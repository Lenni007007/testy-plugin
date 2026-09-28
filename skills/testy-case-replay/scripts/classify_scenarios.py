#!/usr/bin/env python3
"""Сводит каталог бизнес-сценариев в доменные кластеры и готовит worksheet владельцу.

Скрипт — единственное место, где каталог бизнес-сценариев меняет статусы, и меняет он
их только по человеческому решению:

* без ``--decisions`` файл каталога не переписывается вовсе; прогон только печатает
  worksheet с предложением по каждому кластеру;
* с ``--decisions`` применяется подписанное решение владельца: ``approve`` переводит
  пользовательскую поверхность кластера в ``approved`` с доказательствами по классу
  строки, ``reclassify→Rk`` добавляет механическое исключение правилом Rk, ``split``
  оставляет кластер нетронутым;
* строка с непустым ``approved_by`` повторным прогоном не меняется, а значение,
  начинающееся с ``script:``, отклоняется как нечеловеческое авторство.

Механические правила R1–R7 описывают только дубли и внутренние операции; пользовательские
операции, у которых инструмента ещё нет, остаются ``unreviewed`` и образуют очередь волн.

Каталог, cases и snapshot читаются из репозитория; worksheet и решения обязаны лежать вне
репозитория — та же проверка области, что в ``replay_runner.resolve_outside``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import upstream_inventory as ui  # noqa: E402
import replay_runner as rr  # noqa: E402


CLUSTERS = (
    "case",
    "suite",
    "plan",
    "plan_test",
    "result",
    "status",
    "label",
    "parameter",
    "comment",
    "attachment",
    "project",
    "user",
    "rbac",
    "attribute",
    "notification",
    "test_run",
    "permissions",
    "docs_workflow",
    "admin_surface",
    "non_functional",
)

# Домены строк каталога → ровно один доменный кластер. Неизвестный домен — отказ прогона.
DOMAIN_TO_CLUSTER: dict[str, str] = {
    # плоские CRUD-коллекции upstream
    "attachments": "attachment",
    "attachment": "attachment",
    "cases": "case",
    "case": "case",
    "testcase": "case",
    "autotest": "case",
    "comments": "comment",
    "comment": "comment",
    "labels": "label",
    "label": "label",
    "parameters": "parameter",
    "parameter": "parameter",
    "projects": "project",
    "project": "project",
    "results": "result",
    "result": "result",
    "testresult": "result",
    "statuses": "status",
    "status": "status",
    "suites": "suite",
    "suite": "suite",
    "testsuite": "suite",
    "testplans": "plan",
    "plan": "plan",
    "testplan": "plan",
    "testplan-activity": "plan",
    "project-testplan": "plan",
    "test": "plan_test",
    "tests": "plan_test",
    "test-bulk": "plan_test",
    "plan_test": "plan_test",
    "users": "user",
    "user": "user",
    "roles": "rbac",
    "groups": "rbac",
    "role": "rbac",
    "group": "rbac",
    "custom-attributes": "attribute",
    "attribute": "attribute",
    "customattribute": "attribute",
    "custom_attributes": "attribute",
    "notifications": "notification",
    "notification": "notification",
    "me": "user",
    "testrun": "test_run",
    "testrun-add": "test_run",
    "testrun-delete": "test_run",
    "testrun-remove": "test_run",
    "test_run": "test_run",
    "permissions": "permissions",
    # документация и скиллы плагина
    "product_owner": "docs_workflow",
    "plugin_skill": "docs_workflow",
    "project_administration": "docs_workflow",
    "test_plans_results": "docs_workflow",
    "test_suites_cases": "docs_workflow",
    # поверхность плагина и системные утилиты
    "coverage": "admin_surface",
    "automation": "admin_surface",
    "review": "admin_surface",
    "capabilities": "admin_surface",
    "integrations": "admin_surface",
    "system": "admin_surface",
    "transport": "admin_surface",
    "auth": "admin_surface",
    "instance": "admin_surface",
    "non_functional": "non_functional",
}

# Домены, которые не сводятся к ресурсу: кластер берётся из имени файла upstream-теста.
TEST_FILE_TO_CLUSTER: dict[str, str] = {
    "test_testcase_endpoints.py": "case",
    "test_testresult_endpoints.py": "result",
    "test_testsuite_endpoints.py": "suite",
    "test_test_endpoints.py": "plan_test",
    "test_testplan_endpoints.py": "plan",
    "test_testplan_statistics_business.py": "plan",
    "test_testplan_statistic_by_run.py": "plan",
    "test_resultstatus_endpoints.py": "status",
    "test_label_endpoints.py": "label",
    "test_comment_endpoints.py": "comment",
    "test_parameter_endpoints.py": "parameter",
    "test_project_endpoints.py": "project",
    "test_attachment_endpoints.py": "attachment",
    "test_common_features.py": "case",
    "test_user_endpoints.py": "user",
    "test_role_endpoints.py": "rbac",
    "test_group_endpoints.py": "rbac",
    "test_notification_endpoints.py": "notification",
    "test_customattribute_endpoints.py": "attribute",
    "test_testrun_endpoints.py": "test_run",
    "test_testplan_testruns.py": "test_run",
    "test_token_endpoints.py": "auth",
    "test_permissions.py": "permissions",
    "test_query_performance.py": "non_functional",
    "test_product_owner_backend_use_cases.py": "product_owner",
}

# Плоские CRUD-коллекции: суффикс маршрута совпадает с группой возможностей плагина.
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
    "tests": "plan_test",
    "users": "user",
    "groups": "group",
    "roles": "role",
    "notifications": "notification",
    "custom-attributes": "attribute",
    "testrun": "test_run",
    "integrations": "integrations",
}

ROUTE_CRUD_OPERATIONS = {
    ("GET", False): "list",
    ("GET", True): "get",
    ("POST", False): "create",
    ("PUT", True): "update",
    ("PATCH", True): "update",
    ("DELETE", True): "delete",
}

# Action-маршруты, которые уже покрыты операцией плагина и не являются новой возможностью.
# Таблица расширяется вместе с волнами: запись становится действующей только тогда, когда
# в каталоге появляется строка capability с этим символом.
ACTION_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/api/v2/cases/{pk}/tests/"): "case.tests",
    ("GET", "/api/v2/cases/{pk}/history/"): "case.history",
    ("POST", "/api/v2/cases/{pk}/version/restore/"): "case.version_restore",
    ("POST", "/api/v2/cases/copy/"): "case.copy",
    ("PUT", "/api/v2/cases/bulk-update/"): "case.update_batch",
    ("POST", "/api/v2/cases/add-to-testplans/"): "case.add_to_plans",
    ("GET", "/api/v2/cases/search/"): "case.search",
    ("GET", "/api/v2/testplans/{pk}/progress/"): "plan.progress",
    ("GET", "/api/v2/testplans/{pk}/statuses/"): "plan.statuses",
    ("POST", "/api/v2/testplans/copy/"): "plan.copy",
    ("GET", "/api/v2/testplans/{pk}/breadcrumbs/"): "plan.breadcrumbs",
    ("GET", "/api/v2/testplans/{pk}/ancestors/"): "plan.ancestors",
    ("GET", "/api/v2/testplans/{pk}/descendants-tree/"): "plan.subtree",
    ("GET", "/api/v2/testplans/descendants-tree/"): "plan.tree",
    ("GET", "/api/v2/testplans/{pk}/activity/"): "plan.activity",
    ("GET", "/api/v2/testplans/{pk}/activity/statuses/"): "plan.activity",
    ("GET", "/api/v2/testplans/{pk}/histogram/"): "plan.histogram",
    ("GET", "/api/v2/testplans/{pk}/statistics/"): "plan.statistics",
    ("GET", "/api/v2/testplans/statistics/"): "plan.statistics_project",
    ("GET", "/api/v2/testplans/assignee-progress/"): "plan.assignee_progress",
    ("GET", "/api/v2/testplans/{pk}/tests/"): "plan.tests_list",
    ("GET", "/api/v2/testplans/{pk}/cases/"): "plan.tests_list",
    ("GET", "/api/v2/testplans/union/"): "plan.tests_list",
    ("GET", "/api/v2/suites/{pk}/breadcrumbs/"): "suite.breadcrumbs",
    ("GET", "/api/v2/suites/{pk}/ancestors/"): "suite.ancestors",
    ("GET", "/api/v2/suites/{pk}/descendants-tree/"): "suite.subtree",
    ("GET", "/api/v2/suites/descendants-tree/"): "suite.subtree",
    ("GET", "/api/v2/suites/{pk}/plans/"): "suite.plans",
    ("GET", "/api/v2/suites/union/"): "suite.union",
    ("GET", "/api/v2/suites/union-count/"): "suite.union",
    ("GET", "/api/v2/suites/{pk}/cases/"): "suite.cases",
    ("GET", "/api/v2/projects/{pk}/members/"): "project.members",
    ("GET", "/api/v2/projects/{pk}/progress/"): "project.progress",
    ("GET", "/api/v2/roles/permissions/"): "role.permissions",
    ("GET", "/api/v2/tests/{pk}/results-union/"): "plan_test.results_union",
    ("POST", "/api/v2/cases/add-to-testplans-tree/"): "case.add_to_plans",
    ("POST", "/api/v2/cases/bulk-copy/"): "case.bulk_copy",
    ("POST", "/api/v2/cases/bulk-copy-tree/"): "case.bulk_copy",
    ("POST", "/api/v2/suites/copy/"): "suite.copy",
    ("PUT", "/api/v2/tests/bulk-update/"): "plan_test.bulk_update",
    ("PUT", "/api/v2/tests/bulk-update-tree/"): "plan_test.bulk_update",
    ("POST", "/api/v2/tests/bulk-update/excluded-results/"): "plan_test.bulk_update",
    ("GET", "/api/v2/custom-attributes/content-types/"): "attribute.content_types",
    ("DELETE", "/api/v2/results/attributes/"): "result.attributes_clear",
    ("GET", "/api/v2/notifications/settings/"): "notification.settings",
    ("POST", "/api/v2/notifications/mark-as/"): "notification.mark_as",
    ("POST", "/api/v2/notifications/enable/"): "notification.enable",
    ("POST", "/api/v2/notifications/disable/"): "notification.disable",
    ("GET", "/api/v2/users/me/"): "me.get",
    ("PATCH", "/api/v2/users/me/"): "me.update",
    ("GET", "/api/v2/users/me/config/"): "me.config_get",
    ("PATCH", "/api/v2/users/me/config/"): "me.config_update",
    ("POST", "/api/v2/testrun/{pk}/rename/"): "test_run.rename",
    ("POST", "/api/v2/testrun/{pk}/add-tests/"): "test_run.add_tests",
    ("POST", "/api/v2/testrun/{pk}/remove-tests/"): "test_run.remove_tests",
    ("POST", "/api/v2/testrun/{pk}/remove-tests-preview/"): "test_run.remove_tests",
    ("GET", "/api/v2/testrun/{pk}/delete/preview/"): "test_run.delete",
    ("GET", "/api/v2/testplans/union-count/"): "plan.statistics",
}

# Пары «маршрут → уже покрытый replay-кейс» для чтений без собственного инструмента.
REPLAY_COVERED_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/api/v2/labels/{pk}/"): "gap-label-read-one",
    ("GET", "/api/v2/comments/{pk}/"): "gap-comment-read-one",
}

# Ручные gap-сценарии, которые уже покрыты существующим replay-кейсом: они тоже R1b.
REPLAY_COVERED_SCENARIOS: dict[str, str] = {
    "gap-version-conflict": "write-case-version-guard",
}

# Префиксы внутренних и бинарных маршрутов: пользовательской операции у них нет и не будет.
INTERNAL_ROUTE_PREFIXES = (
    "/api/v2/system/",
    "/api/v2/auth/",
    "/api/v2/ws/",
    "/icon/",
    "/change-password/",
    "/me/avatar/",
    "/recovery/",
    "/delete-permanently/",
)

# Точные внутренние маршруты, объявленные не-целями: генерация системой и провижининг доступа.
INTERNAL_ROUTE_EXACT: dict[tuple[str, str], str] = {
    ("POST", "/api/v2/notifications/{pk}/"): "system_generated_notification",
    ("PUT", "/api/v2/notifications/{pk}/"): "system_generated_notification",
    ("PATCH", "/api/v2/notifications/{pk}/"): "system_generated_notification",
    ("DELETE", "/api/v2/notifications/{pk}/"): "system_generated_notification",
    ("POST", "/api/v2/users/"): "user_provisioning",
    ("PUT", "/api/v2/users/{pk}/"): "user_provisioning",
    ("PATCH", "/api/v2/users/{pk}/"): "user_provisioning",
    ("DELETE", "/api/v2/users/{pk}/"): "user_provisioning",
}

# Документационные потоки, у которых уже есть ручной gap-сценарий владельца потока.
# Ключ — раздел документации и stem файла rst; `*` — владелец по умолчанию для раздела.
DOCS_FLOW_OWNER: dict[tuple[str, str], str] = {
    ("project_administration", "5_tab_attributes"): "gap-custom-attributes",
    ("project_administration", "8_tab_Integrations"): "gap-notifications-integrations",
    ("project_administration", "*"): "gap-project-administration",
    ("test_plans_results", "*"): "gap-runs-and-testruns",
}

REASON_PREFIXES = ("duplicate_of:", "covered_by_replay:", "internal_non_user_facing:")

# Живые доказательства: если строка уже их объявляет, класс строки их не переписывает.
LIVE_EVIDENCE = ("replay_read", "replay_write", "permission")

RULE_TITLES = {
    "R1": "route дублирует уже объявленную capability",
    "R1b": "route покрыт replay-кейсом",
    "R3": "empty-collection дублирует pagination",
    "R4": "negative дублирует permission",
    "R5": "действие ProjectPermission.Actions не является пользовательской операцией",
    "R6": "прозаический поток документации дублирует ручной gap-сценарий",
    "R7": "внутренний или бинарный маршрут",
}

DECISION_APPROVE = "approve"
DECISION_SPLIT = "split"
DECISION_RECLASSIFY = "reclassify"

SCRIPT_AUTHOR_PREFIX = "script:"

WORKSHEET_COLUMNS = (
    "cluster",
    "candidates",
    "approved",
    "excluded",
    "rules",
    "tools",
    "replay_cases",
    "unit_tests_missing",
    "live_prerequisites",
    "decision",
    "sign",
)

EXPECTED_STATUS = re.compile(r"expects HTTP (\d{3})")


class ClassificationError(RuntimeError):
    """Останавливает прогон с машиночитаемым кодом"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# Чтение входов
# --------------------------------------------------------------------------


def read_rows(path: Path) -> list[dict[str, Any]]:
    """Читает каталог сценариев, сохраняя порядок и форму строк"""

    rows: list[dict[str, Any]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise ClassificationError("scenarios_invalid", f"{path}:{number}: {error}") from error
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            raise ClassificationError("scenarios_invalid", f"{path}:{number}: a scenario needs a string id")
        rows.append(row)
    if not rows:
        raise ClassificationError("scenarios_invalid", f"{path}: the scenario catalog is empty")
    return rows


def read_case_ids(path: Path) -> set[str]:
    """Читает идентификаторы replay-кейсов"""

    identifiers: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as error:
            raise ClassificationError("cases_invalid", f"{path}:{number}: {error}") from error
        if isinstance(case, dict) and isinstance(case.get("id"), str):
            identifiers.add(case["id"])
    return identifiers


def repo_root_of(scenarios: Path) -> Path:
    """Ищет корень checkout по расположению каталога сценариев"""

    for parent in scenarios.resolve().parents:
        if (parent / "testy-mcp").is_dir():
            return parent
    return ui.default_repo_root() or Path.cwd()


def load_catalog(repo_root: Path) -> dict[str, dict[str, Any]]:
    """Читает каталог инструментов checkout без credentials"""

    return rr.load_catalog(repo_root)


def write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    """Пишет каталог атомарно, не трогая прежний файл при ошибке"""

    payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    handle, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(payload)
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------
# Кластеры
# --------------------------------------------------------------------------


def resolve_cluster(domain: Any, sources: Any) -> str | None:
    """Сводит домен строки к доменному кластеру или None, если домен неизвестен"""

    text = str(domain or "").strip()
    if text in ("unknown", "unmapped"):
        for source in sources or []:
            if not isinstance(source, dict):
                continue
            basename = str(source.get("path") or "").rsplit("/", 1)[-1]
            mapped = TEST_FILE_TO_CLUSTER.get(basename)
            if mapped is not None:
                return DOMAIN_TO_CLUSTER.get(mapped, mapped)
        return None
    return DOMAIN_TO_CLUSTER.get(text)


# --------------------------------------------------------------------------
# Механические правила R1–R7
# --------------------------------------------------------------------------


def route_capability(method: Any, path: Any) -> str | None:
    """Сводит (method, path) маршрута к идентификатору уже объявленной capability"""

    route = (str(method or "").upper(), str(path or ""))
    if route in ACTION_ROUTES:
        return ACTION_ROUTES[route]
    segments = [item for item in route[1].strip("/").split("/") if item]
    if len(segments) not in (3, 4) or segments[:2] != ["api", "v2"]:
        return None
    detail = len(segments) == 4
    if detail and not segments[3].startswith("{"):
        return None
    group = ROUTE_GROUPS.get(segments[2])
    operation = ROUTE_CRUD_OPERATIONS.get((route[0], detail))
    if group is None or operation is None:
        return None
    return f"{group}.{operation}"


def internal_route(method: Any, path: Any) -> str | None:
    """Возвращает причину исключения внутреннего маршрута или None"""

    route = (str(method or "").upper(), str(path or ""))
    if route in INTERNAL_ROUTE_EXACT:
        return f"{route[0]} {route[1]}"
    if any(prefix in route[1] for prefix in INTERNAL_ROUTE_PREFIXES):
        return f"{route[0]} {route[1]}"
    return None


def expected_status(row: dict[str, Any]) -> int:
    """Извлекает ожидаемый HTTP-статус negative-строки, иначе максимум"""

    match = EXPECTED_STATUS.search(str(row.get("title") or ""))
    return int(match.group(1)) if match else 10**6


def capability_row_index(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Строит карту «TestyService.capabilities.<group>.<operation> → id строки операции»"""

    index: dict[str, str] = {}
    for row in rows:
        if row.get("kind") != "operation":
            continue
        for source in row.get("sources") or []:
            if not isinstance(source, dict) or source.get("type") != "plugin_capability":
                continue
            symbol = str(source.get("symbol") or "")
            if symbol.startswith("TestyService.capabilities.") and symbol.count(".") == 3:
                index.setdefault(symbol, row["id"])
    return index


def route_mark(
    *,
    row: dict[str, Any],
    candidate: dict[str, Any] | None,
    capability_rows: dict[str, str],
    rule: str | None = None,
) -> tuple[str, str] | None:
    """Считает R1/R1b/R7 для строки маршрута или None, если строка не подпадает"""

    if candidate is None or candidate.get("source_kind") != "upstream_route":
        return None
    route = (candidate.get("method"), candidate.get("path"))
    operation = candidate.get("kind") == "operation"
    if rule in (None, "R1") and operation:
        capability = route_capability(*route)
        target = capability_rows.get(f"TestyService.capabilities.{capability}") if capability else None
        if target is not None:
            return "R1", f"duplicate_of:{target}"
    if rule in (None, "R1b") and not row.get("tools"):
        covered = REPLAY_COVERED_ROUTES.get((str(route[0] or "").upper(), str(route[1] or "")))
        if covered is not None:
            return "R1b", f"covered_by_replay:{covered}"
    if rule in (None, "R7") and not row.get("tools"):
        internal = internal_route(*route)
        if internal is not None:
            return "R7", f"internal_non_user_facing:{internal}"
    return None


def docs_flow_mark(
    *,
    candidate: dict[str, Any] | None,
    rule: str | None = None,
) -> tuple[str, str] | None:
    """Считает R6: прозаический поток документации дублирует ручной gap-сценарий"""

    if candidate is None or candidate.get("source_kind") != "upstream_docs":
        return None
    section = str(candidate.get("domain") or "")
    stem = str(candidate.get("source_path") or "").rsplit("/", 1)[-1].split(".")[0]
    owner = DOCS_FLOW_OWNER.get((section, stem)) or DOCS_FLOW_OWNER.get((section, "*"))
    if owner is None:
        return None
    return "R6", f"duplicate_of:{owner}"


def scenario_covered_mark(row: dict[str, Any], rule: str | None = None) -> tuple[str, str] | None:
    """Считает R1b для ручного gap-сценария, уже покрытого replay-кейсом"""

    if rule not in (None, "R1b"):
        return None
    case_id = REPLAY_COVERED_SCENARIOS.get(str(row.get("id") or ""))
    return ("R1b", f"covered_by_replay:{case_id}") if case_id else None


def rule_mark(
    *,
    row: dict[str, Any],
    candidate: dict[str, Any] | None,
    capability_rows: dict[str, str],
    rule: str,
) -> tuple[str, str] | None:
    """Проверяет одну строку одним правилом без опоры на общий проход"""

    if rule == "R5":
        for source in row.get("sources") or []:
            if isinstance(source, dict) and str(source.get("symbol") or "").startswith(
                "ProjectPermission.Actions."
            ):
                return "R5", "internal_non_user_facing:permission_action_group"
        return None
    if rule == "R6":
        return docs_flow_mark(candidate=candidate, rule=rule)
    if rule == "R1b":
        covered = scenario_covered_mark(row, rule)
        if covered is not None:
            return covered
    return route_mark(row=row, candidate=candidate, capability_rows=capability_rows, rule=rule)


def rule_marks(
    *,
    rows: list[dict[str, Any]],
    candidates: dict[str, dict[str, Any]],
    capability_rows: dict[str, str],
) -> dict[str, tuple[str, str]]:
    """Считает механические правила R1–R7 и возвращает «id → (правило, причина)»"""

    marks: dict[str, tuple[str, str]] = {}

    def mark(row_id: str, rule: str, reason: str) -> None:
        marks.setdefault(row_id, (rule, reason))

    for row in rows:
        mark_result = rule_mark(
            row=row,
            candidate=candidates.get(row["id"]),
            capability_rows=capability_rows,
            rule="R5",
        )
        if mark_result is not None:
            mark(row["id"], *mark_result)
            continue
        for rule in ("R1", "R1b", "R7"):
            mark_result = rule_mark(
                row=row,
                candidate=candidates.get(row["id"]),
                capability_rows=capability_rows,
                rule=rule,
            )
            if mark_result is not None:
                mark(row["id"], *mark_result)
                break

    boundary_pairs: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    for row in rows:
        candidate = candidates.get(row["id"])
        if candidate is None or candidate.get("source_kind") != "upstream_route":
            continue
        symbol = str(candidate.get("source_symbol") or "")
        if symbol not in ("boundary.pagination", "boundary.empty-collection"):
            continue
        key = (str(candidate.get("method") or ""), str(candidate.get("path") or ""))
        boundary_pairs.setdefault(key, {}).setdefault(symbol, []).append(row)
    for pair in boundary_pairs.values():
        pagination = pair.get("boundary.pagination") or []
        empty = pair.get("boundary.empty-collection") or []
        if len(pagination) == 1 and len(empty) == 1 and pagination[0].get("tools") == empty[0].get("tools"):
            mark(empty[0]["id"], "R3", f"duplicate_of:{pagination[0]['id']}")

    by_symbol: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        candidate = candidates.get(row["id"])
        if candidate is None or row.get("kind") not in ("permission", "negative"):
            continue
        key = (str(candidate.get("source_path") or ""), str(candidate.get("source_symbol") or ""))
        by_symbol.setdefault(key, []).append(row)
    for group in by_symbol.values():
        permissions = [row for row in group if row.get("kind") == "permission"]
        negatives = sorted(
            (row for row in group if row.get("kind") == "negative"),
            key=lambda row: (expected_status(row), row["id"]),
        )
        if not permissions or not negatives:
            continue
        if len(negatives) == 1:
            mark(negatives[0]["id"], "R4", f"duplicate_of:{permissions[0]['id']}")
            continue
        for row in negatives[1:]:
            mark(row["id"], "R4", f"duplicate_of:{negatives[0]['id']}")

    for row in rows:
        mark_result = docs_flow_mark(candidate=candidates.get(row["id"]))
        if mark_result is not None:
            mark(row["id"], *mark_result)
    return marks


# --------------------------------------------------------------------------
# Предложение статуса и доказательств
# --------------------------------------------------------------------------


def writes(row: dict[str, Any], catalog: dict[str, dict[str, Any]]) -> bool:
    """Сообщает, содержит ли строка мутирующий инструмент каталога"""

    return any(
        catalog.get(tool, {}).get("read_only") is False for tool in row.get("tools") or []
    )


def required_evidence(
    row: dict[str, Any],
    catalog: dict[str, dict[str, Any]],
    candidate: dict[str, Any] | None = None,
) -> list[str]:
    """Возвращает доказательства, обязательные для класса строки"""

    kind = row.get("kind")
    if kind == "permission":
        return ["permission", "unit"]
    if kind == "boundary":
        return ["unit", "replay_write"]
    if kind == "negative":
        return ["unit", "replay_write"]
    if kind == "operation":
        return ["unit", "replay_write"] if writes(row, catalog) else ["unit", "replay_read"]
    if kind == "workflow":
        return ["replay_read"]
    if kind == "gap":
        if len(row.get("actors") or []) > 1:
            return ["permission", "unit"]
        method = str((candidate or {}).get("method") or "").upper()
        return ["unit", "replay_write"] if method in ("POST", "PUT", "PATCH", "DELETE") else ["unit", "replay_read"]
    return []


def live_prerequisites(*, rows: list[dict[str, Any]], catalog: dict[str, dict[str, Any]]) -> str:
    """Описывает живые предпосылки кластера без значений репозитория"""

    needs: list[str] = []
    if any(row.get("kind") == "permission" for row in rows):
        needs.append("актёры")
    if any(writes(row, catalog) for row in rows):
        needs.append("sandbox write fixtures")
    if any(row.get("tools") for row in rows):
        needs.append("живой проект")
    if any(source.get("type") == "shipped_skill" for row in rows for source in row.get("sources") or []):
        needs.append("профиль плагина со скиллами")
    if any(row.get("kind") == "gap" and not row.get("tools") and not row.get("replay_cases") for row in rows):
        needs.append("очередь без инструмента и replay-кейса")
    return ", ".join(needs) or "не требуется"


# --------------------------------------------------------------------------
# Worksheet и решения владельца
# --------------------------------------------------------------------------


def cluster_summary(
    *,
    cluster: str,
    rows: list[dict[str, Any]],
    marks: dict[str, tuple[str, str]],
    candidates: dict[str, dict[str, Any]],
    catalog: dict[str, dict[str, Any]],
    case_ids: set[str],
) -> dict[str, Any]:
    """Собирает строку worksheet по кластеру"""

    approved = [row for row in rows if row["id"] not in marks]
    excluded = [row for row in rows if row["id"] in marks]
    rules: dict[str, int] = {}
    for row in excluded:
        rules[marks[row["id"]][0]] = rules.get(marks[row["id"]][0], 0) + 1
    tools = {tool for row in rows for tool in row.get("tools") or []}
    replay_cases = {
        case for row in rows for case in row.get("replay_cases") or [] if case in case_ids
    }
    return {
        "cluster": cluster,
        "candidates": len(rows),
        "approved": len(approved),
        "excluded": len(excluded),
        "rules": " ".join(f"{name}:{count}" for name, count in sorted(rules.items())),
        "tools": len(tools),
        "replay_cases": len(replay_cases),
        "unit_tests_missing": sum(1 for row in rows if not row.get("unit_tests")),
        "live_prerequisites": live_prerequisites(rows=rows, catalog=catalog),
        "decision": "",
        "sign": "",
        "handauth": sum(1 for row in rows if row["id"] not in candidates),
    }


def render_worksheet(*, summaries: list[dict[str, Any]], ref: str, total: int) -> str:
    """Рендерит worksheet: одна подписываемая строка на кластер"""

    lines = [
        "# Классификация бизнес-сценариев Testy",
        "",
        f"Upstream ref: `{ref}`. Строк каталога: {total}.",
        "",
        "`decision`: `approve` — перевести пользовательскую поверхность кластера в approved;",
        "`reclassify→Rk` — исключить строки кластера правилом Rk; `split` — оставить кластер без решения.",
        "`sign` обязателен: без подписи решение не применяется.",
        "",
        "| " + " | ".join(WORKSHEET_COLUMNS) + " |",
        "| " + " | ".join("---" for _ in WORKSHEET_COLUMNS) + " |",
    ]
    for summary in summaries:
        lines.append(
            "| "
            + " | ".join(
                str(summary[column]).replace("|", "\\|") for column in WORKSHEET_COLUMNS
            )
            + " |"
        )
    lines += [
        "",
        "Правила: " + "; ".join(f"{name} — {title}" for name, title in sorted(RULE_TITLES.items())) + ".",
        "",
    ]
    return "\n".join(lines)


def parse_decisions(path: Path) -> dict[str, dict[str, str]]:
    """Читает подписанный worksheet и возвращает решения по кластерам"""

    decisions: dict[str, dict[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text.startswith("|"):
            continue
        cells = [cell.strip().replace("\\|", "|") for cell in text.strip("|").split("|")]
        if len(cells) != len(WORKSHEET_COLUMNS):
            continue
        if cells[0] == WORKSHEET_COLUMNS[0] or set(cells[0]) <= {"-"}:
            continue
        record = dict(zip(WORKSHEET_COLUMNS, cells))
        if record["cluster"] not in CLUSTERS:
            raise ClassificationError("decisions_invalid", f"unknown cluster {record['cluster']!r}")
        decisions[record["cluster"]] = record
    if not decisions:
        raise ClassificationError("decisions_invalid", f"{path}: no cluster rows found")
    return decisions


def decision_of(record: dict[str, str], *, cluster: str) -> tuple[str, str | None]:
    """Разбирает решение владельца, отклоняя нечеловеческое авторство"""

    decision = str(record.get("decision") or "").strip()
    sign = str(record.get("sign") or "").strip()
    if not decision or not sign:
        return "", None
    if sign.startswith(SCRIPT_AUTHOR_PREFIX):
        raise ClassificationError("decisions_invalid", f"{cluster}: a script author is not a human signature")
    if decision == DECISION_APPROVE:
        return DECISION_APPROVE, None
    if decision == DECISION_SPLIT:
        return DECISION_SPLIT, None
    if decision.startswith(DECISION_RECLASSIFY):
        rule = decision[len(DECISION_RECLASSIFY) :].strip(" →->")
        rule = rule.upper()
        if rule not in RULE_TITLES:
            raise ClassificationError("decisions_invalid", f"{cluster}: unknown rule in {decision!r}")
        return DECISION_RECLASSIFY, rule
    raise ClassificationError("decisions_invalid", f"{cluster}: unknown decision {decision!r}")


def apply_decisions(
    *,
    rows: list[dict[str, Any]],
    assignments: dict[str, str],
    decisions: dict[str, dict[str, str]],
    marks: dict[str, tuple[str, str]],
    candidates: dict[str, dict[str, Any]],
    capability_rows: dict[str, str],
    catalog: dict[str, dict[str, Any]],
    approved_by: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Переводит строки каталога по подписанным решениям владельца"""

    if approved_by.startswith(SCRIPT_AUTHOR_PREFIX) or not approved_by.strip():
        raise ClassificationError("approval_invalid", "--approved-by must name a human owner")
    stamp = datetime.now(UTC).isoformat()
    actions: dict[str, int] = {}
    updated: list[dict[str, Any]] = []
    for row in rows:
        identifier = row["id"]
        cluster = assignments.get(identifier)
        record = decisions.get(cluster) if cluster else None
        choice, rule = decision_of(record, cluster=cluster or "?") if record else ("", None)
        row = dict(row)
        if row.get("approved_by"):
            updated.append(row)
            actions["already_decided"] = actions.get("already_decided", 0) + 1
            continue
        if choice == DECISION_APPROVE:
            mark = marks.get(identifier)
            if mark is not None:
                row["status"] = "excluded"
                row["reason"] = mark[1]
            else:
                row["status"] = "approved"
                declared = row.get("required_evidence") or []
                if not any(item in LIVE_EVIDENCE for item in declared):
                    evidence = required_evidence(row, catalog, candidates.get(identifier))
                    if evidence:
                        row["required_evidence"] = evidence
            row["approved_by"] = approved_by
            row["approved_at"] = stamp
            actions["approved" if row["status"] == "approved" else "excluded"] = (
                actions.get("approved" if row["status"] == "approved" else "excluded", 0) + 1
            )
        elif choice == DECISION_RECLASSIFY:
            candidate = candidates.get(identifier)
            mark = marks.get(identifier)
            if mark is None or mark[0] != rule:
                mark = rule_mark(
                    row=row,
                    candidate=candidate,
                    capability_rows=capability_rows,
                    rule=str(rule),
                )
            if mark is not None:
                row["status"] = "excluded"
                row["reason"] = mark[1]
                row["approved_by"] = approved_by
                row["approved_at"] = stamp
                actions["excluded"] = actions.get("excluded", 0) + 1
            else:
                row["status"] = "unreviewed"
                actions["kept"] = actions.get("kept", 0) + 1
        else:
            actions["untouched"] = actions.get("untouched", 0) + 1
        updated.append(row)
    return updated, dict(sorted(actions.items()))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="classify_scenarios.py",
        description="Сводит каталог бизнес-сценариев в кластеры и готовит worksheet владельцу",
    )
    parser.add_argument("--scenarios", required=True, help="путь к business_scenarios.jsonl")
    parser.add_argument("--cases", required=True, help="путь к cases.jsonl")
    parser.add_argument("--snapshot", required=True, help="pinned upstream snapshot")
    parser.add_argument("--service", required=True, help="путь к testy-mcp/testy_mcp/_service.py")
    parser.add_argument("--emit-worksheet", required=True, help="путь worksheet вне репозитория")
    parser.add_argument("--decisions", default=None, help="подписанный worksheet с решениями")
    parser.add_argument("--approved-by", default=None, help="имя владельца решения")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    scenarios_path = Path(arguments.scenarios).expanduser()
    repo_root = repo_root_of(scenarios_path)
    try:
        worksheet_path = rr.resolve_outside(Path(arguments.emit_worksheet), repo_root, "--emit-worksheet")
        decisions_path = (
            rr.resolve_outside(Path(arguments.decisions), repo_root, "--decisions")
            if arguments.decisions
            else None
        )
        if decisions_path is not None and not arguments.approved_by:
            raise ClassificationError("approval_invalid", "--decisions requires --approved-by")
        rows = read_rows(scenarios_path)
        case_ids = read_case_ids(Path(arguments.cases).expanduser())
        service_path = Path(arguments.service)
        if not service_path.is_absolute():
            service_path = repo_root / service_path
        snapshot = json.loads(Path(arguments.snapshot).expanduser().read_text(encoding="utf-8"))
        ui.parse_capabilities(service_path.read_text(encoding="utf-8"), str(service_path))
        catalog = load_catalog(repo_root)
        candidates = {
            item["id"]: item for item in ui.build_candidates(snapshot, repo_root=repo_root)["candidates"]
        }
        capability_rows = capability_row_index(rows)
        marks = rule_marks(rows=rows, candidates=candidates, capability_rows=capability_rows)

        grouped: dict[str, list[dict[str, Any]]] = {cluster: [] for cluster in CLUSTERS}
        assignments: dict[str, str] = {}
        unknown: list[str] = []
        for row in rows:
            cluster = resolve_cluster(row.get("domain"), row.get("sources"))
            if cluster is None or cluster not in grouped:
                unknown.append(f"{row.get('id')} ({row.get('domain')})")
                continue
            grouped[cluster].append(row)
            assignments[row["id"]] = cluster
        if unknown:
            raise ClassificationError(
                "unknown_domain",
                "unknown scenario domains: " + ", ".join(sorted(unknown)),
            )

        summaries = [
            cluster_summary(
                cluster=cluster,
                rows=grouped[cluster],
                marks=marks,
                candidates=candidates,
                catalog=catalog,
                case_ids=case_ids,
            )
            for cluster in CLUSTERS
        ]
        total = sum(summary["candidates"] for summary in summaries)
        if total != len(rows):
            raise ClassificationError(
                "classification_incomplete",
                f"{total} rows were clustered out of {len(rows)}",
            )
        source = snapshot.get("source") if isinstance(snapshot.get("source"), dict) else {}
        worksheet_path.parent.mkdir(parents=True, exist_ok=True)
        worksheet_path.write_text(
            render_worksheet(summaries=summaries, ref=str(source.get("commit_short") or ""), total=total),
            encoding="utf-8",
        )

        actions: dict[str, int] = {}
        if decisions_path is not None:
            decisions = parse_decisions(decisions_path)
            updated, actions = apply_decisions(
                rows=rows,
                assignments=assignments,
                decisions=decisions,
                marks=marks,
                candidates=candidates,
                capability_rows=capability_rows,
                catalog=catalog,
                approved_by=str(arguments.approved_by),
            )
            if updated != rows:
                write_rows(scenarios_path, updated)
    except ClassificationError as error:
        print(json.dumps({"status": "blocked", "code": error.code, "message": error.message}, ensure_ascii=False))
        return 1
    except rr.ReplayError as error:
        print(json.dumps({"status": "blocked", "code": error.code, "message": error.message}, ensure_ascii=False))
        return 1

    payload = {
        "status": "ready",
        "worksheet": str(worksheet_path),
        "scenarios": str(scenarios_path),
        "rows": total,
        "clusters": len(summaries),
        "excluded_proposals": sum(summary["excluded"] for summary in summaries),
        "decisions": str(decisions_path) if decisions_path is not None else None,
        "actions": actions,
        "summary": summaries,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
