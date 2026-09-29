#!/usr/bin/env python3
"""Собирает независимый join-отчёт «сценарий → инструменты → тесты → живое доказательство»

Отчёт сводит четыре независимых среза, которые нельзя сворачивать в один процент:

* ``inventory`` — сколько сгенерированных кандидатов получили бизнес-классификацию;
* ``specification`` — сколько утверждённых сценариев схемно валидны и разрешаются в snapshot;
* ``evidence`` — сколько пар «сценарий × требуемый тип доказательства» удовлетворено;
* ``live`` — сколько сценариев с живым требованием реально наблюдались.

Типы доказательств: ``unit`` и ``protocol`` приходят из corpus-gate, ``replay_read``,
``replay_write`` и ``permission`` — из per-case отчётов replay-прогонов. Несколько прогонов
объединяются монотонно: успешное доказательство накапливается и не теряется, если более
поздний прогон показал хуже; но текущий upstream drift, перевод сценария в ``unreviewed``,
непокрытый остаток или неподтверждённый runtime немедленно понижают verdict.

Вердикты: ``complete`` — только при нулевых остатках и подтверждённых runtime/corpus gates;
``not_proven`` — доказательство неполно; ``blocked`` — schema/gate ошибка входа.

Входы (ожидаемая форма):

* ``--upstream-snapshot``: JSON снимка upstream (``source.commit_short``/``ref``, ``files``,
  ``routes``, ``tests``, ``docs``, ``swagger``, ``models``, ``permissions``); необязательный
  блок drift (``drift``/``check``/``added``/``removed``/``changed``).
* ``--scenario-catalog``: JSONL бизнес-сценариев; строка —
  ``{id, title, domain, kind, status, actors, sources, tools, replay_cases, unit_tests,
  required_evidence}`` плюс ``reason``/``approved_by``/``approved_at`` для ``excluded``.
* ``--corpus-gate``: JSON существующего гейта; используются ``status``, ``errors``,
  ``inventory``/``classification``/``candidates`` (total/classified), ``upstream_drift`` и
  необязательное per-scenario evidence в ``scenarios``/``scenario_evidence``/``evidence``.
* ``--replay-summary``: JSON ``summary.json`` replay-прогона; читаются данные per-case отчётов
  (``cases[]``): ``case_id``, ``status``, ``group``, ``violations``, ``unknown_tools``,
  ``review.verdict``, ``restore``/``fixture.restore``, ``evidence_eligible``, ``evidence``,
  ``evidence_blockers``, ``tool_calls``/``tools_used``, ``outcomes``, ``scenarios_observed``.
  Значения ``before``/``after`` sandbox и любые payload'ы не читаются.
* ``--mcp-smoke``: JSON ``mcp_smoke.py``; ``status == "verified"`` и совпадение
  ``catalog.declared == catalog.listed`` подтверждают паритет смонтированного runtime с
  checkout.
* ``--scope-manifest``: внешний JSON allowlist ordinary-user кейсов; он сверяется с
  ``skills/testy-case-replay/cases.jsonl`` и фиксированными read/write группами, а в отчёт
  добавляется отдельный ``scope`` с latest complete replay, functional coverage и formal evidence.

Ни один входной ID, credential или sensitive-значение не переносится в отчёт: поля с
ID-подобными ключами и sensitive-значения вырезаются, а Markdown печатает только безопасные
слаги.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


EVIDENCE_TYPES = ("unit", "protocol", "replay_read", "replay_write", "permission")
LIVE_EVIDENCE = frozenset({"replay_read", "replay_write", "permission"})
SCENARIO_KINDS = frozenset({"workflow", "operation", "permission", "negative", "boundary", "gap"})
SCENARIO_STATUSES = frozenset({"approved", "excluded", "unreviewed"})
SUMMARY_STATUSES = frozenset({"complete", "incomplete"})
GATE_STATUSES = frozenset({"ready", "blocked"})

# Нарушения кейса, при которых он не может служить доказательством сценария.
FORBIDDEN_VIOLATIONS = frozenset(
    {
        "unknown_tool",
        "write_in_read_case",
        "transport_fallback",
        "session_failed",
        "budget_exceeded",
        "restore_failed",
        "sandbox_drift",
        "write_outside_sandbox",
    }
)
RESTORE_OK = frozenset({"verified", "not_applicable"})
REASON_LABELS = {
    "unreviewed_scenarios": "остались unreviewed-сценарии",
    "upstream_drift": "upstream drift не пуст",
    "missing_evidence": "не хватает требуемого evidence",
    "unresolved_replay_cases": "replay-кейсы оставили нерешённые нарушения",
    "inventory_classification_incomplete": "классификация inventory неполна",
    "runtime_not_proven": "смонтированный runtime не подтверждён",
    "permission_matrix_incomplete": "матрица прав не полна по четырём актёрам",
    "actor_collision_or_flat_roles": "роли актёров неразличимы на живой проверке",
}
UPSTREAM_SOURCE_TYPES = frozenset({"upstream", "upstream_snapshot", "upstream_test", "docs", "doc", "swagger"})

UNIT_NODE = re.compile(r"^[\w.\-/]+\.py::\w+$")
SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-/]{0,119}$")
NUMERIC = re.compile(r"^\d+$")
ID_LIKE_KEY = re.compile(r"(^|_)(ids?)$")
SENSITIVE_KEY = re.compile(r"(?i)(token|secret|password|passwd|credential|api[_-]?key|authorization|bearer)")
SENSITIVE_VALUE = re.compile(r"(?i)(bearer\s+\S|password\s*=|token\s*=|secret\s*=|api[_-]?key\s*=|-----BEGIN)")
KEEP_KEYS = frozenset({"scenario_ids", "scope_id"})

ORDINARY_USER_SCOPE_CASES = {
    "read": frozenset(
        {
            "case-count-by-archive",
            "case-list-page-and-total",
            "case-search-substring",
            "case-read-one",
            "case-offline-snapshot",
            "case-history-versions",
            "case-label-dictionary",
            "case-plans-of-case",
            "plan-records-list",
            "plan-test-read-one",
            "plan-test-resolve-case",
            "case-list-by-suite-name",
            "case-list-archive-included",
            "case-list-page-past-end",
            "case-list-large-page-size",
            "case-search-by-label",
            "plan-test-results-union",
            "plan-statuses-of-plan",
            "comment-list-of-object",
            "attachment-list-project",
            "attachment-read-one",
            "status-dictionary",
            "test-run-read",
            "case-server-search",
        }
    ),
    "write": frozenset(
        {
            "write-case-lifecycle",
            "write-case-labels",
            "write-case-version-guard",
            "write-plan-membership",
            "write-result-and-status",
            "write-attachment-lifecycle",
            "write-comment-lifecycle",
            "write-case-copy",
            "write-case-batch",
            "write-plan-cases-replace",
            "write-case-attributes",
            "write-case-steps-edit",
            "write-case-step-attachments",
            "write-case-update-dry-run",
            "write-case-batch-guards",
            "write-comment-models",
            "write-result-steps",
            "write-test-unassign",
            "write-case-archive-in-plan",
            "test-run-lifecycle",
            "write-attachment-content-types",
        }
    ),
}
ORDINARY_USER_SCOPE_EXCLUDED = frozenset({"write-plan-lifecycle", "write-plan-copy-parent", "write-review-finish"})

SCOPE_FUNCTIONAL_BLOCKERS = frozenset(
    {"session_failed", "upstream_outage", "write_outside_sandbox", "sandbox_drift", "restore_failed"}
)

EXIT_CODES = {"complete": 0, "not_proven": 1, "blocked": 2}


class ReportError(RuntimeError):
    """Представляет ошибку входа отчёта с машиночитаемым кодом"""

    def __init__(self, code: str, message: str) -> None:
        """Создаёт ошибку отчёта"""

        super().__init__(message)
        self.code = code
        self.message = message


def safe_url(value: Any) -> str | None:
    """Возвращает URL без userinfo, query и fragment, либо None для небезопасного входа"""

    if not _text(value):
        return None
    try:
        parsed = urlsplit(str(value))
    except ValueError:
        return None
    if parsed.username or parsed.password or SENSITIVE_VALUE.search(str(value)):
        return None
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


# --- безопасность вывода ---------------------------------------------------------------


def safe_label(value: Any) -> str:
    """Возвращает безопасный слаг или заглушку для всего остального"""

    text = str(value)
    if NUMERIC.match(text) or not SAFE_TOKEN.match(text):
        return "<redacted>"
    return text


def safe_labels(values: Any) -> list[str]:
    """Превращает список в отсортированный набор безопасных слагов"""

    if not isinstance(values, list):
        return []
    return sorted({safe_label(item) for item in values})


def strip_unsafe(value: Any) -> Any:
    """Рекурсивно вырезает ID-подобные ключи и sensitive-значения из отчёта"""

    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if name not in KEEP_KEYS and (ID_LIKE_KEY.search(name) or SENSITIVE_KEY.search(name)):
                continue
            cleaned[name] = strip_unsafe(item)
        return cleaned
    if isinstance(value, list):
        return [strip_unsafe(item) for item in value]
    if isinstance(value, str) and SENSITIVE_VALUE.search(value):
        return "<redacted>"
    return value


# --- строгая загрузка ------------------------------------------------------------------


def read_json(path: Path, label: str) -> Any:
    """Читает JSON-файл и падает машиночитаемой ошибкой вместо догадки"""

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ReportError("input_missing", f"{label}: {error.strerror or error}") from error
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ReportError("input_malformed", f"{label}: line {error.lineno}: {error.msg}") from error


def read_jsonl(path: Path, label: str) -> list[dict[str, Any]]:
    """Читает JSONL-каталог, требуя объект в каждой непустой строке"""

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise ReportError("input_missing", f"{label}: {error.strerror or error}") from error
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise ReportError("input_malformed", f"{label}:{number}: line {error.lineno}: {error.msg}") from error
        if not isinstance(row, dict):
            raise ReportError("input_malformed", f"{label}:{number}: a scenario must be a JSON object")
        rows.append(row)
    if not rows:
        raise ReportError("input_empty", f"{label}: the catalog is empty")
    return rows

def load_scope_manifest(path: Path, repo_root: Path) -> dict[str, Any]:
    """Читает и проверяет внешний ordinary-user manifest против фиксированного корпуса"""

    manifest_path = path.expanduser().resolve()
    checkout = repo_root.expanduser().resolve()
    if not manifest_path.is_absolute() or manifest_path == checkout or manifest_path.is_relative_to(checkout):
        raise ReportError("scope_manifest_inside_repo", "scope manifest must be an absolute path outside repo-root")
    payload = read_json(manifest_path, "scope-manifest")
    if not isinstance(payload, dict):
        raise ReportError("scope_manifest_invalid", "scope manifest must be a JSON object")
    for field in ("scope_id", "approved_by", "policy"):
        if not _text(payload.get(field)):
            raise ReportError("scope_manifest_invalid", f"scope manifest field {field!r} must be non-empty text")

    include = payload.get("include_cases")
    if not isinstance(include, dict) or set(include) != set(ORDINARY_USER_SCOPE_CASES):
        raise ReportError("scope_manifest_invalid", "include_cases must contain exactly read and write lists")
    normalized_include: dict[str, list[str]] = {}
    all_included: list[str] = []
    for group, allowed in ORDINARY_USER_SCOPE_CASES.items():
        values = include[group]
        if not isinstance(values, list) or any(not _text(value) for value in values):
            raise ReportError("scope_manifest_invalid", f"include_cases.{group} must be a list of case ids")
        values = [str(value) for value in values]
        if len(values) != len(set(values)):
            raise ReportError("scope_manifest_duplicate", f"include_cases.{group} contains duplicate case ids")
        normalized_include[group] = values
        all_included.extend(values)
    if len(all_included) != len(set(all_included)):
        raise ReportError("scope_manifest_duplicate", "include_cases contains a case in more than one group")
    for group, allowed in ORDINARY_USER_SCOPE_CASES.items():
        selected = set(normalized_include[group])
        unknown = sorted(selected - allowed)
        missing = sorted(allowed - selected)
        if unknown:
            raise ReportError("scope_manifest_case_not_allowed", f"{group} contains case ids outside the fixed scope")
        if missing:
            raise ReportError("scope_manifest_incomplete", f"{group} is missing fixed ordinary-user cases")

    excluded = payload.get("exclude_cases")
    if not isinstance(excluded, list) or any(not _text(value) for value in excluded):
        raise ReportError("scope_manifest_invalid", "exclude_cases must be a list of case ids")
    excluded = [str(value) for value in excluded]
    if len(excluded) != len(set(excluded)):
        raise ReportError("scope_manifest_duplicate", "exclude_cases contains duplicate case ids")
    if set(excluded) != set(ORDINARY_USER_SCOPE_EXCLUDED):
        raise ReportError("scope_manifest_invalid", "exclude_cases must contain exactly the fixed exclusions")
    if set(excluded) & set(all_included):
        raise ReportError("scope_manifest_overlap", "exclude_cases overlaps include_cases")

    cases_path = checkout / "skills/testy-case-replay/cases.jsonl"
    rows = read_jsonl(cases_path, "replay-cases")
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        case_id = row.get("id")
        if not _text(case_id):
            raise ReportError("scope_cases_invalid", "every replay case must have a non-empty id")
        key = str(case_id)
        if key in by_id:
            raise ReportError("scope_cases_duplicate", f"replay case {key!r} is duplicated")
        by_id[key] = row
    for group, case_ids in normalized_include.items():
        for case_id in case_ids:
            row = by_id.get(case_id)
            if row is None:
                raise ReportError("scope_case_unknown", f"ordinary-user case {case_id!r} is absent from cases.jsonl")
            if not _text(row.get("group")):
                raise ReportError("scope_case_group_missing", f"ordinary-user case {case_id!r} has no group")
            if str(row["group"]) != group:
                raise ReportError("scope_case_group_mismatch", f"ordinary-user case {case_id!r} is not in group {group!r}")
    for case_id in excluded:
        if case_id not in by_id:
            raise ReportError("scope_case_unknown", f"excluded case {case_id!r} is absent from cases.jsonl")
    return {
        "scope_id": str(payload["scope_id"]),
        "approved_by": str(payload["approved_by"]),
        "policy": str(payload["policy"]),
        "include_cases": normalized_include,
        "exclude_cases": excluded,
    }


def _text(value: Any) -> bool:
    """Сообщает, является ли значение непустой строкой"""

    return isinstance(value, str) and bool(value.strip())


def _count(value: Any) -> int | None:
    """Возвращает неотрицательное целое, если значение на него похоже"""

    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


# --- upstream snapshot -----------------------------------------------------------------


def snapshot_paths(payload: dict[str, Any]) -> set[str]:
    """Собирает все пути, которые снимок объявляет известными"""

    paths: set[str] = set()

    def add(value: Any) -> None:
        """Добавляет непустой путь"""

        if _text(value):
            paths.add(str(value))

    for item in payload.get("files") or []:
        if isinstance(item, dict):
            add(item.get("path"))
    for item in payload.get("routes") or []:
        if isinstance(item, dict):
            add(item.get("path"))
            add(item.get("source"))
    for item in payload.get("websockets") or []:
        if isinstance(item, dict):
            add(item.get("path"))
            add(item.get("source"))
    tests = payload.get("tests") if isinstance(payload.get("tests"), dict) else {}
    for item in tests.get("files") or []:
        if isinstance(item, dict):
            add(item.get("file"))
            add(item.get("path"))
    for group in tests.get("groups") or []:
        if not isinstance(group, dict):
            continue
        add(group.get("file"))
        for item in group.get("files") or []:
            if isinstance(item, dict):
                add(item.get("path"))
                add(item.get("file"))
    docs = payload.get("docs") if isinstance(payload.get("docs"), dict) else {}
    for flow in docs.get("flows") or []:
        if not isinstance(flow, dict):
            continue
        add(flow.get("path"))
        for item in flow.get("files") or []:
            add(item if isinstance(item, str) else (item.get("path") if isinstance(item, dict) else None))
    swagger = payload.get("swagger") if isinstance(payload.get("swagger"), dict) else {}
    for item in swagger.get("operations") or []:
        if isinstance(item, dict):
            add(item.get("file"))
    for item in payload.get("models") or []:
        if isinstance(item, dict):
            add(item.get("file"))
    for item in payload.get("enums") or []:
        if isinstance(item, dict):
            add(item.get("file"))
    permissions = payload.get("permissions") if isinstance(payload.get("permissions"), dict) else {}
    for item in permissions.get("classes") or []:
        if isinstance(item, dict):
            add(item.get("file"))
    for item in permissions.get("test_actions") or []:
        if isinstance(item, dict):
            add(item.get("file"))
    return paths


def drift_entries(block: Any) -> list[str]:
    """Разворачивает блок drift в список безопасных записей"""

    entries: list[str] = []
    if isinstance(block, dict):
        for key in ("added", "removed", "changed"):
            for item in block.get(key) or []:
                if isinstance(item, dict):
                    entries.append(f"{key}:{safe_label(item.get('path') or item.get('id'))}")
                elif _text(item):
                    entries.append(f"{key}:{safe_label(item)}")
    elif isinstance(block, list):
        for item in block:
            if isinstance(item, dict):
                entries.append(safe_label(item.get("path") or item.get("id")))
            elif _text(item):
                entries.append(safe_label(item))
    return entries


def read_snapshot(payload: dict[str, Any], blocked: list[str]) -> dict[str, Any]:
    """Извлекает из снимка ref, источник, известные пути и drift"""

    if not isinstance(payload, dict):
        blocked.append("upstream-snapshot: the snapshot must be a JSON object")
        return {"ref": None, "source_url": None, "paths": set(), "drift": []}
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    ref = (
        source.get("commit_short")
        or source.get("ref_requested")
        or source.get("ref")
        or source.get("commit")
        or payload.get("commit")
    )
    drift: list[str] = []
    for key in ("drift", "check", "added", "removed", "changed"):
        block = payload.get(key)
        drift.extend(drift_entries(block if key in {"drift", "check"} else {key: block}))
    return {
        "ref": str(ref) if _text(ref) else None,
        "source_url": safe_url(source.get("url")),
        "paths": snapshot_paths(payload),
        "drift": sorted(set(drift)),
    }


def path_known(paths: set[str], wanted: str) -> bool:
    """Считает источник разрешённым, если снимок знает путь или его basename"""

    if wanted in paths:
        return True
    name = wanted.rsplit("/", 1)[-1]
    return any(candidate.rsplit("/", 1)[-1] == name for candidate in paths)


# --- каталог сценариев -----------------------------------------------------------------


def validate_scenario(row: dict[str, Any], *, number: int, seen: set[str]) -> list[str]:
    """Проверяет строку каталога по закрытой схеме и возвращает список ошибок"""

    identifier = row.get("id")
    if not _text(identifier):
        return [f"scenario #{number}: id must be a non-empty string"]
    where = f"scenario {safe_label(identifier)}"
    errors: list[str] = []
    if identifier in seen:
        errors.append(f"{where}: duplicate id")
    for field in ("title", "domain"):
        if not _text(row.get(field)):
            errors.append(f"{where}: {field} must be a non-empty string")
    kind = row.get("kind")
    if kind not in SCENARIO_KINDS:
        errors.append(f"{where}: kind must be one of {sorted(SCENARIO_KINDS)}")
    status = row.get("status")
    if status not in SCENARIO_STATUSES:
        errors.append(f"{where}: status must be one of {sorted(SCENARIO_STATUSES)}")
    actors = row.get("actors")
    if not isinstance(actors, list) or any(not _text(actor) for actor in actors):
        errors.append(f"{where}: actors must be a list of role names")
    sources = row.get("sources")
    if not isinstance(sources, list) or not sources:
        errors.append(f"{where}: sources must be a non-empty list")
    else:
        for index, source in enumerate(sources):
            if not isinstance(source, dict) or not _text(source.get("type")) or not _text(source.get("path")):
                errors.append(f"{where}: sources[{index}] must carry type and path")
            elif "symbol" in source and not isinstance(source["symbol"], str):
                errors.append(f"{where}: sources[{index}].symbol must be a string")
    tools = row.get("tools")
    if not isinstance(tools, list) or any(not _text(tool) for tool in tools):
        errors.append(f"{where}: tools must be a list of tool names")
    else:
        if len(set(tools)) != len(tools):
            errors.append(f"{where}: tools must be unique")
        if not tools and kind != "gap" and status != "excluded":
            errors.append(f"{where}: tools may be empty only for a gap or an excluded scenario")
    for field in ("replay_cases", "unit_tests"):
        value = row.get(field)
        if not isinstance(value, list) or any(not _text(item) for item in value):
            errors.append(f"{where}: {field} must be a list of strings")
    unit_tests = row.get("unit_tests")
    if isinstance(unit_tests, list):
        for node in unit_tests:
            if _text(node) and not UNIT_NODE.match(str(node)):
                errors.append(f"{where}: unit_tests node must look like path.py::test_name")
    required = row.get("required_evidence")
    if not isinstance(required, list) or any(item not in EVIDENCE_TYPES for item in required):
        errors.append(f"{where}: required_evidence must be a subset of {sorted(EVIDENCE_TYPES)}")
    elif len(set(required)) != len(required):
        errors.append(f"{where}: required_evidence must be unique")
    elif status == "approved" and kind != "gap" and not required:
        errors.append(f"{where}: an approved non-gap scenario needs required_evidence")
    if status == "excluded":
        for field in ("reason", "approved_by", "approved_at"):
            if not _text(row.get(field)):
                errors.append(f"{where}: an excluded scenario needs {field}")
    return errors


def load_scenarios(path: Path, blocked: list[str]) -> list[dict[str, Any]]:
    """Читает и проверяет каталог сценариев, складывая schema-ошибки в blocked"""

    try:
        rows = read_jsonl(path, "scenario-catalog")
    except ReportError as error:
        blocked.append(f"{error.code}: {error.message}")
        return []
    seen: set[str] = set()
    errors: list[str] = []
    for number, row in enumerate(rows, start=1):
        row_errors = validate_scenario(row, number=number, seen=seen)
        errors.extend(row_errors)
        if _text(row.get("id")):
            seen.add(str(row["id"]))
    if errors:
        blocked.extend(f"scenario-catalog: {message}" for message in errors)
        return []
    return [{**row, "id": str(row["id"])} for row in rows]


# --- corpus gate -----------------------------------------------------------------------


def evidence_values(node: Any) -> set[str]:
    """Извлекает типы доказательств из узла произвольной формы"""

    found: set[str] = set()
    if not isinstance(node, dict):
        return found
    for key in ("evidence", "types", "evidence_types", "verified", "satisfied"):
        value = node.get(key)
        if isinstance(value, list):
            found |= {str(item) for item in value if str(item) in EVIDENCE_TYPES}
        elif isinstance(value, dict):
            found |= {str(name) for name, flag in value.items() if flag and str(name) in EVIDENCE_TYPES}
        elif isinstance(value, str) and value in EVIDENCE_TYPES:
            found.add(value)
    return found


def evidence_block(node: Any) -> dict[str, set[str]]:
    """Нормализует блок per-scenario evidence из corpus-gate"""

    result: dict[str, set[str]] = {}
    if isinstance(node, list):
        for row in node:
            if not isinstance(row, dict):
                continue
            identifier = row.get("id") or row.get("scenario_id") or row.get("scenario")
            if not _text(identifier):
                continue
            found = evidence_values(row)
            if found:
                result.setdefault(str(identifier), set()).update(found)
        return result
    if not isinstance(node, dict):
        return result
    keys = set(node)
    if keys and keys <= set(EVIDENCE_TYPES) and all(isinstance(value, list) for value in node.values()):
        for etype, identifiers in node.items():
            for identifier in identifiers or []:
                if _text(identifier):
                    result.setdefault(str(identifier), set()).add(etype)
        return result
    for identifier, value in node.items():
        found = evidence_values(value if isinstance(value, dict) else {"evidence": value})
        if found:
            result.setdefault(str(identifier), set()).update(found)
    return result


def read_inventory(payload: dict[str, Any]) -> dict[str, Any]:
    """Достаёт классификацию inventory candidates из вывода гейта"""

    absent = {"total": None, "classified": None, "unclassified": [], "source": "absent"}
    for key in ("inventory", "classification", "candidates"):
        block = payload.get(key)
        if isinstance(block, dict) and ("total" in block or "classified" in block):
            return {
                "total": _count(block.get("total")),
                "classified": _count(block.get("classified")),
                "unclassified": safe_labels(block.get("unclassified")),
                "source": f"corpus_gate.{key}",
            }
        if isinstance(block, list) and block:
            rows = [row for row in block if isinstance(row, dict)]
            unclassified = [
                row.get("id") or row.get("scenario_id")
                for row in rows
                if str(row.get("classification") or row.get("status") or "").lower() not in {"approved", "excluded"}
            ]
            return {
                "total": len(rows),
                "classified": len(rows) - len(unclassified),
                "unclassified": safe_labels(unclassified),
                "source": f"corpus_gate.{key}",
            }
    return absent


def read_gate(payload: Any, blocked: list[str]) -> dict[str, Any]:
    """Нормализует вывод corpus-gate: статус, классификацию, evidence, drift"""

    if not isinstance(payload, dict):
        blocked.append("corpus-gate: the gate output must be a JSON object")
        return {"present": True, "status": None, "inventory": None, "scenario_evidence": {}, "drift": []}
    status = payload.get("status")
    if status not in GATE_STATUSES:
        blocked.append("corpus-gate: status must be ready or blocked")
        status = None
    scenario_evidence: dict[str, set[str]] = {}
    coverage = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
    for key in ("scenarios", "scenario_evidence", "evidence"):
        scenario_evidence.update(evidence_block(payload.get(key)))
        scenario_evidence.update(evidence_block(coverage.get(key)))
    drift = set(drift_entries(payload.get("upstream_drift")))
    for key in ("drift", "check"):
        drift |= set(drift_entries(payload.get(key)))
    for key in ("added", "removed", "changed"):
        drift |= set(drift_entries({key: payload.get(key)}))
    return {
        "present": True,
        "status": status,
        "inventory": read_inventory(payload),
        "scenario_evidence": scenario_evidence,
        "drift": drift,
    }


# --- replay summaries ------------------------------------------------------------------


def case_tools(report: dict[str, Any]) -> set[str]:
    """Собирает имена реально вызванных инструментов кейса"""

    tools: set[str] = set()
    for key in ("tool_calls", "tools_used"):
        value = report.get(key)
        if isinstance(value, list):
            tools |= {str(item) for item in value if _text(item)}
    return tools


def report_evidence_types(report: dict[str, Any]) -> set[str]:
    """Читает явные типы доказательств кейса без регэксп-эвристики"""

    value = report.get("evidence_types")
    if not isinstance(value, list):
        return set()
    return {str(item) for item in value if _text(item) and str(item) in EVIDENCE_TYPES}


def report_permission(report: dict[str, Any]) -> dict[str, Any]:
    """Читает явный блок permission кейса"""

    block = report.get("permission")
    return block if isinstance(block, dict) else {}


def normalize_case(report: dict[str, Any]) -> dict[str, Any]:
    """Проецирует per-case отчёт в минимальную выжимку без ID и payload'ов"""

    status = str(report.get("status") or "")
    violations = [str(item) for item in report.get("violations") or [] if isinstance(item, str)]
    review = report.get("review") if isinstance(report.get("review"), dict) else {}
    verdict = str(review.get("verdict") or "unparsed").strip().lower()
    unknown = report.get("unknown_tools")
    evidence = evidence_values(report)
    fixture = report.get("fixture") if isinstance(report.get("fixture"), dict) else {}
    restore_block = fixture.get("restore") if isinstance(fixture.get("restore"), dict) else {}
    restore = report.get("restore")
    restore_ok = (
        restore in RESTORE_OK or restore_block.get("verified") is True or restore_block.get("applicable") is False
    )
    group = report.get("group") if report.get("group") in {"read", "write", "permission"} else None
    if group is None:
        group = "write" if report.get("write_calls") else "read"
    declared_eligible = report.get("evidence_eligible")
    if isinstance(declared_eligible, bool):
        eligible = declared_eligible
    else:
        eligible = status == "ran" and verdict == "sufficient" and not (
            {item for item in violations if item in FORBIDDEN_VIOLATIONS}
            or (isinstance(unknown, list) and unknown)
        )
    declared_evidence = report.get("evidence")
    if isinstance(declared_evidence, bool):
        evidence_ok = declared_evidence
    else:
        evidence_ok = eligible and (group != "write" or restore_ok)
    forbidden = {item for item in violations if item in FORBIDDEN_VIOLATIONS}
    if isinstance(unknown, list) and unknown:
        forbidden.add("unknown_tool")
    if not eligible:
        forbidden |= {str(item) for item in report.get("evidence_blockers") or [] if str(item) in FORBIDDEN_VIOLATIONS}
    permission = report_permission(report)
    actor = report.get("actor")
    return {
        "actor": str(actor) if _text(actor) else None,
        "eligible": eligible,
        "evidence_ok": evidence_ok,
        "group": group,
        "restore_ok": restore_ok,
        "evidence": evidence,
        "types": report_evidence_types(report),
        "permission": permission.get("ok") is True,
        "permission_tool": str(permission.get("tool")) if _text(permission.get("tool")) else None,
        "permission_observed": str(permission.get("observed")) if _text(permission.get("observed")) else "not_run",
        "permission_writes": permission.get("writes") is True,
        "tools": case_tools(report),
        "scenarios": {str(item) for item in report.get("scenarios_observed") or [] if _text(item)},
        "forbidden": forbidden,
    }

def scope_artifact_path(summary_path: Path | None) -> str | None:
    """Возвращает относительный путь summary-артефакта без answer text и case ids"""

    if summary_path is None:
        return None
    parts = summary_path.expanduser().parts
    try:
        replay_index = parts.index("replay")
    except ValueError:
        return summary_path.name
    relative = "/".join(parts[replay_index + 1 :])
    return relative or summary_path.name

def normalize_scope_case(report: dict[str, Any], summary_path: Path | None) -> dict[str, Any]:
    """Проецирует replay-кейс на functional/formal verdict без raw ответа и resource IDs"""

    normalized = normalize_case(report)
    violations = sorted({str(item) for item in report.get("violations") or [] if _text(item)})
    evidence_blockers = sorted({str(item) for item in report.get("evidence_blockers") or [] if _text(item)})
    review = report.get("review") if isinstance(report.get("review"), dict) else {}
    review_classes = sorted(
        {
            str(item.get("class"))
            for item in review.get("issues") or []
            if isinstance(item, dict) and _text(item.get("class"))
        }
    )
    fixture = report.get("fixture") if isinstance(report.get("fixture"), dict) else {}
    restore_fixture = fixture.get("restore") if isinstance(fixture.get("restore"), dict) else {}
    status = str(report.get("status") or "not_run")
    restore = str(report.get("restore") or "")
    functional_blockers = set(violations) & SCOPE_FUNCTIONAL_BLOCKERS
    error_results = report.get("error_results") if isinstance(report.get("error_results"), int) else 0
    if normalized["group"] == "write" and restore == "not_applicable" and error_results:
        functional_blockers.add("action_not_completed")
    return {
        "status": status,
        "group": normalized["group"],
        "functional": "covered" if status == "ran" and not functional_blockers else "blocked",
        "formal": "evidenced" if report.get("evidence") is True else "not_proven",
        "functional_blockers": functional_blockers,
        "formal_blockers": sorted(set(evidence_blockers) | set(review_classes)),
        "violations": violations,
        "evidence_blockers": evidence_blockers,
        "review_classes": review_classes,
        "restore": restore or None,
        "restore_verified": restore == "verified",
        "evidence": report.get("evidence") is True,
        "write_calls": report.get("write_calls") if isinstance(report.get("write_calls"), int) else 0,
        "restore_applicable": restore_fixture.get("applicable") is not False,
        "artifact_path": scope_artifact_path(summary_path),
    }


def merge_case(store: dict[str, dict[str, Any]], key: str, entry: dict[str, Any]) -> None:
    """Накопительно объединяет evidence кейса между прогонами с учётом актёра"""

    current = store.setdefault(
        key,
        {
            "qualified": False,
            "evidence_ok": False,
            "group": None,
            "actor": None,
            "restore_ok": False,
            "evidence": set(),
            "types": set(),
            "permission": False,
            "permission_tool": None,
            "permission_observed": "not_run",
            "permission_writes": False,
            "tools": set(),
            "scenarios": set(),
            "forbidden": set(),
        },
    )
    if entry["eligible"]:
        # Успешный прогон перекрывает прежние нарушения того же кейса.
        current["qualified"] = True
        current["evidence_ok"] = current["evidence_ok"] or entry["evidence_ok"]
        current["group"] = entry["group"] or current["group"]
        current["actor"] = entry["actor"] or current["actor"]
        current["restore_ok"] = current["restore_ok"] or entry["restore_ok"]
        current["evidence"] |= entry["evidence"]
        current["types"] |= entry["types"]
        current["permission"] = current["permission"] or entry["permission"]
        current["permission_tool"] = current["permission_tool"] or entry["permission_tool"]
        if current["permission"]:
            current["permission_observed"] = entry["permission_observed"]
            current["permission_writes"] = entry["permission_writes"]
        current["tools"] |= entry["tools"]
        current["scenarios"] |= entry["scenarios"]
        current["forbidden"] = set()
    elif not current["qualified"]:
        current["forbidden"] |= entry["forbidden"]
        current["actor"] = entry["actor"] or current["actor"]
        current["tools"] |= entry["tools"]
        current["scenarios"] |= entry["scenarios"]


def case_key(case_id: str, entry: dict[str, Any]) -> str:
    """Строит ключ стора: один кейс одного актёра"""

    return f"{case_id}@{entry['actor']}" if entry.get("actor") else case_id


def read_summary(payload: Any, index: int, blocked: list[str], artifact_path: Path | None = None) -> dict[str, Any]:
    """Нормализует один summary.json replay-прогона"""

    label = f"replay-summary #{index}"
    artifact = str(artifact_path) if artifact_path is not None else None
    if not isinstance(payload, dict):
        blocked.append(f"{label}: the summary must be a JSON object")
        return {
            "label": label,
            "status": None,
            "drift": [],
            "cases": [],
            "actors": {},
            "defects": 0,
            "artifact": artifact,
        }
    status = payload.get("status")
    if status not in SUMMARY_STATUSES:
        blocked.append(f"{label}: status must be complete or incomplete")
    cases = payload.get("cases")
    if not isinstance(cases, list):
        blocked.append(f"{label}: cases must be a list")
        cases = []
    drift: set[str] = set()
    for error in payload.get("errors") or []:
        if isinstance(error, str) and "sandbox_drift" in error:
            drift.add("sandbox_drift")
    sandbox = payload.get("sandbox") if isinstance(payload.get("sandbox"), dict) else {}
    if sandbox.get("drift") is True:
        drift.add("sandbox_drift")
    drift |= set(drift_entries(payload.get("upstream_drift")))
    coverage = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
    scenarios_block = coverage.get("scenarios") if isinstance(coverage.get("scenarios"), dict) else {}
    drift |= set(drift_entries(scenarios_block.get("upstream_drift")))
    normalized: list[dict[str, Any]] = []
    for report in cases:
        if not isinstance(report, dict) or not _text(report.get("case_id")):
            continue
        normalized.append(
            {
                "case_id": str(report["case_id"]),
                "entry": normalize_case(report),
                "scope": normalize_scope_case(report, artifact_path),
            }
        )
    actors_block = payload.get("actors") if isinstance(payload.get("actors"), dict) else {}
    return {
        "label": label,
        "status": status if status in SUMMARY_STATUSES else None,
        "drift": sorted(drift),
        "cases": normalized,
        "actors": {str(key): value for key, value in actors_block.items() if isinstance(value, dict)},
        "artifact": artifact,
    }


def merge_summaries(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """Сводит все прогоны в один накопительный store кейсов, ключ — кейс вместе с актёром"""

    store: dict[str, dict[str, Any]] = {}
    drift: set[str] = set()
    actors: dict[str, dict[str, Any]] = {}
    for summary in summaries:
        drift |= set(summary["drift"])
        for label, block in (summary.get("actors") or {}).items():
            attestation = block.get("attestation") if isinstance(block, dict) else None
            if isinstance(attestation, dict):
                actors[str(label)] = attestation
        for case in summary["cases"]:
            merge_case(store, case_key(case["case_id"], case["entry"]), case["entry"])
    return {"cases": store, "drift": sorted(drift), "actors": actors}

def build_scope_payload(manifest: dict[str, Any], summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """Сводит ordinary-user кейсы независимо от глобального corpus verdict"""

    include = manifest["include_cases"]
    included = {case_id: group for group, case_ids in include.items() for case_id in case_ids}
    latest: dict[str, dict[str, Any]] = {}
    for summary in summaries:
        if summary.get("status") != "complete":
            continue
        for item in summary.get("cases") or []:
            case_id = item.get("case_id")
            if case_id not in included:
                continue
            entry = dict(item.get("scope") or {})
            entry["summary_drift"] = list(summary.get("drift") or [])
            entry["summary_artifact"] = Path(summary["artifact"]).name if summary.get("artifact") else None
            latest[str(case_id)] = entry

    per_case: list[dict[str, Any]] = []
    functional_covered = 0
    formal_evidence = 0
    case_slot = 0
    for group, case_ids in include.items():
        for case_id in case_ids:
            case_slot += 1
            entry = latest.get(case_id)
            if entry is None:
                per_case.append(
                    {
                        "case_slot": case_slot,
                        "group": group,
                        "functional_status": "not_run",
                        "formal_status": "not_proven",
                        "functional_blockers": ["not_ran"],
                        "formal_blockers": ["not_ran"],
                        "evidence_blockers": ["not_ran"],
                        "review_classes": [],
                        "evidence": False,
                        "restore": None,
                        "latest_artifact_path": None,
                    }
                )
                continue

            functional_blockers = set(entry.get("functional_blockers") or [])
            if entry.get("status") != "ran":
                functional_blockers.add("not_ran")
            if entry.get("group") != group:
                functional_blockers.add("group_mismatch")
            if "sandbox_drift" in set(entry.get("summary_drift") or []):
                functional_blockers.add("sandbox_drift")
            if group == "write" and entry.get("restore") != "verified" and not (
                entry.get("restore") == "not_applicable" and entry.get("restore_applicable") is False
            ):
                functional_blockers.add("restore_not_verified")
            functional_ok = not functional_blockers
            evidence_ok = entry.get("evidence") is True
            evidence_blockers = set(entry.get("evidence_blockers") or [])
            review_classes = set(entry.get("review_classes") or [])
            formal_blockers = set(entry.get("formal_blockers") or []) | evidence_blockers | review_classes
            if not evidence_ok and not formal_blockers:
                formal_blockers.add("evidence_missing")
            if functional_ok:
                functional_covered += 1
            if evidence_ok:
                formal_evidence += 1
            per_case.append(
                {
                    "case_slot": case_slot,
                    "group": group,
                    "functional_status": "covered" if functional_ok else "blocked",
                    "formal_status": "evidenced" if evidence_ok else "not_proven",
                    "functional_blockers": sorted(functional_blockers),
                    "formal_blockers": sorted(formal_blockers),
                    "evidence_blockers": sorted(evidence_blockers),
                    "review_classes": sorted(review_classes),
                    "evidence": evidence_ok,
                    "restore": entry.get("restore"),
                    "latest_artifact_path": entry.get("artifact_path") or entry.get("summary_artifact"),
                }
            )

    total = len(included)
    drift = sorted({drift for entry in latest.values() for drift in entry.get("summary_drift") or []})
    return {
        "scope_id": manifest["scope_id"],
        "approved_by": manifest["approved_by"],
        "policy": manifest["policy"],
        "included": {"read": len(include["read"]), "write": len(include["write"]), "total": total},
        "excluded": {"count": len(manifest["exclude_cases"])},
        "functional_covered": {"covered": functional_covered, "total": total},
        "functional_status": "complete" if functional_covered == total else "not_proven",
        "formal_evidence": {"evidenced": formal_evidence, "total": total},
        "formal_status": "complete" if formal_evidence == total else "not_proven",
        "upstream_drift": drift,
        "cases": per_case,
    }


# --- mcp smoke -------------------------------------------------------------------------


def read_smoke(payload: Any, index: int, blocked: list[str]) -> dict[str, Any]:
    """Нормализует вывод mcp_smoke.py и проверяет паритет runtime с checkout"""

    label = f"mcp-smoke #{index}"
    if not isinstance(payload, dict):
        blocked.append(f"{label}: the smoke output must be a JSON object")
        return {"label": label, "verified": False, "declared": None, "listed": None, "checks": []}
    status = payload.get("status")
    catalog = payload.get("catalog") if isinstance(payload.get("catalog"), dict) else {}
    declared = _count(catalog.get("declared"))
    listed = _count(catalog.get("listed"))
    checks = [str(item) for item in payload.get("checks") or [] if _text(item)]
    verified = status == "verified"
    if not verified:
        code = payload.get("code") or "runtime_not_verified"
        blocked.append(f"runtime: {label} is {status!r} ({code}); the mounted runtime is not proven")
    if verified and declared is not None and listed is not None and declared != listed:
        blocked.append(f"runtime: {label} lists {listed} tools against {declared} declared; the runtime drifted from the checkout")
        verified = False
    if verified and checks and ("tools_list" not in checks or "catalog" not in checks):
        blocked.append(f"runtime: {label} is missing the tools_list/catalog checks")
        verified = False
    return {"label": label, "verified": verified, "declared": declared, "listed": listed, "checks": checks}


def runtime_verdict(smokes: list[dict[str, Any]], gate: dict[str, Any], blocked: list[str]) -> dict[str, Any]:
    """Проверяет согласованность нескольких smoke-прогонов и гейта"""

    declared = {smoke["declared"] for smoke in smokes if smoke["declared"] is not None}
    if len(declared) > 1:
        blocked.append("runtime: the smoke inputs report different checkout catalogs")
    inventory = gate.get("inventory") or {}
    return {
        "runs": len(smokes),
        "verified": bool(smokes) and all(smoke["verified"] for smoke in smokes),
        "declared": sorted(declared),
        "gate_total": inventory.get("total"),
    }


# --- сборка отчёта ---------------------------------------------------------------------


def scenario_satisfied(
    scenario: dict[str, Any],
    cases: dict[str, dict[str, Any]],
    gate_evidence: dict[str, set[str]],
) -> set[str]:
    """Считает фактически удовлетворённые типы доказательств сценария"""

    required = set(scenario["required_evidence"])
    satisfied = set(required & gate_evidence.get(scenario["id"], set()))
    linked = set(scenario["replay_cases"])
    for case_id, entry in cases.items():
        if scenario["id"] in entry["scenarios"]:
            linked.add(case_id)
    tools = set(scenario["tools"])
    for case_id in sorted(linked):
        entry = cases.get(case_id)
        if entry is None or not entry["qualified"]:
            continue
        if tools and not (tools & entry["tools"]):
            continue
        satisfied |= set(entry["evidence"]) & required
        satisfied |= set(entry["types"]) & required
        if not entry["evidence_ok"]:
            continue
        if "replay_read" in required and entry["group"] == "read":
            satisfied.add("replay_read")
        if "replay_write" in required and entry["group"] == "write" and entry["restore_ok"]:
            satisfied.add("replay_write")
        if "permission" in required and entry["permission"]:
            satisfied.add("permission")
    return satisfied


def scenario_verdicts(
    scenarios: list[dict[str, Any]],
    snapshot: dict[str, Any],
    gate: dict[str, Any],
    store: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Раскладывает сценарии по статусам и считает доказательства"""

    by_status: dict[str, list[dict[str, Any]]] = {status: [] for status in SCENARIO_STATUSES}
    for scenario in scenarios:
        by_status[scenario["status"]].append(scenario)
    drift = set(snapshot["drift"]) | set(gate.get("drift") or [])
    details: dict[str, dict[str, Any]] = {}
    required_by_type = {etype: 0 for etype in EVIDENCE_TYPES}
    satisfied_by_type = {etype: 0 for etype in EVIDENCE_TYPES}
    invalid_spec: list[str] = []
    missing_evidence: list[str] = []
    observed: list[str] = []
    required_total = 0
    satisfied_total = 0
    live_required = 0
    live_observed = 0
    for scenario in by_status["approved"]:
        for source in scenario["sources"]:
            if str(source.get("type")) in UPSTREAM_SOURCE_TYPES and not path_known(snapshot["paths"], str(source["path"])):
                drift.add(f"source:{safe_label(source['path'])}")
                invalid_spec.append(scenario["id"])
        required = set(scenario["required_evidence"])
        satisfied = scenario_satisfied(scenario, store, gate.get("scenario_evidence") or {})
        missing = sorted(required - satisfied)
        required_total += len(required)
        satisfied_total += len(required & satisfied)
        for etype in required:
            required_by_type[etype] += 1
        for etype in required & satisfied:
            satisfied_by_type[etype] += 1
        live_needs = required & LIVE_EVIDENCE
        if live_needs:
            live_required += 1
            if live_needs <= satisfied:
                live_observed += 1
        if live_needs & satisfied:
            observed.append(scenario["id"])
        if missing:
            missing_evidence.append(scenario["id"])
        details[scenario["id"]] = {
            "kind": scenario["kind"],
            "required": sorted(required),
            "satisfied": sorted(satisfied),
            "missing": missing,
        }
    defects = sorted(case_id for case_id, entry in store.items() if entry["forbidden"])
    return {
        "by_status": by_status,
        "details": details,
        "drift": sorted(drift),
        "invalid_spec": sorted(set(invalid_spec)),
        "missing_evidence": sorted(missing_evidence),
        "observed": sorted(observed),
        "defects": defects,
        "required_total": required_total,
        "satisfied_total": satisfied_total,
        "required_by_type": required_by_type,
        "satisfied_by_type": satisfied_by_type,
        "live_required": live_required,
        "live_observed": live_observed,
    }


def classification_barrier(inventory: dict[str, Any] | None) -> bool:
    """Сообщает, закрыта ли классификация inventory candidates"""

    if not inventory:
        return False
    total = inventory.get("total")
    classified = inventory.get("classified")
    return isinstance(total, int) and isinstance(classified, int) and classified == total


PERMISSION_ACTORS = ("admin", "editor", "read_only", "non_member")
PERMISSION_OBSERVED_ORDER = ("ok", "permission_denied", "not_found", "error", "not_run")
ACTOR_COLLISION_CODE = "actor_collision_or_flat_roles"


def permission_matrix(
    *,
    scenarios: list[dict[str, Any]],
    store: dict[str, dict[str, Any]],
    actors: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Строит матрицу «сценарий × актёр» и проверяет инвариант различимости ролей"""

    required = [
        scenario
        for scenario in scenarios
        if scenario["status"] == "approved" and "permission" in set(scenario["required_evidence"])
    ]
    if not required:
        return {"required": False, "actors": [], "missing_actors": [], "rows": [], "violations": [], "complete": True}
    missing_actors = sorted(label for label in PERMISSION_ACTORS if label not in actors)
    rows: list[dict[str, Any]] = []
    violations: list[str] = []
    for scenario in required:
        cells: dict[str, str] = {label: "not_run" for label in PERMISSION_ACTORS}
        tool: str | None = None
        writes = False
        for entry in store.values():
            if not entry["qualified"] or scenario["id"] not in entry["scenarios"]:
                continue
            label = entry.get("actor")
            if label not in cells:
                continue
            if not entry["permission"]:
                continue
            observed = str(entry["permission_observed"])
            observed = observed if observed in PERMISSION_OBSERVED_ORDER else "error"
            if label in cells and (cells[label] == "not_run" or PERMISSION_OBSERVED_ORDER.index(observed) < PERMISSION_OBSERVED_ORDER.index(cells[label])):
                cells[label] = observed
            tool = tool or entry.get("permission_tool")
            writes = writes or entry["permission_writes"]
        rows.append({"scenario": scenario["id"], "tool": tool, "writes": writes, "cells": cells})
        if writes and cells["read_only"] == "permission_denied" and cells["admin"] == "permission_denied":
            violations.append(f"{scenario['id']}: read_only and admin both got permission_denied")
    return {
        "required": True,
        "actors": [label for label in PERMISSION_ACTORS if label in actors],
        "missing_actors": missing_actors,
        "rows": rows,
        "violations": violations,
        "complete": not missing_actors and not violations,
    }


def actor_verdict(actors: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Собирает булевы итоги аттестации актёров без значений настроек"""

    return {
        "labels": sorted(actors),
        "verified": sorted(label for label, block in actors.items() if block.get("status") == "verified"),
        "failed": sorted(label for label, block in actors.items() if block.get("status") != "verified"),
    }


def build_payload(
    *,
    snapshot: dict[str, Any],
    scenarios: list[dict[str, Any]],
    gate: dict[str, Any],
    merged: dict[str, Any],
    smokes: list[dict[str, Any]],
    blocked: list[str],
    scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Собирает итоговый payload отчёта и решает verdict"""

    verdicts = scenario_verdicts(scenarios, snapshot, gate, merged["cases"])
    drift = sorted(set(verdicts["drift"]) | set(merged["drift"]))
    inventory = gate.get("inventory") if gate.get("present") else None
    by_status = verdicts["by_status"]
    unreviewed = [scenario["id"] for scenario in by_status["unreviewed"]]
    approved_ids = sorted(scenario["id"] for scenario in by_status["approved"])
    excluded_ids = sorted(scenario["id"] for scenario in by_status["excluded"])
    runtime = runtime_verdict(smokes, gate, blocked)
    matrix = permission_matrix(
        scenarios=scenarios,
        store=merged["cases"],
        actors=merged.get("actors") or {},
    )
    actor_block = actor_verdict(merged.get("actors") or {})
    if gate.get("present") and gate.get("status") == "blocked":
        blocked.append("corpus-gate: the gate is blocked; scenario traceability is not proven")
    if matrix["violations"]:
        blocked.append(
            "actors: read_only and admin both got permission_denied for the same write tool; "
            "the roles are indistinguishable"
        )
    complete = (
        not blocked
        and not drift
        and not unreviewed
        and not verdicts["missing_evidence"]
        and not verdicts["defects"]
        and classification_barrier(inventory)
        and runtime["verified"]
        and matrix["complete"]
    )
    status = "blocked" if blocked else ("complete" if complete else "not_proven")
    reasons: list[str] = []
    if not blocked:
        if unreviewed:
            reasons.append("unreviewed_scenarios")
        if drift:
            reasons.append("upstream_drift")
        if verdicts["missing_evidence"]:
            reasons.append("missing_evidence")
        if verdicts["defects"]:
            reasons.append("unresolved_replay_cases")
        if not classification_barrier(inventory):
            reasons.append("inventory_classification_incomplete")
        if not runtime["verified"]:
            reasons.append("runtime_not_proven")
        if not matrix["complete"]:
            reasons.append("permission_matrix_incomplete")
    coverage = {
        "total": len(scenarios),
        "approved": len(approved_ids),
        "excluded": len(excluded_ids),
        "unreviewed": len(unreviewed),
        "evidenced": len(approved_ids) - len(verdicts["missing_evidence"]),
        "missing_evidence": verdicts["missing_evidence"],
        "observed": verdicts["observed"],
        "upstream_ref": snapshot["ref"],
        "upstream_drift": drift,
        "verdict": status,
    }
    payload = {
        "status": status,
        "reasons": reasons,
        "inventory": inventory
        or {"total": None, "classified": None, "unclassified": [], "source": "gate_absent"},
        "specification": {
            "approved": len(approved_ids),
            "valid": len(approved_ids) - len(verdicts["invalid_spec"]),
            "invalid": verdicts["invalid_spec"],
        },
        "evidence": {
            "required": verdicts["required_total"],
            "satisfied": verdicts["satisfied_total"],
            "required_by_type": verdicts["required_by_type"],
            "satisfied_by_type": verdicts["satisfied_by_type"],
        },
        "live": {"required": verdicts["live_required"], "observed": verdicts["live_observed"]},
        "runtime": runtime,
        "actors": actor_block,
        "permission_matrix": matrix,
        "upstream": {"ref": snapshot["ref"], "source_url": snapshot["source_url"]},
        "runs": [
            {"label": summary["label"], "status": summary["status"], "cases": len(summary["cases"]), "drift": summary["drift"]}
            for summary in merged["summaries"]
        ],
        "coverage": {"scenarios": coverage},
        "scenario_ids": {
            "approved": approved_ids,
            "excluded": excluded_ids,
            "unreviewed": sorted(unreviewed),
            "missing_evidence": verdicts["missing_evidence"],
            "observed": verdicts["observed"],
            "invalid_specification": verdicts["invalid_spec"],
            "unresolved_cases": verdicts["defects"],
            "drift": drift,
        },
        "scenarios": verdicts["details"],
        "errors": list(blocked),
    }
    if scope is not None:
        payload["scope"] = scope
    return strip_unsafe(payload)


def blocked_payload(blocked: list[str]) -> dict[str, Any]:
    """Собирает минимальный payload для провала входных данных"""

    return strip_unsafe(
        {
            "status": "blocked",
            "reasons": [],
            "inventory": {"total": None, "classified": None, "unclassified": [], "source": None},
            "specification": {"approved": 0, "valid": 0, "invalid": []},
            "evidence": {
                "required": 0,
                "satisfied": 0,
                "required_by_type": {etype: 0 for etype in EVIDENCE_TYPES},
                "satisfied_by_type": {etype: 0 for etype in EVIDENCE_TYPES},
            },
            "live": {"required": 0, "observed": 0},
            "runtime": {"runs": 0, "verified": False, "declared": [], "gate_total": None},
            "actors": {"labels": [], "verified": [], "failed": []},
            "permission_matrix": {
                "required": False,
                "actors": [],
                "missing_actors": [],
                "rows": [],
                "violations": [],
                "complete": False,
            },
            "upstream": {"ref": None, "source_url": None},
            "runs": [],
            "coverage": {
                "scenarios": {
                    "total": 0,
                    "approved": 0,
                    "excluded": 0,
                    "unreviewed": 0,
                    "evidenced": 0,
                    "missing_evidence": [],
                    "observed": [],
                    "upstream_ref": None,
                    "upstream_drift": [],
                    "verdict": "blocked",
                }
            },
            "scenario_ids": {
                "approved": [],
                "excluded": [],
                "unreviewed": [],
                "missing_evidence": [],
                "observed": [],
                "invalid_specification": [],
                "unresolved_cases": [],
                "drift": [],
            },
            "scenarios": {},
            "errors": list(blocked),
        }
    )


# --- Markdown --------------------------------------------------------------------------


def cell(value: Any) -> str:
    """Возвращает безопасную ячейку Markdown без ID и credentials"""

    return safe_label(value)


def cell_list(values: Any) -> str:
    """Печатает список безопасных слагов одной ячейкой"""

    labels = safe_labels(values)
    return ", ".join(labels) if labels else "—"


def ratio(part: Any, whole: Any) -> str:
    """Печатает пару «часть/целое» без деления на ноль"""

    left = "—" if part is None else str(part)
    right = "—" if whole is None else str(whole)
    return f"{left}/{right}"


def render_markdown(payload: dict[str, Any]) -> str:
    """Рендерит безопасный Markdown-отчёт"""

    coverage = payload["coverage"]["scenarios"]
    inventory = payload["inventory"]
    evidence = payload["evidence"]
    live = payload["live"]
    lines = [
        "# Покрытие бизнес-сценариев Testy: join-отчёт",
        "",
        f"Итог: **{cell(payload['status'])}**",
        "",
        "Утверждение о полном покрытии допустимо только при нулевых остатках и подтверждённых",
        "runtime/corpus gates; четыре числа ниже независимы и не сворачиваются в один процент.",
        "",
        "## Четыре независимых числа",
        "",
        "| Срез | Значение |",
        "| --- | --- |",
        f"| Классификация inventory | {ratio(inventory['classified'], inventory['total'])} |",
        f"| Утверждённая спецификация | {ratio(payload['specification']['valid'], payload['specification']['approved'])} |",
        f"| Требуемое evidence | {ratio(evidence['satisfied'], evidence['required'])} |",
        f"| Живое наблюдение | {ratio(live['observed'], live['required'])} |",
        "",
        "## Каталог сценариев",
        "",
        "| Статус | Число |",
        "| --- | --- |",
        f"| approved | {coverage['approved']} |",
        f"| excluded | {coverage['excluded']} |",
        f"| unreviewed | {coverage['unreviewed']} |",
        f"| evidenced | {coverage['evidenced']} |",
        f"| total | {coverage['total']} |",
        "",
        "## Остатки",
        "",
        f"- unreviewed: {cell_list(payload['scenario_ids']['unreviewed'])}",
        f"- missing evidence: {cell_list(coverage['missing_evidence'])}",
        f"- unresolved replay cases: {cell_list(payload['scenario_ids']['unresolved_cases'])}",
        f"- upstream drift: {cell_list(coverage['upstream_drift'])}",
        f"- upstream ref: {cell(coverage['upstream_ref']) if coverage['upstream_ref'] else '—'}",
        f"- mounted runtime verified: {'да' if payload['runtime']['verified'] else 'нет'}",
        f"- inventory classification source: {cell(inventory['source']) if inventory.get('source') else '—'}",
        f"- входных ошибок: {len(payload['errors'])}",
        "",
    ]
    matrix = payload.get("permission_matrix") or {}
    if matrix.get("required"):
        lines += [
            "## Матрица прав",
            "",
            "| scenario | tool | " + " | ".join(PERMISSION_ACTORS) + " |",
            "| --- | --- | " + " | ".join("---" for _ in PERMISSION_ACTORS) + " |",
        ]
        for row in matrix["rows"]:
            cells = [cell(row["cells"].get(label, "not_run")) for label in PERMISSION_ACTORS]
            lines.append(f"| {cell(row['scenario'])} | {cell(row['tool'])} | " + " | ".join(cells) + " |")
        lines += [
            "",
            f"- actors complete: {'да' if matrix['complete'] else 'нет'}",
            f"- missing actors: {cell_list(matrix['missing_actors'])}",
        ]
        if matrix["violations"]:
            lines.append(f"- {ACTOR_COLLISION_CODE}: {cell_list(matrix['violations'])}")
        lines.append("")
    scope = payload.get("scope") or {}
    if scope:
        lines += [
            "## Ordinary-user scope",
            "",
            f"- scope: {cell(scope.get('scope_id'))}",
            f"- approved by: {cell(scope.get('approved_by'))}",
            f"- functional: {cell(scope.get('functional_status'))} ({ratio(scope['functional_covered']['covered'], scope['functional_covered']['total'])})",
            f"- formal: {cell(scope.get('formal_status'))} ({ratio(scope['formal_evidence']['evidenced'], scope['formal_evidence']['total'])})",
            f"- excluded: {scope['excluded']['count']}",
            "",
            "| case | group | functional | formal | blockers | artifact |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for detail in scope.get("cases") or []:
            identifier = f"case-{detail.get('case_slot')}"
            lines.append(
                f"| {cell(identifier)} | {cell(detail.get('group'))} | {cell(detail.get('functional_status'))} | "
                f"{cell(detail.get('formal_status'))} | {cell_list(detail.get('formal_blockers'))} | "
                f"{cell(detail.get('latest_artifact_path')) if detail.get('latest_artifact_path') else '—'} |"
            )
        lines.append("")

    if payload["reasons"]:
        lines += ["Причины вердикта:", ""]
        lines += [f"- {REASON_LABELS.get(reason, cell(reason))}" for reason in payload["reasons"]]
        lines.append("")
    scenarios = payload.get("scenarios") or {}
    if scenarios:
        lines += ["## Сценарии с незакрытым evidence", "", "| scenario | kind | missing |", "| --- | --- | --- |"]
        rows = [item for item in sorted(scenarios.items()) if item[1].get("missing")]
        if rows:
            for identifier, detail in rows:
                lines.append(f"| {cell(identifier)} | {cell(detail['kind'])} | {cell_list(detail['missing'])} |")
        else:
            lines.append("| — | — | — |")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# --- CLI -------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Собирает разбор аргументов командной строки"""

    parser = argparse.ArgumentParser(
        description="Join approved business scenarios with tools, tests and live replay evidence",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Exit codes: 0 complete, 1 not_proven, 2 blocked.",
    )
    parser.add_argument("--repo-root", default=".", help="checkout whose catalog the runtime must match")
    parser.add_argument(
        "--upstream-snapshot",
        default="skills/testy-case-replay/references/upstream_testy_snapshot.json",
        help="pinned upstream snapshot JSON",
    )
    parser.add_argument(
        "--scenario-catalog",
        default="skills/testy-case-replay/business_scenarios.jsonl",
        help="canonical business scenario catalog (JSONL)",
    )
    parser.add_argument("--corpus-gate", default=None, help="corpus_gate.py JSON output")
    parser.add_argument("--replay-summary", action="append", default=[], help="replay_runner.py summary.json; repeatable")
    parser.add_argument("--mcp-smoke", action="append", default=[], help="mcp_smoke.py JSON output; repeatable")
    parser.add_argument("--scope-manifest", default=None, help="external ordinary-user scope manifest JSON")
    parser.add_argument("--json-output", default=None, help="write the JSON report here")
    parser.add_argument("--markdown-output", default=None, help="write the Markdown report here")
    return parser


def emit(path: str, content: str) -> None:
    """Пишет артефакт, создавая родительские каталоги"""

    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Собирает отчёт, печатает JSON и возвращает код вердикта"""

    arguments = build_parser().parse_args(argv)
    repo_root = Path(arguments.repo_root).expanduser().resolve()
    blocked: list[str] = []

    def resolved(option: str) -> Path:
        """Разрешает путь входа относительно repo-root"""

        path = Path(option).expanduser()
        return path if path.is_absolute() else repo_root / path

    def load(option: str, label: str) -> Any:
        """Читает вход и копит ошибку вместо падения на первом файле"""

        try:
            return read_json(resolved(option), label)
        except ReportError as error:
            blocked.append(f"{error.code}: {error.message}")
            return None

    snapshot = read_snapshot(load(arguments.upstream_snapshot, "upstream-snapshot"), blocked)
    scenarios = load_scenarios(resolved(arguments.scenario_catalog), blocked)
    gate = {"present": False, "status": None, "inventory": None, "scenario_evidence": {}, "drift": []}
    if arguments.corpus_gate:
        gate = read_gate(load(arguments.corpus_gate, "corpus-gate"), blocked)
    scope_manifest: dict[str, Any] | None = None
    if arguments.scope_manifest:
        try:
            scope_manifest = load_scope_manifest(resolved(arguments.scope_manifest), repo_root)
        except ReportError as error:
            blocked.append(f"{error.code}: {error.message}")
    summaries: list[dict[str, Any]] = []
    for index, option in enumerate(arguments.replay_summary, start=1):
        summary_path = resolved(option)
        summaries.append(read_summary(load(option, f"replay-summary #{index}"), index, blocked, summary_path))
    smokes: list[dict[str, Any]] = [
        read_smoke(load(option, f"mcp-smoke #{index}"), index, blocked)
        for index, option in enumerate(arguments.mcp_smoke, start=1)
    ]

    if blocked or not scenarios:
        if not blocked:
            blocked.append("scenario-catalog: the catalog carries no scenario")
        payload = blocked_payload(blocked)
    else:
        merged = merge_summaries(summaries)
        merged["summaries"] = summaries
        payload = build_payload(
            snapshot=snapshot,
            scenarios=scenarios,
            gate=gate,
            merged=merged,
            smokes=smokes,
            blocked=blocked,
            scope=build_scope_payload(scope_manifest, summaries) if scope_manifest is not None else None,
        )
    render(payload, arguments)
    return EXIT_CODES.get(payload["status"], 1)


def render(payload: dict[str, Any], arguments: argparse.Namespace) -> None:
    """Печатает JSON в stdout и пишет запрошенные артефакты"""

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if arguments.json_output:
        emit(arguments.json_output, text + "\n")
    print(text)
    if arguments.markdown_output:
        emit(arguments.markdown_output, render_markdown(payload))


if __name__ == "__main__":
    sys.exit(main())
