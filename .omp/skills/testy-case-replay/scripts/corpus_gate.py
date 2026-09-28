#!/usr/bin/env python3
"""Проверяет, что корпус replay покрывает каталог инструментов checkout.

Legacy-режим (``catalog`` + ``cases_path``) остаётся прежним: сверка 74 tools,
бюджеты, fixture-контракт и ``needs``. Дополнительно гейт умеет проверять
двустороннюю трассируемость каталога бизнес-сценариев:

* снимок upstream не читается по сети: пути и digest берутся из pinned JSON,
  кандидаты пересобираются локально через ``upstream_inventory.build_candidates``;
* unit-узлы проверяются разбором AST, pytest не запускается;
* статус ``blocked`` возвращается только при структурных ошибках, пустом
  каталоге, drift или (в strict-режиме) при остатках unreviewed/missing evidence;
* отчёт печатается одним JSON-объектом и не содержит credentials и живых ID.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import replay_runner as rr  # noqa: E402
import upstream_inventory as ui  # noqa: E402


REVIEW_FIXTURE_NEED = "binding.review_case_id"

CASE_FIELDS = ("id", "group", "stage", "prompt", "expect", "budget", "tools")

SCENARIO_FIELDS = (
    "id",
    "title",
    "domain",
    "kind",
    "status",
    "actors",
    "sources",
    "tools",
    "replay_cases",
    "unit_tests",
    "required_evidence",
)
EXCLUSION_FIELDS = ("reason", "approved_by", "approved_at")
SOURCE_FIELDS = ("type", "path", "symbol")

# Закрытый набор префиксов причины исключения: дубль, покрытие replay-кейсом, внутренняя операция.
REASON_PREFIXES = ("duplicate_of:", "covered_by_replay:", "internal_non_user_facing:")

SCENARIO_KINDS = frozenset({"workflow", "operation", "permission", "negative", "boundary", "gap"})
SCENARIO_STATUSES = frozenset({"approved", "excluded", "unreviewed"})
EVIDENCE_TYPES = frozenset({"unit", "protocol", "replay_read", "replay_write", "permission"})
SOURCE_TYPES = frozenset(
    {
        "upstream_route",
        "upstream_test",
        "upstream_permission_test",
        "upstream_permission",
        "upstream_docs",
        "plugin_capability",
        "plugin_path",
        "shipped_skill",
    },
)
UPSTREAM_SOURCE_TYPES = frozenset({"upstream_route", "upstream_test", "upstream_permission_test", "upstream_permission", "upstream_docs"})
CAPABILITY_PREFIX = "TestyService.capabilities."

# Единственное исключение из формулы testy_<group>_<operation>: имена заданы в каталоге checkout.
CAPABILITY_TOOL_ALIASES = {
    ("case", "autotest_metadata_sync"): "testy_autotest_metadata_sync",
    ("plan_test", "results_union"): "testy_test_results_union",
    ("plan_test", "update"): "testy_test_update",
    ("coverage", "automation"): "testy_automation_coverage",
}

# Плоские CRUD-коллекции upstream API, у которых суффикс совпадает с группой MCP-каталога.
ROUTE_GROUPS = {
    "attachments": "attachment",
    "cases": "case",
    "comments": "comment",
    "labels": "label",
    "parameters": "parameter",
    "projects": "project",
    "results": "result",
    "statuses": "status",
    "suites": "suite",
    "testplans": "plan",
    "users": "user",
}

ROUTE_CRUD_OPERATIONS = {
    ("GET", False): "list",
    ("GET", True): "get",
    ("POST", False): "create",
    ("PUT", True): "update",
    ("PATCH", True): "update",
    ("DELETE", True): "delete",
}

LIFECYCLE_OPERATIONS = {"archive": "archive", "restore": "restore"}


def need_values(case: dict) -> list[str]:
    """Возвращает нужды кейса одним списком независимо от формы записи"""

    needs = case.get("needs")
    if isinstance(needs, str):
        return [needs]
    return [str(item) for item in (needs or [])]


def fixture_errors(case: dict) -> list[str]:
    """Проверяет строгий контракт fixture: обратимый кейс либо только review-фикстура"""

    identifier = case["id"]
    if case.get("group") != "write":
        return []
    fixture = case.get("fixture")
    if not isinstance(fixture, dict):
        return [f"{identifier}: a write case needs a fixture block"]
    reversible = fixture.get("reversible")
    if not isinstance(reversible, bool):
        return [f"{identifier}: fixture.reversible must be a boolean"]
    if reversible:
        return []
    errors: list[str] = []
    if fixture.get("uses_anchor") is not False:
        errors.append(f"{identifier}: an irreversible case must set fixture.uses_anchor to false")
    if fixture.get("creates"):
        errors.append(f"{identifier}: an irreversible case must not create fixtures")
    if need_values(case) != [REVIEW_FIXTURE_NEED]:
        errors.append(f"{identifier}: an irreversible case may only need {REVIEW_FIXTURE_NEED}")
    return errors


# ---------------------------------------------------------------------------
# Каталог инструментов и capability-символы
# ---------------------------------------------------------------------------


def capability_tool(group: str, operation: str, catalog: set[str]) -> str | None:
    """Возвращает MCP-инструмент для пары capability group/operation, если он есть в каталоге"""

    if group == "unsupported":
        return None
    direct = f"testy_{group}_{operation}"
    if direct in catalog:
        return direct
    alias = CAPABILITY_TOOL_ALIASES.get((group, operation))
    if alias and alias in catalog:
        return alias
    return None


def capability_symbols(source: str, label: str) -> set[str]:
    """Читает литерал capabilities() и перечисляет допустимые символы сценариев"""

    try:
        capabilities = ui.parse_capabilities(source, label)
    except ui.UpstreamError:
        return set()
    symbols: set[str] = set()
    for group, operations in capabilities.items():
        if group == "constraints":
            if not isinstance(operations, dict):
                continue
            for name, payload in operations.items():
                if isinstance(payload, dict):
                    for field in payload:
                        symbols.add(f"{CAPABILITY_PREFIX}constraints.{name}.{field}")
            continue
        if not isinstance(operations, list):
            continue
        for operation in operations:
            if isinstance(operation, str):
                symbols.add(f"{CAPABILITY_PREFIX}{group}.{operation}")
    return symbols


def capability_symbol_tool(symbol: str, catalog: set[str]) -> str | None:
    """Разбирает TestyService.capabilities.<group>.<operation> в имя инструмента"""

    if not symbol.startswith(CAPABILITY_PREFIX):
        return None
    parts = symbol[len(CAPABILITY_PREFIX) :].split(".")
    if len(parts) < 2 or parts[0] == "constraints":
        return None
    return capability_tool(parts[0], parts[1], catalog)


def route_tool(route: dict) -> str | None:
    """Сводит плоский upstream CRUD-маршрут к имени MCP-инструмента, иначе None"""

    segments = [item for item in str(route.get("path") or "").strip("/").split("/") if item]
    if len(segments) not in (3, 4) or segments[:2] != ["api", "v2"]:
        return None
    detail = len(segments) == 4
    if detail and not segments[3].startswith("{"):
        return None
    group = ROUTE_GROUPS.get(segments[2])
    operation = ROUTE_CRUD_OPERATIONS.get((str(route.get("method") or "").upper(), detail))
    if group is None or operation is None:
        return None
    return f"testy_{group}_{operation}"


# ---------------------------------------------------------------------------
# AST-проверка unit-узлов (pytest не запускается)
# ---------------------------------------------------------------------------


def collect_test_nodes(source: str) -> set[str]:
    """Собирает node IDs модуля: test_x и Class::test_x"""

    nodes: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            nodes.add(node.name)
        elif isinstance(node, ast.ClassDef):
            for inner in node.body:
                if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)) and inner.name.startswith("test"):
                    nodes.add(f"{node.name}::{inner.name}")
    return nodes


class UnitNodes:
    """Разбирает node IDs вида path/to/test_x.py::[Class::]test_name через AST"""

    def __init__(self, repo_root: Path | None) -> None:
        self.repo_root = repo_root
        self._cache: dict[str, set[str] | None] = {}

    def nodes(self, relative: str) -> set[str] | None:
        """Возвращает узлы файла или None, если файл недоступен"""

        if relative not in self._cache:
            self._cache[relative] = self._read(relative)
        return self._cache[relative]

    def _read(self, relative: str) -> set[str] | None:
        if self.repo_root is None:
            return None
        path = self.repo_root / relative
        if not path.is_file():
            return None
        try:
            return collect_test_nodes(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            return None

    def known(self, node_id: str) -> bool:
        """Проверяет, что node ID существует в файле: path::test или path::Class::test"""

        if not isinstance(node_id, str) or node_id.count("::") == 0:
            return False
        relative, node = node_id.split("::", 1)
        if not relative or not node:
            return False
        nodes = self.nodes(relative)
        return bool(nodes) and node in nodes


# ---------------------------------------------------------------------------
# Чтение входов
# ---------------------------------------------------------------------------


def load_cases(path: Path, *, require_scenarios: bool = False) -> list[dict]:
    """Читает корпус JSONL; сценарная трассируемость требуется только в scenario-режиме"""

    cases: list[dict] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as error:
            raise rr.ReplayError("cases_invalid", f"{path}:{number}: {error}") from error
        if not isinstance(case, dict):
            raise rr.ReplayError("cases_invalid", f"{path}:{number}: a case must be a JSON object")
        for field in CASE_FIELDS:
            if field not in case:
                raise rr.ReplayError("cases_invalid", f"{path}:{number}: missing field {field}")
        if require_scenarios and not scenario_ids(case):
            raise rr.ReplayError(
                "cases_invalid",
                f"{path}:{number}: scenarios must be a non-empty list of business scenario ids",
            )
        if case["id"] in seen:
            raise rr.ReplayError("cases_invalid", f"{path}:{number}: duplicate id {case['id']}")
        seen.add(case["id"])
        cases.append(case)
    if not cases:
        raise rr.ReplayError("cases_invalid", f"{path}: the corpus is empty")
    return cases


def scenario_ids(case: dict) -> list[str]:
    """Возвращает корректные непустые идентификаторы сценариев кейса"""

    values = case.get("scenarios") if isinstance(case, dict) else None
    if not isinstance(values, list):
        return []
    return [item for item in values if isinstance(item, str) and item]


def read_scenario_rows(path: Path) -> tuple[list[dict], list[str]]:
    """Читает каталог сценариев JSONL и собирает ошибки разбора"""

    rows: list[dict] = []
    errors: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            errors.append(f"{path}:{number}: {error}")
            continue
        if not isinstance(row, dict):
            errors.append(f"{path}:{number}: a scenario must be a JSON object")
            continue
        rows.append(row)
    return rows, errors


def read_snapshot(path: Path) -> tuple[dict | None, list[str]]:
    """Читает pinned upstream-снимок без сети"""

    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return None, [f"{path}: cannot read the upstream snapshot: {error}"]
    if not isinstance(snapshot, dict):
        return None, [f"{path}: the upstream snapshot must be a JSON object"]
    return snapshot, []


# ---------------------------------------------------------------------------
# Legacy-проверки корпуса
# ---------------------------------------------------------------------------


def corpus_errors(cases: list[dict], catalog: dict) -> tuple[list[str], list[str], set[str]]:
    """Сверяет корпус с каталогом инструментов и возвращает ошибки, uncovered и declared"""

    errors: list[str] = []
    declared = {tool for case in cases for tool in case.get("tools", [])}
    unknown = sorted(declared - set(catalog))
    uncovered = sorted(set(catalog) - declared)
    if unknown:
        errors.append(f"unknown tools in the corpus: {', '.join(unknown)}")
    if uncovered:
        errors.append(f"catalog tools with no case: {', '.join(uncovered)}")
    for case in cases:
        if int(case["budget"]) < 1:
            errors.append(f"{case['id']}: budget must be at least 1")
        errors.extend(fixture_errors(case))
        for item in need_values(case):
            if not str(item).startswith("binding."):
                errors.append(f"{case['id']}: needs must name a binding field")
    return errors, uncovered, declared


def legacy_payload(cases: list[dict], catalog: dict, errors: list[str], uncovered: list[str], declared: set[str]) -> dict:
    """Собирает прежний отчёт гейта без сценарных аргументов"""

    return {
        "status": "ready" if not errors else "blocked",
        "cases": len(cases),
        "tools_total": len(catalog),
        "declared": len(declared),
        "uncovered": uncovered,
        "errors": errors,
        "checks": ["cases", "catalog-coverage", "budgets", "fixtures", "needs"],
    }


# ---------------------------------------------------------------------------
# Сценарная трассируемость
# ---------------------------------------------------------------------------


def detect_repo_root(scenario_catalog_path: Path) -> Path | None:
    """Ищет корень checkout по расположению каталога сценариев"""

    for parent in scenario_catalog_path.resolve().parents:
        if (parent / "testy-mcp").is_dir():
            return parent
    return ui.default_repo_root()


def source_presence(repo_root: Path | None, snapshot_paths: set[str] | None, source: dict) -> str | None:
    """Проверяет, что источник существует в checkout или в pinned снимке"""

    kind = source["type"]
    relative = source["path"]
    if kind in UPSTREAM_SOURCE_TYPES:
        if snapshot_paths is None:
            return None
        if relative in snapshot_paths:
            return None
        if any(path.startswith(relative.rstrip("/") + "/") for path in snapshot_paths):
            return None
        return f"{relative} is absent from the upstream snapshot"
    if repo_root is None:
        return None
    if not (repo_root / relative).is_file():
        return f"{relative} is absent from the checkout"
    if kind == "shipped_skill" and not (relative.startswith("skills/") or relative.startswith(".omp/skills/")):
        return f"{relative} is not a shipped skill path"
    return None


def shape_errors(row: dict, index: int, identifiers: set[str] | None = None) -> list[str]:
    """Проверяет закрытую схему одного сценария"""

    errors: list[str] = []
    label = str(row.get("id") or f"line {index}")
    missing = [field for field in SCENARIO_FIELDS if field not in row]
    if missing:
        errors.append(f"{label}: missing scenario fields: {', '.join(missing)}")
        return errors
    unknown = sorted(set(row) - set(SCENARIO_FIELDS) - set(EXCLUSION_FIELDS))
    if unknown:
        errors.append(f"{label}: unknown scenario fields: {', '.join(unknown)}")
    for field in ("id", "title", "domain"):
        if not isinstance(row[field], str) or not row[field].strip():
            errors.append(f"{label}: {field} must be a non-empty string")
    kind = row["kind"] if isinstance(row["kind"], str) else ""
    status = row["status"] if isinstance(row["status"], str) else ""
    if kind not in SCENARIO_KINDS:
        errors.append(f"{label}: kind must be one of {', '.join(sorted(SCENARIO_KINDS))}")
    if status not in SCENARIO_STATUSES:
        errors.append(f"{label}: status must be one of {', '.join(sorted(SCENARIO_STATUSES))}")
    actors = row["actors"]
    if not isinstance(actors, list) or not actors or not all(isinstance(item, str) and item for item in actors):
        errors.append(f"{label}: actors must be a non-empty list of roles")
    sources = row["sources"]
    if not isinstance(sources, list) or not sources:
        errors.append(f"{label}: sources must be a non-empty list")
    else:
        for source in sources:
            if not isinstance(source, dict) or tuple(sorted(source)) != tuple(sorted(SOURCE_FIELDS)):
                errors.append(f"{label}: a source needs exactly {', '.join(SOURCE_FIELDS)}")
                continue
            if source["type"] not in SOURCE_TYPES:
                errors.append(f"{label}: unknown source type {source['type']}")
            if not isinstance(source["path"], str) or not source["path"].strip():
                errors.append(f"{label}: a source path must be a non-empty string")
            if not isinstance(source["symbol"], str) or not source["symbol"].strip():
                errors.append(f"{label}: a source symbol must be a non-empty string")
    for field in ("tools", "replay_cases", "unit_tests", "required_evidence"):
        value = row[field]
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            errors.append(f"{label}: {field} must be a list of non-empty strings")
        elif len(set(value)) != len(value):
            errors.append(f"{label}: {field} must not repeat values")
    if isinstance(row["required_evidence"], list):
        wrong = sorted({item for item in row["required_evidence"] if item not in EVIDENCE_TYPES})
        if wrong:
            errors.append(f"{label}: unknown evidence types: {', '.join(wrong)}")
    if isinstance(row["tools"], list) and not row["tools"] and kind != "gap" and status != "excluded":
        errors.append(f"{label}: tools may be empty only for a gap or an excluded scenario")
    if status == "excluded":
        for field in EXCLUSION_FIELDS:
            if not isinstance(row.get(field), str) or not row.get(field).strip():
                errors.append(f"{label}: an excluded scenario needs a non-empty {field}")
        reason = row.get("reason")
        if isinstance(reason, str) and not reason.startswith(REASON_PREFIXES):
            errors.append(f"{label}: reason must start with one of {', '.join(REASON_PREFIXES)}")
        if isinstance(reason, str) and reason.startswith("duplicate_of:") and identifiers is not None:
            target = reason[len("duplicate_of:") :]
            if target not in identifiers:
                errors.append(f"{label}: duplicate_of target {target} does not exist")
    if status == "approved" and kind != "gap" and isinstance(row["required_evidence"], list) and not row["required_evidence"]:
        errors.append(f"{label}: an approved scenario must declare the evidence it requires")
    return errors


def scenario_report(
    *,
    rows: list[dict],
    catalog: dict,
    cases: list[dict],
    repo_root: Path | None,
    snapshot: dict | None,
) -> dict:
    """Проверяет трассируемость сценариев и собирает блоки отчёта"""

    errors: list[str] = []
    dangling: list[str] = []
    one_way: list[str] = []
    unknown_tools: set[str] = set()
    drift: list[str] = []

    identifiers: list[str] = []
    known_ids = {
        row["id"] for row in rows if isinstance(row.get("id"), str) and row["id"]
    }
    for index, row in enumerate(rows, start=1):
        errors.extend(shape_errors(row, index, known_ids))
        identifier = row.get("id")
        if isinstance(identifier, str) and identifier:
            identifiers.append(identifier)
    duplicated = sorted({item for item in identifiers if identifiers.count(item) > 1})
    if duplicated:
        errors.append(f"duplicate scenario ids: {', '.join(duplicated)}")

    case_ids = {case["id"] for case in cases if isinstance(case.get("id"), str)}
    nodes = UnitNodes(repo_root)
    snapshot_paths = None
    if snapshot is not None:
        files = snapshot.get("files")
        if not isinstance(files, list) or not files:
            errors.append("the upstream snapshot has no files section")
        else:
            snapshot_paths = set()
            for entry in files:
                if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                    continue
                digest = entry.get("digest")
                if not isinstance(digest, str) or not digest.startswith("sha256:") or len(digest) != 71:
                    errors.append(f"the upstream snapshot entry {entry.get('path')} has no sha256 digest")
                snapshot_paths.add(entry["path"])

    capability_source = repo_root / "testy-mcp/testy_mcp/_service.py" if repo_root is not None else None
    known_symbols: set[str] = set()
    if capability_source is not None and capability_source.is_file():
        known_symbols = capability_symbols(capability_source.read_text(encoding="utf-8"), "testy-mcp/testy_mcp/_service.py")

    scenario_index: dict[str, dict] = {}
    evidence_rows: list[dict] = []
    missing_evidence: list[str] = []
    evidence_pending: dict[str, list[str]] = {}

    for row in rows:
        identifier = row.get("id")
        if not isinstance(identifier, str) or not identifier:
            continue
        scenario_index[identifier] = row
        for tool in row.get("tools") or []:
            if tool not in catalog:
                unknown_tools.add(str(tool))
                errors.append(f"{identifier}: unknown tool {tool}")
        for unit in row.get("unit_tests") or []:
            if not nodes.known(str(unit)):
                errors.append(f"{identifier}: unit test node {unit} does not exist by AST")
        for case_id in row.get("replay_cases") or []:
            if case_id not in case_ids:
                dangling.append(f"{identifier}: replay case {case_id} does not exist")
        for source in row.get("sources") or []:
            if not isinstance(source, dict) or tuple(sorted(source)) != tuple(sorted(SOURCE_FIELDS)):
                continue
            problem = source_presence(repo_root, snapshot_paths, source)
            if problem:
                errors.append(f"{identifier}: {problem}")
                drift.append(f"source:{source['path']}")
            symbol = source.get("symbol")
            if source.get("type") == "plugin_capability" and isinstance(symbol, str) and symbol.startswith(CAPABILITY_PREFIX):
                if known_symbols and symbol not in known_symbols:
                    errors.append(f"{identifier}: capability symbol {symbol} is absent from the checkout")
                    continue
                tool = capability_symbol_tool(symbol, set(catalog))
                if tool and (row.get("tools") or []) and tool not in row.get("tools"):
                    errors.append(f"{identifier}: capability {symbol} is not linked to {tool} in tools")
        verified = {"unit"} if (row.get("unit_tests") and all(nodes.known(str(unit)) for unit in row["unit_tests"])) else set()
        evidence_rows.append({"id": identifier, "status": row.get("status"), "evidence": sorted(verified)})
        if row.get("status") == "approved":
            required = set(row.get("required_evidence") or [])
            missing = sorted(required & {"unit"} - verified)
            if missing:
                missing_evidence.append(identifier)
            pending = sorted(required - verified - {"unit"})
            if pending:
                evidence_pending[identifier] = pending

    for case in cases:
        listed = scenario_ids(case)
        for identifier in listed:
            if identifier not in scenario_index:
                dangling.append(f"{case['id']}: scenario {identifier} does not exist")
        for identifier in listed:
            row = scenario_index.get(identifier)
            if row is not None and case["id"] not in (row.get("replay_cases") or []):
                one_way.append(f"{case['id']}: scenario {identifier} does not list the case")
    for identifier, row in scenario_index.items():
        for case_id in row.get("replay_cases") or []:
            case = next((item for item in cases if item.get("id") == case_id), None)
            if case is not None and identifier not in scenario_ids(case):
                one_way.append(f"{identifier}: case {case_id} does not list the scenario")

    if dangling:
        errors.append(f"dangling scenario links: {len(dangling)}")
    if one_way:
        errors.append(f"one-way scenario links: {len(one_way)}")

    unreviewed = sorted(row["id"] for row in rows if row.get("status") == "unreviewed" and isinstance(row.get("id"), str))
    approved = sorted(row["id"] for row in rows if row.get("status") == "approved" and isinstance(row.get("id"), str))
    excluded = sorted(row["id"] for row in rows if row.get("status") == "excluded" and isinstance(row.get("id"), str))

    return {
        "errors": errors,
        "dangling": dangling,
        "one_way_links": one_way,
        "unknown_tools": sorted(unknown_tools),
        "drift": sorted(set(drift)),
        "scenarios": evidence_rows,
        "unreviewed": unreviewed,
        "approved": approved,
        "excluded": excluded,
        "missing_evidence": sorted(missing_evidence),
        "evidence_pending": evidence_pending,
    }


def candidate_report(*, rows: list[dict], repo_root: Path | None, snapshot: dict | None) -> dict:
    """Пересобирает inventory-кандидатов локально и сверяет классификацию каталога"""

    block: dict = {"total": None, "classified": None, "unclassified": [], "missing": [], "unknown": [], "source": "absent"}
    if snapshot is None:
        return block
    try:
        inventory = ui.build_candidates(snapshot, repo_root=repo_root)
    except Exception as error:  # защита от неполного снимка; сеть не используется
        return {**block, "source": "error", "error": str(error)[:200]}
    candidates = inventory.get("candidates")
    if not isinstance(candidates, list):
        return {**block, "source": "error", "error": "the inventory returned no candidates"}
    candidate_ids = {item["id"] for item in candidates if isinstance(item, dict) and isinstance(item.get("id"), str)}
    statuses = {
        row["id"]: row.get("status")
        for row in rows
        if isinstance(row.get("id"), str)
    }
    plugin_rows = {
        row["id"]
        for row in rows
        if isinstance(row.get("id"), str)
        and any(isinstance(source, dict) and source.get("type") == "plugin_path" for source in row.get("sources") or [])
    }
    present = candidate_ids & set(statuses)
    classified = sorted(identifier for identifier in present if statuses.get(identifier) in {"approved", "excluded"})
    unclassified = sorted(identifier for identifier in present if statuses.get(identifier) not in {"approved", "excluded"})
    missing = sorted(candidate_ids - set(statuses))
    unknown = sorted(
        identifier
        for identifier in statuses
        if identifier not in candidate_ids and identifier not in plugin_rows
    )
    return {
        "total": len(candidate_ids),
        "classified": len(classified),
        "unclassified": unclassified,
        "missing": missing,
        "unknown": unknown,
        "source": "upstream_inventory.build_candidates",
    }


def drift_entries(block: dict, snapshot: dict | None) -> list[str]:
    """Собирает точные строки drift для strict-режима и scenario_report"""

    entries: list[str] = []
    for identifier in block.get("missing") or []:
        entries.append(f"candidate:{identifier}")
    if snapshot is not None and snapshot.get("schema_version") != ui.SCHEMA_VERSION:
        entries.append(f"snapshot_schema:{snapshot.get('schema_version')}")
    return entries


def check(
    *,
    catalog: dict,
    cases_path: Path,
    scenario_catalog_path: Path | None = None,
    upstream_snapshot_path: Path | None = None,
    require_approved: bool = False,
) -> dict:
    """Собирает отчёт о согласованности корпуса, каталога и бизнес-сценариев"""

    cases = load_cases(cases_path, require_scenarios=scenario_catalog_path is not None)
    corpus_problems, uncovered, declared = corpus_errors(cases, catalog)
    if scenario_catalog_path is None:
        return legacy_payload(cases, catalog, corpus_problems, uncovered, declared)

    catalog_path = Path(scenario_catalog_path)
    if not catalog_path.is_file():
        return {
            "status": "blocked",
            "provisional": False,
            "cases": len(cases),
            "tools_total": len(catalog),
            "declared": len(declared),
            "uncovered": uncovered,
            "errors": [f"{catalog_path}: the scenario catalog does not exist"],
            "checks": ["cases", "catalog-coverage", "budgets", "fixtures", "needs", "scenario-catalog"],
        }

    rows, errors = read_scenario_rows(catalog_path)
    errors = list(corpus_problems) + errors
    if not rows:
        errors.append(f"{catalog_path}: the scenario catalog is empty")

    snapshot = None
    if upstream_snapshot_path is not None:
        snapshot, snapshot_errors = read_snapshot(Path(upstream_snapshot_path))
        errors.extend(snapshot_errors)

    repo_root = detect_repo_root(catalog_path)
    traceability = scenario_report(rows=rows, catalog=catalog, cases=cases, repo_root=repo_root, snapshot=snapshot)
    errors.extend(traceability["errors"])

    candidates = candidate_report(rows=rows, repo_root=repo_root, snapshot=snapshot)
    drift = sorted(set(traceability["drift"]) | set(drift_entries(candidates, snapshot)))

    unreviewed = traceability["unreviewed"]
    missing_evidence = traceability["missing_evidence"]
    approved = traceability["approved"]
    excluded = traceability["excluded"]

    blocked = bool(errors) or bool(require_approved and (unreviewed or missing_evidence or drift))
    provisional = bool(unreviewed or missing_evidence or drift) and not blocked
    status_counts = {
        "approved": len(approved),
        "excluded": len(excluded),
        "unreviewed": len(unreviewed),
    }
    source = (snapshot or {}).get("source") if isinstance((snapshot or {}).get("source"), dict) else None
    payload = {
        "status": "blocked" if blocked else "ready",
        "provisional": provisional,
        "strict": bool(require_approved),
        "cases": len(cases),
        "tools_total": len(catalog),
        "declared": len(declared),
        "uncovered": uncovered,
        "errors": errors,
        "checks": [
            "cases",
            "catalog-coverage",
            "budgets",
            "fixtures",
            "needs",
            "scenario-catalog",
            "scenario-schema",
            "scenario-links",
            "scenario-tools",
            "unit-nodes",
            "sources",
            "candidates",
        ],
        "scenario_catalog": str(catalog_path),
        "upstream_snapshot": str(upstream_snapshot_path) if upstream_snapshot_path is not None else None,
        "upstream_ref": {
            "commit": source.get("commit"),
            "commit_short": source.get("commit_short"),
            "url": source.get("url"),
            "generated_at": (snapshot or {}).get("generated_at"),
        }
        if source
        else None,
        "scenarios_total": len(rows),
        "status_counts": status_counts,
        "approved": approved,
        "excluded": excluded,
        "unreviewed": unreviewed,
        "missing_evidence": missing_evidence,
        "evidence_pending": traceability["evidence_pending"],
        "unknown_tools": traceability["unknown_tools"],
        "dangling": traceability["dangling"],
        "one_way_links": traceability["one_way_links"],
        "candidates": candidates,
        "drift": drift,
        "upstream_drift": drift,
        "scenarios": traceability["scenarios"],
        "coverage": {
            "scenarios": {
                "total": len(rows),
                "approved": len(approved),
                "excluded": len(excluded),
                "unreviewed": len(unreviewed),
                "evidenced": len(approved) - len(missing_evidence),
                "missing_evidence": missing_evidence,
                "observed": [],
                "upstream_ref": (source or {}).get("commit_short"),
                "upstream_drift": drift,
                "verdict": "blocked" if blocked else ("provisional" if provisional else "complete"),
            },
        },
    }
    return payload


def main(argv: list[str] | None = None) -> int:
    """Печатает один JSON-отчёт и возвращает код возврата"""

    parser = argparse.ArgumentParser(description="Check the replay corpus against the tool catalog")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--cases", default=".omp/skills/testy-case-replay/cases.jsonl")
    parser.add_argument("--scenario-catalog", default=None)
    parser.add_argument("--upstream-snapshot", default=None)
    parser.add_argument("--require-approved", action="store_true")
    arguments = parser.parse_args(argv)
    try:
        payload = check(
            catalog=rr.load_catalog(Path(arguments.repo_root).expanduser().resolve()),
            cases_path=Path(arguments.cases),
            scenario_catalog_path=Path(arguments.scenario_catalog) if arguments.scenario_catalog else None,
            upstream_snapshot_path=Path(arguments.upstream_snapshot) if arguments.upstream_snapshot else None,
            require_approved=arguments.require_approved,
        )
    except rr.ReplayError as error:
        payload = {"status": "blocked", "provisional": False, "cases": 0, "tools_total": 0, "declared": 0, "uncovered": [], "errors": [f"{error.code}: {error.message}"], "checks": []}
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if payload["status"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
