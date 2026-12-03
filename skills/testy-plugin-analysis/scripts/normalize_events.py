#!/usr/bin/env python3
"""Приводит один артефакт сессии агента к общему потоку событий

Скрипт читает только переданный файл, не ходит в сеть и не обращается к Testy.
Формат входа заранее неизвестен: поддерживаются JSONL, JSON-массив, объект с
`messages`/`events` и текст. Неизвестные записи сохраняются как `message`, а не
отбрасываются, чтобы потеря данных была видна в счётчике `unparsed`.

Секреты вычищаются до записи: значения по именам полей и userinfo в URL.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

FORMAT_VERSION = 1
SECRET_KEY = re.compile(
    r"(token|secret|password|passwd|authorization|api[_-]?key|cookie|credential|private[_-]?key|session[_-]?key)",
    re.IGNORECASE,
)
URL_USERINFO = re.compile(r"(?<=//)[^/\s@]+@")
# OMP mounts MCP tools as shell commands too (`mcp__testy_api_testy_case_get`), so a
# Testy call arrives as a bash call whose command line names the tool. The name is
# taken from the command text, because otherwise every MCP call is invisible in the
# measurement and the plugin looks unused.
MCP_COMMAND = re.compile(r"\bmcp__[A-Za-z0-9_]+")
MAX_TEXT = 4000

TOOL_NAME_KEYS = ("tool", "tool_name", "toolName", "name")
TOOL_ARGS_KEYS = ("arguments", "args", "input", "parameters")
RESULT_KEYS = ("result", "output", "content", "tool_result", "toolResult")
ERROR_KEYS = ("error", "is_error", "isError")
TIME_KEYS = ("time", "timestamp", "created_at", "createdAt", "at")
TURN_KEYS = ("turn", "turn_id", "turnId")
SESSION_KEYS = ("session", "session_id", "sessionId")
CALL_KEYS = ("call_id", "callId", "tool_use_id", "toolUseId", "id")
KIND_KEYS = ("kind", "type", "role", "event")


def _flatten(value: Any, prefix: str = "") -> Iterable[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _flatten(item, f"{prefix}.{key}" if prefix else str(key))
    else:
        yield prefix, value


def _find(record: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in record and record[key] not in (None, ""):
            return record[key]
    flat = dict(_flatten(record))
    for key in keys:
        for path, value in flat.items():
            if path.split(".")[-1] == key and value not in (None, ""):
                return value
    return None


def link_results(events: list[dict[str, Any]]) -> None:
    """Переносит исход результата на исходный вызов по call_id

    Без этой связи ошибка результата не приписывается инструменту, и отчёт
    показывал бы «неизвестный исход» у успешно завершённого вызова.
    """

    calls = {
        str(event["call_id"]): event
        for event in events
        if event.get("kind") == "tool_call" and event.get("call_id") is not None
    }
    for event in events:
        if event.get("kind") != "tool_result":
            continue
        call = calls.get(str(event.get("call_id")))
        if call is None:
            continue
        if not event.get("tool"):
            event["tool"] = call.get("tool")
        call["outcome"] = event.get("outcome", "unknown")
        if event.get("outcome") == "error":
            call["error_evidence"] = event.get("evidence")


def redact(value: Any) -> tuple[Any, int]:
    """Возвращает значение без секретов и число вычищенных полей"""

    removed = 0
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if SECRET_KEY.fullmatch(key) or SECRET_KEY.search(key):
                removed += 1
                continue
            cleaned[key], count = redact(item)
            removed += count
        return cleaned, removed
    if isinstance(value, list):
        items = []
        for item in value:
            cleaned, count = redact(item)
            items.append(cleaned)
            removed += count
        return items, removed
    if isinstance(value, str):
        return URL_USERINFO.sub("[redacted]@", value), removed
    return value, removed


def canonical_tool(name: Any) -> str | None:
    """Возвращает имя Testy-инструмента без префикса харнесса

    Хосты монтируют MCP-инструменты под своими именами (`mcp__<server>__<tool>`,
    `mcp_<server>_<tool>`, `mcp__<plugin>_<server>_<tool>`), поэтому сравнение с
    каталогом checkout возможно только после отбрасывания этого префикса.
    """

    if name is None:
        return None
    text = str(name)
    index = text.rfind("testy_")
    return text[index:] if index > 0 else text


def normalize_record(record: dict[str, Any], source: str, index: int, evidence: str) -> dict[str, Any]:
    """Строит одно нормализованное событие из произвольной записи"""

    tool = _find(record, TOOL_NAME_KEYS)
    args = _find(record, TOOL_ARGS_KEYS)
    result = _find(record, RESULT_KEYS)
    error = _find(record, ERROR_KEYS)
    kind = _find(record, KIND_KEYS)
    declared = kind.lower() if isinstance(kind, str) else ""
    if declared == "unparsed":
        event_kind = "unparsed"
    elif declared in {"tool_result", "tool_response", "function_result", "command_output", "result"}:
        event_kind = "tool_result"
    elif declared in {"tool_use", "tool_call", "function_call", "command"} or tool:
        event_kind = "tool_call"
    elif isinstance(error, (str, bool)) and error not in (False, "", None):
        event_kind = "error"
    elif result is not None and tool is None and declared not in {"user", "assistant", "message", "human", "ai"}:
        event_kind = "tool_result"
    else:
        event_kind = "message"

    text = record.get("content") or record.get("text") or record.get("message") or ""
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    is_error = error not in (None, False, "", 0)
    if event_kind == "tool_result":
        outcome = "error" if is_error else ("success" if (error is False or result is not None or text) else "unknown")
        result_chars = len(text)
    else:
        outcome = "error" if is_error else ("success" if result is not None else "unknown")
        result_chars = len(text) if result is not None else None
    mcp_tools: list[str] = []
    if event_kind == "tool_call" and isinstance(args, dict):
        command = args.get("command")
        if isinstance(command, str):
            mcp_tools = sorted(
                {name for name in map(canonical_tool, MCP_COMMAND.findall(command)) if name and name.startswith("testy_")}
            )
    cleaned_args, removed_args = redact(args if isinstance(args, dict) else {"value": args}) if args is not None else ({}, 0)
    cleaned_text, removed_text = redact(text[:MAX_TEXT])

    return {
        "event": index,
        "source": source,
        "session": _find(record, SESSION_KEYS),
        "turn": _find(record, TURN_KEYS),
        "time": _find(record, TIME_KEYS),
        "kind": event_kind,
        "declared_kind": kind if isinstance(kind, str) else None,
        "tool": canonical_tool(tool),
        "mcp_tools": mcp_tools,
        "raw_tool": str(tool) if tool is not None else None,
        "call_id": _find(record, CALL_KEYS),
        "outcome": outcome,
        "text": cleaned_text,
        "args": cleaned_args,
        "result_chars": result_chars,
        "evidence": evidence,
        "_redactions": removed_args + removed_text,
    }


def flatten_omp(records: list[Any]) -> list[dict[str, Any]]:
    """Разворачивает запись OMP-сессии в события канонического вида

    OMP хранит одну строку на факт: `message` с массивом блоков (`text`,
    `thinking`, `toolCall`) и `toolResult` с `toolName`/`toolCallId`, а также
    `custom`-события с типом в `customType`. Родовой разбор видит в такой строке
    `message` и не находит ни `name`, ни `call_id`, поэтому сессия теряла и
    вызовы, и их связь с результатами. Здесь строки превращаются в плоские
    события, которые родовой код нормализует как обычно.

    Один вызов записан дважды: блок `toolCall` в ответе ассистента и событие
    `tool_execution_start` с тем же `toolCallId`. Блок первичен — он несёт
    аргументы, — поэтому событие с уже известным id пропускается, иначе вызов
    считался бы дважды и портил и повторы, и долю ошибок.
    """

    session_id = next(
        (
            record["id"]
            for record in records
            if isinstance(record, dict) and record.get("type") == "session" and record.get("id")
        ),
        None,
    )
    recorded_calls = {
        block.get("id")
        for record in records
        if isinstance(record, dict) and isinstance(record.get("message"), dict)
        for block in record["message"].get("content") or []
        if isinstance(block, dict) and block.get("type") == "toolCall" and block.get("id")
    }
    flattened: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            flattened.append(record)
            continue
        if record.get("type") == "custom":
            data = record.get("data") if isinstance(record.get("data"), dict) else {}
            if record.get("customType") != "tool_execution_start" or not data.get("toolName"):
                continue
            if data.get("toolCallId") in recorded_calls:
                continue
            flattened.append(
                {
                    "type": "tool_call",
                    "name": data.get("toolName"),
                    "arguments": data.get("args"),
                    "id": data.get("toolCallId"),
                    "timestamp": record.get("timestamp"),
                }
            )
            continue
        if record.get("type") != "message":
            continue
        message = record.get("message") if isinstance(record.get("message"), dict) else {}
        role = message.get("role")
        blocks = message.get("content")
        if not isinstance(blocks, list):
            flipped = {"type": "message", "role": role, "text": blocks, "timestamp": record.get("timestamp")}
            flattened.append(flipped)
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "toolCall":
                flattened.append(
                    {
                        "type": "tool_call",
                        "name": block.get("name"),
                        "arguments": block.get("arguments"),
                        "id": block.get("id"),
                        "timestamp": record.get("timestamp"),
                    }
                )
            elif kind == "toolResult" or role == "toolResult":
                flattened.append(
                    {
                        "type": "tool_result",
                        "name": message.get("toolName"),
                        "id": message.get("toolCallId"),
                        "content": block.get("text"),
                        "is_error": bool(message.get("isError")),
                        "timestamp": record.get("timestamp"),
                    }
                )
            elif kind == "text":
                flattened.append(
                    {"type": "message", "role": role, "text": block.get("text"), "timestamp": record.get("timestamp")}
                )
            elif kind == "thinking":
                continue
    if session_id:
        for item in flattened:
            if isinstance(item, dict) and item.get("session") is None:
                item["session"] = session_id
    return flattened


def looks_like_omp(records: list[Any]) -> bool:
    """Определяет собственный формат сессии OMP, не принимая чужой экспорт за него

    Признак — запись `session` с id и хотя бы одна запись `message` с вложенным
    объектом `message`. Одного `type` недостаточно: экспорт другого хоста тоже
    называет записи `message` и был бы разобран не тем адаптером.
    """

    has_session = any(
        isinstance(record, dict) and record.get("type") == "session" and record.get("id") for record in records
    )
    has_message = any(
        isinstance(record, dict) and record.get("type") == "message" and isinstance(record.get("message"), dict)
        for record in records
    )
    return has_session and has_message


def read_records(path: Path) -> tuple[list[Any], str, int]:
    """Возвращает записи, определённый формат и число нераспознанных строк"""

    if path.suffix.lower() in {".jsonl", ".ndjson"}:
        records, unparsed = [], 0
        for line_number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                unparsed += 1
                records.append({"kind": "unparsed", "text": line, "_line": line_number})
        if looks_like_omp(records):
            return flatten_omp(records), "jsonl:omp-session", unparsed
        return records, "jsonl", unparsed

    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(payload, list):
            return payload, "json-array", 0
        for key in ("messages", "events", "entries", "transcript"):
            if isinstance(payload.get(key), list):
                return payload[key], f"json-object:{key}", 0
        return [payload], "json-object", 0

    text = path.read_text(encoding="utf-8", errors="replace")
    return [{"kind": "message", "text": line} for line in text.splitlines() if line.strip()], "text", 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Normalize one agent-session artifact into events.jsonl")
    parser.add_argument("--input", required=True, help="artifact file to read")
    parser.add_argument("--source", required=True, help="source label recorded on every event")
    parser.add_argument("--out", required=True, help="events.jsonl path to write")
    parser.add_argument("--session", default=None, help="session id when the artifact omits it")
    arguments = parser.parse_args(argv)

    source_path = Path(arguments.input)
    if not source_path.is_file():
        print(json.dumps({"error": "input_not_found", "path": str(source_path)}))
        return 2
    output = Path(arguments.out)
    if output.resolve() == source_path.resolve():
        print(json.dumps({"error": "output_overwrites_input", "path": str(output)}))
        return 2

    try:
        records, shape, unparsed = read_records(source_path)
    except (OSError, json.JSONDecodeError) as error:
        print(json.dumps({"error": "unreadable_input", "detail": str(error)}))
        return 2

    events: list[dict[str, Any]] = []
    redactions = 0
    for index, record in enumerate(records, 1):
        if not isinstance(record, dict):
            record = {"kind": "message", "text": str(record)}
        event = normalize_record(record, arguments.source, index, f"{source_path}:{index}")
        if event["session"] is None and arguments.session:
            event["session"] = arguments.session
        redactions += int(event.pop("_redactions", 0))
        events.append(event)
    link_results(events)

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    print(json.dumps({
        "status": "ok",
        "format_version": FORMAT_VERSION,
        "input": str(source_path),
        "shape": shape,
        "records": len(records),
        "events": len(events),
        "unparsed": unparsed,
        "redactions": redactions,
        "out": str(output),
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
