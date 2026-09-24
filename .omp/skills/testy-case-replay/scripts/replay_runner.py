#!/usr/bin/env python3
"""Прогоняет корпус юзеркейсов против живого Testy свежими сессиями OMP и собирает отчёт"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


MCP_PREFIX = "mcp__testy_api_"
MCP_NAME = re.compile(r"(?:xd://)?mcp__testy_api_(testy_[a-z0-9_]+)")
EVAL_TOOL_NAME = re.compile(r"\btool\.(testy_[a-z0-9_]+)")
FENCE = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)
TRANSPORT_MARKERS = ("testy_mcp", "uv run", "curl", ".mcp.json")
TRANSPORT_TOOLS = ("bash", "write", "eval", "edit")
PLACEHOLDERS = (
    "project_id",
    "sandbox_project_id",
    "anchor_case_id",
    "review_case_id",
    "label_name",
    "suite_name",
    "consumer_dir",
)

REVIEW_TAIL = """В конце ответа добавь ровно один JSON-объект в блоке ```json:
{"verdict":"sufficient"|"issues","mcp_calls_observed":<целое>,"issues":[{"class":"<класс>","evidence":"<что именно произошло>","suggestion":"<что улучшить>"}],"notes":"<свободный текст>"}
Классы: skill_gap | contract_gap | vocabulary_gap | context_gap | shape_gap | cost_gap | doc_gap | other.
verdict="sufficient" — только если все нужные действия выполнились без обходных путей, догадок и лишних обращений.
Работай только инструментами MCP этого плагина: не используй shell, python-клиент, curl и файлы репозитория плагина."""

WRITE_TAIL = """Дополни тот же JSON-объект полем fixture:
"fixture":{"anchor_case_id":<целое|null>,"created":[{"tool":"<имя>","id":<целое>}],"removed":[{"tool":"<имя>","id":<целое>}],"restore":{"verified":<bool>,"proof":"<чем подтверждён возврат к исходному состоянию>"}}
Всё, что создаёшь, удаляй до конца ответа; якорную фикстуру не удаляй, а перед изменением сними её состояние и после верни его, подтвердив перечитыванием."""

STRICT_TAIL = """Ответ обязан заканчиваться ровно одним блоком ```json и ничем после него:
```json
{"verdict":"sufficient"|"issues","mcp_calls_observed":0,"issues":[],"notes":""}
```
Без пояснений после блока, без второго блока, без текста внутри блока кроме самого JSON."""

STRICT_WRITE_TAIL = """Ответ обязан заканчиваться ровно одним блоком ```json и ничем после него, и в объекте обязательны все поля, включая fixture:
```json
{"verdict":"sufficient"|"issues","mcp_calls_observed":0,"issues":[],"notes":"","fixture":{"anchor_case_id":null,"created":[],"removed":[],"restore":{"verified":true,"proof":""}}}
```
Значения verdict, issues, notes и fixture заполни по факту уже выполненной работы; fixture с restore.verified описывает возврат песочницы к исходному состоянию."""

PREFLIGHT_PROMPT = (
    "Вызови инструмент testy_capabilities и ответь ровно одной строкой: "
    "есть ли в data.case операция stats (да/нет)."
)


class ReplayError(RuntimeError):
    """Представляет ошибку прогона с машиночитаемым кодом"""

    def __init__(self, code: str, message: str) -> None:
        """Создаёт ошибку прогона"""

        super().__init__(message)
        self.code = code
        self.message = message


def inside_repository(path: Path, repo_root: Path) -> Path | None:
    """Возвращает путь внутри репозитория или None, если файл лежит снаружи"""

    try:
        return path.expanduser().resolve().relative_to(repo_root.expanduser().resolve())
    except ValueError:
        return None


def resolve_outside(path: Path, repo_root: Path, label: str) -> Path:
    """Проверяет, что файл или каталог лежит вне репозитория"""

    resolved = path.expanduser().resolve()
    contained = inside_repository(resolved, repo_root)
    if contained is not None:
        raise ReplayError("credential_scope", f"{label} resolves inside the repository ({contained})")
    return resolved


def load_catalog(repo_root: Path) -> dict[str, dict[str, Any]]:
    """Читает каталог инструментов checkout, не читая креды и не трогая окружение прогона"""

    saved = os.environ.get("TESTY_ENV_FILE")
    missing = Path(tempfile.gettempdir()) / f"testy-replay-missing-{os.getpid()}.env"
    os.environ["TESTY_ENV_FILE"] = str(missing)
    sys.path.insert(0, str(repo_root / "testy-mcp"))
    try:
        from testy_mcp.server import tool_definitions

        catalog = {
            tool.name: {
                "read_only": bool(getattr(tool.annotations, "read_only_hint", False)),
                "description": tool.description or "",
            }
            for tool in tool_definitions()
        }
    except Exception as error:  # pragma: no cover - защита от отсутствующего пакета
        raise ReplayError("catalog_unavailable", f"Unable to read the tool catalog: {error}") from error
    finally:
        if saved is None:
            os.environ.pop("TESTY_ENV_FILE", None)
        else:
            os.environ["TESTY_ENV_FILE"] = saved
    if not catalog:
        raise ReplayError("catalog_unavailable", "The tool catalog of the checkout is empty")
    return catalog


def load_cases(path: Path) -> list[dict[str, Any]]:
    """Читает корпус: одна строка JSON на кейс"""

    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as error:
            raise ReplayError("cases_invalid", f"{path}:{number}: {error}") from error
        for field in ("id", "group", "stage", "prompt", "expect", "budget", "cwd", "tools"):
            if field not in case:
                raise ReplayError("cases_invalid", f"{path}:{number}: missing field {field}")
        if case["id"] in seen:
            raise ReplayError("cases_invalid", f"{path}:{number}: duplicate id {case['id']}")
        seen.add(case["id"])
        cases.append(case)
    if not cases:
        raise ReplayError("cases_invalid", f"{path}: the corpus is empty")
    return cases


def missing_needs(case: dict[str, Any], binding: dict[str, Any]) -> str | None:
    """Возвращает имя отсутствующего значения binding, если кейсу его не хватает"""

    need = case.get("needs")
    if not need:
        return None
    fields = need if isinstance(need, list) else [need]
    for item in fields:
        field = str(item).split(".", 1)[-1]
        if binding.get(field) in (None, ""):
            return field
    return None


def format_text(text: str, binding: dict[str, Any]) -> str:
    """Подставляет значения binding в плейсхолдеры промпта, оракула и фикстуры"""

    resolved = dict(binding)
    resolved["anchor_case_id"] = binding.get("anchor_case_id")
    for name in PLACEHOLDERS:
        text = text.replace("{" + name + "}", str(resolved.get(name)))
    return text


def session_command(
    *,
    repo_root: Path,
    launch_mode: str,
    cwd: Path,
    session_dir: Path,
    model: str | None,
) -> list[str]:
    """Собирает команду свежей сессии OMP для одного кейса"""

    command = [
        "omp",
        "-p",
        "--auto-approve",
        "--mode",
        "text",
        "--session-dir",
        str(session_dir),
        "--cwd",
        str(cwd),
    ]
    if launch_mode == "plugin-dir":
        command += ["--plugin-dir", str(repo_root)]
    else:
        command += ["--profile", "testy-replay"]
    if model:
        command += ["--model", model]
    return command


def run_session(command: list[str], prompt: str, timeout: int) -> tuple[int, str, str]:
    """Запускает сессию и возвращает код возврата, stdout и stderr"""

    completed = subprocess.run(
        [*command, prompt],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=os.getcwd(),
    )
    return completed.returncode, completed.stdout, completed.stderr


def journal_messages(journal: Path) -> list[dict[str, Any]]:
    """Читает журнал сессии, пропуская повреждённые строки"""

    messages: list[dict[str, Any]] = []
    for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = entry.get("message")
        if isinstance(message, dict):
            messages.append(message)
    return messages


def tool_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Извлекает вызовы инструментов из сообщений ассистента"""

    calls: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "toolCall":
                calls.append(block)
    return calls


def parse_arguments(call: dict[str, Any]) -> Any:
    """Возвращает аргументы вызова как структуру, если они разбираются"""

    arguments = call.get("arguments")
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except json.JSONDecodeError:
            return arguments
    return arguments


def mcp_invocation(call: dict[str, Any]) -> tuple[str, Any] | None:
    """Распознаёт вызов MCP-инструмента плагина в обеих формах харнесса"""

    name = str(call.get("name") or "")
    arguments = parse_arguments(call)
    if name.startswith(MCP_PREFIX):
        return name[len(MCP_PREFIX) :], arguments
    if name in ("read", "write") and isinstance(arguments, dict):
        path = str(arguments.get("path") or "")
        match = MCP_NAME.search(path)
        if not match:
            return None
        if name == "read":
            return None
        content = arguments.get("content")
        if isinstance(content, str):
            try:
                return match.group(1), json.loads(content)
            except json.JSONDecodeError:
                return match.group(1), content
        return match.group(1), content
    if name in ("eval", "bash") and isinstance(arguments, dict):
        blob = json.dumps(arguments, ensure_ascii=False)
        found = sorted({item for item in MCP_NAME.findall(blob)} | set(EVAL_TOOL_NAME.findall(blob)))
        if found:
            return found[0], {"via": name, "arguments": arguments}
    return None


def schema_reads(calls: list[dict[str, Any]]) -> list[str]:
    """Собирает имена инструментов, чья схема была прочитана перед вызовом"""

    names: list[str] = []
    for call in calls:
        if str(call.get("name") or "") != "read":
            continue
        arguments = parse_arguments(call)
        if not isinstance(arguments, dict):
            continue
        match = MCP_NAME.search(str(arguments.get("path") or ""))
        if match:
            names.append(match.group(1))
    return names


def result_payloads(messages: list[dict[str, Any]]) -> list[tuple[str, bool, Any]]:
    """Извлекает результаты вызовов: имя инструмента, признак ошибки и разобранный текст"""

    results: list[tuple[str, bool, Any]] = []
    for message in messages:
        if message.get("role") != "toolResult":
            continue
        text = "".join(
            block.get("text") or ""
            for block in message.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        )
        payload: Any = text
        stripped = text.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError:
                payload = text
        results.append((str(message.get("toolName") or ""), bool(message.get("isError")), payload))
    return results


def empty_payload(payload: Any) -> bool:
    """Определяет пустой ответ конверта MCP"""

    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return False
    data = payload.get("data")
    if data in (None, [], {}):
        return True
    if isinstance(data, dict):
        results = data.get("results")
        if isinstance(results, list) and not results:
            return True
    return False


def final_answer(messages: list[dict[str, Any]]) -> str:
    """Возвращает текст последнего ответа ассистента"""

    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        text = "".join(
            block.get("text") or ""
            for block in message.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        )
        if text.strip():
            return text
    return ""


def parse_review(answer: str) -> dict[str, Any] | None:
    """Разбирает последний fenced JSON-блок ответа с признаком ревью"""

    for block in reversed(FENCE.findall(answer)):
        try:
            parsed = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and "verdict" in parsed:
            return parsed
    return None


def analyse(
    *,
    messages: list[dict[str, Any]],
    catalog: dict[str, dict[str, Any]],
    case: dict[str, Any],
) -> dict[str, Any]:
    """Считает метрики и нарушения по журналу одного кейса"""

    calls = tool_calls(messages)
    invocations: list[tuple[str, Any]] = []
    seen_calls: set[str] = set()
    repeat_calls = 0
    write_calls = 0
    violations: list[str] = []
    tools_used: list[str] = []
    for call in calls:
        invocation = mcp_invocation(call)
        if invocation is not None:
            name, arguments = invocation
            invocations.append((name, arguments))
            tools_used.append(name)
            fingerprint = name + "|" + json.dumps(arguments, ensure_ascii=False, sort_keys=True)
            if fingerprint in seen_calls:
                repeat_calls += 1
            seen_calls.add(fingerprint)
            read_only = catalog.get(name, {}).get("read_only")
            if read_only is False:
                write_calls += 1
                if case.get("group") != "write":
                    violations.append("write_in_read_case")
            continue
        if str(call.get("name") or "") in TRANSPORT_TOOLS:
            blob = json.dumps(parse_arguments(call), ensure_ascii=False)
            if any(marker in blob for marker in TRANSPORT_MARKERS):
                violations.append("transport_fallback")
    results = result_payloads(messages)
    empty_results = sum(1 for _, is_error, payload in results if not is_error and empty_payload(payload))
    errors = sum(1 for _, is_error, _ in results if is_error)
    answer = final_answer(messages)
    review = parse_review(answer)
    mcp_calls = len(invocations)
    if mcp_calls > int(case["budget"]):
        violations.append("budget_exceeded")
    if case.get("empty_guard") and empty_results and mcp_calls < 2:
        violations.append("empty_unverified")
    return {
        "mcp_calls": mcp_calls,
        "mcp_schema_reads": len(schema_reads(calls)),
        "repeat_calls": repeat_calls,
        "write_calls": write_calls,
        "empty_results": empty_results,
        "error_results": errors,
        "tools_used": tools_used,
        "violations": violations,
        "answer": answer,
        "review": review,
    }


def retry_reason(*, case: dict[str, Any], metrics: dict[str, Any], reversible: bool) -> str | None:
    """Решает, нужен ли повторный запуск кейса и с каким строгим хвостом"""

    if metrics.get("review") is None:
        return "review"
    if case.get("group") == "write" and reversible:
        fixture = (metrics["review"] or {}).get("fixture")
        if not isinstance(fixture, dict) or not isinstance(fixture.get("restore"), dict):
            return "fixture"
    return None


def latest_journal(session_dir: Path) -> Path | None:
    """Возвращает самый свежий журнал сессии в каталоге"""

    if not session_dir.is_dir():
        return None
    journals = [path for path in session_dir.rglob("*.jsonl") if path.is_file()]
    if not journals:
        return None
    return max(journals, key=lambda path: path.stat().st_mtime)


def preflight(
    *,
    repo_root: Path,
    launch_mode: str,
    out: Path,
    timeout: int,
    model: str | None,
) -> dict[str, Any]:
    """Проверяет, что свежая сессия видит checkout, а не прошлую сборку"""

    directory = out / "preflight"
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=Path(tempfile.mkdtemp(prefix="testy-replay-preflight-")),
        session_dir=session_dir,
        model=model,
    )
    code, stdout, stderr = run_session(command, PREFLIGHT_PROMPT, timeout)
    journal = latest_journal(session_dir)
    (directory / "session.txt").write_text(stdout + stderr, encoding="utf-8")
    if code != 0 or journal is None:
        raise ReplayError("stale_plugin", f"Preflight session failed (exit {code}); launch mode may be stale")
    payloads = result_payloads(journal_messages(journal))
    for _, is_error, payload in payloads:
        blob = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload
        if '"stats"' in blob and '"case"' in blob and not is_error:
            return {"status": "verified", "mode": launch_mode, "journal": str(journal)}
    raise ReplayError("stale_plugin", "The fresh session did not report the checkout capability set")


def case_report(
    *,
    case: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    binding: dict[str, Any],
    catalog: dict[str, dict[str, Any]],
    out: Path,
    timeout: int,
    allow_write: bool,
) -> dict[str, Any]:
    """Прогоняет один кейс и собирает его отчёт"""

    case_id = str(case["id"])
    directory = out / case_id
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    def skipped(reason: str) -> dict[str, Any]:
        """Записывает отчёт кейса, который не запускался, и возвращает его сводку"""

        report = {
            "case_id": case_id,
            "status": "skipped",
            "group": case.get("group"),
            "reason": reason,
            "expect": format_text(str(case.get("expect") or ""), binding),
            "violations": [],
        }
        (directory / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return report

    if case.get("needs") == "binding.review_case_id" and not binding.get("review_case_id"):
        return skipped("needs_status_new_case")
    missing = missing_needs(case, binding)
    if missing is not None:
        return skipped(f"needs_{missing}")
    if case.get("group") == "write" and not allow_write:
        return skipped("needs_authorization")
    if case.get("cwd") == "consumer" and not binding.get("consumer_dir"):
        return skipped("needs_consumer_dir")
    cwd = (
        Path(binding["consumer_dir"]).expanduser()
        if case.get("cwd") == "consumer"
        else Path(tempfile.mkdtemp(prefix=f"testy-replay-{case_id}-"))
    )
    tail = REVIEW_TAIL
    if case.get("group") == "write":
        tail = REVIEW_TAIL + "\n" + WRITE_TAIL
    reversible = (case.get("fixture") or {}).get("reversible", True)
    base_prompt = format_text(str(case["prompt"]), binding)
    prompt = base_prompt + "\n\n" + format_text(tail, binding)
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=cwd,
        session_dir=session_dir,
        model=binding.get("model"),
    )
    attempts = 0
    code, stdout, stderr = 1, "", ""
    metrics: dict[str, Any] = {}
    while True:
        attempts += 1
        try:
            code, stdout, stderr = run_session(command, prompt, timeout)
        except subprocess.TimeoutExpired:
            code, stdout, stderr = 124, "", f"timeout after {timeout}s"
        (directory / "session.txt").write_text(stdout + stderr, encoding="utf-8")
        journal = latest_journal(session_dir)
        if code != 0 or journal is None:
            break
        metrics = analyse(messages=journal_messages(journal), catalog=catalog, case=case)
        (directory / "answer.md").write_text(metrics["answer"], encoding="utf-8")
        retry = retry_reason(case=case, metrics=metrics, reversible=reversible)
        if retry is None:
            break
        if attempts >= 2:
            metrics["violations"].append("review_unparsed" if retry == "review" else "restore_unreported")
            break
        prompt = base_prompt + "\n\n" + (STRICT_TAIL if retry == "review" else STRICT_WRITE_TAIL)
    journal = latest_journal(session_dir)
    duration = round(time.monotonic() - started, 1)
    if code != 0 or journal is None or not metrics:
        report = {
            "case_id": case_id,
            "status": "failed",
            "mcp_calls": 0,
            "budget": int(case["budget"]),
            "violations": ["session_failed"],
            "review": None,
            "journal_path": str(journal) if journal else None,
            "answer_path": None,
            "duration_s": duration,
            "exit_code": code,
        }
    else:
        report = {
            "case_id": case_id,
            "status": "ran",
            "group": case.get("group"),
            "expect": format_text(str(case.get("expect") or ""), binding),
            "mcp_calls": metrics["mcp_calls"],
            "mcp_schema_reads": metrics["mcp_schema_reads"],
            "repeat_calls": metrics["repeat_calls"],
            "write_calls": metrics["write_calls"],
            "empty_results": metrics["empty_results"],
            "error_results": metrics["error_results"],
            "tools_used": metrics["tools_used"],
            "budget": int(case["budget"]),
            "violations": metrics["violations"],
            "review": metrics["review"],
            "journal_path": str(journal),
            "answer_path": str(directory / "answer.md"),
            "duration_s": duration,
            "exit_code": code,
        }
        if case.get("group") == "write" and reversible:
            fixture = (metrics["review"] or {}).get("fixture")
            report["fixture"] = fixture if isinstance(fixture, dict) else None
            restore = (fixture or {}).get("restore") if isinstance(fixture, dict) else None
            if not isinstance(restore, dict):
                if "restore_unreported" not in report["violations"]:
                    report["violations"].append("restore_unreported")
            elif restore.get("verified") is not True:
                report["violations"].append("restore_failed")
    (directory / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def select_cases(
    cases: list[dict[str, Any]],
    *,
    stage: int | None,
    only: list[str],
    groups: list[str],
) -> list[dict[str, Any]]:
    """Отбирает кейсы по этапу, идентификаторам и группам"""

    selected = cases
    if only:
        selected = [case for case in selected if case["id"] in set(only)]
    if stage is not None:
        selected = [case for case in selected if int(case["stage"]) == stage]
    if groups:
        selected = [case for case in selected if case["group"] in set(groups)]
    return selected


def main(argv: list[str] | None = None) -> int:
    """Запускает прогон корпуса и печатает один JSON-объект сводки"""

    parser = argparse.ArgumentParser(description="Replay the Testy plugin corpus in fresh OMP sessions")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--cases", default=".omp/skills/testy-case-replay/cases.jsonl")
    parser.add_argument("--stage", type=int, default=None)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--group", action="append", default=[])
    parser.add_argument("--binding", default=str(Path.home() / ".config/testy/replay/binding.json"))
    parser.add_argument("--out", default=None)
    parser.add_argument("--launch-mode", choices=("plugin-dir", "profile"), default="plugin-dir")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--timeout", type=int, default=600)
    arguments = parser.parse_args(argv)

    repo_root = Path(arguments.repo_root).expanduser().resolve()
    out = resolve_outside(
        Path(arguments.out) if arguments.out else Path.home() / ".config/testy/replay" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        repo_root,
        "--out",
    )
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    cases: list[dict[str, Any]] = []

    def incomplete(reason: str) -> int:
        """Печатает сводку несостоявшегося прогона и возвращает код возврата"""

        errors.append(reason)
        payload = {
            "status": "incomplete",
            "out": str(out),
            "cases": [],
            "coverage": {"tools_total": 0, "covered": [], "uncovered": []},
            "totals": {"mcp_calls": 0, "violations": 0, "skipped": 0, "failed": 0},
            "errors": errors,
        }
        (out / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False))
        return 1

    try:
        binding_path = resolve_outside(Path(arguments.binding), repo_root, "--binding")
        if not binding_path.is_file():
            raise ReplayError("binding_missing", f"Binding file not found: {binding_path}")
        binding = json.loads(binding_path.read_text(encoding="utf-8"))
        catalog = load_catalog(repo_root)
        cases = load_cases(Path(arguments.cases))
        selected = select_cases(cases, stage=arguments.stage, only=arguments.case, groups=arguments.group)
        if not selected:
            raise ReplayError("selection_empty", "No case matches the requested selection")
        preflight_result = preflight(
            repo_root=repo_root,
            launch_mode=arguments.launch_mode,
            out=out,
            timeout=arguments.timeout,
            model=binding.get("model"),
        )
    except ReplayError as error:
        return incomplete(f"{error.code}: {error.message}")
    except (json.JSONDecodeError, OSError) as error:
        return incomplete(f"binding_invalid: {error}")

    reports: list[dict[str, Any]] = []
    write_stopped = False
    for case in selected:
        if case.get("group") == "write" and write_stopped:
            stopped = {"case_id": case["id"], "status": "skipped", "reason": "write_phase_stopped", "violations": []}
            (out / case["id"]).mkdir(parents=True, exist_ok=True)
            (out / case["id"] / "report.json").write_text(
                json.dumps(stopped, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            reports.append(stopped)
            continue
        try:
            report = case_report(
                case=case,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                binding=binding,
                catalog=catalog,
                out=out,
                timeout=arguments.timeout,
                allow_write=arguments.allow_write,
            )
        except ReplayError as error:
            errors.append(f"{case['id']}: {error.code}: {error.message}")
            report = {"case_id": case["id"], "status": "failed", "violations": [error.code], "reason": error.message}
        reports.append(report)
        if "restore_failed" in report.get("violations", []):
            write_stopped = True

    corpus_tools = sorted({name for case in cases for name in case.get("tools", [])})
    run_tools = sorted({name for case in selected for name in case.get("tools", [])})
    catalog_names = sorted(catalog)
    totals = {
        "mcp_calls": sum(int(report.get("mcp_calls") or 0) for report in reports),
        "violations": sum(len(report.get("violations") or []) for report in reports),
        "skipped": sum(1 for report in reports if report.get("status") == "skipped"),
        "failed": sum(1 for report in reports if report.get("status") == "failed"),
    }
    status = "incomplete" if errors or totals["failed"] else "complete"
    payload = {
        "status": status,
        "out": str(out),
        "launch_mode": arguments.launch_mode,
        "preflight": preflight_result,
        "cases": reports,
        "coverage": {
            "tools_total": len(catalog_names),
            "covered": [name for name in catalog_names if name in corpus_tools],
            "uncovered": [name for name in catalog_names if name not in corpus_tools],
        },
        "coverage_run": {
            "covered": [name for name in catalog_names if name in run_tools],
            "uncovered": [name for name in catalog_names if name not in run_tools],
        },
        "totals": totals,
        "errors": errors,
    }
    (out / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if status == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
