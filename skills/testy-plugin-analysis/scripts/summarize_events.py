#!/usr/bin/env python3
"""Считает измеримые факты по нормализованному потоку событий

Скрипт читает `events.jsonl`, созданный `normalize_events.py`, и печатает один
JSON-объект. Он не ходит в сеть, не обращается к Testy и не делает выводов о
причинах: повторы, ошибки и покрытие — это наблюдения для последующего анализа
агентом.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

FORMAT_VERSION = 1


def read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"{path}:{line_number}: {error}") from error
        if not isinstance(record, dict):
            raise ValueError(f"{path}:{line_number}: event is not an object")
        events.append(record)
    return events


def signature(event: dict[str, Any]) -> str:
    payload = json.dumps(event.get("args") or {}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def by_session(events: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        grouped[str(event.get("session") or "unknown")].append(event)
    return grouped


def count_repeats(events: list[dict[str, Any]]) -> dict[str, int]:
    """Считает повторный идентичный вызов после успешного результата

    Идентичный вызов до результата — это ретрай (считается отдельно); повтор
    после успеха — дублирующая работа, которую агент мог не делать.
    """

    repeats: Counter[str] = Counter()
    previous: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        if event.get("kind") != "tool_call" or not event.get("tool"):
            continue
        key = (str(event["tool"]), signature(event))
        earlier = previous.get(key)
        if earlier is not None and earlier.get("outcome") == "success":
            repeats[str(event["tool"])] += 1
        previous[key] = event
    return dict(sorted(repeats.items()))


def count_retries(events: list[dict[str, Any]]) -> dict[str, int]:
    """Считает вызов, непосредственно следующий за результатом с ошибкой"""

    retries: Counter[str] = Counter()
    for index in range(1, len(events)):
        previous = events[index - 1]
        current = events[index]
        if previous.get("outcome") == "error" and current.get("kind") == "tool_call" and current.get("tool"):
            retries[str(current["tool"])] += 1
    return dict(sorted(retries.items()))


def _non_empty(events: list[dict[str, Any]], counter) -> dict[str, dict[str, int]]:
    """Оставляет только сессии, где счётчик что-то нашёл"""

    result: dict[str, dict[str, int]] = {}
    for session, group in sorted(by_session(events).items()):
        counts = counter(group)
        if counts:
            result[session] = counts
    return result


def count_mcp(events: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Считает вызовы MCP-инструментов по имени, даже когда их делает shell

    Хост монтирует MCP ещё и командами (`mcp__testy_api_<tool>`), поэтому вызов
    Testy идёт как вызов bash. Без отдельного счётчика такой прогон выглядит как
    «MCP не использовался», хотя каждая строка отчёта построена на нём.
    """

    counts: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    for event in events:
        if event.get("kind") != "tool_call":
            continue
        for name in event.get("mcp_tools") or []:
            counts[str(name)] += 1
            if event.get("outcome") == "error":
                errors[str(name)] += 1
    return {
        name: {"calls": calls, "errors": errors.get(name, 0)}
        for name, calls in sorted(counts.items())
    }


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    kinds = Counter(str(event.get("kind") or "unknown") for event in events)
    outcomes = Counter(str(event.get("outcome") or "unknown") for event in events)
    tools: dict[str, dict[str, Any]] = {}
    sources = Counter(str(event.get("source") or "unknown") for event in events)
    sessions = Counter(str(event.get("session") or "unknown") for event in events)
    times = sorted(str(event["time"]) for event in events if event.get("time"))
    turns = {str(event["turn"]) for event in events if event.get("turn") is not None}

    for event in events:
        tool = event.get("tool")
        if not tool:
            continue
        bucket = tools.setdefault(str(tool), {"calls": 0, "errors": 0, "unknown_outcome": 0, "result_chars": 0})
        if event.get("kind") == "tool_call":
            bucket["calls"] += 1
            if event.get("outcome") == "error":
                bucket["errors"] += 1
            elif event.get("outcome") == "unknown":
                bucket["unknown_outcome"] += 1
        if event.get("kind") == "tool_result":
            bucket["result_chars"] += int(event.get("result_chars") or 0)

    return {
        "format_version": FORMAT_VERSION,
        "events": len(events),
        "kinds": dict(sorted(kinds.items())),
        "outcomes": dict(sorted(outcomes.items())),
        "tools": dict(sorted(tools.items())),
        "mcp_tools": count_mcp(events),
        "repeats": {"by_session": _non_empty(events, count_repeats)},
        "retries_after_error": {"by_session": _non_empty(events, count_retries)},
        "coverage": {
            "sources": dict(sorted(sources.items())),
            "sessions": len([name for name in sessions if name != "unknown"]),
            "turns": len(turns),
            "first_time": times[0] if times else None,
            "last_time": times[-1] if times else None,
            "events_without_time": sum(1 for event in events if not event.get("time")),
            "events_without_session": sum(1 for event in events if not event.get("session")),
            "unparsed_events": sum(1 for event in events if event.get("kind") == "unparsed"),
        },
        "catalog": {
            "checked": False,
            "unknown_tools": [],
        },
    }


def compare_catalog(summary: dict[str, Any], catalog_path: Path) -> None:
    payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    names = {item.get("name") for item in payload.get("tools", []) if item.get("name")}
    known = set(summary["tools"])
    summary["catalog"] = {
        "checked": True,
        "declared": len(names),
        "unknown_tools": sorted(known - names),
        "unused_declared": sorted(names - known),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize normalized agent-session events")
    parser.add_argument("--events", required=True, help="events.jsonl produced by normalize_events.py")
    parser.add_argument("--out", default=None, help="optional JSON output path")
    parser.add_argument("--catalog", default=None, help="optional JSON output of skill_gate.py catalog")
    arguments = parser.parse_args(argv)

    events_path = Path(arguments.events)
    if not events_path.is_file():
        print(json.dumps({"error": "events_not_found", "path": str(events_path)}))
        return 2
    try:
        events = read_events(events_path)
    except (OSError, ValueError) as error:
        print(json.dumps({"error": "unreadable_events", "detail": str(error)}))
        return 2

    summary = summarize(events)
    if arguments.catalog:
        catalog_path = Path(arguments.catalog)
        if not catalog_path.is_file():
            print(json.dumps({"error": "catalog_not_found", "path": str(catalog_path)}))
            return 2
        compare_catalog(summary, catalog_path)

    text = json.dumps(summary, ensure_ascii=False, indent=2)
    if arguments.out:
        output = Path(arguments.out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
