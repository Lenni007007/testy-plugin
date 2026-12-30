"""Предоставляет безопасные предметные операции Testy для MCP и совместимых клиентов"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version as package_version
from pathlib import Path
from typing import Any

from testy_mcp import _progress as progress
from testy_mcp import _transport as transport
from testy_mcp._endpoints import TestyApiEndpoints as EPs
from testy_mcp._overview import OVERVIEW
from testy_mcp._transport import TestyClient, TestyError


# Набор маршрутов живого инстанса, подтверждающих соответствие pinned upstream-снимку.
ROUTE_FINGERPRINT_PATH = Path(__file__).with_name("upstream_route_fingerprint.json")
ROUTE_PRESENT_CODES = {"validation_error", "permission_denied", "method_not_allowed", "conflict", "rate_limited"}
VERSION_KEY_HINTS = ("version", "build", "release", "commit", "revision")
ROUTE_PROBE_OPERATION = "instance_info"


CASE_MUTABLE_FIELDS = {
    "name",
    "suite",
    "setup",
    "scenario",
    "expected",
    "teardown",
    "estimate",
    "description",
    "is_steps",
    "is_archive",
    "attributes",
    "attachments",
    "labels",
    "steps",
    "auto_name",
}

STEP_MUTABLE_FIELDS = {"name", "scenario", "expected", "sort_order", "attachments"}

CASE_LIST_FIELDS = ("id", "name", "suite", "labels", "is_archive")

CASE_STATS_GROUPS = ("label", "suite", "is_archive")
CASE_STATS_FIELDS = {"label": ("labels",), "suite": ("suite",), "is_archive": ("is_archive",)}

RESULT_MUTABLE_FIELDS = {"comment", "steps_results", "status"}
SUITE_MUTABLE_FIELDS = {"name", "description", "parent", "attributes"}
LABEL_MUTABLE_FIELDS = {"name", "color"}
STATUS_MUTABLE_FIELDS = {"name", "color"}
PARAMETER_MUTABLE_FIELDS = {"data", "group_name"}
TEST_MUTABLE_FIELDS = {"assignee"}

COMMENT_MODELS = {"testcase", "test", "testresult", "testplan"}

# Поля выбора тестов, которые принимает TestRunTestsSelectSerializer.
TEST_RUN_SELECTION_FIELDS = (
    "included_tests",
    "included_plans",
    "excluded_tests",
    "excluded_plans",
    "select_all",
    "filter_conditions",
)
MAX_PAGINATION_PAGES = 1_000

AUTOTEST_METADATA_OPERATION = "autotest_metadata_sync"
LIFECYCLE_ROLE_ALIASES: dict[str, tuple[str, ...]] = {
    "automation": ("auto", "status:auto"),
    "manual_unreviewed": ("new", "status:new"),
    "reviewed": ("rev", "status:rev"),
}
RECONCILABLE_ERROR_CODES = {"upstream_error", "rate_limited"}


def _first_message(settings: transport.TestyConfig, missing: list[str], *, debug_dev: bool) -> str:
    """Отделяет состояние настроек от инструкции по подключению"""

    if missing:
        names = ", ".join(missing).replace(" or ", " или ")
        return (
            f"Тейсти ещё не подключён. Не хватает: {names}. "
            "Скажите «добавь аккаунт Testy», чтобы открыть локальную форму, или «открой админку Testy», "
            "чтобы настроить стенды и аккаунты. Инструкцию для ручной настройки файла дам по запросу."
        )

    if debug_dev and not settings.dev_url:
        return "Отладка MCP заблокирована: не задан TESTY_DEV_URL. Запросов к рабочему серверу не будет."
    pinned = " TESTY_DEV_URL: это DEV только для отладки MCP, не источник рабочих кейсов." if settings.dev_url else ""
    if settings.dev_url and not debug_dev:
        pinned += " Запросы заблокированы. Проверьте TESTY_URL, уберите TESTY_DEV_URL и перезапустите MCP."
    message = (
        f"Тейсти настроен: {settings.base_url}, проект {settings.project_id}.{pinned} "
        "Доступ к проекту ещё не проверен."
    )
    if pinned:
        return message
    return message + " Попробуйте: «Покажи один тест-кейс из моего проекта в Тейсти»."


def _reference_ids(items: Iterable[Any] | None) -> list[Any]:
    """Возвращает идентификаторы ссылочных сущностей без пустых значений"""

    return [
        item["id"] if isinstance(item, dict) else item
        for item in items or []
        if (item.get("id") is not None if isinstance(item, dict) else item is not None)
    ]


def case_payload(case: dict[str, Any]) -> dict[str, Any]:
    """Собирает полный запрос с сохранением идентификаторов шагов и вложений"""

    return {
        "name": case["name"],
        "project": case["project"],
        "suite": case["suite"]["id"] if isinstance(case.get("suite"), dict) else case.get("suite"),
        "setup": case.get("setup", ""),
        "scenario": case.get("scenario", ""),
        "expected": case.get("expected", ""),
        "teardown": case.get("teardown", ""),
        "estimate": case.get("estimate"),
        "description": case.get("description", ""),
        "is_steps": case.get("is_steps", False),
        "is_archive": case.get("is_archive", False),
        "attributes": case.get("attributes") or {},
        "attachments": _reference_ids(case.get("attachments")),
        "labels": [
            {"id": item["id"], "name": item.get("name"), "color": item.get("color")}
            for item in case.get("labels") or []
            if isinstance(item, dict) and item.get("id") is not None
        ],
        "steps": [
            {
                **({"id": step.get("id")} if step.get("id") is not None else {}),
                "name": step.get("name"),
                "scenario": step.get("scenario", ""),
                "expected": step.get("expected", ""),
                "sort_order": step.get("sort_order"),
                "attachments": _reference_ids(step.get("attachments")),
            }
            for step in case.get("steps") or []
        ],
    }


def _version(value: dict[str, Any]) -> Any:
    """Извлекает доступный признак версии сущности"""

    return value.get("version", value.get("current_version", value.get("updated_at", value.get("modified"))))


def _field_value(value: dict[str, Any], field: str) -> Any:
    """Возвращает значение поля с учётом виртуальных контрактов сервиса"""

    if field == "auto_name":
        return value.get("auto_name") or (value.get("attributes") or {}).get("auto_name")
    return value.get(field)

def _normalize_case_search(value: Any) -> str:
    """Нормализует имя кейса и запрос для Unicode-регистронезависимого поиска"""

    return str(value or "").casefold().replace("ё", "е")


def _normalize_label_name(value: object) -> str:
    """Нормализует имя метки только для controlled role matching"""

    return str(value).strip().casefold()


def _match_lifecycle_role(labels: Sequence[Mapping[str, Any]], role: str) -> tuple[int, str]:
    """Разрешает semantic lifecycle role ровно к одной метке словаря проекта"""

    aliases = LIFECYCLE_ROLE_ALIASES.get(role)
    if aliases is None:
        raise TestyError("validation_error", f"Unknown lifecycle role: {role}", operation="label_resolution")
    candidates = {_normalize_label_name(alias) for alias in aliases}
    available: list[dict[str, Any]] = []
    matched: list[dict[str, Any]] = []
    for item in labels:
        if not isinstance(item, Mapping) or item.get("id") is None or item.get("name") is None:
            continue
        entry = {"id": item["id"], "name": item["name"]}
        available.append(entry)
        if _normalize_label_name(item["name"]) in candidates:
            matched.append(entry)
    data = {
        "role": role,
        "candidate_spellings": list(aliases),
        "available_labels": available,
        "matched_labels": matched,
    }
    if len(matched) == 1:
        try:
            return int(matched[0]["id"]), str(matched[0]["name"])
        except (TypeError, ValueError) as exc:
            raise TestyError(
                "upstream_error",
                f"Testy returned a non-numeric label id for lifecycle role {role!r}",
                operation="label_resolution",
                data=data,
            ) from exc
    code = "not_found" if not matched else "ambiguous"
    matched_names = ", ".join(str(item["name"]) for item in matched) or "none"
    available_names = ", ".join(str(item["name"]) for item in available) or "none"
    qualifier = "was not found" if not matched else "is ambiguous"
    message = (
        f"Lifecycle role {role!r} {qualifier}; candidate spellings: {', '.join(aliases)}; "
        f"matched project labels: {matched_names}; available project labels: {available_names}"
    )
    raise TestyError(code, message, operation="label_resolution", data=data)



def _hierarchy_test_ids(nodes: list[dict[str, Any]]) -> list[int]:
    """Возвращает идентификаторы записей плана в порядке его иерархии"""

    test_ids: list[int] = []
    for node in nodes:
        test_ids.extend(int(test["id"]) for test in node.get("tests", []) if test.get("id") is not None)
        test_ids.extend(_hierarchy_test_ids(node.get("children", [])))
    return test_ids


def _error_message(error: TestyError) -> str:
    """Возвращает исходное сообщение ошибки без служебного префикса"""

    return str(error.args[0]) if error.args else str(error)


def _case_projection(fields: list[str] | None) -> tuple[str, ...] | None:
    """Проверяет список запрошенных полей кейса и возвращает проекцию в порядке запроса"""

    if fields is None:
        return None
    unknown = sorted({field for field in fields if field not in CASE_LIST_FIELDS})
    if unknown:
        raise TestyError(
            "validation_error",
            f"Unsupported case fields: {', '.join(unknown)}; allowed: {', '.join(CASE_LIST_FIELDS)}",
            operation="case_list",
        )
    return tuple(fields)


def _case_labels(value: dict[str, Any]) -> list[dict[str, Any]]:
    """Возвращает метки кейса, у которых есть идентификатор"""

    return [
        item for item in value.get("labels") or [] if isinstance(item, dict) and item.get("id") is not None
    ]


def _label_ids(value: dict[str, Any]) -> set[Any]:
    """Возвращает идентификаторы меток кейса"""

    return {item["id"] for item in _case_labels(value)}


def _label_names(value: dict[str, Any]) -> set[Any]:
    """Возвращает имена меток кейса без пустых значений"""

    return {item.get("name") for item in _case_labels(value) if item.get("name") is not None}


def _autotest_blocked(
    code: str,
    message: str,
    case_id: int,
    stage: str,
    partial_mutation: str,
    *,
    retryable: bool = False,
    status_code: int | None = None,
    observations: dict[str, Any] | None = None,
) -> TestyError:
    """Собирает безопасную ошибку синхронизации метаданных автотеста"""

    data: dict[str, Any] = {
        "status": "blocked",
        "case_id": case_id,
        "stage": stage,
        "partial_mutation": partial_mutation,
    }
    if observations:
        data.update(observations)
    return TestyError(
        code,
        message,
        operation=AUTOTEST_METADATA_OPERATION,
        resource=f"case:{case_id}",
        retryable=retryable,
        status_code=status_code,
        data=data,
    )


def _autotest_observations(value: Any) -> dict[str, Any]:
    """Возвращает наблюдаемые целевые поля кейса для безопасного отчёта"""

    if not isinstance(value, dict):
        return {}
    return {"auto_name": _field_value(value, "auto_name"), "labels": sorted(_label_names(value), key=str)}


def _autotest_unchanged(fresh: dict[str, Any], final: dict[str, Any]) -> bool:
    """Проверяет, что ни одно целевое поле не изменилось относительно свежего чтения"""

    return _field_value(fresh, "auto_name") == _field_value(final, "auto_name") and _label_ids(
        fresh
    ) == _label_ids(final)


def _autotest_target_holds(
    final: dict[str, Any],
    auto_name: str,
    fresh_labels: list[dict[str, Any]],
    lifecycle_roles: Mapping[str, tuple[int, str]],
    replacement_applies: bool,
) -> bool:
    """Проверяет полное целевое состояние кейса после синхронизации"""

    if _version(final) is None or not TestyService._same_field("auto_name", auto_name, final):
        return False
    automation_id = lifecycle_roles["automation"][0]
    manual_id = lifecycle_roles["manual_unreviewed"][0]
    reviewed_id = lifecycle_roles["reviewed"][0]
    final_ids = _label_ids(final)
    if automation_id not in final_ids:
        return False
    for item in fresh_labels:
        if item["id"] in final_ids:
            continue
        if replacement_applies and item.get("id") == manual_id:
            continue
        return False
    if replacement_applies and (manual_id in final_ids or reviewed_id not in final_ids):
        return False
    return True


def _autotest_verified(
    fresh: dict[str, Any],
    final: dict[str, Any],
    case_id: int,
    auto_name: str,
    lifecycle_roles: Mapping[str, tuple[int, str]],
    replacement_applies: bool,
) -> dict[str, Any]:
    """Собирает подтверждённый результат синхронизации метаданных автотеста"""

    changed: list[str] = []
    if _field_value(fresh, "auto_name") != _field_value(final, "auto_name"):
        changed.append("attributes.auto_name")
    if _label_ids(fresh) != _label_ids(final):
        changed.append("labels")
    automation_name = lifecycle_roles["automation"][1]
    manual_name = lifecycle_roles["manual_unreviewed"][1]
    reviewed_name = lifecycle_roles["reviewed"][1]
    proof = f"metadata sync proof: auto_name={auto_name}; label={automation_name} verified for Testy case {case_id}"
    if replacement_applies:
        proof = f"{proof}; {manual_name} replaced with {reviewed_name}"
    return {
        "status": "verified",
        "case_id": case_id,
        "auto_name": auto_name,
        "labels": sorted(_label_names(final), key=str),
        "status_new_replaced": replacement_applies,
        "changed_fields": changed,
        "version": _version(final),
        "proof": proof,
    }


class TestyService:
    """Предоставляет стабильные операции Testy и явно отклоняет неподдерживаемые действия"""

    def __init__(self, client: TestyClient | None = None) -> None:
        """Создаёт сервис поверх переданного или собственного HTTP-клиента"""

        self.client = client or TestyClient()
        self._account_pages = None
        self._admin = None

    def close(self) -> None:
        """Освобождает сетевые ресурсы сервиса"""

        if self._admin is not None:
            self._admin.close()
            self._admin = None
        if self._account_pages is not None:
            self._account_pages.close()
            self._account_pages = None
        self.client.close()

    def _project(self, project_id: int | str | None) -> int | str:
        """Разрешает явный или настроенный идентификатор проекта"""

        resolved = project_id or self.client.config.project_id
        if not resolved:
            raise TestyError(
                "configuration_error",
                f"Testy is not configured: TESTY_PROJECT_ID is missing. {transport.configuration_hint()}",
                data={"help": transport.setup_help()},
            )
        return resolved


    def _resolve_lifecycle_roles(self, project_id: int | str) -> dict[str, tuple[int, str]]:
        """Читает полный словарь меток проекта и разрешает все lifecycle roles"""

        resolved_project_id = self._project(project_id)
        labels = self._all_results(
            lambda page: self.label_list(project_id=resolved_project_id, page=page, page_size=200)
        )
        return {role: _match_lifecycle_role(labels, role) for role in LIFECYCLE_ROLE_ALIASES}


    @staticmethod
    def _changed(before: dict[str, Any], after: dict[str, Any], fields: Iterable[str]) -> list[str]:
        """Возвращает поля с фактически изменившимися значениями"""

        return sorted(field for field in fields if _field_value(before, field) != _field_value(after, field))

    @staticmethod
    def _compact_value(field: str, value: Any) -> Any:
        """Возвращает компактное представление значения в diff обновления"""

        if field in {"suite", "project"} and isinstance(value, dict):
            return value.get("id")
        if field in {"labels", "attachments"}:
            return _reference_ids(value)
        return value

    @classmethod
    def _step_diff(cls, before: Any, after: Any) -> dict[str, Any]:
        """Собирает изменения шагов без повторения полных объектов кейса"""

        before_steps = [step for step in before or [] if isinstance(step, dict)]
        after_steps = [step for step in after or [] if isinstance(step, dict)]
        step_fields = ("name", "scenario", "expected", "sort_order", "attachments")
        before_by_id = {step.get("id"): step for step in before_steps if step.get("id") is not None}
        after_by_id = {step.get("id"): step for step in after_steps if step.get("id") is not None}
        items: dict[str, Any] = {}
        for step_id in dict.fromkeys([*before_by_id, *after_by_id]):
            previous = before_by_id.get(step_id, {})
            current = after_by_id.get(step_id, {})
            changed_fields = [field for field in step_fields if previous.get(field) != current.get(field)]
            if not changed_fields:
                continue
            item: dict[str, Any] = {"changed_fields": changed_fields}
            if previous and not current:
                item["removed"] = True
            for field in changed_fields:
                item[field] = {
                    "before": cls._compact_value(field, previous.get(field)),
                    "after": cls._compact_value(field, current.get(field)),
                }
            if "attachments" not in changed_fields:
                item["attachments_preserved"] = True
            items[str(step_id)] = item
        addition_index = 0
        for step in after_steps:
            if step.get("id") is not None:
                continue
            addition_index += 1
            item = {"changed_fields": list(step_fields)}
            for field in step_fields:
                if field == "attachments":
                    value = _reference_ids(step.get(field))
                elif field in {"scenario", "expected"}:
                    value = step.get(field, "")
                else:
                    value = step.get(field)
                item[field] = {"before": None, "after": value}
            items[f"new-{addition_index}"] = item
        order_before = [step.get("id") for step in before_steps]
        order_after = [step.get("id") for step in after_steps]
        result: dict[str, Any] = {"items": items}
        if order_before != order_after:
            result["order"] = {"before": order_before, "after": order_after}
        return result

    @classmethod
    def _case_diff(cls, before: dict[str, Any], after: dict[str, Any], fields: Iterable[str]) -> dict[str, Any]:
        """Собирает компактный diff только по изменённым полям"""

        diff: dict[str, Any] = {}
        for field in sorted(fields):
            previous = _field_value(before, field)
            current = _field_value(after, field)
            if cls._same_field(field, previous, current):
                continue
            if field == "steps":
                diff[field] = cls._step_diff(previous, current)
            else:
                diff[field] = {
                    "before": cls._compact_value(field, previous),
                    "after": cls._compact_value(field, current),
                }
        return diff

    @staticmethod
    def _compact_update_result(result: dict[str, Any]) -> dict[str, Any]:
        """Оставляет в пакетном результате только проверяемые изменения"""

        return {
            "id": result["id"],
            "version": result.get("version"),
            "changed_fields": result["changed_fields"],
            "diff": result["diff"],
            "verification_status": result["verification_status"],
        }

    @staticmethod
    def _same_field(field: str, expected: Any, actual: Any) -> bool:
        """Сравнивает поле с учётом представления связанных сущностей"""

        if field == "auto_name" and isinstance(actual, dict):
            return expected == _field_value(actual, field)
        if field in {"suite", "parent", "project", "test", "plan", "status"}:
            expected_id = expected.get("id") if isinstance(expected, dict) else expected
            actual_id = actual.get("id") if isinstance(actual, dict) else actual
            return str(expected_id) == str(actual_id)
        if field in {"labels", "attachments", "parameters", "test_cases"}:
            expected_ids = {item.get("id") if isinstance(item, dict) else item for item in expected or []}
            actual_ids = {item.get("id") if isinstance(item, dict) else item for item in actual or []}
            return expected_ids == actual_ids

        if field == "data":

            def decode(value: Any) -> Any:
                if isinstance(value, str):
                    try:
                        return json.loads(value)
                    except json.JSONDecodeError:
                        return value
                return value

            return decode(expected) == decode(actual)
        if field in {"started_at", "due_date", "finished_at"} and isinstance(expected, str) and isinstance(actual, str):
            try:
                expected_datetime = datetime.fromisoformat(expected.replace("Z", "+00:00"))
                actual_datetime = datetime.fromisoformat(actual.replace("Z", "+00:00"))
                if expected_datetime.tzinfo is None:
                    expected_datetime = expected_datetime.replace(tzinfo=UTC)
                if actual_datetime.tzinfo is None:
                    actual_datetime = actual_datetime.replace(tzinfo=UTC)
                return expected_datetime == actual_datetime
            except ValueError:
                pass
        if field == "steps":
            expected_steps = expected or []
            actual_steps = actual or []
            if len(expected_steps) != len(actual_steps):
                return False
            expected_ids = [step.get("id") for step in expected_steps]
            actual_assigned_ids = [step.get("id") for step in actual_steps if step.get("id") is not None]
            try:
                if len(actual_assigned_ids) != len(set(actual_assigned_ids)):
                    return False
            except TypeError:
                return False
            if all(step_id is not None for step_id in expected_ids):
                actual_by_id = {step.get("id"): step for step in actual_steps}
                if len(actual_by_id) != len(actual_steps) or any(
                    step_id not in actual_by_id for step_id in expected_ids
                ):
                    return False
                return all(
                    all(
                        (key == "id" and value is None)
                        or TestyService._same_field(key, value, actual_by_id[step_id].get(key))
                        for key, value in expected_step.items()
                    )
                    for expected_step, step_id in zip(expected_steps, expected_ids, strict=True)
                )
            if any(step_id is not None for step_id in expected_ids):
                update_ids = {step_id for step_id in expected_ids if step_id is not None}
                actual_by_id = {step.get("id"): step for step in actual_steps}
                if any(step_id not in actual_by_id for step_id in update_ids):
                    return False
                for expected_step, step_id in zip(expected_steps, expected_ids, strict=True):
                    if step_id is not None and not all(
                        TestyService._same_field(key, value, actual_by_id[step_id].get(key))
                        for key, value in expected_step.items()
                    ):
                        return False
                candidates = [step for step in actual_steps if step.get("id") not in update_ids]
                for expected_step, step_id in zip(expected_steps, expected_ids, strict=True):
                    if step_id is not None:
                        continue
                    match = next(
                        (
                            candidate
                            for candidate in candidates
                            if all(
                                (key == "id" and value is None)
                                or TestyService._same_field(key, value, candidate.get(key))
                                for key, value in expected_step.items()
                            )
                        ),
                        None,
                    )
                    if match is None:
                        return False
                    candidates.remove(match)
                return not candidates
            return all(
                all(
                    (key == "id" and value is None) or TestyService._same_field(key, value, actual_step.get(key))
                    for key, value in expected_step.items()
                )
                for expected_step, actual_step in zip(expected_steps, actual_steps, strict=True)
            )
        return expected == actual

    @staticmethod
    def _same_result_field(field: str, expected: Any, actual: Any) -> bool:
        """Сравнивает поле результата и пары шаговых статусов"""

        if field == "steps_results":
            expected_pairs = {(int(item["step"]), int(item["status"])) for item in expected or []}
            actual_pairs = {
                (int(item["step"]), int(item["status"]) if item.get("status") is not None else None)
                for item in actual or []
            }
            return expected_pairs == actual_pairs
        return TestyService._same_field(field, expected, actual)

    @classmethod
    def _matches_fields(
        cls, expected: dict[str, Any], actual: dict[str, Any], fields: Iterable[str] | None = None
    ) -> bool:
        """Проверяет запрошенные поля в каноническом ответе Testy"""

        selected = fields if fields is not None else expected.keys()
        return all(
            cls._same_field(
                field,
                _field_value(expected, field),
                actual if field == "auto_name" else actual.get(field),
            )
            for field in selected
        )

    @staticmethod
    def _assert_version(
        current: dict[str, Any],
        expected_version: Any,
        resource: str,
        *,
        required: bool = False,
        operation: str = "update",
    ) -> None:
        """Останавливает запись при несовпадении ожидаемой версии"""

        if expected_version is None:
            if required:
                raise TestyError(
                    "validation_error",
                    "expected_version is required for case_update",
                    operation=operation,
                    resource=resource,
                )
            return
        current_version = _version(current)
        if current_version is None:
            raise TestyError(
                "upstream_error",
                "Testy returned a case without a version",
                operation=operation,
                resource=resource,
            )
        if str(current_version) != str(expected_version):
            raise TestyError(
                "conflict",
                f"Case version mismatch: expected {expected_version}, current {current_version}",
                operation=operation,
                resource=resource,
                data={"expected_version": expected_version, "current_version": current_version},
            )

    @staticmethod
    def _all_results(load_page: Callable[[int], dict[str, Any]]) -> list[dict[str, Any]]:
        """Объединяет все страницы списка без потери элементов"""

        results: list[dict[str, Any]] = []
        seen_next_pages: set[str] = set()
        page = 1
        for _ in range(MAX_PAGINATION_PAGES):
            payload = load_page(page)
            results.extend(payload["results"])
            progress.report_page(page)
            next_page = payload["next_page"]
            if not next_page:
                return results
            marker = str(next_page)
            if marker in seen_next_pages:
                raise TestyError("upstream_error", "Testy pagination did not advance", operation="pagination")
            seen_next_pages.add(marker)
            page += 1
        raise TestyError("upstream_error", "Testy pagination exceeded the safety limit", operation="pagination")

    def _subtree_plan_ids(self, plan_id: int, *, hierarchy: dict[str, Any] | None = None) -> list[int]:
        """Возвращает идентификаторы всех планов поддерева, включая сам план"""

        if hierarchy is None:
            hierarchy = self.plan_tree(plan_id)
        data = hierarchy.get("data", []) if isinstance(hierarchy, dict) else hierarchy or []
        plan_ids: list[int] = [plan_id]

        def collect(nodes: list[dict[str, Any]]) -> None:
            for node in nodes or []:
                if not isinstance(node, dict) or node.get("id") is None:
                    continue
                plan_ids.append(int(node["id"]))
                collect(node.get("children") or [])

        collect(data)
        return list(dict.fromkeys(plan_ids))

    @staticmethod
    def _collect_results(load_page: Callable[[int], dict[str, Any]], *, limit: int | None) -> list[dict[str, Any]]:
        """Собирает страницы списка до границы записей, не выдавая усечение за полноту"""

        if limit is None:
            return TestyService._all_results(load_page)
        records: list[dict[str, Any]] = []
        seen_next_pages: set[str] = set()
        page = 1
        for _ in range(MAX_PAGINATION_PAGES):
            payload = load_page(page)
            records.extend(payload["results"])
            if len(records) >= limit:
                return records
            next_page = payload["next_page"]
            if not next_page:
                return records
            marker = str(next_page)
            if marker in seen_next_pages:
                raise TestyError("upstream_error", "Testy pagination did not advance", operation="pagination")
            seen_next_pages.add(marker)
            page += 1
        raise TestyError("upstream_error", "Testy pagination exceeded the safety limit", operation="pagination")

    def _plan_test_records(
        self,
        plan_id: int,
        project_id: int,
        *,
        limit: int | None = None,
        hierarchy: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Возвращает записи кейсов всего поддерева без служебных записей дочерних планов"""

        plan_ids = self._subtree_plan_ids(plan_id, hierarchy=hierarchy)
        records: list[dict[str, Any]] = []
        for pid in plan_ids:
            records.extend(
                self._collect_results(
                    lambda page, pid=pid: self.client.paginate(
                        EPs.testplans_union,
                        params={"project": project_id, "parent": pid},
                        page=page,
                        page_size=200,
                        operation="plan_tests_list",
                    ),
                    limit=limit,
                )
            )
            if limit is not None and len(records) >= limit:
                break
        unique: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        for record in records:
            if record.get("case") is None:
                continue
            record_id = int(record["id"])
            if record_id in seen_ids:
                continue
            seen_ids.add(record_id)
            unique.append(record)
        return unique

    def _plan_direct_records(self, plan_id: int, project_id: int) -> list[dict[str, Any]]:
        """Возвращает записи кейсов только самого плана без поддерева"""

        records = self._all_results(
            lambda page: self.client.paginate(
                EPs.testplans_union,
                params={"project": project_id, "parent": plan_id},
                page=page,
                page_size=200,
                operation="plan_tests_list",
            )
        )
        return [record for record in records if record.get("case") is not None]

    def _plan_direct_case_ids(self, plan_id: int, project_id: int) -> set[int]:
        """Возвращает идентификаторы кейсов прямой членской записи плана"""

        return {int(record["case"]) for record in self._plan_direct_records(plan_id, project_id)}

    def admin(self, *, profile: str, access: str, tool_count: int, version: str, port: int = 0) -> dict[str, Any]:
        from ._admin import Admin

        if self._admin is None:
            self._admin = Admin({'profile': profile, 'access': access, 'tool_count': tool_count,
                                 'version': version, 'debug_dev': self.client.debug_dev}, port)
        return self._admin.invite()

    def account_add(self, fields: dict[str, str], *, make_active: bool = False) -> dict[str, Any]:
        """Prepare local setup without receiving credentials through MCP."""
        from testy_mcp import _accounts
        from testy_mcp._account_page import AccountPages, TTL

        result = _accounts.terminal_setup(fields, make_active=make_active)
        if self._account_pages is None:
            try:
                self._account_pages = AccountPages()
            except OSError:
                return result
        defaults = _accounts.connection_defaults(self.client.config)
        current = self.client.config.account or defaults.get("url")
        prefill = defaults | result["fields"]
        if "stand" in prefill:
            prefill.update(_accounts.list_stands()[prefill["stand"]])
        link = self._account_pages.invite(prefill, make_active, current)
        port = self._account_pages.server_port
        return {
            "status": "needs_secret", "alias": result["alias"], "expires_in": TTL,
            "browser_url": link, "terminal_command": result["terminal_command"],
            "how": "Откройте ссылку на машине MCP в течение 10 минут, заполните форму и нажмите «Сохранить и проверить». "
                   f"Для удалённого MCP используйте ssh -L {port}:127.0.0.1:{port} <хост>. "
                   "Пароль или токен в чат не отправляйте.",
        }

    def overview(self) -> dict[str, Any]:
        """Возвращает заранее написанный обзор интеграции для человека

        Ответ стабилен между прогонами и не требует сети: модель не синтезирует
        группы возможностей заново из 137 описаний инструментов.
        """

        return dict(OVERVIEW)

    def capabilities(self) -> dict[str, Any]:
        """Возвращает подтверждённые и явно неподдерживаемые возможности сервиса"""

        return {
            "config": ["get"],
            "overview": ["get"],
            "accounts": ["add", "list", "use"],
            "admin": ["open"],
            "case": [
                "list",
                "stats",
                "search",
                "get",
                "history",
                "create",
                "update",
                "update_batch",
                "delete",
                "archive",
                "restore",
                "copy",
                "bulk_copy",
                "add_to_plans",
                "version_restore",
                "tests",
                "labels_add",
                "labels_remove",
                "autotest_metadata_sync",
                "snapshot",
                "review_finish",
            ],
            "plan": [
                "list",
                "get",
                "tree",
                "tests_list",
                "statuses",
                "progress",
                "statistics",
                "statistics_project",
                "breadcrumbs",
                "ancestors",
                "subtree",
                "activity",
                "histogram",
                "assignee_progress",
                "create",
                "delete",
                "copy",
                "cases_add",
                "cases_remove",
                "cases_replace",
            ],
            "plan_test": ["get", "resolve_case", "update", "results_union", "status_set", "bulk_update"],
            "attribute": ["list", "content_types", "create", "update", "delete"],
            "notification": ["list", "settings", "mark_as", "enable", "disable"],
            "me": ["get", "update", "config_get", "config_update"],
            "result": ["list", "get", "create", "update", "delete", "attributes_clear"],
            "status": ["list", "get", "create", "update", "delete"],
            "suite": [
                "get",
                "list",
                "create",
                "update",
                "delete",
                "copy",
                "breadcrumbs",
                "ancestors",
                "subtree",
                "plans",
                "union",
            ],
            "label": ["list", "get", "create", "update", "delete"],
            "comment": ["list", "get", "create", "update", "delete"],
            "parameter": ["list", "create", "update", "delete", "get"],
            "attachment": ["upload", "get", "list", "delete"],
            "project": ["list", "get", "members", "progress", "create", "update", "delete", "access"],
            "user": ["list", "get"],
            "coverage": ["automation"],
            "role": ["list", "get", "permissions", "create", "update", "delete", "assign", "unassign"],
            "group": ["list", "get", "create", "update", "delete"],
            "instance": ["info"],
            "test_run": ["list", "get", "create", "rename", "add_tests", "remove_tests", "delete"],
            "unsupported": ["user_manage"],
            "constraints": {
                "case_update": {
                    "expected_version": "required",
                    "dry_run": "read_only_preview",
                    "step_patches": "addressed_existing_steps",
                    "step_attachments": ["preserve", "clear", "replace"],
                    "steps": "preserve_existing_id_set_allow_append_or_addressed_removal",
                    "step_removal": "addressed_remove_flag_requires_confirmation",
                    "batch": "sequential_no_rollback",
                }
            },
        }

    def config(self) -> dict[str, Any]:
        """Возвращает разрешённую нечувствительную конфигурацию подключения к Testy"""

        self.client.refresh_settings()
        settings = self.client.config
        missing = [
            name
            for name, present in (
                ("TESTY_URL", bool(settings.base_url)),
                ("TESTY_PROJECT_ID", bool(settings.project_id)),
                ("TESTY_USERNAME/TESTY_PASSWORD or TESTY_API_TOKEN", settings.auth_mode != "none"),
            )
            if not present
        ]
        registry = __import__("testy_mcp._accounts", fromlist=["load_registry"]).load_registry()
        _, setting_sources = transport.setting_layers(registry.get("settings", {}))
        return {
            "settings_file": str(transport.LOADED_ENV_FILE) if transport.LOADED_ENV_FILE else None,
            "browser_opener": bool(transport.auxiliary_settings(registry.get("settings", {})).get("TESTY_BROWSER_OPENER")),
            "browser_opener_source": setting_sources.get("browser_opener"),
            "accounts_file": __import__("testy_mcp._accounts", fromlist=["list_accounts"]).list_accounts(session=settings)["accounts_file"],
            "account": settings.account,
            "accounts": [item["alias"] for item in __import__("testy_mcp._accounts", fromlist=["list_accounts"]).list_accounts(session=settings)["accounts"]],
            "settings_template": str(transport.HOME_CONFIG_PATH),
            "setup_command": transport.setup_command(),
            # The onboarding skill names the settings file and tells the user to open it,
            # so the tool must publish the ready command instead of making it up.
            "edit_command": f"${{EDITOR:-vi}} {transport.HOME_CONFIG_PATH}",
            "base_url": settings.base_url,
            "pinned_to_dev_url": bool(settings.dev_url),
            "debug_dev": self.client.debug_dev,
            "project_id": settings.project_id,
            "auth": settings.auth_mode,
            "access": settings.access,
            "configured": settings.configured,
            "missing": missing,
            "first_message": _first_message(settings, missing, debug_dev=self.client.debug_dev),
            **({"help": transport.setup_help()} if missing else {}),
        }

    def _route_fingerprint(self) -> dict[str, Any]:
        """Читает pinned набор маршрутов, подтверждающий соответствие живого инстанса"""

        payload = json.loads(ROUTE_FINGERPRINT_PATH.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("paths"), list):
            raise TestyError("upstream_error", "The shipped route fingerprint is unusable", operation=ROUTE_PROBE_OPERATION)
        return payload

    def _route_present(self, path: str) -> bool | None:
        """Определяет наличие маршрута по ответу Testy, не читая тело ошибки"""

        try:
            self.client.request("GET", path, operation=ROUTE_PROBE_OPERATION)
        except TestyError as error:
            if error.code == "not_found":
                detail = error.data if isinstance(error.data, dict) else {}
                return detail.get("upstream_detail") is not None
            if error.code in ROUTE_PRESENT_CODES:
                return True
            return None
        return True

    def _version_field(self) -> str | None:
        """Ищет в системной статистике поле, похожее на версию сборки, не догадываясь о схеме"""

        try:
            payload = self.client.request("GET", EPs.system_statistics, operation=ROUTE_PROBE_OPERATION)
        except TestyError:
            return None
        if not isinstance(payload, dict):
            return None
        for key in sorted(payload):
            if any(hint in str(key).lower() for hint in VERSION_KEY_HINTS) and isinstance(payload[key], (str, int)):
                return f"{key}={payload[key]}"
        return None

    def instance_info(self) -> dict[str, Any]:
        """Сверяет живой инстанс с pinned upstream-снимком по набору маршрутов"""

        fingerprint = self._route_fingerprint()
        mismatches: list[dict[str, Any]] = []
        added = False
        for item in fingerprint["paths"]:
            path = str(item.get("path") or "")
            expected = item.get("expected_exists") is True
            observed = self._route_present(path)
            if observed is expected:
                continue
            mismatches.append(
                {
                    "path": path,
                    "expected_exists": expected,
                    "observed_exists": observed,
                }
            )
            if observed is True and not expected:
                added = True
        if not mismatches:
            match = "match"
        else:
            match = "drift:added" if added else "drift:removed"
        settings = self.client.config
        try:
            plugin = package_version("testy-mcp")
        except PackageNotFoundError:  # pragma: no cover - пакет без метаданных установки
            plugin = None
        return {
            "plugin_version": plugin,
            "base_url": settings.base_url,
            "project_id": settings.project_id,
            "version_field": self._version_field(),
            "route_fingerprint": {
                "ref": fingerprint.get("ref"),
                "sha256": fingerprint.get("sha256"),
                "match": match,
                "mismatches": mismatches,
            },
        }


    def plan_breadcrumbs(self, plan_id: int) -> dict[str, Any]:
        """Возвращает хлебные крошки тест-плана"""

        return self.client.request("GET", EPs.plan_breadcrumbs.format(plan_id=plan_id), operation="plan_breadcrumbs")

    def plan_ancestors(self, plan_id: int) -> list[Any]:
        """Возвращает предков тест-плана"""

        return self.client.request("GET", EPs.plan_ancestors.format(plan_id=plan_id), operation="plan_ancestors")

    def plan_subtree(self, plan_id: int) -> list[Any]:
        """Возвращает поддерево тест-плана от самого плана"""

        return self.client.request("GET", EPs.plan_subtree.format(plan_id=plan_id), operation="plan_subtree")

    def plan_activity(self, plan_id: int, *, statuses_only: bool = False) -> Any:
        """Возвращает ленту активности плана или только использованные статусы"""

        path = EPs.plan_activity_statuses if statuses_only else EPs.plan_activity
        return self.client.request("GET", path.format(plan_id=plan_id), operation="plan_activity")

    def plan_histogram(self, plan_id: int, *, start_date: str, end_date: str) -> list[Any]:
        """Возвращает гистограмму результатов плана за интервал дат"""

        return self.client.request(
            "GET",
            EPs.plan_histogram.format(plan_id=plan_id),
            params={"start_date": start_date, "end_date": end_date},
            operation="plan_histogram",
        )

    def plan_statistics_project(self, *, project_id: int | str | None = None) -> list[Any]:
        """Возвращает статистику планов проекта одним уровнем"""

        return self.client.request(
            "GET",
            EPs.plan_statistics_project,
            params={"project": self._project(project_id)},
            operation="plan_statistics_project",
        )

    def plan_assignee_progress(self, *, project_id: int | str | None, parent: int, assignee: int) -> list[Any]:
        """Возвращает прогресс назначенного исполнителя внутри проекта и плана"""

        return self.client.request(
            "GET",
            EPs.plan_assignee_progress,
            params={"project": self._project(project_id), "parent": parent, "assignee": assignee},
            operation="plan_assignee_progress",
        )

    def suite_breadcrumbs(self, suite_id: int) -> dict[str, Any]:
        """Возвращает хлебные крошки тест-набора"""

        return self.client.request(
            "GET", EPs.suite_breadcrumbs.format(suite_id=suite_id), operation="suite_breadcrumbs"
        )

    def suite_ancestors(self, suite_id: int) -> list[Any]:
        """Возвращает предков тест-набора"""

        return self.client.request("GET", EPs.suite_ancestors.format(suite_id=suite_id), operation="suite_ancestors")

    def suite_subtree(self, suite_id: int) -> list[Any]:
        """Возвращает поддерево тест-набора от самого набора"""

        return self.client.request("GET", EPs.suite_subtree.format(suite_id=suite_id), operation="suite_subtree")

    def suite_plans(self, suite_id: int) -> dict[str, Any]:
        """Возвращает тест-планы, которые ссылаются на набор"""

        return self.client.request("GET", EPs.suite_plans.format(suite_id=suite_id), operation="suite_plans")

    def suite_union(self, *, project_id: int | str | None = None, count_only: bool = False) -> Any:
        """Возвращает объединение наборов проекта или только их число"""

        page = self.client.paginate(
            EPs.suite_union,
            params={"project": self._project(project_id)},
            page=1,
            page_size=1,
            include_total=True,
            operation="suite_union",
        )
        if count_only:
            return {"project_id": self._project(project_id), "count": page.get("total")}
        return page

    def project_get(self, project_id: int | str) -> dict[str, Any]:
        """Возвращает проект по идентификатору"""

        return self.client.request(
            "GET", EPs.project_detail.format(project_id=project_id), operation="project_get"
        )

    def project_members(self, *, project_id: int | str, page: int = 1, page_size: int | None = None) -> dict[str, Any]:
        """Возвращает участников проекта"""

        return self.client.paginate(
            EPs.project_members.format(project_id=project_id),
            page=page,
            page_size=page_size,
            operation="project_members",
        )

    def project_progress(self, project_id: int | str) -> list[Any]:
        """Возвращает прогресс тест-планов проекта"""

        return self.client.request(
            "GET", EPs.project_progress.format(project_id=project_id), operation="project_progress"
        )

    def user_get(self, user_id: int) -> dict[str, Any]:
        """Возвращает пользователя по идентификатору"""

        return self.client.request("GET", EPs.user_detail.format(user_id=user_id), operation="user_get")

    def label_get(self, label_id: int) -> dict[str, Any]:
        """Возвращает метку проекта по идентификатору"""

        return self.client.request("GET", EPs.labels_detail.format(label_id=label_id), operation="label_get")

    def role_list(self, *, page: int = 1, page_size: int | None = None) -> dict[str, Any]:
        """Возвращает роли Testy"""

        return self.client.paginate(EPs.roles, page=page, page_size=page_size, operation="role_list")

    def role_get(self, role_id: int) -> dict[str, Any]:
        """Возвращает роль с её списком прав"""

        return self.client.request("GET", EPs.role_detail.format(role_id=role_id), operation="role_get")

    def role_permissions(self) -> list[Any]:
        """Возвращает словарь прав, которые можно выдать роли"""

        return self.client.request("GET", EPs.role_permissions, operation="role_permissions")

    def group_list(self, *, page: int = 1, page_size: int | None = None) -> dict[str, Any]:
        """Возвращает группы пользователей"""

        return self.client.paginate(EPs.groups, page=page, page_size=page_size, operation="group_list")

    def group_get(self, group_id: int) -> dict[str, Any]:
        """Возвращает группу пользователей по идентификатору"""

        return self.client.request("GET", EPs.group_detail.format(group_id=group_id), operation="group_get")

    def case_search(self, *, search: str, project_id: int | str | None = None) -> list[Any]:
        """Возвращает серверное дерево поиска кейсов, не разбирая его локально"""

        return self.client.request(
            "GET",
            EPs.case_search,
            params={"project": self._project(project_id), "search": search},
            operation="case_search",
        )

    def case_list(
        self,
        *,
        project_id: int | None = None,
        suite_id: int | None = None,
        search: str | None = None,
        search_case_insensitive: bool = False,
        search_backend: str = "local",
        labels: str | None = None,
        is_archive: bool = False,
        archived_only: bool = False,
        fields: list[str] | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """Возвращает страницу кейсов проекта с фильтрами сьюта, поиска, меток и архива"""

        if search_backend not in ("local", "server"):
            raise TestyError(
                "validation_error",
                "search_backend must be local or server",
                operation="case_list",
            )
        if search_backend == "server":
            if not search:
                raise TestyError(
                    "validation_error",
                    "search_backend=server requires search",
                    operation="case_list",
                )
            return {
                "results": self.case_search(search=search, project_id=project_id),
                "next_page": None,
                "total": None,
                "backend": "server",
            }
        projection = _case_projection(fields)
        params: dict[str, Any] = {"project": self._project(project_id), "ordering": "id"}
        if suite_id is not None:
            params["suite"] = suite_id
        if search is not None and not search_case_insensitive:
            params["search"] = search
        if is_archive or archived_only:
            params["is_archive"] = "true"
        resolved: list[dict[str, Any]] = []
        if labels is not None:
            tokens = [token.strip() for token in labels.split(",") if token.strip()]
            dictionary = self._all_results(
                lambda page: self.label_list(project_id=self._project(project_id), page=page, page_size=200)
            )
            by_name = {item.get("name"): item for item in dictionary}
            by_id = {str(item.get("id")): item for item in dictionary if item.get("id") is not None}
            entries = [
                (by_id.get(token) if token.isdigit() else by_name.get(token)) for token in tokens
            ]
            missing = [token for token, entry in zip(tokens, entries) if entry is None]
            if missing:
                raise TestyError("not_found", f"Labels not found: {', '.join(missing)}", operation="case_list")
            resolved_entries = [entry for entry in entries if entry is not None]
            params["labels"] = ",".join(str(entry["id"]) for entry in resolved_entries)
            resolved = [{"id": entry.get("id"), "name": entry.get("name")} for entry in resolved_entries]
        if search_case_insensitive and search is not None:
            result = self._case_search_page(
                params=params,
                search=search,
                page=page,
                page_size=page_size,
                archived_only=archived_only,
            )
        elif archived_only:
            result = self._archived_case_page(params=params, page=page, page_size=page_size)
        else:
            result = self._case_page(params=params, page=page, page_size=page_size)
        if (
            not search_case_insensitive
            and search is not None
            and page == 1
            and ("ё" in search or "Ё" in search)
            and not result.get("results")
        ):
            retried_search = search.replace("ё", "е").replace("Ё", "Е")
            if archived_only:
                retried = self._archived_case_page(params={**params, "search": retried_search}, page=1, page_size=page_size)
            else:
                retried = self._case_page(
                    params={**params, "search": retried_search},
                    page=1,
                    page_size=page_size,
                )
            if retried.get("results"):
                retried["search_effective"] = retried_search
                result = retried
        if projection is not None:
            result["results"] = [
                {key: case.get(key) for key in projection} for case in result["results"] if isinstance(case, dict)
            ]
        for case in result.get("results", []):
            if isinstance(case, dict):
                version = _version(case)
                if version is not None:
                    case["version"] = version
        if labels is not None:
            result["labels_resolved"] = resolved
        filters: dict[str, Any] = {}
        if search is not None:
            filters["search"] = search
            filters["search_case_insensitive"] = search_case_insensitive
            if search_case_insensitive:
                filters["search_normalized"] = _normalize_case_search(search)
        if is_archive:
            filters["is_archive"] = True
        if archived_only:
            filters["archived_only"] = True
        if filters:
            result["filters"] = filters

        return result

    def _case_search_page(
        self,
        *,
        params: dict[str, Any],
        search: str,
        page: int,
        page_size: int | None,
        archived_only: bool,
    ) -> dict[str, Any]:
        """Фильтрует выбранную область кейсов по Unicode-регистронезависимому имени"""

        cases = self._all_results(
            lambda current_page: self._case_page(params=params, page=current_page, page_size=200)
        )
        if archived_only:
            cases = [case for case in cases if isinstance(case, dict) and case.get("is_archive") is True]
        needle = _normalize_case_search(search)
        matches = [case for case in cases if needle in _normalize_case_search(case.get("name"))]
        return self._local_case_page(matches, page=page, page_size=page_size)

    def _archived_case_page(
        self, *, params: dict[str, Any], page: int, page_size: int | None
    ) -> dict[str, Any]:
        """Возвращает страницу только архивных кейсов с корректным общим количеством"""

        cases = self._all_results(
            lambda current_page: self._case_page(params=params, page=current_page, page_size=200)
        )
        archived = [case for case in cases if isinstance(case, dict) and case.get("is_archive") is True]
        return self._local_case_page(archived, page=page, page_size=page_size)

    def _local_case_page(
        self, cases: list[dict[str, Any]], *, page: int, page_size: int | None
    ) -> dict[str, Any]:
        """Нарезает локально отфильтрованный список на страницу с полным total"""

        effective_page_size = min(page_size or self.client.config.page_size, 200)
        current_page = max(1, page)
        start = (current_page - 1) * effective_page_size
        end = start + effective_page_size
        next_page = current_page + 1 if end < len(cases) else None
        return {"results": cases[start:end], "next_page": next_page, "total": len(cases)}

    def _case_page(self, *, params: dict[str, Any], page: int, page_size: int | None) -> dict[str, Any]:
        """Читает одну страницу кейсов, отдавая пустой список за пределами последней страницы"""

        try:
            result = self.client.paginate(
                EPs.test_cases,
                params=params,
                page=page,
                page_size=page_size,
                operation="case_list",
                include_total=True,
            )
        except TestyError as exc:
            if exc.code != "not_found" or page <= 1:
                raise
            first = self.client.paginate(
                EPs.test_cases,
                params=params,
                page=1,
                page_size=page_size,
                operation="case_list",
                include_total=True,
            )
            total = first.get("total")
            effective = min(page_size or self.client.config.page_size, 200)
            if not isinstance(total, int) or page <= max(1, (total + effective - 1) // effective):
                raise
            return {"results": [], "next_page": None, "total": total}
        return result

    def case_stats(
        self,
        *,
        project_id: int | None = None,
        group_by: str = "label",
        suite_id: int | None = None,
    ) -> dict[str, Any]:
        """Считает кейсы проекта в разрезе одной оси: метка, сьют или архивность"""

        if group_by not in CASE_STATS_GROUPS:
            raise TestyError(
                "validation_error",
                f"Unsupported group_by: {group_by}; allowed: {', '.join(CASE_STATS_GROUPS)}",
                operation="case_stats",
            )
        cases = self._all_results(
            lambda page: self.case_list(
                project_id=project_id,
                suite_id=suite_id,
                is_archive=group_by == "is_archive",
                fields=list(CASE_STATS_FIELDS[group_by]),
                page=page,
                page_size=200,
            )
        )
        if group_by == "is_archive":
            archived = sum(1 for case in cases if case.get("is_archive"))
            buckets = [
                {"key": True, "name": "archived", "cases_count": archived},
                {"key": False, "name": "active", "cases_count": len(cases) - archived},
            ]
        else:
            buckets = self._case_buckets(cases, group_by=group_by, project_id=project_id)
        return {"group_by": group_by, "results": buckets, "total": len(cases)}

    def _case_buckets(
        self, cases: list[dict[str, Any]], *, group_by: str, project_id: int | None
    ) -> list[dict[str, Any]]:
        """Считает кейсы по меткам проекта или по сьютам, которые эти кейсы занимают"""

        counter: dict[Any, dict[str, Any]] = {}
        if group_by == "label":
            for label in self._all_results(
                lambda page: self.label_list(project_id=self._project(project_id), page=page, page_size=200)
            ):
                counter[label.get("id")] = {
                    "key": label.get("id"),
                    "name": label.get("name"),
                    "cases_count": 0,
                }
            for case in cases:
                for label in _case_labels(case):
                    if label.get("id") in counter:
                        counter[label["id"]]["cases_count"] += 1
        else:
            for case in cases:
                suite = case.get("suite") or {}
                if suite.get("id") is None:
                    continue
                entry = counter.setdefault(
                    suite["id"], {"key": suite["id"], "name": suite.get("name"), "cases_count": 0}
                )
                entry["cases_count"] += 1
        return sorted(counter.values(), key=lambda entry: (-entry["cases_count"], str(entry["name"])))

    def automation_coverage(
        self, functional_coverage: float, *, project_id: int | None = None
    ) -> dict[str, float | int]:
        """Рассчитывает покрытие автоматизацией для выбранного проекта"""

        cases = self._all_results(lambda page: self.case_list(project_id=project_id, page=page, page_size=200))
        if not cases:
            raise TestyError("not_found", "No test cases found for the project", operation="automation_coverage")
        automated_cases = sum(bool(_field_value(case, "auto_name")) for case in cases)
        automation_pct = round(automated_cases / len(cases) * 100, 1)
        return {
            "total_cases": len(cases),
            "automated_cases": automated_cases,
            "automation_pct": automation_pct,
            "functional_automation_pct": round(functional_coverage * automation_pct / 100, 1),
        }

    def case_get(self, case_id: int, *, version: int | None = None) -> dict[str, Any]:
        """Возвращает актуальную или выбранную отображаемую версию кейса"""

        request_kwargs: dict[str, Any] = {"operation": "case_get"}
        if version is not None:
            request_kwargs["params"] = {"ver": version}
        case = self.client.request("GET", EPs.test_case_detail.format(case_id=case_id), **request_kwargs)
        if isinstance(case, dict):
            current_version = _version(case)
            if current_version is not None:
                case["version"] = current_version
        return case

    def case_snapshot(self, case_id: int) -> dict[str, Any]:
        """Возвращает кейс в каноническом конверте офлайн-снапшота"""

        fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"fetched_at": fetched_at, "case": self.case_get(case_id)}

    def case_history(self, case_id: int, *, page: int = 1, page_size: int | None = None) -> dict[str, Any]:
        """Возвращает страницу истории версий кейса"""

        return self.client.paginate(
            EPs.test_case_history.format(case_id=case_id), page=page, page_size=page_size, operation="case_history"
        )

    def case_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт кейс в указанном или настроенном проекте и проверяет запись"""

        body = {**payload, "project": self._project(payload.get("project"))}
        created = self.client.request("POST", EPs.test_cases, json=body, operation="case_create")
        case_id = created.get("id") if isinstance(created, dict) else None
        if case_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid case", operation="case_create")
        after = self.case_get(int(case_id))
        verification = {"id": int(case_id)}
        verification_fields = {"id"}
        for field in ("name", "project"):
            if field in body and field in after:
                verification[field] = body[field]
                verification_fields.add(field)
        verified = self._matches_fields(verification, after, verification_fields)
        return {
            "id": int(case_id),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    @staticmethod
    def _attachment_ids(value: Any) -> list[int]:
        """Проверяет и нормализует список идентификаторов вложений"""

        if not isinstance(value, list) or any(
            not isinstance(item, int) or isinstance(item, bool) or item < 1 for item in value
        ):
            raise TestyError(
                "validation_error",
                "Step attachments must be a list of positive ids",
                operation="case_update",
            )
        return list(value)

    @classmethod
    def _step_attachment_patch(cls, value: Any) -> list[int] | None:
        """Преобразует режим вложений шага в список идентификаторов"""

        if value == "preserve":
            return None
        if value == "clear":
            return []
        if isinstance(value, dict) and value.get("mode") == "replace" and set(value) == {"mode", "ids"}:
            return cls._attachment_ids(value["ids"])
        raise TestyError(
            "validation_error",
            "Step attachments must use preserve, clear, or replace mode",
            operation="case_update",
        )

    @staticmethod
    def _step_map(steps: Any) -> dict[Any, dict[str, Any]]:
        """Проверяет текущие шаги и индексирует их по идентификаторам"""

        if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
            raise TestyError("upstream_error", "Testy returned case steps without ids", operation="case_update")
        result: dict[Any, dict[str, Any]] = {}
        for step in steps:
            step_id = step.get("id")
            if not isinstance(step_id, (int, str)) or isinstance(step_id, bool) or step_id in result:
                raise TestyError(
                    "upstream_error", "Testy returned case steps without unique ids", operation="case_update"
                )
            result[step_id] = step
        return result

    @classmethod
    def _merge_case_steps(cls, current_steps: list[dict[str, Any]], requested_steps: Any) -> list[dict[str, Any]]:
        """Сливает полный список шагов и добавляет записи без id в конец"""

        if not isinstance(requested_steps, list) or not all(isinstance(step, dict) for step in requested_steps):
            raise TestyError(
                "validation_error",
                "Case steps must be a list of objects with existing ids",
                operation="case_update",
            )
        current_by_id = cls._step_map(current_steps)
        additions = [step for step in requested_steps if step.get("id") is None]
        updates = [step for step in requested_steps if step.get("id") is not None]
        updated_ids = [step.get("id") for step in updates]
        if any(not isinstance(step_id, (int, str)) or isinstance(step_id, bool) for step_id in updated_ids) or len(
            updated_ids
        ) != len(set(updated_ids)):
            raise TestyError(
                "validation_error",
                "Case steps must be a list of objects with existing ids",
                operation="case_update",
            )
        unknown = set(updated_ids) - set(current_by_id)
        if unknown:
            raise TestyError(
                "validation_error",
                "Case step updates must reference existing step ids; "
                f"unknown ids: {', '.join(map(str, sorted(unknown, key=str)))}",
                operation="case_update",
            )
        missing = set(current_by_id) - set(updated_ids)
        if missing:
            raise TestyError(
                "validation_error",
                "Case step updates must preserve every existing step id; "
                f"removing steps is not supported, missing ids: {sorted(missing, key=str)}",
                operation="case_update",
            )
        merged: list[dict[str, Any]] = []
        for requested_step in updates:
            unknown = set(requested_step) - ({"id"} | STEP_MUTABLE_FIELDS)
            if unknown:
                raise TestyError(
                    "validation_error",
                    f"Unsupported step fields: {', '.join(sorted(unknown))}",
                    operation="case_update",
                )
            if "attachments" in requested_step:
                requested_step = {
                    **requested_step,
                    "attachments": cls._attachment_ids(requested_step["attachments"]),
                }
            merged.append({**current_by_id[requested_step["id"]], **requested_step})
        for requested_step in additions:
            unknown = set(requested_step) - ({"id"} | STEP_MUTABLE_FIELDS | {"attachments"})
            if unknown:
                raise TestyError(
                    "validation_error",
                    f"Unsupported step fields: {', '.join(sorted(unknown))}",
                    operation="case_update",
                )
            if (
                not str(requested_step.get("name") or "").strip()
                or not str(requested_step.get("scenario") or "").strip()
            ):
                raise TestyError(
                    "validation_error",
                    "Added steps must provide non-empty name and scenario",
                    operation="case_update",
                )
            if not isinstance(requested_step.get("sort_order"), int) or isinstance(
                requested_step.get("sort_order"), bool
            ):
                raise TestyError(
                    "validation_error",
                    "Added steps must provide an integer sort_order",
                    operation="case_update",
                )
            if "attachments" in requested_step:
                requested_step = {
                    **requested_step,
                    "attachments": cls._attachment_ids(requested_step["attachments"]),
                }
            merged.append(requested_step)
        return merged

    @staticmethod
    def _requests_step_removal(patch: Any) -> bool:
        """Проверяет, запрашивает ли патч удаление хотя бы одного шага"""

        if not isinstance(patch, dict):
            return False
        patches = patch.get("step_patches")
        if not isinstance(patches, list):
            return False
        return any(isinstance(item, dict) and item.get("remove") is True for item in patches)

    @classmethod
    def _apply_step_patches(cls, current_steps: list[dict[str, Any]], step_patches: Any) -> list[dict[str, Any]]:
        """Применяет адресные правки и удаления шагов, перенумеровывая остаток"""

        if not isinstance(step_patches, list) or not step_patches:
            raise TestyError("validation_error", "step_patches must be a non-empty list", operation="case_update")
        current_by_id = cls._step_map(current_steps)
        patched_ids: set[Any] = set()
        updates: dict[Any, dict[str, Any]] = {}
        removed_ids: set[Any] = set()
        for item in step_patches:
            if not isinstance(item, dict) or set(item) - {"step_id", "patch", "attachments", "remove"}:
                raise TestyError("validation_error", "Invalid step patch", operation="case_update")
            step_id = item.get("step_id")
            if step_id not in current_by_id or step_id in patched_ids:
                raise TestyError(
                    "validation_error",
                    "step_patches must reference each existing step once",
                    operation="case_update",
                )
            patched_ids.add(step_id)
            remove = item.get("remove", False)
            if not isinstance(remove, bool):
                raise TestyError("validation_error", "remove must be a boolean", operation="case_update")
            if remove:
                if set(item) - {"step_id", "remove"}:
                    raise TestyError(
                        "validation_error",
                        "remove cannot be combined with patch or attachments",
                        operation="case_update",
                    )
                removed_ids.add(step_id)
                continue
            patch = item.get("patch")
            if not isinstance(patch, dict) or set(patch) - STEP_MUTABLE_FIELDS:
                raise TestyError("validation_error", "Invalid step patch fields", operation="case_update")
            if "attachments" in patch:
                patch = {**patch, "attachments": cls._attachment_ids(patch["attachments"])}
            if "attachments" in item:
                attachment_ids = cls._step_attachment_patch(item["attachments"])
                if attachment_ids is not None:
                    patch = {**patch, "attachments": attachment_ids}
            updates[step_id] = {**current_by_id[step_id], **patch}
        remaining = [updates.get(step.get("id"), step) for step in current_steps if step.get("id") not in removed_ids]
        if not removed_ids:
            return remaining
        ordered = sorted(
            remaining,
            key=lambda step: (
                step.get("sort_order") if isinstance(step.get("sort_order"), int) else 0,
                step.get("id") or 0,
            ),
        )
        return [{**step, "sort_order": index} for index, step in enumerate(ordered, start=1)]

    def _prepare_case_update(
        self, case_id: int, patch: dict[str, Any], *, expected_version: Any
    ) -> tuple[dict[str, Any], dict[str, Any], set[str]]:
        """Готовит полный payload кейса после проверки версии и шагов"""

        if not isinstance(patch, dict):
            raise TestyError("validation_error", "Case patch must be an object", operation="case_update")
        unknown = set(patch) - (CASE_MUTABLE_FIELDS | {"step_patches"})
        if unknown:
            raise TestyError(
                "validation_error", f"Unsupported case fields: {', '.join(sorted(unknown))}", operation="case_update"
            )
        if "steps" in patch and "step_patches" in patch:
            raise TestyError("validation_error", "Use either steps or step_patches, not both", operation="case_update")
        before = self.case_get(case_id)
        self._assert_version(before, expected_version, f"case:{case_id}", required=True, operation="case_update")
        requested_fields = set(patch)
        normalized = dict(patch)
        if "steps" in normalized:
            normalized["steps"] = self._merge_case_steps(before.get("steps") or [], normalized["steps"])
        if "step_patches" in normalized:
            normalized["steps"] = self._apply_step_patches(before.get("steps") or [], normalized.pop("step_patches"))
            requested_fields.discard("step_patches")
            requested_fields.add("steps")
        if "auto_name" in normalized:
            attributes = {**(before.get("attributes") or {}), **(normalized.get("attributes") or {})}
            attributes["auto_name"] = normalized["auto_name"]
            normalized["attributes"] = attributes
        merged_case = {**before, **normalized}
        if merged_case.get("is_steps") and not merged_case.get("steps"):
            raise TestyError(
                "validation_error",
                "Testy requires at least one step while is_steps is true: "
                "convert the case with is_steps=false to remove every step",
                operation="case_update",
            )
        return before, merged_case, requested_fields

    def case_update(
        self,
        case_id: int,
        patch: dict[str, Any],
        *,
        expected_version: Any,
        dry_run: bool = False,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Обновляет кейс с обязательной проверкой версии или возвращает предварительный diff"""

        if not dry_run and self._requests_step_removal(patch):
            self._confirm(case_id, confirmation or "")
        before, merged, requested_fields = self._prepare_case_update(case_id, patch, expected_version=expected_version)
        if dry_run:
            return {
                "id": case_id,
                "version": _version(before),
                "expected_version": expected_version,
                "changed_fields": self._changed(before, merged, requested_fields),
                "diff": self._case_diff(before, merged, requested_fields),
                "verification_status": "dry_run",
            }
        self.client.request(
            "PUT", EPs.test_case_detail.format(case_id=case_id), json=case_payload(merged), operation="case_update"
        )
        after = self.case_get(case_id)
        verified = all(
            self._same_field(
                field,
                _field_value(merged, field),
                after if field == "auto_name" else after.get(field),
            )
            for field in requested_fields
        )
        return {
            "id": case_id,
            "version": _version(after),
            "expected_version": expected_version,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, requested_fields),
            "diff": self._case_diff(before, after, requested_fields),
            "verification_status": "verified" if verified else "mismatch",
        }

    def case_update_batch(self, updates: list[dict[str, Any]], *, dry_run: bool = False) -> dict[str, Any]:
        """Последовательно обновляет кейсы и возвращает компактный результат каждого шага"""

        if not isinstance(updates, list) or not updates:
            raise TestyError("validation_error", "updates must be a non-empty list", operation="case_update_batch")
        case_ids = [item.get("case_id") if isinstance(item, dict) else None for item in updates]
        if any(not isinstance(case_id, int) or isinstance(case_id, bool) or case_id < 1 for case_id in case_ids):
            raise TestyError(
                "validation_error",
                "Each update must contain a positive case_id",
                operation="case_update_batch",
            )
        if len(case_ids) != len(set(case_ids)):
            raise TestyError(
                "validation_error",
                "updates must not contain duplicate case_id values",
                operation="case_update_batch",
            )
        results: list[dict[str, Any]] = []
        completed_case_ids: list[int] = []
        for item, case_id in zip(updates, case_ids, strict=True):
            try:
                result = self.case_update(
                    case_id,
                    item["patch"],
                    expected_version=item["expected_version"],
                    confirmation=item.get("confirmation"),
                    dry_run=dry_run,
                )
                if result["verification_status"] != ("dry_run" if dry_run else "verified"):
                    raise TestyError(
                        "verification_failed",
                        f"Testy did not confirm case update for case {case_id}",
                        operation="case_update",
                        resource=f"case:{case_id}",
                        retryable=False,
                        data={"result": result},
                    )
            except (KeyError, TestyError) as exc:
                error = (
                    exc
                    if isinstance(exc, TestyError)
                    else TestyError(
                        "validation_error",
                        f"Each update must contain patch and expected_version: {exc}",
                        operation="case_update_batch",
                    )
                )
                results.append({"id": case_id, "verification_status": "failed", "error": error.as_dict()})
                # Частично применённый batch нельзя повторять целиком.
                error_data = error.data if isinstance(error.data, dict) else {}
                retryable = (
                    error.retryable
                    and not completed_case_ids
                    and error_data.get("partial_mutation") not in {"possible", "confirmed"}
                )
                raise TestyError(
                    error.code,
                    f"Case update batch stopped at case {case_id}: {error}",
                    operation="case_update_batch",
                    resource=f"case:{case_id}",
                    retryable=retryable,
                    status_code=error.status_code,
                    data={
                        "results": results,
                        "completed_case_ids": completed_case_ids,
                        "failed_case_ids": [case_id],
                    },
                ) from exc
            results.append(self._compact_update_result(result))
            completed_case_ids.append(case_id)
        return {
            "results": results,
            "completed_case_ids": completed_case_ids,
            "failed_case_ids": [],
            "verification_status": "dry_run" if dry_run else "verified",
        }

    def case_archive(self, case_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Архивирует кейс через штатный endpoint после проверки версии и подтверждения"""

        self._confirm(case_id, confirmation)
        before = self.case_get(case_id)
        self._assert_version(before, expected_version, f"case:{case_id}")
        response = self.client.request("POST", EPs.test_case_archive.format(case_id=case_id), operation="case_archive")
        after = self.case_get(case_id)
        return {
            "id": case_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, {"is_archive"}),
            "verification_status": "verified" if after.get("is_archive") is True else "mismatch",
            "response": response,
        }

    def case_delete(self, case_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Удаляет кейс через штатный endpoint после проверки версии и подтверждения"""

        self._confirm(case_id, confirmation)
        before = self.case_get(case_id)
        self._assert_version(before, expected_version, f"case:{case_id}")
        response = self.client.request("DELETE", EPs.test_case_detail.format(case_id=case_id), operation="case_delete")
        try:
            self.case_get(case_id)
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": case_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": case_id,
            "before": before,
            "verification_status": "mismatch",
            "response": response,
        }

    def case_restore(self, case_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Восстанавливает кейс после проверки версии и подтверждения"""

        self._confirm(case_id, confirmation)
        before = self.case_get(case_id)
        self._assert_version(before, expected_version, f"case:{case_id}")
        response = self.client.request(
            "POST",
            EPs.test_case_restore,
            json={"instance_ids": [case_id]},
            operation="case_restore",
        )
        after = self.case_get(case_id)
        return {
            "id": case_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, {"is_archive"}),
            "verification_status": "verified" if after.get("is_archive") is False else "mismatch",
            "response": response,
        }

    @staticmethod
    def _require_selection(payload: dict[str, Any], *, operation: str) -> None:
        """Запрещает пустую выборку, которую upstream трактует как «весь сьют»

        `included_cases: []` без поверхностного выбора (`select_all`) означает у
        Testy весь текущий сьют: одна пустая правка копирует или добавляет все
        кейсы сьюта. Такое намерение нельзя вывести из пустого списка, поэтому
        вызов останавливается до запроса с явным кодом.
        """

        cases = payload.get("included_cases")
        if payload.get("select_all") is True:
            return
        if isinstance(cases, list) and cases:
            return
        raise TestyError(
            "validation_error",
            "An empty included_cases selects the whole suite upstream; list the case ids or pass select_all",
            operation=operation,
        )

    @staticmethod
    def _confirm(resource_id: int, confirmation: str) -> None:
        """Проверяет точное подтверждение опасной операции"""

        if confirmation != str(resource_id):
            raise TestyError(
                "validation_error", "Confirmation must exactly equal the resource ID", operation="destructive"
            )

    def label_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int | None = None
    ) -> dict[str, Any]:
        """Возвращает страницу меток выбранного проекта"""

        return self.client.paginate(
            EPs.labels,
            params={"project": self._project(project_id)},
            page=page,
            page_size=page_size,
            operation="label_list",
        )

    def case_labels_add(self, case_id: int, names: list[str], *, expected_version: Any = None) -> dict[str, Any]:
        """Добавляет метки по именам без потери существующих меток"""

        case = self.case_get(case_id)
        labels = self._all_results(lambda page: self.label_list(project_id=case["project"], page=page, page_size=200))
        indexed = {item.get("name"): item for item in labels}
        missing = [name for name in names if name not in indexed]
        if missing:
            raise TestyError("not_found", f"Labels not found: {', '.join(missing)}", operation="case_labels_add")
        existing = {
            item["id"]: item
            for item in case.get("labels") or []
            if isinstance(item, dict) and item.get("id") is not None
        }
        for name in names:
            label = indexed[name]
            existing[label["id"]] = label
        version = expected_version if expected_version is not None else _version(case)
        result = self.case_update(
            case_id,
            {"labels": [existing[item_id] for item_id in sorted(existing)]},
            expected_version=version,
        )
        result.pop("response", None)
        return result
    def case_labels_remove(
        self, case_id: int, names: list[str], *, expected_version: Any, confirmation: str
    ) -> dict[str, Any]:
        """Удаляет выбранные метки после проверки версии и подтверждения"""

        self._confirm(case_id, confirmation)
        case = self.case_get(case_id)
        remove = set(names)
        project_labels = self._all_results(
            lambda page: self.label_list(project_id=case["project"], page=page, page_size=200)
        )
        labels_by_name = {item.get("name"): item.get("id") for item in project_labels}
        missing = sorted(name for name in remove if name not in labels_by_name)
        if missing:
            raise TestyError("not_found", f"Labels not found: {', '.join(missing)}", operation="case_labels_remove")
        target_ids = {labels_by_name[name] for name in remove if name in labels_by_name}
        labels = [
            item
            for item in case.get("labels") or []
            if (item.get("id") if isinstance(item, dict) else item) not in target_ids
        ]
        result = self.case_update(case_id, {"labels": labels}, expected_version=expected_version)
        result.pop("response", None)
        return result


    def autotest_metadata_sync(self, case_id: int, auto_name: str, *, replace_status_new: bool) -> dict[str, Any]:
        """Связывает кейс с автотестом и приводит его метки к согласованному состоянию"""

        if not isinstance(auto_name, str) or not auto_name.strip():
            raise _autotest_blocked(
                "validation_error",
                "auto_name must be a non-blank string",
                case_id,
                "input_validation",
                "none",
            )
        try:
            case = self.case_get(case_id)
        except TestyError as exc:
            raise _autotest_blocked(
                exc.code,
                _error_message(exc),
                case_id,
                "precondition_read",
                "none",
                retryable=exc.retryable,
                status_code=exc.status_code,
            ) from exc
        token = _version(case)
        if token is None:
            raise _autotest_blocked(
                "upstream_error",
                "Testy returned a case without a version",
                case_id,
                "precondition_read",
                "none",
            )
        project_id = case.get("project")
        if isinstance(project_id, dict):
            project_id = project_id.get("id")
        try:
            lifecycle_roles = self._resolve_lifecycle_roles(self._project(project_id))
        except TestyError as exc:
            observations = exc.data if exc.code in {"not_found", "ambiguous"} and isinstance(exc.data, dict) else None
            raise _autotest_blocked(
                exc.code,
                _error_message(exc),
                case_id,
                "label_resolution",
                "none",
                retryable=exc.retryable,
                status_code=exc.status_code,
                observations=observations,
            ) from exc
        fresh_labels = _case_labels(case)
        manual_id = lifecycle_roles["manual_unreviewed"][0]
        replacement_applies = bool(replace_status_new) and manual_id in _label_ids(case)
        required_roles = ("automation", "reviewed") if replacement_applies else ("automation",)
        target: dict[Any, dict[str, Any]] = {}
        for item in fresh_labels:
            if replacement_applies and item.get("id") == manual_id:
                continue
            target[item["id"]] = item
        for role in required_roles:
            role_id, role_name = lifecycle_roles[role]
            definition = next(
                (dict(item) for item in fresh_labels if item.get("id") == role_id),
                {"id": role_id},
            )
            definition["id"] = role_id
            definition["name"] = role_name
            target[role_id] = definition
        target_ids = set(target)
        patch: dict[str, Any] = {"auto_name": auto_name}
        if _label_ids(case) != target_ids:
            patch["labels"] = [target[label_id] for label_id in sorted(target)]

        def blocked(code, message, stage, partial_mutation, **kwargs):
            """Собирает ошибку синхронизации для этого кейса"""

            return _autotest_blocked(code, message, case_id, stage, partial_mutation, **kwargs)

        def holds(candidate):
            """Проверяет целевое состояние конкретного чтения кейса"""

            return _autotest_target_holds(
                candidate,
                auto_name,
                fresh_labels,
                lifecycle_roles,
                replacement_applies,
            )

        if _field_value(case, "auto_name") == auto_name and _label_ids(case) == target_ids:
            final = case
        else:
            try:
                result = self.case_update(case_id, patch, expected_version=token)
            except TestyError as exc:
                if exc.code == "conflict" or exc.code not in RECONCILABLE_ERROR_CODES:
                    raise blocked(
                        exc.code,
                        _error_message(exc),
                        "write",
                        "none",
                        retryable=exc.retryable if exc.code != "conflict" else False,
                        status_code=exc.status_code,
                    ) from exc
                try:
                    final = self.case_get(case_id)
                except TestyError:
                    raise blocked(
                        exc.code,
                        _error_message(exc),
                        "write",
                        "possible",
                        retryable=exc.retryable,
                        status_code=exc.status_code,
                    ) from exc
                if not holds(final):
                    raise blocked(
                        exc.code,
                        _error_message(exc),
                        "write",
                        "none" if _autotest_unchanged(case, final) else "confirmed",
                        retryable=exc.retryable,
                        status_code=exc.status_code,
                    ) from exc
            else:
                if result["verification_status"] != "verified":
                    raise blocked(
                        "verification_failed",
                        f"Testy did not confirm the autotest metadata for case {case_id}",
                        "final_verification",
                        "confirmed",
                        observations=_autotest_observations(result.get("after")),
                    )
                final = result["after"]
        if not holds(final):
            raise blocked(
                "verification_failed",
                f"Testy did not confirm the autotest metadata for case {case_id}",
                "final_verification",
                "confirmed",
                observations=_autotest_observations(final),
            )
        return _autotest_verified(case, final, case_id, auto_name, lifecycle_roles, replacement_applies)


    def case_review_finish(
        self, case_id: int, *, expected_version: Any, dry_run: bool = False
    ) -> dict[str, Any]:
        """Завершает ревью кейса: переводит manual_unreviewed в reviewed, сохраняя остальные метки"""

        case = self.case_get(case_id)
        self._assert_version(
            case, expected_version, f"case:{case_id}", required=True, operation="case_review_finish"
        )
        project_id = case.get("project")
        if isinstance(project_id, dict):
            project_id = project_id.get("id")
        try:
            lifecycle_roles = self._resolve_lifecycle_roles(self._project(project_id))
        except TestyError as exc:
            data = exc.data if exc.code in {"not_found", "ambiguous"} and isinstance(exc.data, dict) else None
            raise TestyError(
                exc.code,
                _error_message(exc),
                operation="case_review_finish",
                resource=f"case:{case_id}",
                retryable=exc.retryable,
                status_code=exc.status_code,
                data=data,
            ) from exc
        manual_id, manual_name = lifecycle_roles["manual_unreviewed"]
        reviewed_id, reviewed_name = lifecycle_roles["reviewed"]
        label_ids = _label_ids(case)
        names = _label_names(case)
        removed = [manual_name] if manual_id in label_ids else []
        added = [reviewed_name] if reviewed_id not in label_ids else []
        if not removed and not added:
            return {
                "status": "no_change",
                "case_id": case_id,
                "labels": sorted(name for name in names if name is not None),
                "removed": [],
                "added": [],
                "version": _version(case),
            }
        target: dict[Any, dict[str, Any]] = {
            item["id"]: item for item in _case_labels(case) if item.get("id") != manual_id
        }
        if reviewed_id in target:
            target[reviewed_id] = {**target[reviewed_id], "id": reviewed_id, "name": reviewed_name}
        else:
            target[reviewed_id] = {"id": reviewed_id, "name": reviewed_name}
        before_names = sorted(name for name in names if name is not None)
        after_names = sorted(str(item.get("name")) for item in target.values())
        if dry_run:
            return {
                "status": "dry_run",
                "case_id": case_id,
                "action": "update",
                "removed": removed,
                "added": added,
                "labels_before": before_names,
                "labels_after": after_names,
                "version": _version(case),
            }
        result = self.case_update(
            case_id,
            {"labels": [target[label_id] for label_id in sorted(target)]},
            expected_version=expected_version,
        )
        final_ids = _label_ids(result["after"])
        if result["verification_status"] != "verified" or manual_id in final_ids or reviewed_id not in final_ids:
            raise TestyError(
                "verification_failed",
                f"Testy did not confirm the review finish for case {case_id}",
                operation="case_review_finish",
                resource=f"case:{case_id}",
            )
        final_names = _label_names(result["after"])
        version = _version(result["after"])
        return {
            "status": "verified",
            "case_id": case_id,
            "removed": removed,
            "added": added,
            "labels": sorted(name for name in final_names if name is not None),
            "changed_fields": ["labels"],
            "version": version,
            "proof": f"review finish proof: case={case_id}; labels={','.join(after_names)}; version={version}",
        }

    def suite_get(self, suite_id: int) -> dict[str, Any]:
        """Возвращает набор кейсов по идентификатору"""

        suite = self.client.request("GET", EPs.test_suite_detail.format(suite_id=suite_id), operation="suite_get")
        if isinstance(suite, dict):
            version = _version(suite)
            if version is not None:
                suite["version"] = version
        return suite

    def plan_list(
        self,
        *,
        project_id: int | None = None,
        search: str | None = None,
        parameter: int | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """Возвращает страницу тест-планов выбранного проекта с фильтрами поиска и параметра"""

        params: dict[str, Any] = {"project": self._project(project_id)}
        if search is not None:
            params["search"] = search
        if parameter is not None:
            params["parameter"] = parameter
        return self.client.paginate(
            EPs.testplans,
            params=params,
            page=page,
            page_size=page_size,
            operation="plan_list",
        )

    def plan_get(self, plan_id: int) -> dict[str, Any]:
        """Возвращает актуальный тест-план"""

        return self.client.request("GET", EPs.testplan_detail.format(plan_id=plan_id), operation="plan_get")

    def plan_delete(self, plan_id: int, *, expected_case_ids: list[int], confirmation: str) -> dict[str, Any]:
        """Удаляет тест-план после проверки состава и явного подтверждения"""

        self._confirm(plan_id, confirmation)
        plan = self.plan_get(plan_id)
        current_records = self._plan_test_records(plan_id, int(plan["project"]))
        current = {int(record["case"]) for record in current_records if record.get("case") is not None}
        self._assert_expected_cases(current, expected_case_ids, plan_id)
        response = self.client.request("DELETE", EPs.testplan_detail.format(plan_id=plan_id), operation="plan_delete")
        try:
            self.plan_get(plan_id)
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": plan_id,
                    "before_case_ids": sorted(current),
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": plan_id,
            "before_case_ids": sorted(current),
            "verification_status": "mismatch",
            "response": response,
        }

    def plan_tree(self, plan_id: int) -> dict[str, Any]:
        """Возвращает иерархию тест-плана, подтверждая существование плана"""

        self.plan_get(plan_id)
        return self._plan_hierarchy(plan_id)

    def _plan_hierarchy(self, plan_id: int) -> dict[str, Any]:
        """Читает иерархию плана без повторного подтверждения его существования"""

        return self.client.request("GET", EPs.plan_hierarchy.format(plan_id=plan_id), operation="plan_tree")

    def _ordered_plan_tests(self, records: list[dict[str, Any]], ordering: str) -> list[dict[str, Any]]:
        """Сортирует записи плана по одному названному полю, отвергая неизвестное поле"""

        field = ordering[1:] if ordering.startswith("-") else ordering
        if field not in {"id", "name", "status", "assignee"}:
            raise TestyError(
                "validation_error",
                f"Unsupported plan-test ordering: {ordering}",
                operation="plan_tests_list",
            )

        def key(record: dict[str, Any]) -> tuple[bool, Any]:
            """Ставит записи без значения в конец независимо от направления"""

            value = record.get(field)
            return (value is None, value if value is not None else 0)

        return sorted(records, key=key, reverse=ordering.startswith("-"))

    def plan_tests_list(
        self,
        plan_id: int | None = None,
        *,
        project_id: int | None = None,
        status: str | int | None = None,
        assignee: int | None = None,
        search: str | None = None,
        ordering: str | None = None,
        page: int = 1,
        page_size: int | None = None,
        direct: bool = False,
        fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """Возвращает страницу записей плана или всего проекта с фильтрами"""

        if plan_id is None:
            if project_id is None:
                raise TestyError(
                    "validation_error",
                    "plan_id or project_id is required",
                    operation="plan_tests_list",
                )
            if direct:
                raise TestyError(
                    "validation_error",
                    "direct is only meaningful together with plan_id",
                    operation="plan_tests_list",
                )
            return self._project_test_records(
                project_id=project_id,
                status=status,
                assignee=assignee,
                search=search,
                ordering=ordering,
                page=page,
                page_size=page_size,
                fields=fields,
            )

        resolved_project_id = project_id
        if resolved_project_id is None:
            resolved_project_id = int(self.plan_get(plan_id)["project"])
        if direct:
            records = self._plan_direct_records(plan_id, resolved_project_id)
        else:
            records = self._plan_test_records(plan_id, resolved_project_id)
        if status is not None:
            wanted = str(status).strip().casefold()
            status_id, status_name = self._resolve_status_id(resolved_project_id, status)
            records = [
                record
                for record in records
                if str(record.get("last_status")) == str(status_id)
                or str(record.get("last_status_name") or "").strip().casefold() in {wanted, status_name.casefold()}
            ]
        if assignee is not None:
            records = [record for record in records if str(record.get("assignee")) == str(assignee)]
        if search is not None:
            needle = search.strip().casefold()
            records = [
                record
                for record in records
                if needle in str(record.get("name") or "").casefold()
                or needle in str(record.get("case_name") or "").casefold()
            ]
        if ordering is not None:
            records = self._ordered_plan_tests(records, ordering)

        selected_fields = self._plan_test_fields(fields)
        output = records if selected_fields is None else [self._project_plan_test(record, selected_fields) for record in records]
        size = min(page_size or self.client.config.page_size, 200)
        current_page = max(1, page)
        start = (current_page - 1) * size
        return {
            "results": output[start : start + size],
            "next_page": current_page + 1 if start + size < len(output) else None,
            "total": len(output),
        }

    def _plan_test_fields(self, fields: list[str] | None) -> tuple[str, ...] | None:
        """Проверяет запрошенную проекцию записи плана"""

        if fields is None:
            return None
        allowed_fields = {"id", "case", "name", "plan", "status", "last_status", "last_status_name", "assignee", "assignee_username"}
        unknown = sorted(set(fields) - allowed_fields - {"compact"})
        if unknown:
            raise TestyError(
                "validation_error",
                f"Unsupported plan-test fields: {', '.join(unknown)}",
                operation="plan_tests_list",
            )
        if "compact" in fields:
            if fields != ["compact"]:
                raise TestyError(
                    "validation_error",
                    "compact cannot be combined with other plan-test fields",
                    operation="plan_tests_list",
                )
            return ("id", "case", "name", "plan")
        return tuple(fields)

    def _project_plan_test(self, record: dict[str, Any], selected_fields: tuple[str, ...]) -> dict[str, Any]:
        """Оставляет в записи плана только запрошенные поля"""

        projected: dict[str, Any] = {}
        for field in selected_fields:
            if field == "case":
                value = record.get("case")
                if isinstance(value, dict):
                    projected[field] = {"id": value.get("id"), "name": value.get("name") or record.get("name")}
                else:
                    projected[field] = {"id": value, "name": record.get("case_name") or record.get("name")}
            else:
                projected[field] = record.get(field)
        return projected

    def _project_test_records(
        self,
        *,
        project_id: int,
        status: str | int | None,
        assignee: int | None,
        search: str | None,
        ordering: str | None,
        page: int,
        page_size: int | None,
        fields: list[str] | None,
    ) -> dict[str, Any]:
        """Возвращает страницу записей всего проекта через коллекцию tests

        Upstream принимает проект обязательным параметром коллекции и сам умеет
        фильтры статуса, исполнителя, поиска и порядка, поэтому проектный срез
        не требует перебора планов.
        """

        params: dict[str, Any] = {"project": project_id}
        if status is not None:
            params["status"] = status
        if assignee is not None:
            params["assignee"] = assignee
        if search is not None:
            params["search"] = search
        if ordering is not None:
            params["ordering"] = ordering
        size = min(page_size or self.client.config.page_size, 200)
        page_data = self.client.paginate(
            EPs.tests,
            params=params,
            page=max(1, page),
            page_size=size,
            operation="plan_tests_list",
            include_total=True,
        )
        selected_fields = self._plan_test_fields(fields)
        records = page_data["results"]
        output = records if selected_fields is None else [self._project_plan_test(record, selected_fields) for record in records]
        return {
            "results": output,
            "next_page": page_data.get("next_page"),
            "total": page_data.get("total"),
        }

    def plan_test_get(self, plan_test_id: int) -> dict[str, Any]:
        """Возвращает запись кейса внутри тест-плана"""

        return self.client.request("GET", EPs.tests_detail.format(plan_test_id=plan_test_id), operation="plan_test_get")

    def resolve_case_to_plan_test(self, case_id: int, *, plan_id: int, project_id: int | None = None) -> int:
        """Находит идентификатор записи тест-плана по идентификатору кейса"""

        resolved_project_id = project_id
        if resolved_project_id is None:
            resolved_project_id = int(self.plan_get(plan_id)["project"])
        records = self._plan_test_records(plan_id, resolved_project_id)
        for record in records:
            if record.get("case") == case_id:
                return int(record["id"])
        raise TestyError(
            "not_found",
            "Case is not present in the test plan",
            operation="resolve_case_to_plan_test",
            resource=f"case:{case_id}",
        )

    def resolve_case_to_any_plan_test(self, case_id: int) -> int:
        """Находит первую запись кейса среди всех тест-планов его проекта"""

        case = self.case_get(case_id)
        project_id = int(case["project"])
        configured_project_id = self.client.config.project_id
        if configured_project_id is not None and int(configured_project_id) == project_id:
            page = self.case_tests(case_id, page=1, page_size=200)
            for record in page.get("results") or []:
                if record.get("case") is None or int(record["case"]) == case_id:
                    return int(record["id"])
            raise TestyError(
                "not_found",
                "Case is not present in any test plan",
                operation="resolve_case_to_any_plan_test",
                resource=f"case:{case_id}",
            )
        plans = self._all_results(lambda page: self.plan_list(project_id=project_id, page=page, page_size=200))
        for plan in plans:
            current_plan_id = int(plan["id"])
            records = self._plan_test_records(current_plan_id, project_id)
            for record in records:
                if record.get("case") == case_id:
                    return int(record["id"])
        raise TestyError(
            "not_found",
            "Case is not present in any test plan",
            operation="resolve_case_to_any_plan_test",
            resource=f"case:{case_id}",
        )

    def plan_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт тест-план в указанном или настроенном проекте и проверяет запись"""

        body = {**payload, "project": self._project(payload.get("project"))}
        created = self.client.request("POST", EPs.testplans_create, json=body, operation="plan_create")
        if isinstance(created, list) and len(created) == 1 and isinstance(created[0], dict):
            created = created[0]
        if not isinstance(created, dict):
            raise TestyError("upstream_error", "Testy returned an invalid plan", operation="plan_create")
        plan_id = created.get("id")
        if plan_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid plan", operation="plan_create")
        after = self.plan_get(int(plan_id))
        verification = {"id": int(plan_id)}
        verification_fields = {"id"}
        for field in ("name", "project", "parent"):
            if field in body and field in after:
                verification[field] = body[field]
                verification_fields.add(field)
        verified = self._matches_fields(verification, after, verification_fields)
        return {
            "id": int(plan_id),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }


    def _plan_cases_change(
        self,
        plan_id: int,
        case_ids: list[int],
        *,
        mode: str,
        expected_case_ids: list[int],
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Изменяет состав плана в выбранном безопасном режиме"""

        plan = self.plan_get(plan_id)
        project_id = int(plan["project"])
        current = self._plan_direct_case_ids(plan_id, project_id)
        requested = {int(item) for item in case_ids}
        if mode == "add":
            self._confirm(plan_id, confirmation or "")
            self._assert_expected_cases(current, expected_case_ids, plan_id)
            missing = requested - current
            if not missing:
                return {
                    "id": plan_id,
                    "before_case_ids": sorted(current),
                    "after_case_ids": sorted(current),
                    "verification_status": "verified",
                }
            self.client.request(
                "POST",
                EPs.cases_add_to_testplans,
                json={"project": project_id, "included_cases": sorted(missing), "test_plans": [plan_id]},
                operation="case_add_to_plans",
            )
            after = self._plan_direct_case_ids(plan_id, project_id)
            return {
                "id": plan_id,
                "before_case_ids": sorted(current),
                "after_case_ids": sorted(after),
                "verification_status": "verified" if current <= after and requested <= after else "mismatch",
            }
        self._confirm(plan_id, confirmation or "")
        self._assert_expected_cases(current, expected_case_ids, plan_id)
        # Снимок и PATCH не атомарны: внешний писатель может вмешаться между ними.
        if mode == "remove":
            target = current - requested
        else:
            target = requested
        self.client.request(
            "PATCH",
            EPs.testplan_detail.format(plan_id=plan_id),
            json={"test_cases": sorted(target)},
            operation=f"plan_cases_{mode}",
        )
        after = self._plan_direct_case_ids(plan_id, project_id)
        return {
            "id": plan_id,
            "before_case_ids": sorted(current),
            "after_case_ids": sorted(after),
            "verification_status": "verified" if after == target else "mismatch",
        }

    @staticmethod
    def _assert_expected_cases(current: set[int], expected_case_ids: list[int], plan_id: int) -> None:
        """Проверяет прочитанный состав плана перед разрушающим изменением"""

        if current != {int(case_id) for case_id in expected_case_ids}:
            raise TestyError(
                "conflict",
                "Plan membership changed after it was read",
                operation="update",
                resource=f"plan:{plan_id}",
            )

    def plan_cases_add(
        self,
        plan_id: int,
        case_ids: list[int],
        *,
        expected_case_ids: list[int],
        confirmation: str,
    ) -> dict[str, Any]:
        """Добавляет кейсы в план с сохранением текущего состава

        Аддитивная запись идёт маршрутом add-to-testplans, а не PATCH состава:
        PATCH заменяет членство целиком и теряет чужие добавления. Маршрут требует
        `current_suite` — сьют, из которого идёт выбор, — поэтому кейсы группируются
        по их собственным сьютам и на каждый сьют уходит один запрос.
        """

        plan = self.plan_get(plan_id)
        project_id = int(plan["project"])
        current = self._plan_direct_case_ids(plan_id, project_id)
        self._confirm(plan_id, confirmation)
        self._assert_expected_cases(current, expected_case_ids, plan_id)
        requested = {int(item) for item in case_ids}
        missing = sorted(requested - current)
        if not missing:
            return {
                "id": plan_id,
                "before_case_ids": sorted(current),
                "after_case_ids": sorted(current),
                "added_case_ids": [],
                "verification_status": "verified",
            }
        grouped: dict[Any, list[int]] = {}
        for case_id in missing:
            case = self.case_get(case_id)
            suite = case.get("suite") if isinstance(case, dict) else None
            suite_id = suite.get("id") if isinstance(suite, dict) else suite
            grouped.setdefault(suite_id, []).append(case_id)
        absent = [suite_id for suite_id in grouped if suite_id is None]
        if absent:
            raise TestyError(
                "validation_error",
                "Every case needs a suite: Testy requires current_suite to add cases to a plan",
                operation="case_add_to_plans",
            )
        after = current
        for suite_id, members in grouped.items():
            self.client.request(
                "POST",
                EPs.cases_add_to_testplans,
                json={"project": project_id, "current_suite": suite_id, "included_cases": sorted(members), "test_plans": [plan_id]},
                operation="case_add_to_plans",
            )
            after = self._plan_direct_case_ids(plan_id, project_id)
            if not set(members) <= after:
                break
        return {
            "id": plan_id,
            "before_case_ids": sorted(current),
            "after_case_ids": sorted(after),
            "added_case_ids": sorted(after - current),
            "verification_status": "verified" if current <= after and requested <= after else "mismatch",
        }

    def plan_cases_remove(
        self, plan_id: int, case_ids: list[int], *, expected_case_ids: list[int], confirmation: str
    ) -> dict[str, Any]:
        """Удаляет перечисленные кейсы из плана после явного подтверждения"""

        return self._plan_cases_change(
            plan_id, case_ids, mode="remove", expected_case_ids=expected_case_ids, confirmation=confirmation
        )

    def plan_cases_replace(
        self, plan_id: int, case_ids: list[int], *, expected_case_ids: list[int], confirmation: str
    ) -> dict[str, Any]:
        """Полностью заменяет состав плана после явного подтверждения"""

        return self._plan_cases_change(
            plan_id, case_ids, mode="replace", expected_case_ids=expected_case_ids, confirmation=confirmation
        )

    def comment_list(
        self,
        object_id: int,
        *,
        model: str = "test",
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """Возвращает комментарии выбранного объекта"""

        if model not in COMMENT_MODELS:
            raise TestyError(
                "validation_error",
                f"Comment model must be one of: {', '.join(sorted(COMMENT_MODELS))}",
                operation="comment_list",
            )
        result = self.client.paginate(
            EPs.comments,
            params={"model": model, "object_id": object_id},
            page=page,
            page_size=page_size,
            operation="comment_list",
        )
        for item in result.get("results", []):
            if isinstance(item, dict) and item.get("deleted_at"):
                item["deleted"] = True
        return result

    @staticmethod
    def _check_status_scope(operation: str, apply_to_steps: bool | None, explicit_steps: bool) -> None:
        """Оставляет выбор пользователю: агент передаёт ответ отдельным вызовом."""

        if explicit_steps and apply_to_steps is not None:
            raise TestyError("validation_error", "Use either steps_results or apply_to_steps", operation=operation)
        if not explicit_steps and apply_to_steps is None:
            raise TestyError(
                "needs_confirmation",
                "Проставить статус тесткейсу и всем шагам внутри?",
                operation=operation,
                data={
                    "status": "blocked",
                    "choices": {"Кейсу и всем шагам": True, "Только тесткейсу": False},
                    "argument": "apply_to_steps",
                    "cancel": "Отмена или пустой ответ: не вызывайте инструмент повторно.",
                },
            )

    def _case_step_statuses(self, target: dict[str, Any], status_id: int) -> list[dict[str, int]]:
        """Для нового результата берёт реальные идентификаторы шагов, а не их номера."""

        if not target.get("case"):
            raise TestyError("upstream_error", "Testy did not identify the case", operation="plan_test_get")
        case = self.case_get(int(target["case"]))
        steps = case.get("steps")
        if steps is None and case.get("is_steps") is False:
            return []
        if not isinstance(steps, list) or any(not isinstance(step, dict) or not step.get("id") for step in steps):
            raise TestyError("upstream_error", "Testy did not return the case steps", operation="case_get")
        return [{"step": int(step["id"]), "status": status_id} for step in steps]

    def result_create(
        self,
        plan_test_id: int,
        status: str | int,
        *,
        comment: str | None = None,
        steps_results: list[dict[str, Any]] | None = None,
        apply_to_steps: bool | None = None,
    ) -> dict[str, Any]:
        """Добавляет результат выполнения и проверяет каноническую запись"""

        target = self.plan_test_get(plan_test_id)
        status_id, _ = self._resolve_status_id(int(target["project"]), status)
        self._check_status_scope("result_create", apply_to_steps, steps_results is not None)
        payload: dict[str, Any] = {"status": status_id, "test": plan_test_id}
        if comment:
            payload["comment"] = comment[:10_000]
        if apply_to_steps:
            if steps := self._case_step_statuses(target, status_id):
                payload["steps_results"] = steps
        elif steps_results is not None:
            normalized_steps = []
            for item in steps_results:
                if item.get("step") is None or item.get("status") is None:
                    raise TestyError(
                        "validation_error", "Each step result requires step and status", operation="result_create"
                    )
                normalized_steps.append({"step": int(item["step"]), "status": int(item["status"])})
            payload["steps_results"] = normalized_steps
        created = self.client.request("POST", EPs.results, json=payload, operation="result_create")
        if isinstance(created, list) and len(created) == 1 and isinstance(created[0], dict):
            created = created[0]
        result_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(result_id, int) or isinstance(result_id, bool) or result_id < 1:
            raise TestyError("upstream_error", "Testy returned an invalid result", operation="result_create")
        requested = {"id": result_id, **payload}
        after = self.result_get(result_id)
        verified = all(
            field in after and self._same_result_field(field, expected, _field_value(after, field))
            for field, expected in requested.items()
        )
        return {
            "id": result_id,
            "version": _version(after),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def result_get(self, result_id: int) -> dict[str, Any]:
        """Возвращает результат выполнения"""

        result = self.client.request("GET", EPs.results_detail.format(result_id=result_id), operation="result_get")
        if isinstance(result, dict):
            version = _version(result)
            if version is not None:
                result["version"] = version
        return result

    def result_update(
        self, result_id: int, patch: dict[str, Any], *, expected_version: Any = None, apply_to_steps: bool | None = None
    ) -> dict[str, Any]:
        """Обновляет статус, комментарий или результаты шагов."""

        unknown = set(patch) - RESULT_MUTABLE_FIELDS
        if unknown:
            raise TestyError(
                "validation_error",
                f"Unsupported result fields: {', '.join(sorted(unknown))}",
                operation="result_update",
            )
        before = self.result_get(result_id)
        self._assert_version(before, expected_version, f"result:{result_id}")
        request_patch = dict(patch)
        if request_patch.get("status") is not None:
            request_patch["status"] = self._resolve_status_id(
                self._project(before.get("project")), request_patch["status"]
            )[0]
            self._check_status_scope("result_update", apply_to_steps, patch.get("steps_results") is not None)
            if "steps_results" in patch and patch["steps_results"] is None:
                raise TestyError("validation_error", "Omit null steps_results when setting status", operation="result_update")
            if apply_to_steps:
                # Existing results belong to a specific revision; never substitute today's step IDs.
                rows = before.get("steps_results")
                if not rows:
                    target = self.plan_test_get(int(before["test"]))
                    if self._case_step_statuses(target, request_patch["status"]):
                        raise TestyError(
                            "validation_error", "The result has no step result IDs to update", operation="result_update"
                        )
                else:
                    request_patch["steps_results"] = [
                        {"step": row.get("step"), "status": request_patch["status"]} for row in rows
                    ]
        elif apply_to_steps is not None:
            raise TestyError("validation_error", "apply_to_steps requires patch.status", operation="result_update")
        if "steps_results" in request_patch and request_patch["steps_results"] is not None:
            current_by_step = {
                int(item["step"]): int(item["id"])
                for item in before.get("steps_results") or []
                if item.get("step") is not None and item.get("id") is not None
            }
            current_ids = set(current_by_step.values())
            normalized_steps = []
            for item in request_patch["steps_results"] or []:
                if item.get("step") is None or item.get("status") is None:
                    raise TestyError(
                        "validation_error", "Each step result requires step and status", operation="result_update"
                    )
                step = int(item["step"])
                step_id = item.get("id")
                expected_id = current_by_step.get(step)
                if expected_id is None:
                    raise TestyError(
                        "validation_error",
                        f"Step {step} is not present in the current result",
                        operation="result_update",
                    )
                if step_id is not None and (int(step_id) not in current_ids or int(step_id) != expected_id):
                    raise TestyError(
                        "validation_error",
                        f"Step result for step {step} does not match the current result",
                        operation="result_update",
                    )
                normalized_steps.append({**item, "id": expected_id, "step": step, "status": int(item["status"])})
            request_patch["steps_results"] = normalized_steps
        response = self.client.request(
            "PATCH", EPs.results_detail.format(result_id=result_id), json=request_patch, operation="result_update"
        )
        after = self.result_get(result_id)
        verified = all(
            self._same_result_field(field, expected, after.get(field)) for field, expected in request_patch.items()
        )
        return {
            "id": result_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, set(request_patch)),
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def plan_test_status_set(
        self,
        plan_test_id: int,
        status: str | int,
        *,
        comment: str | None = None,
        dry_run: bool = False,
        apply_to_steps: bool | None = None,
    ) -> dict[str, Any]:
        """Приводит текущий статус записи плана к заданному значению"""

        target = self.plan_test_get(plan_test_id)
        status_id, status_name = self._resolve_status_id(int(target["project"]), status)
        results = self._result_records(plan_test_id, project_id=int(target["project"]))
        latest = max(results, key=lambda item: int(item["id"])) if results else None
        result_id = int(latest["id"]) if latest is not None else None
        previous_status = int(latest["status"]) if latest is not None else None
        unchanged = latest is not None and previous_status == status_id and comment is None
        if unchanged and apply_to_steps:
            rows = self.result_get(result_id).get("steps_results")
            unchanged = (
                all(row.get("status") == status_id for row in rows)
                if rows else not self._case_step_statuses(target, status_id)
            )
        if unchanged:
            return {
                "status": "no_change",
                "plan_test_id": plan_test_id,
                "status_id": status_id,
                "status_name": status_name,
                "result_id": result_id,
                "previous_status": previous_status,
            }
        action = "update" if latest is not None else "create"
        if dry_run:
            return {
                "status": "dry_run",
                "plan_test_id": plan_test_id,
                "status_id": status_id,
                "status_name": status_name,
                "result_id": result_id,
                "previous_status": previous_status,
                "action": action,
            }
        self._check_status_scope("plan_test_status_set", apply_to_steps, False)
        if latest is not None:
            patch: dict[str, Any] = {"status": status_id}
            if comment is not None:
                patch["comment"] = comment
            written = self.result_update(result_id, patch, apply_to_steps=apply_to_steps)
        else:
            written = self.result_create(plan_test_id, status_id, comment=comment, apply_to_steps=apply_to_steps)
            result_id = int(written["id"])
        after = written["after"]
        if written["verification_status"] != "verified" or (comment is not None and after.get("comment") != comment[:10_000]):
            observed_comment = after.get("comment")
            if isinstance(observed_comment, str):
                observed_comment = observed_comment[:10_000]
            raise TestyError(
                "verification_failed",
                "Testy did not confirm the requested result status",
                operation="plan_test_status_set",
                retryable=False,
                data={
                    "verification_status": "mismatch",
                    "result_id": result_id,
                    "expected_status": status_id,
                    "observed_status": after.get("status"),
                    "expected_comment": comment is not None,
                    "observed_comment": observed_comment,
                    "stage": "verification",
                    "partial_mutation": "possible",
                },
            )
        changed_fields = [field for field, changed in (("status", previous_status != status_id), ("comment", comment is not None)) if changed]
        if apply_to_steps and (
            "steps_results" in written.get("changed_fields", []) or (latest is None and after.get("steps_results"))
        ):
            changed_fields.append("steps_results")
        return {
            "status": "verified",
            "plan_test_id": plan_test_id,
            "status_id": status_id,
            "status_name": status_name,
            "result_id": result_id,
            "previous_status": previous_status,
            "changed_fields": changed_fields,
            "proof": f"plan status proof: plan_test={plan_test_id}; status={status_name}; result={result_id}",
        }

    def result_delete(self, result_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Удаляет результат после проверки версии и подтверждения"""

        self._confirm(result_id, confirmation)
        before = self.result_get(result_id)
        self._assert_version(before, expected_version, f"result:{result_id}")
        response = self.client.request(
            "DELETE", EPs.results_detail.format(result_id=result_id), operation="result_delete"
        )
        try:
            self.result_get(result_id)
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": result_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": result_id,
            "before": before,
            "verification_status": "mismatch",
            "response": response,
        }


    def _test_runs_by_id(self, project_id: int, *, add_tests_count: bool = False) -> dict[int, dict[str, Any]]:
        """Читает прогоны проекта одним проходом по страницам, чтобы сверить счётчики тестов"""

        params: dict[str, Any] = {"project": project_id}
        if add_tests_count:
            params["add_tests_count"] = "true"
        runs: dict[int, dict[str, Any]] = {}
        for page in self._all_results(
            lambda number: self.client.paginate(
                EPs.test_runs, params=params, page=number, page_size=200, operation="test_run_list"
            )
        ):
            if isinstance(page, dict) and page.get("id") is not None:
                runs[int(page["id"])] = page
        return runs

    def _test_run_default_id(self, project_id: int) -> int | None:
        """Возвращает прогон, который upstream считает прогоном по умолчанию"""

        page = self.client.paginate(
            EPs.test_runs,
            params={"project": project_id, "default_only": "true"},
            page=1,
            page_size=1,
            operation="test_run_list",
        )
        results = page.get("results") if isinstance(page, dict) else None
        if isinstance(results, list) and results and results[0].get("id") is not None:
            return int(results[0]["id"])
        return None

    def test_run_list(
        self,
        *,
        project_id: int | str | None = None,
        plan_id: int | None = None,
        test_id: int | None = None,
        add_tests_count: bool = False,
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """Возвращает страницу прогонов проекта с фильтрами плана и теста"""

        params: dict[str, Any] = {"project": self._project(project_id)}
        if plan_id is not None:
            params["plan"] = plan_id
        if test_id is not None:
            params["test"] = test_id
        if add_tests_count:
            params["add_tests_count"] = "true"
        return self.client.paginate(
            EPs.test_runs, params=params, page=page, page_size=page_size, operation="test_run_list"
        )

    def test_run_get(self, run_id: int) -> dict[str, Any]:
        """Возвращает один прогон с полями TestRun"""

        return self.client.request("GET", EPs.test_run_detail.format(run_id=run_id), operation="test_run_get")

    def test_run_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт прогон после проверки имени в проекте и подтверждает запись чтением"""

        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise TestyError("validation_error", "A test run needs a non-empty name", operation="test_run_create")
        project_id = self._project(payload.get("project"))
        for run in self._test_runs_by_id(int(project_id)).values():
            if str(run.get("name")) == name:
                raise TestyError(
                    "conflict",
                    f"A test run named {name!r} already exists in project {project_id}",
                    operation="test_run_create",
                    data={"run_id": run.get("id")},
                )
        body = {**payload, "project": project_id}
        created = self.client.request("POST", EPs.test_runs, json=body, operation="test_run_create")
        run_id = created.get("id") if isinstance(created, dict) else None
        if run_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid test run", operation="test_run_create")
        after = self.test_run_get(int(run_id))
        verified = str(after.get("name")) == name and str(after.get("project")) == str(project_id)
        return {
            "id": int(run_id),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def test_run_rename(
        self,
        run_id: int,
        name: str,
        *,
        expected_name: str,
        merge_on_conflict: bool = False,
        plan_id: int | None = None,
        include_descendants: bool = False,
    ) -> dict[str, Any]:
        """Переименовывает прогон, сверяя текущее имя, и различает слияние с существующим прогоном"""

        if not name.strip():
            raise TestyError("validation_error", "A test run needs a non-empty name", operation="test_run_rename")
        before = self.test_run_get(run_id)
        if str(before.get("name")) != expected_name:
            raise TestyError(
                "conflict",
                f"Test run {run_id} is named {before.get('name')!r}, not {expected_name!r}",
                operation="test_run_rename",
            )
        project_id = int(before.get("project")) if before.get("project") is not None else None
        target_id = None
        if project_id is not None and not merge_on_conflict:
            for run in self._test_runs_by_id(project_id).values():
                if run.get("id") != run_id and str(run.get("name")) == name:
                    raise TestyError(
                        "conflict",
                        f"A test run named {name!r} already exists in project {project_id}",
                        operation="test_run_rename",
                        data={"run_id": run.get("id")},
                    )
        elif project_id is not None:
            for run in self._test_runs_by_id(project_id).values():
                if run.get("id") != run_id and str(run.get("name")) == name:
                    target_id = int(run["id"])
        body: dict[str, Any] = {"name": name}
        if plan_id is not None:
            body["plan"] = plan_id
        if include_descendants:
            body["include_descendants"] = True
        if merge_on_conflict:
            body["merge_on_conflict"] = True
        response = self.client.request(
            "POST", EPs.test_run_rename.format(run_id=run_id), json=body, operation="test_run_rename"
        )
        try:
            after = self.test_run_get(run_id)
        except TestyError as error:
            if error.code != "not_found":
                raise
            return {
                "id": run_id,
                "name": name,
                "merged_into": target_id,
                "verification_status": "partial_mutation",
                "response": response,
            }
        verified = str(after.get("name")) == name
        return {
            "id": run_id,
            "name": name,
            "after": after,
            "merged_into": target_id if target_id != run_id else None,
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def _test_run_selection(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Проверяет закрытый набор полей выбора тестов для прогона"""

        unknown = sorted(set(payload) - set(TEST_RUN_SELECTION_FIELDS))
        if unknown:
            raise TestyError(
                "validation_error",
                f"Unsupported test run selection fields: {', '.join(unknown)}",
                operation="test_run_add_tests",
            )
        selection = {key: value for key, value in payload.items() if value is not None}
        if not selection.get("select_all") and not (
            selection.get("included_tests") or selection.get("included_plans")
        ):
            raise TestyError(
                "validation_error",
                "A test run selection needs select_all or at least one of included_tests and included_plans",
                operation="test_run_add_tests",
            )
        return selection

    def _test_run_count(self, run_id: int, project_id: int) -> int | None:
        """Возвращает число тестов прогона из списка, где upstream отдаёт счётчик"""

        run = self._test_runs_by_id(project_id, add_tests_count=True).get(run_id)
        count = run.get("tests_count") if isinstance(run, dict) else None
        return int(count) if isinstance(count, int) and not isinstance(count, bool) else None

    def test_run_add_tests(
        self,
        run_id: int,
        payload: dict[str, Any],
        *,
        expected_tests_count: int,
        confirmation: str,
    ) -> dict[str, Any]:
        """Добавляет тесты в прогон после сверки счётчика и подтверждения"""

        if str(confirmation) != str(run_id):
            raise TestyError(
                "validation_error",
                "confirmation must equal the test run id",
                operation="test_run_add_tests",
            )
        before = self.test_run_get(run_id)
        project_id = int(before["project"])
        selection = self._test_run_selection(payload)
        current = self._test_run_count(run_id, project_id)
        if current is not None and current != expected_tests_count:
            raise TestyError(
                "conflict",
                f"Test run {run_id} carries {current} tests, not the expected {expected_tests_count}",
                operation="test_run_add_tests",
            )
        self.client.request(
            "POST", EPs.test_run_add_tests.format(run_id=run_id), json=selection, operation="test_run_add_tests"
        )
        after_count = self._test_run_count(run_id, project_id)
        return {
            "id": run_id,
            "tests_count_before": current,
            "tests_count_after": after_count,
            "verification_status": "verified" if after_count is None or current is None or after_count >= current else "mismatch",
            "selection": sorted(selection),
        }

    def test_run_remove_tests(
        self,
        run_id: int,
        payload: dict[str, Any],
        *,
        expected_tests_count: int,
        dry_run: bool,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Считает снимаемые тесты превью, а удаляет их только после подтверждения"""

        before = self.test_run_get(run_id)
        project_id = int(before["project"])
        selection = self._test_run_selection(payload)
        current = self._test_run_count(run_id, project_id)
        if dry_run:
            preview = self.client.request(
                "POST",
                EPs.test_run_remove_preview.format(run_id=run_id),
                json=selection,
                operation="test_run_remove_preview",
            )
            return {
                "id": run_id,
                "dry_run": True,
                "tests_count_before": current,
                "preview": preview,
                "verification_status": "dry_run",
            }
        if str(confirmation or "") != str(run_id):
            raise TestyError(
                "validation_error",
                "confirmation must equal the test run id",
                operation="test_run_remove_tests",
            )
        if current is not None and current != expected_tests_count:
            raise TestyError(
                "conflict",
                f"Test run {run_id} carries {current} tests, not the expected {expected_tests_count}",
                operation="test_run_remove_tests",
            )
        preview = self.client.request(
            "POST",
            EPs.test_run_remove_preview.format(run_id=run_id),
            json=selection,
            operation="test_run_remove_preview",
        )
        response = self.client.request(
            "POST", EPs.test_run_remove_tests.format(run_id=run_id), json=selection, operation="test_run_remove_tests"
        )
        after_count = self._test_run_count(run_id, project_id)
        removed = len(preview) if isinstance(preview, list) else None
        expected_after = None if current is None or removed is None else max(0, current - removed)
        verified = after_count is None or expected_after is None or after_count == expected_after
        return {
            "id": run_id,
            "dry_run": False,
            "tests_count_before": current,
            "tests_count_after": after_count,
            "preview": preview,
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def test_run_delete(self, run_id: int, *, dry_run: bool, confirmation: str | None = None) -> dict[str, Any]:
        """Считает превью удаления прогона, а удаляет только после подтверждения"""

        before = self.test_run_get(run_id)
        project_id = int(before["project"])
        if self._test_run_default_id(project_id) == run_id:
            raise TestyError(
                "conflict",
                f"Test run {run_id} is the default run of project {project_id}; upstream refuses to delete it",
                operation="test_run_delete",
            )
        if dry_run:
            preview = self.client.request(
                "GET", EPs.test_run_delete_preview.format(run_id=run_id), operation="test_run_delete_preview"
            )
            return {"id": run_id, "dry_run": True, "preview": preview, "verification_status": "dry_run"}
        if str(confirmation or "") != str(run_id):
            raise TestyError(
                "validation_error", "confirmation must equal the test run id", operation="test_run_delete"
            )
        response = self.client.request(
            "DELETE", EPs.test_run_detail.format(run_id=run_id), operation="test_run_delete"
        )
        try:
            self.test_run_get(run_id)
        except TestyError as error:
            if error.code != "not_found":
                raise
            return {"id": run_id, "dry_run": False, "verification_status": "verified", "response": response}
        return {"id": run_id, "dry_run": False, "verification_status": "mismatch", "response": response}


    def case_add_to_plans(
        self,
        plan_id: int,
        payload: dict[str, Any],
        *,
        expected_case_ids: list[int],
        confirmation: str,
        include_suite_tree: bool = False,
    ) -> dict[str, Any]:
        """Добавляет выбранные кейсы в план, не заменяя состав; для tree-выбора подтверждает лишь отсутствие потерь"""

        if str(confirmation) != str(plan_id):
            raise TestyError(
                "validation_error",
                "confirmation must equal the plan id",
                operation="case_add_to_plans",
            )
        self._require_selection(payload, operation="case_add_to_plans")
        plan = self.plan_get(plan_id)
        project_id = int(plan["project"])
        current = self._plan_direct_case_ids(plan_id, project_id)
        self._assert_expected_cases(current, expected_case_ids, plan_id)
        for case_id in payload.get("included_cases") or []:
            target = self.case_get(int(case_id))
            if isinstance(target, dict) and target.get("is_archive") is True:
                raise TestyError(
                    "validation_error",
                    f"Case {case_id} is archived and cannot join a test plan",
                    operation="case_add_to_plans",
                    resource=f"case:{case_id}",
                )
        endpoint = EPs.cases_add_to_testplans_tree if include_suite_tree else EPs.cases_add_to_testplans
        self.client.request(
            "POST",
            endpoint,
            json={**payload, "project": project_id, "test_plans": [plan_id]},
            operation="case_add_to_plans",
        )
        after = self._plan_direct_case_ids(plan_id, project_id)
        added = sorted(after - current)
        # Для tree/неявного выбора доказывается только отсутствие потерь, а не полнота наборов.
        verified = current <= after
        selected_cases = payload.get("included_cases")
        if not include_suite_tree and isinstance(selected_cases, list) and selected_cases:
            verified = verified and {int(case_id) for case_id in selected_cases} <= after
        return {
            "id": plan_id,
            "before_case_ids": sorted(current),
            "after_case_ids": sorted(after),
            "added_case_ids": added,
            "verification_status": "verified" if verified else "mismatch",
        }

    def case_bulk_copy(self, payload: dict[str, Any], *, include_suite_tree: bool = False) -> dict[str, Any]:
        """Копирует выбранные кейсы и подтверждает каждую копию чтением

        Пустая выборка — это не «все»: upstream в этом случае копирует целиком
        текущий сьют, поэтому пустой `included_cases` без поверхностного выбора
        останавливается до запроса.
        """

        self._require_selection(payload, operation="case_bulk_copy")
        endpoint = EPs.cases_bulk_copy_tree if include_suite_tree else EPs.cases_bulk_copy
        response = self.client.request("POST", endpoint, json=payload, operation="case_bulk_copy")
        copies = response if isinstance(response, list) else []
        created: list[dict[str, Any]] = []
        for item in copies:
            case_id = item.get("id") if isinstance(item, dict) else None
            if case_id is None:
                continue
            after = self.case_get(int(case_id))
            created.append(
                {
                    "id": int(case_id),
                    "name": after.get("name") if isinstance(after, dict) else None,
                    "suite": after.get("suite") if isinstance(after, dict) else None,
                }
            )
        by_name: dict[str, list[int]] = {}
        for item in created:
            by_name.setdefault(str(item["name"]), []).append(item["id"])
        source_to_copy: dict[str, int] = {}
        unmapped: list[int] = []
        for case_id in payload.get("included_cases") or []:
            source = self.case_get(int(case_id))
            name = str(source.get("name")) if isinstance(source, dict) else ""
            candidates = by_name.get(name, [])
            if len(candidates) == 1 and int(case_id) != candidates[0]:
                source_to_copy[str(case_id)] = candidates[0]
            else:
                unmapped.append(int(case_id))
        return {
            "created": created,
            "copied_count": len(created),
            "source_to_copy": source_to_copy,
            "unmapped_source_ids": unmapped,
            "verification_status": "verified" if created or not copies else "mismatch",
        }

    def suite_copy(
        self,
        suite_id: int,
        *,
        confirmation: str,
        dst_parent_id: int | None = None,
        dst_project_id: int | None = None,
        new_name: str | None = None,
    ) -> dict[str, Any]:
        """Копирует набор в выбранное место и подтверждает каждую копию чтением"""

        if str(confirmation) != str(suite_id):
            raise TestyError(
                "validation_error", "confirmation must equal the suite id", operation="suite_copy"
            )
        body: dict[str, Any] = {"suites": [{"id": suite_id, **({"new_name": new_name} if new_name else {})}]}
        if dst_project_id is not None:
            body["dst_project_id"] = dst_project_id
        if dst_parent_id is not None:
            body["dst_suite_id"] = dst_parent_id
        response = self.client.request("POST", EPs.suites_copy, json=body, operation="suite_copy")
        copies = response if isinstance(response, list) else []
        created = []
        for item in copies:
            copy_id = item.get("id") if isinstance(item, dict) else None
            if copy_id is None:
                continue
            after = self.suite_get(int(copy_id))
            created.append({"id": int(copy_id), "name": after.get("name") if isinstance(after, dict) else None})
        return {
            "source_id": suite_id,
            "created": created,
            "verification_status": "verified" if created or not copies else "mismatch",
        }

    def plan_test_bulk_update(
        self,
        payload: dict[str, Any],
        *,
        dry_run: bool,
        confirmation: str | None = None,
        include_suite_tree: bool = False,
    ) -> dict[str, Any]:
        """Считает превью массового изменения записей плана, а применяет его только с подтверждением"""

        project_id = payload.get("project")
        if project_id is None:
            raise TestyError(
                "validation_error",
                "A bulk update of plan-test records needs the project",
                operation="plan_test_bulk_update",
            )
        if dry_run:
            preview = self.client.request(
                "POST",
                EPs.tests_bulk_update_excluded,
                json=payload,
                operation="plan_test_bulk_update_preview",
            )
            return {"dry_run": True, "preview": preview, "verification_status": "dry_run"}
        plan_id = payload.get("plan_id")
        if plan_id is None or str(confirmation or "") != str(plan_id):
            raise TestyError(
                "validation_error",
                "confirmation must equal the plan id of the bulk update",
                operation="plan_test_bulk_update",
            )
        endpoint = EPs.tests_bulk_update_tree if include_suite_tree else EPs.tests_bulk_update
        response = self.client.request("PUT", endpoint, json=payload, operation="plan_test_bulk_update")
        updated = response if isinstance(response, list) else []
        touched = [item.get("id") for item in updated if isinstance(item, dict) and item.get("id") is not None]
        return {
            "dry_run": False,
            "updated_count": len(touched),
            "updated_test_ids": sorted(int(item) for item in touched),
            "verification_status": "verified" if touched or not updated else "mismatch",
            "note": "the route has no rollback: a failed run leaves the already updated records changed",
        }


    def attribute_list(self, *, project_id: int | str | None = None) -> list[Any]:
        """Возвращает словарь пользовательских атрибутов проекта"""

        return self.client.request(
            "GET",
            EPs.custom_attributes,
            params={"project": self._project(project_id)},
            operation="attribute_list",
        )

    def attribute_content_types(self) -> list[Any]:
        """Возвращает типы содержимого, к которым можно привязать атрибут"""

        return self.client.request("GET", EPs.custom_attribute_content_types, operation="attribute_content_types")

    def attribute_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт атрибут после проверки имени в проекте и подтверждает запись чтением"""

        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise TestyError("validation_error", "An attribute needs a non-empty name", operation="attribute_create")
        project_id = self._project(payload.get("project"))
        for item in self.attribute_list(project_id=project_id):
            if isinstance(item, dict) and str(item.get("name")) == name:
                raise TestyError(
                    "conflict",
                    f"An attribute named {name!r} already exists in project {project_id}",
                    operation="attribute_create",
                    data={"attribute_id": item.get("id")},
                )
        created = self.client.request(
            "POST", EPs.custom_attributes, json={**payload, "project": project_id}, operation="attribute_create"
        )
        attribute_id = created.get("id") if isinstance(created, dict) else None
        if attribute_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid attribute", operation="attribute_create")
        after = self.client.request(
            "GET", EPs.custom_attribute_detail.format(attribute_id=attribute_id), operation="attribute_get"
        )
        verified = isinstance(after, dict) and str(after.get("name")) == name
        return {
            "id": int(attribute_id),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def attribute_update(
        self,
        attribute_id: int,
        patch: dict[str, Any],
        *,
        expected_name: str,
    ) -> dict[str, Any]:
        """Изменяет атрибут, сверяя прочитанное имя: у ресурса нет поля версии"""

        if not patch:
            raise TestyError("validation_error", "An attribute update needs a patch", operation="attribute_update")
        unknown = sorted(set(patch) - {"name", "type", "choices", "applied_to"})
        if unknown:
            raise TestyError(
                "validation_error",
                f"Unsupported attribute fields: {', '.join(unknown)}",
                operation="attribute_update",
            )
        before = self.client.request(
            "GET", EPs.custom_attribute_detail.format(attribute_id=attribute_id), operation="attribute_get"
        )
        current = before.get("name") if isinstance(before, dict) else None
        if str(current) != expected_name:
            raise TestyError(
                "conflict",
                f"Attribute {attribute_id} is named {current!r}, not {expected_name!r}",
                operation="attribute_update",
            )
        response = self.client.request(
            "PATCH",
            EPs.custom_attribute_detail.format(attribute_id=attribute_id),
            json=patch,
            operation="attribute_update",
        )
        after = self.client.request(
            "GET", EPs.custom_attribute_detail.format(attribute_id=attribute_id), operation="attribute_get"
        )
        verified = all(
            isinstance(after, dict) and str(after.get(field)) == str(value)
            for field, value in patch.items()
            if field != "applied_to"
        )
        return {
            "id": attribute_id,
            "before": before,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def attribute_delete(self, attribute_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет атрибут после подтверждения и подтверждает исчезновение чтением"""

        if str(confirmation) != str(attribute_id):
            raise TestyError(
                "validation_error", "confirmation must equal the attribute id", operation="attribute_delete"
            )
        before = self.client.request(
            "GET", EPs.custom_attribute_detail.format(attribute_id=attribute_id), operation="attribute_get"
        )
        response = self.client.request(
            "DELETE", EPs.custom_attribute_detail.format(attribute_id=attribute_id), operation="attribute_delete"
        )
        try:
            self.client.request(
                "GET", EPs.custom_attribute_detail.format(attribute_id=attribute_id), operation="attribute_get"
            )
        except TestyError as error:
            if error.code == "not_found":
                return {
                    "id": attribute_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {"id": attribute_id, "before": before, "verification_status": "mismatch", "response": response}

    def _attribute_affected_plan_tests(
        self,
        plan_id: int,
        *,
        attribute_name: str,
        attribute_value: str,
        max_tests: int,
    ) -> dict[str, Any]:
        """Считает локально записи плана, у которых результат несёт названный атрибут"""

        project_id = int(self.plan_get(plan_id)["project"])
        records = self._plan_direct_records(plan_id, project_id)[:max_tests]
        affected: list[int] = []
        scanned = 0
        for record in records:
            for result in self.result_list(int(record["id"]))["results"]:
                scanned += 1
                attributes = result.get("attributes") if isinstance(result, dict) else None
                if not isinstance(attributes, dict):
                    continue
                if str(attributes.get(attribute_name)) == attribute_value:
                    affected.append(int(record["id"]))
                    break
        return {"scanned_records": len(records), "scanned_results": scanned, "affected_test_ids": sorted(affected)}

    def result_attributes_clear(
        self,
        plan_id: int,
        *,
        attribute_name: str,
        attribute_value: str,
        dry_run: bool,
        confirmation: str | None = None,
        max_tests: int = 50,
    ) -> dict[str, Any]:
        """Считает превью удаления результатов по атрибуту, а удаляет их только с подтверждением"""

        if not attribute_name.strip():
            raise TestyError(
                "validation_error", "attribute_name must not be empty", operation="result_attributes_clear"
            )
        preview = self._attribute_affected_plan_tests(
            plan_id, attribute_name=attribute_name, attribute_value=attribute_value, max_tests=max_tests
        )
        if dry_run:
            return {
                "plan_id": plan_id,
                "dry_run": True,
                "attribute_name": attribute_name,
                "attribute_value": attribute_value,
                **preview,
                "verification_status": "dry_run",
                "note": "upstream exposes no preview route; the count is read locally from the plan records",
            }
        if str(confirmation or "") != str(plan_id):
            raise TestyError(
                "validation_error",
                "confirmation must equal the plan id",
                operation="result_attributes_clear",
            )
        response = self.client.request(
            "DELETE",
            EPs.results_attributes,
            params={
                "plan": plan_id,
                "attribute_name": attribute_name,
                "attribute_value": attribute_value,
            },
            operation="result_attributes_clear",
        )
        after = self._attribute_affected_plan_tests(
            plan_id, attribute_name=attribute_name, attribute_value=attribute_value, max_tests=max_tests
        )
        remaining = after["affected_test_ids"]
        expected_remaining = [] if preview["affected_test_ids"] else []
        return {
            "plan_id": plan_id,
            "dry_run": False,
            "attribute_name": attribute_name,
            "attribute_value": attribute_value,
            "affected_test_ids": preview["affected_test_ids"],
            "remaining_test_ids": remaining,
            "verification_status": "verified" if remaining == expected_remaining else "mismatch",
            "response": response,
        }


    def notification_list(self, *, page: int = 1, page_size: int | None = None) -> dict[str, Any]:
        """Возвращает страницу уведомлений текущего пользователя"""

        return self.client.paginate(
            EPs.notifications, page=page, page_size=page_size, operation="notification_list"
        )

    def notification_settings(self) -> list[Any]:
        """Возвращает словарь настроек уведомлений с признаком включённости"""

        return self.client.request("GET", EPs.notifications_settings, operation="notification_settings")

    def notification_mark_as(self, *, unread: bool, notification_ids: list[int] | None = None) -> Any:
        """Помечает уведомления прочитанными или непрочитанными идемпотентно"""

        payload: dict[str, Any] = {"unread": unread}
        if notification_ids:
            payload["notifications"] = notification_ids
        return self.client.request("POST", EPs.notifications_mark_as, json=payload, operation="notification_mark_as")

    def notification_enable(self, settings: list[str]) -> Any:
        """Включает выбранные коды уведомлений"""

        return self._notification_settings_change(settings, enabled=True)

    def notification_disable(self, settings: list[str]) -> Any:
        """Выключает выбранные коды уведомлений"""

        return self._notification_settings_change(settings, enabled=False)

    def _notification_settings_change(self, settings: list[str], *, enabled: bool) -> Any:
        """Меняет набор включённых кодов уведомлений одним запросом"""

        if not settings:
            raise TestyError(
                "validation_error",
                "At least one notification setting code is required",
                operation="notification_enable" if enabled else "notification_disable",
            )
        operation = "notification_enable" if enabled else "notification_disable"
        endpoint = EPs.notifications_enable if enabled else EPs.notifications_disable
        response = self.client.request("POST", endpoint, json={"settings": settings}, operation=operation)
        after = {item.get("action_code"): item.get("enabled") for item in self.notification_settings()}
        return {
            "settings": settings,
            "enabled": enabled,
            "state": {code: after.get(code) for code in settings},
            "verification_status": "verified" if all(after.get(code) is enabled for code in settings) else "mismatch",
            "response": response,
        }

    def me_get(self) -> dict[str, Any]:
        """Возвращает профиль текущего пользователя"""

        return self.client.request("GET", EPs.users_me, operation="me_get")

    def me_update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Изменяет имя и фамилию профиля, отвергая поля доступа и учётных данных до отправки"""

        allowed = {"first_name", "last_name"}
        unknown = sorted(set(patch) - allowed)
        if unknown:
            raise TestyError(
                "validation_error",
                f"Profile update accepts only {', '.join(sorted(allowed))}; refused: {', '.join(unknown)}",
                operation="me_update",
            )
        if not patch:
            raise TestyError("validation_error", "A profile update needs a patch", operation="me_update")
        before = self.me_get()
        response = self.client.request("PATCH", EPs.users_me, json=patch, operation="me_update")
        after = self.me_get()
        verified = all(str(after.get(field)) == str(value) for field, value in patch.items())
        return {
            "before": before,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def me_config_get(self) -> Any:
        """Возвращает пользовательскую конфигурацию интерфейса"""

        return self.client.request("GET", EPs.users_me_config, operation="me_config_get")

    def me_config_update(self, patch: dict[str, Any]) -> Any:
        """Изменяет пользовательскую конфигурацию интерфейса переданным патчем"""

        if not isinstance(patch, dict) or not patch:
            raise TestyError("validation_error", "A config update needs a patch", operation="me_config_update")
        return self.client.request("PATCH", EPs.users_me_config, json=patch, operation="me_config_update")


    def _role_memberships(self, project_id: int | str) -> list[dict[str, Any]]:
        """Читает членство проекта: пользователь и его роли"""

        members = self.project_members(project_id=project_id, page=1, page_size=200).get("results", [])
        return [item for item in members if isinstance(item, dict)]

    def role_create(self, name: str, permissions: list[int]) -> dict[str, Any]:
        """Создаёт роль с правами и подтверждает запись чтением"""

        if not name.strip():
            raise TestyError("validation_error", "A role needs a non-empty name", operation="role_create")
        created = self.client.request(
            "POST", EPs.roles, json={"name": name, "permissions": permissions}, operation="role_create"
        )
        role_id = created.get("id") if isinstance(created, dict) else None
        if role_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid role", operation="role_create")
        after = self.role_get(int(role_id))
        verified = isinstance(after, dict) and str(after.get("name")) == name and sorted(
            after.get("permissions") or []
        ) == sorted(permissions)
        return {
            "id": int(role_id),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def role_update(self, role_id: int, patch: dict[str, Any], *, expected_name: str) -> dict[str, Any]:
        """Изменяет роль, сверяя прочитанное имя"""

        unknown = sorted(set(patch) - {"name", "permissions"})
        if unknown:
            raise TestyError(
                "validation_error", f"Unsupported role fields: {', '.join(unknown)}", operation="role_update"
            )
        if not patch:
            raise TestyError("validation_error", "A role update needs a patch", operation="role_update")
        before = self.role_get(role_id)
        current = before.get("name") if isinstance(before, dict) else None
        if str(current) != expected_name:
            raise TestyError(
                "conflict",
                f"Role {role_id} is named {current!r}, not {expected_name!r}",
                operation="role_update",
            )
        response = self.client.request(
            "PATCH", EPs.role_detail.format(role_id=role_id), json=patch, operation="role_update"
        )
        after = self.role_get(role_id)
        verified = isinstance(after, dict) and all(
            str(after.get(field)) == str(value) for field, value in patch.items() if field != "permissions"
        )
        return {
            "id": role_id,
            "before": before,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def role_delete(self, role_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет роль после подтверждения и проверяет, что она больше не читается"""

        if str(confirmation) != str(role_id):
            raise TestyError("validation_error", "confirmation must equal the role id", operation="role_delete")
        before = self.role_get(role_id)
        response = self.client.request(
            "DELETE", EPs.role_detail.format(role_id=role_id), operation="role_delete"
        )
        try:
            self.role_get(role_id)
        except TestyError as error:
            if error.code == "not_found":
                return {"id": role_id, "before": before, "verification_status": "verified", "response": response}
            raise
        return {"id": role_id, "before": before, "verification_status": "mismatch", "response": response}

    def role_assign(
        self,
        project_id: int,
        user_id: int,
        roles: list[int],
        *,
        mode: str,
        expected_member_snapshot: list[int],
        confirmation: str,
    ) -> dict[str, Any]:
        """Выдаёт роли участнику проекта, сверяя прочитанный состав участников"""

        if mode not in ("add", "replace"):
            raise TestyError("validation_error", "mode must be add or replace", operation="role_assign")
        if str(confirmation) != str(project_id):
            raise TestyError("validation_error", "confirmation must equal the project id", operation="role_assign")
        members = self._role_memberships(project_id)
        current = sorted(int(item["id"]) for item in members if item.get("id") is not None)
        if current != sorted(int(item) for item in expected_member_snapshot):
            raise TestyError(
                "conflict",
                "Project membership changed after it was read",
                operation="role_assign",
                resource=f"project:{project_id}",
            )
        before_roles = sorted(
            int(item)
            for item in (next((entry for entry in members if int(entry.get("id", 0)) == user_id), None) or {}).get(
                "roles", []
            )
            or []
        )
        method = "POST" if mode == "add" else "PUT"
        response = self.client.request(
            method,
            EPs.roles_assign,
            json={"project": project_id, "user": user_id, "roles": roles},
            operation="role_assign",
        )
        after = self._role_memberships(project_id)
        member = next((item for item in after if int(item.get("id", 0)) == user_id), None)
        assigned = sorted(int(item) for item in (member or {}).get("roles", []) or [])
        return {
            "project_id": project_id,
            "user_id": user_id,
            "mode": mode,
            "roles_before": before_roles,
            "roles_after": assigned,
            "verification_status": "verified" if set(roles) <= set(assigned) else "mismatch",
            "response": response,
        }

    def role_unassign(
        self,
        project_id: int,
        user_id: int,
        *,
        dry_run: bool,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Считает превью снимаемых ролей, а снимает их только с подтверждением"""

        members = self._role_memberships(project_id)
        member = next((item for item in members if int(item.get("id", 0)) == user_id), None)
        if member is None:
            raise TestyError(
                "not_found",
                f"User {user_id} is not a member of project {project_id}",
                operation="role_unassign",
            )
        current = sorted(int(item) for item in (member.get("roles") or []))
        if dry_run:
            return {
                "project_id": project_id,
                "user_id": user_id,
                "dry_run": True,
                "roles_to_remove": current,
                "verification_status": "dry_run",
                "note": "upstream has no unassign preview route; the current roles are read before the call",
            }
        if str(confirmation or "") != str(project_id):
            raise TestyError(
                "validation_error", "confirmation must equal the project id", operation="role_unassign"
            )
        response = self.client.request(
            "POST",
            EPs.roles_unassign,
            json={"project": project_id, "user": user_id},
            operation="role_unassign",
        )
        after = self._role_memberships(project_id)
        remaining = next((item for item in after if int(item.get("id", 0)) == user_id), None)
        return {
            "project_id": project_id,
            "user_id": user_id,
            "roles_removed": current,
            "still_member": remaining is not None,
            "verification_status": "verified" if remaining is None or not (remaining.get("roles") or []) else "mismatch",
            "response": response,
        }

    def group_create(self, name: str, permissions: list[int]) -> dict[str, Any]:
        """Создаёт группу пользователей и подтверждает запись чтением"""

        if not name.strip():
            raise TestyError("validation_error", "A group needs a non-empty name", operation="group_create")
        created = self.client.request(
            "POST", EPs.groups, json={"name": name, "permissions": permissions}, operation="group_create"
        )
        group_id = created.get("id") if isinstance(created, dict) else None
        if group_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid group", operation="group_create")
        after = self.group_get(int(group_id))
        verified = isinstance(after, dict) and str(after.get("name")) == name
        return {
            "id": int(group_id),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def group_update(self, group_id: int, patch: dict[str, Any], *, expected_name: str) -> dict[str, Any]:
        """Изменяет группу, сверяя прочитанное имя"""

        unknown = sorted(set(patch) - {"name", "permissions"})
        if unknown:
            raise TestyError(
                "validation_error", f"Unsupported group fields: {', '.join(unknown)}", operation="group_update"
            )
        if not patch:
            raise TestyError("validation_error", "A group update needs a patch", operation="group_update")
        before = self.group_get(group_id)
        current = before.get("name") if isinstance(before, dict) else None
        if str(current) != expected_name:
            raise TestyError(
                "conflict",
                f"Group {group_id} is named {current!r}, not {expected_name!r}",
                operation="group_update",
            )
        response = self.client.request(
            "PATCH", EPs.group_detail.format(group_id=group_id), json=patch, operation="group_update"
        )
        after = self.group_get(group_id)
        verified = isinstance(after, dict) and all(
            str(after.get(field)) == str(value) for field, value in patch.items() if field != "permissions"
        )
        return {
            "id": group_id,
            "before": before,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def group_delete(self, group_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет группу после подтверждения и проверяет, что она больше не читается"""

        if str(confirmation) != str(group_id):
            raise TestyError("validation_error", "confirmation must equal the group id", operation="group_delete")
        before = self.group_get(group_id)
        response = self.client.request(
            "DELETE", EPs.group_detail.format(group_id=group_id), operation="group_delete"
        )
        try:
            self.group_get(group_id)
        except TestyError as error:
            if error.code == "not_found":
                return {"id": group_id, "before": before, "verification_status": "verified", "response": response}
            raise
        return {"id": group_id, "before": before, "verification_status": "mismatch", "response": response}

    def project_access_request(self, project_id: int, *, reason: str | None = None) -> dict[str, Any]:
        """Отправляет запрос доступа к проекту; подтверждение не требуется"""

        body: dict[str, Any] = {}
        if reason:
            body["reason"] = reason
        response = self.client.request(
            "POST", EPs.project_access.format(project_id=project_id), json=body, operation="project_access_request"
        )
        return {"project_id": project_id, "requested": True, "response": response}

    def project_create(self, name: str, **fields: Any) -> dict[str, Any]:
        """Создаёт проект и подтверждает запись чтением"""

        if not name.strip():
            raise TestyError("validation_error", "A project needs a non-empty name", operation="project_create")
        created = self.client.request(
            "POST", EPs.projects, json={"name": name, **fields}, operation="project_create"
        )
        project_id = created.get("id") if isinstance(created, dict) else None
        if project_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid project", operation="project_create")
        after = self.project_get(int(project_id))
        verified = isinstance(after, dict) and str(after.get("name")) == name
        return {
            "id": int(project_id),
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def project_update(
        self, project_id: int, patch: dict[str, Any], *, expected_name: str
    ) -> dict[str, Any]:
        """Изменяет проект, сверяя прочитанное имя и переводя запрет смены в стабильный код"""

        unknown = sorted(set(patch) - {"name", "description", "is_private", "settings", "is_favorite"})
        if unknown:
            raise TestyError(
                "validation_error", f"Unsupported project fields: {', '.join(unknown)}", operation="project_update"
            )
        if not patch:
            raise TestyError("validation_error", "A project update needs a patch", operation="project_update")
        before = self.project_get(project_id)
        current = before.get("name") if isinstance(before, dict) else None
        if str(current) != expected_name:
            raise TestyError(
                "conflict",
                f"Project {project_id} is named {current!r}, not {expected_name!r}",
                operation="project_update",
            )
        try:
            response = self.client.request(
                "PATCH", EPs.project_detail.format(project_id=project_id), json=patch, operation="project_update"
            )
        except TestyError as error:
            if error.code == "validation_error" and "private" in str(error).lower():
                raise TestyError(
                    "project_change_forbidden",
                    "This project cannot be changed while it is private",
                    operation="project_update",
                    status_code=error.status_code,
                ) from error
            raise
        after = self.project_get(project_id)
        verified = isinstance(after, dict) and all(
            str(after.get(field)) == str(value) for field, value in patch.items() if field not in {"settings"}
        )
        return {
            "id": project_id,
            "before": before,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def project_delete(self, project_id: int, *, confirmation: str) -> dict[str, Any]:
        """Снимает состав проекта, удаляет его и проверяет исчезновение"""

        if str(confirmation) != str(project_id):
            raise TestyError("validation_error", "confirmation must equal the project id", operation="project_delete")
        before = self.project_get(project_id)
        members = self.project_members(project_id=project_id, page=1, page_size=200).get("results", [])
        snapshot = {
            "name": before.get("name") if isinstance(before, dict) else None,
            "members": sorted(int(item["id"]) for item in members if isinstance(item, dict) and item.get("id") is not None),
            "cases_count": before.get("cases_count") if isinstance(before, dict) else None,
            "plans_count": before.get("plans_count") if isinstance(before, dict) else None,
            "suites_count": before.get("suites_count") if isinstance(before, dict) else None,
        }
        response = self.client.request(
            "DELETE", EPs.project_detail.format(project_id=project_id), operation="project_delete"
        )
        try:
            self.project_get(project_id)
        except TestyError as error:
            if error.code == "not_found":
                return {"id": project_id, "snapshot": snapshot, "verification_status": "verified", "response": response}
            raise
        return {"id": project_id, "snapshot": snapshot, "verification_status": "mismatch", "response": response}

    def comment_get(self, comment_id: int) -> dict[str, Any]:
        """Возвращает комментарий"""

        return self.client.request("GET", EPs.comments_detail.format(comment_id=comment_id), operation="comment_get")

    def comment_create(self, model: str, object_id: int, content: str) -> dict[str, Any]:
        """Добавляет комментарий к объекту Testy"""

        if not content or not content.strip():
            raise TestyError("validation_error", "Comment content must not be empty", operation="comment_create")
        if model not in COMMENT_MODELS:
            raise TestyError(
                "validation_error",
                f"Comment model must be one of: {', '.join(sorted(COMMENT_MODELS))}",
                operation="comment_create",
            )
        created = self.client.request(
            "POST",
            EPs.comments,
            json={"model": model, "object_id": object_id, "content": content[:10_000]},
            operation="comment_create",
        )
        comment_id = created.get("id") if isinstance(created, dict) else None
        if comment_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid comment", operation="comment_create")
        after = self.comment_get(comment_id)
        verified = self._matches_fields({"id": int(comment_id)}, after, {"id"}) if "id" in after else True
        return {
            "id": comment_id,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def comment_update(self, comment_id: int, content: str) -> dict[str, Any]:
        """Редактирует текст комментария"""

        if not content or not content.strip():
            raise TestyError("validation_error", "Comment content must not be empty", operation="comment_update")
        before = self.comment_get(comment_id)
        response = self.client.request(
            "PUT",
            EPs.comments_detail.format(comment_id=comment_id),
            json={"content": content[:10_000]},
            operation="comment_update",
        )
        after = self.comment_get(comment_id)
        return {
            "id": comment_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, {"content"}),
            "verification_status": "verified" if str(after.get("content")) == content else "mismatch",
            "response": response,
        }

    def comment_delete(self, comment_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет комментарий после подтверждения"""

        self._confirm(comment_id, confirmation)
        before = self.comment_get(comment_id)
        response = self.client.request(
            "DELETE", EPs.comments_detail.format(comment_id=comment_id), operation="comment_delete"
        )
        after = self.comment_get(comment_id)
        return {
            "id": comment_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, {"deleted_at"}),
            "verification_status": "verified" if after.get("deleted_at") is not None else "mismatch",
            "response": response,
        }

    def status_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int | None = None
    ) -> dict[str, Any]:
        """Возвращает страницу статусов результатов проекта"""

        result = self.client.paginate(
            EPs.statuses,
            params={"project": self._project(project_id)},
            page=page,
            page_size=page_size,
            operation="status_list",
        )
        for item in result.get("results", []):
            if isinstance(item, dict):
                version = _version(item)
                if version is not None:
                    item["version"] = version
        return result

    def _project_statuses(self, project_id: int) -> list[dict[str, Any]]:
        """Возвращает все статусы результатов проекта"""

        return self._all_results(lambda page: self.status_list(project_id=project_id, page=page, page_size=200))

    def _resolve_status_id(self, project_id: int, status: str | int) -> tuple[int, str]:
        """Преобразует имя или номер статуса в номер и каноническое имя"""

        statuses = self._project_statuses(project_id)
        by_id = {
            int(item["id"]): str(item["name"])
            for item in statuses
            if item.get("id") is not None and item.get("name") is not None
        }
        by_name = {name.casefold(): status_id for status_id, name in by_id.items()}
        text = str(status).strip()
        if not isinstance(status, bool) and text.lstrip("+-").isdigit():
            if int(text) in by_id:
                return int(text), by_id[int(text)]
        else:
            resolved = by_name.get(text.casefold())
            if resolved is not None:
                return resolved, by_id[resolved]
        raise TestyError(
            "validation_error",
            f"Unknown status {status!r}. Available: {', '.join(sorted(by_id.values()))}",
            operation="status_resolve",
        )

    def status_get(self, status_id: int) -> dict[str, Any]:
        """Возвращает статус результата"""

        status = self.client.request("GET", EPs.status_detail.format(status_id=status_id), operation="status_get")
        if isinstance(status, dict):
            version = _version(status)
            if version is not None:
                status["version"] = version
        return status

    def status_create(self, name: str, color: str, *, project_id: int | None = None) -> dict[str, Any]:
        """Создаёт собственный статус результата проекта и проверяет запись"""

        body = {"name": name, "color": color, "project": self._project(project_id)}
        created = self.client.request("POST", EPs.statuses, json=body, operation="status_create")
        status_id = created.get("id") if isinstance(created, dict) else None
        if status_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid status", operation="status_create")
        after = self.status_get(status_id)
        verification = {"id": int(status_id)}
        verification_fields = {"id"}
        for field in ("name", "project"):
            if field in after:
                verification[field] = body[field]
                verification_fields.add(field)
        verified = self._matches_fields(verification, after, verification_fields)
        return {
            "id": status_id,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def status_update(self, status_id: int, patch: dict[str, Any], *, expected_version: Any = None) -> dict[str, Any]:
        """Обновляет имя или цвет статуса результата"""

        unknown = set(patch) - STATUS_MUTABLE_FIELDS
        if unknown:
            raise TestyError(
                "validation_error",
                f"Unsupported status fields: {', '.join(sorted(unknown))}",
                operation="status_update",
            )
        before = self.status_get(status_id)
        self._assert_version(before, expected_version, f"status:{status_id}")
        response = self.client.request(
            "PATCH", EPs.status_detail.format(status_id=status_id), json=patch, operation="status_update"
        )
        after = self.status_get(status_id)
        verified = all(self._same_field(field, patch[field], after.get(field)) for field in patch)
        return {
            "id": status_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, set(patch)),
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def status_delete(self, status_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет собственный статус после подтверждения"""

        self._confirm(status_id, confirmation)
        before = self.status_get(status_id)
        response = self.client.request(
            "DELETE", EPs.status_detail.format(status_id=status_id), operation="status_delete"
        )
        try:
            self.status_get(status_id)
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": status_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": status_id,
            "before": before,
            "verification_status": "mismatch",
            "response": response,
        }

    def plan_statuses(self, plan_id: int) -> list[dict[str, Any]]:
        """Возвращает статусы результатов, проставленные в тест-плане"""

        data = self.client.request("GET", EPs.testplan_statuses.format(plan_id=plan_id), operation="plan_statuses")
        if not isinstance(data, list):
            raise TestyError(
                "upstream_error", "Testy returned an invalid plan statuses payload", operation="plan_statuses"
            )
        return data

    def test_update(self, test_id: int, patch: dict[str, Any], *, expected_version: Any = None) -> dict[str, Any]:
        """Обновляет назначение записи тест-плана"""

        unknown = set(patch) - TEST_MUTABLE_FIELDS
        if unknown:
            raise TestyError(
                "validation_error", f"Unsupported test fields: {', '.join(sorted(unknown))}", operation="test_update"
            )
        before = self.plan_test_get(test_id)
        self._assert_version(before, expected_version, f"test:{test_id}")
        response = self.client.request(
            "PATCH", EPs.tests_detail.format(plan_test_id=test_id), json=patch, operation="test_update"
        )
        after = self.plan_test_get(test_id)
        verified = all(
            (after.get(field) is None and expected is None) or str(after.get(field)) == str(expected)
            for field, expected in patch.items()
        )

        def _compact(record: dict[str, Any]) -> dict[str, Any]:
            """Оставляет в снимке записи плана только значимые для ответа поля"""

            return {
                key: record.get(key) for key in ("id", "case", "name", "assignee", "assignee_username", "updated_at")
            }

        return {
            "id": test_id,
            "before": _compact(before),
            "after": _compact(after),
            "changed_fields": self._changed(before, after, set(patch)),
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def suite_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int | None = None
    ) -> dict[str, Any]:
        """Возвращает страницу сьютов проекта"""

        result = self.client.paginate(
            EPs.test_suites,
            params={"project": self._project(project_id)},
            page=page,
            page_size=page_size,
            operation="suite_list",
        )
        for item in result.get("results", []):
            if isinstance(item, dict):
                version = _version(item)
                if version is not None:
                    item["version"] = version
        return result

    def suite_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт сьют в указанном или настроенном проекте и проверяет запись"""

        body = {**payload, "project": self._project(payload.get("project"))}
        created = self.client.request("POST", EPs.test_suites, json=body, operation="suite_create")
        suite_id = created.get("id") if isinstance(created, dict) else None
        if suite_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid suite", operation="suite_create")
        after = self.suite_get(suite_id)
        verification = {"id": int(suite_id)}
        verification_fields = {"id"}
        for field in ("name", "project", "parent"):
            if field in body and field in after:
                verification[field] = body[field]
                verification_fields.add(field)
        verified = self._matches_fields(verification, after, verification_fields)
        return {
            "id": suite_id,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def suite_update(self, suite_id: int, patch: dict[str, Any], *, expected_version: Any = None) -> dict[str, Any]:
        """Обновляет разрешённые поля сьюта"""

        unknown = set(patch) - SUITE_MUTABLE_FIELDS
        if unknown:
            raise TestyError(
                "validation_error", f"Unsupported suite fields: {', '.join(sorted(unknown))}", operation="suite_update"
            )
        before = self.suite_get(suite_id)
        self._assert_version(before, expected_version, f"suite:{suite_id}")
        response = self.client.request(
            "PATCH", EPs.test_suite_detail.format(suite_id=suite_id), json=patch, operation="suite_update"
        )
        after = self.suite_get(suite_id)
        verified = all(
            self._same_field(
                field, patch[field], after.get(field) if field != "parent" else (after.get("parent") or {}).get("id")
            )
            for field in patch
        )
        return {
            "id": suite_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, set(patch)),
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def suite_delete(self, suite_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет сьют после подтверждения"""

        self._confirm(suite_id, confirmation)
        before = self.suite_get(suite_id)
        response = self.client.request(
            "DELETE", EPs.test_suite_detail.format(suite_id=suite_id), operation="suite_delete"
        )
        try:
            self.suite_get(suite_id)
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": suite_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": suite_id,
            "before": before,
            "verification_status": "mismatch",
            "response": response,
        }

    def label_create(self, name: str, color: str, *, project_id: int | None = None) -> dict[str, Any]:
        """Создаёт метку в указанном или настроенном проекте и проверяет запись"""

        body = {"name": name, "color": color, "project": self._project(project_id)}
        created = self.client.request("POST", EPs.labels, json=body, operation="label_create")
        label_id = created.get("id") if isinstance(created, dict) else None
        if label_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid label", operation="label_create")
        after = self.client.request("GET", EPs.labels_detail.format(label_id=label_id), operation="label_get")
        verification = {"id": int(label_id)}
        verification_fields = {"id"}
        for field in ("name", "project"):
            if field in after:
                verification[field] = body[field]
                verification_fields.add(field)
        verified = self._matches_fields(verification, after, verification_fields)
        return {
            "id": label_id,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def label_update(self, label_id: int, patch: dict[str, Any], *, expected_version: Any = None) -> dict[str, Any]:
        """Обновляет имя или цвет метки"""

        unknown = set(patch) - LABEL_MUTABLE_FIELDS
        if unknown:
            raise TestyError(
                "validation_error", f"Unsupported label fields: {', '.join(sorted(unknown))}", operation="label_update"
            )
        before = self.client.request("GET", EPs.labels_detail.format(label_id=label_id), operation="label_get")
        self._assert_version(before, expected_version, f"label:{label_id}")
        response = self.client.request(
            "PATCH", EPs.labels_detail.format(label_id=label_id), json=patch, operation="label_update"
        )
        after = self.client.request("GET", EPs.labels_detail.format(label_id=label_id), operation="label_get")
        verified = all(self._same_field(field, patch[field], after.get(field)) for field in patch)
        return {
            "id": label_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, set(patch)),
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def label_delete(self, label_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет метку после подтверждения"""

        self._confirm(label_id, confirmation)
        before = self.client.request("GET", EPs.labels_detail.format(label_id=label_id), operation="label_get")
        response = self.client.request("DELETE", EPs.labels_detail.format(label_id=label_id), operation="label_delete")
        try:
            self.client.request("GET", EPs.labels_detail.format(label_id=label_id), operation="label_get")
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": label_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": label_id,
            "before": before,
            "verification_status": "mismatch",
            "response": response,
        }

    def parameter_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int | None = None
    ) -> dict[str, Any]:
        """Возвращает страницу параметров проекта с total и resolved project_id"""

        resolved_project_id = self._project(project_id)
        project_page = self.project_list(project_id=resolved_project_id, page=1, page_size=200)
        projects = project_page.get("results", [])
        if not projects:
            raise TestyError(
                "not_found",
                f"Project {resolved_project_id} was not found",
                operation="parameter_list",
                resource=f"project:{resolved_project_id}",
            )
        result = self.client.paginate(
            EPs.parameters,
            params={"project": resolved_project_id},
            page=page,
            page_size=page_size,
            operation="parameter_list",
            include_total=True,
        )
        if result.get("total") is None and result.get("next_page") is None:
            result["total"] = len(result.get("results", []))
        result["project_id"] = resolved_project_id
        result["scope"] = {
            "type": "project",
            "project_id": resolved_project_id,
            "name": projects[0].get("name"),
        }
        result["authoritative"] = True
        return result

    def user_list(self, *, page: int = 1, page_size: int | None = None) -> dict[str, Any]:
        """Возвращает страницу пользователей, доступных для назначения исполнителя"""

        result = self.client.paginate(
            EPs.users,
            page=page,
            page_size=page_size,
            operation="user_list",
            include_total=True,
        )
        if result.get("total") is None and result.get("next_page") is None:
            result["total"] = len(result.get("results", []))
        return result

    def parameter_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт параметр тест-планов в проекте и проверяет запись"""

        body = {**payload, "project": self._project(payload.get("project"))}
        if isinstance(body.get("data"), dict):
            body["data"] = json.dumps(body["data"], ensure_ascii=False)
        created = self.client.request("POST", EPs.parameters, json=body, operation="parameter_create")
        parameter_id = created.get("id") if isinstance(created, dict) else None
        if parameter_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid parameter", operation="parameter_create")
        after = self.parameter_get(parameter_id)
        verification = {"id": int(parameter_id)}
        verification_fields = {"id"}
        if "project" in after:
            verification["project"] = body["project"]
            verification_fields.add("project")
        verified = self._matches_fields(verification, after, verification_fields)
        return {
            "id": parameter_id,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def parameter_get(self, parameter_id: int) -> dict[str, Any]:
        """Возвращает параметр"""

        return self.client.request(
            "GET", EPs.parameter_detail.format(parameter_id=parameter_id), operation="parameter_get"
        )

    def parameter_update(
        self, parameter_id: int, patch: dict[str, Any], *, expected_version: Any = None
    ) -> dict[str, Any]:
        """Обновляет данные или группу параметра"""

        unknown = set(patch) - PARAMETER_MUTABLE_FIELDS
        if unknown:
            raise TestyError(
                "validation_error",
                f"Unsupported parameter fields: {', '.join(sorted(unknown))}",
                operation="parameter_update",
            )
        before = self.parameter_get(parameter_id)
        self._assert_version(before, expected_version, f"parameter:{parameter_id}")
        body = dict(patch)
        if isinstance(body.get("data"), dict):
            body["data"] = json.dumps(body["data"], ensure_ascii=False)
        response = self.client.request(
            "PATCH", EPs.parameter_detail.format(parameter_id=parameter_id), json=body, operation="parameter_update"
        )
        after = self.parameter_get(parameter_id)
        verified = all(
            str(_field_value(after, field)) == str(patch[field] if patch[field] is not None else "") for field in patch
        )
        return {
            "id": parameter_id,
            "before": before,
            "after": after,
            "changed_fields": self._changed(before, after, set(patch)),
            "verification_status": "verified" if verified else "mismatch",
            "response": response,
        }

    def parameter_delete(self, parameter_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет параметр после подтверждения"""

        self._confirm(parameter_id, confirmation)
        before = self.parameter_get(parameter_id)
        response = self.client.request(
            "DELETE", EPs.parameter_detail.format(parameter_id=parameter_id), operation="parameter_delete"
        )
        try:
            self.parameter_get(parameter_id)
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": parameter_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": parameter_id,
            "before": before,
            "verification_status": "mismatch",
            "response": response,
        }

    def attachment_get(self, attachment_id: int) -> dict[str, Any]:
        """Возвращает вложение"""

        return self.client.request(
            "GET", EPs.attachments_detail.format(attachment_id=attachment_id), operation="attachment_get"
        )

    def attachment_upload(
        self,
        project_id: int,
        filename: str,
        content_base64: str,
        content_type: str,
    ) -> dict[str, Any]:
        """Загружает файл (base64) в проект и возвращает созданное вложение"""

        import base64

        try:
            payload = base64.b64decode(content_base64, validate=True)
        except (ValueError, TypeError) as exc:
            raise TestyError(
                "validation_error", "Attachment content must be valid base64", operation="attachment_upload"
            ) from exc
        if not payload:
            raise TestyError("validation_error", "Attachment content is empty", operation="attachment_upload")
        resolved_project_id = self._project(project_id)
        created = self.client.request_files(
            "POST",
            EPs.attachments,
            data={"project": resolved_project_id},
            files={"file": (filename, payload, content_type)},
            operation="attachment_upload",
        )
        if isinstance(created, list) and created:
            created = created[0]
        attachment_id = created.get("id") if isinstance(created, dict) else None
        if attachment_id is None:
            raise TestyError("upstream_error", "Testy returned an invalid attachment", operation="attachment_upload")
        after = self.attachment_get(attachment_id)
        verification = {"id": int(attachment_id)}
        verification_fields = {"id"}
        if "project" in after:
            verification["project"] = resolved_project_id
            verification_fields.add("project")
        filename_field = "filename" if "filename" in after else "name" if "name" in after else None
        if filename_field is not None:
            verification[filename_field] = filename
            verification_fields.add(filename_field)
        verified = self._matches_fields(verification, after, verification_fields)
        return {
            "id": attachment_id,
            "after": after,
            "verification_status": "verified" if verified else "mismatch",
            "response": created,
        }

    def attachment_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int | None = None
    ) -> dict[str, Any]:
        """Возвращает страницу вложений проекта"""

        records = self._all_results(
            lambda current_page: self.client.paginate(
                EPs.attachments,
                params={"project": self._project(project_id)},
                page=current_page,
                page_size=200,
                operation="attachment_list",
            )
        )
        size = min(page_size or self.client.config.page_size, 200)
        current_page = max(1, page)
        start = (current_page - 1) * size
        return {
            "results": records[start : start + size],
            "total": len(records),
            "next_page": current_page + 1 if start + size < len(records) else None,
        }

    def attachment_delete(self, attachment_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет вложение после подтверждения"""

        self._confirm(attachment_id, confirmation)
        before = self.attachment_get(attachment_id)
        response = self.client.request(
            "DELETE", EPs.attachments_detail.format(attachment_id=attachment_id), operation="attachment_delete"
        )
        try:
            self.attachment_get(attachment_id)
        except TestyError as exc:
            if exc.code == "not_found":
                return {
                    "id": attachment_id,
                    "before": before,
                    "verification_status": "verified",
                    "response": response,
                }
            raise
        return {
            "id": attachment_id,
            "before": before,
            "verification_status": "mismatch",
            "response": response,
        }

    def case_copy(self, case_ids: list[int], *, dst_suite_id: int | None = None) -> dict[str, Any]:
        """Копирует кейсы в тот же или указанный сьют"""

        body: dict[str, Any] = {"cases": [{"id": int(case_id)} for case_id in case_ids]}
        if dst_suite_id is not None:
            body["dst_suite_id"] = dst_suite_id
        copied = self.client.request(
            "POST",
            EPs.test_cases_copy,
            json=body,
            operation="case_copy",
        )
        items = copied if isinstance(copied, list) else (copied or {}).get("results", [])
        new_ids = [int(item["id"]) for item in items if isinstance(item, dict) and item.get("id") is not None]
        source_ids = {int(case_id) for case_id in case_ids}
        if len(new_ids) != len(case_ids) or len(set(new_ids)) != len(new_ids) or source_ids & set(new_ids):
            raise TestyError("upstream_error", "Testy returned an invalid copy result", operation="case_copy")
        verified = all(self.case_get(new_id).get("name") for new_id in new_ids)
        if verified and dst_suite_id is not None:
            verified = all(self._entity_id(self.case_get(new_id).get("suite")) == dst_suite_id for new_id in new_ids)
        return {
            "source_case_ids": [int(case_id) for case_id in case_ids],
            "new_case_ids": new_ids,
            "verification_status": "verified" if verified else "mismatch",
            "response": copied,
        }

    @staticmethod
    def _entity_id(value: Any) -> int | None:
        """Извлекает идентификатор связанной сущности в любом представлении"""

        if isinstance(value, dict):
            return value.get("id")
        return value

    def case_restore_version(
        self,
        case_id: int,
        version: int,
        *,
        expected_version: Any,
        confirmation: str,
    ) -> dict[str, Any]:
        """Восстанавливает кейс из выбранной версии после проверки версии и подтверждения"""

        self._confirm(case_id, confirmation)
        before = self.case_get(case_id)
        self._assert_version(before, expected_version, f"case:{case_id}")
        selected = self.case_get(case_id, version=version)
        restored = self.client.request(
            "POST",
            EPs.test_case_version_restore.format(case_id=case_id),
            json={"version": int(version)},
            operation="case_restore_version",
        )
        after = self.case_get(case_id)
        fields = {field for field in CASE_MUTABLE_FIELDS if field in selected}
        verified = self._matches_fields(selected, after, fields)
        return {
            "id": case_id,
            "before": before,
            "selected": selected,
            "after": after,
            "version": int(version),
            "verification_status": "verified" if verified else "mismatch",
            "response": restored,
        }

    def case_tests(self, case_id: int, *, page: int = 1, page_size: int | None = None) -> dict[str, Any]:
        """Возвращает записи тест-планов, содержащие кейс"""

        return self.client.paginate(
            EPs.test_case_tests.format(case_id=case_id),
            page=page,
            page_size=page_size,
            operation="case_tests",
        )

    def _result_records(
        self, test_id: int, *, test_run_id: int | None = None, project_id: int | None = None
    ) -> list[dict[str, Any]]:
        """Собирает все результаты записи тест-плана одним полным проходом"""

        resolved_project_id = int(self.plan_test_get(test_id)["project"]) if project_id is None else int(project_id)
        params: dict[str, Any] = {"project": resolved_project_id, "test": test_id}
        if test_run_id is not None:
            params["test_runs"] = test_run_id
        return self._all_results(
            lambda page: self.client.paginate(
                EPs.results,
                params=params,
                page=page,
                page_size=200,
                operation="result_list",
            )
        )

    def result_list(
        self,
        test_id: int,
        *,
        test_run_id: int | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """Возвращает страницу результатов выполнения записи тест-плана"""

        target = self.plan_test_get(test_id)
        records = self._result_records(test_id, test_run_id=test_run_id, project_id=int(target["project"]))
        size = min(page_size or self.client.config.page_size, 200)
        current_page = max(1, page)
        start = (current_page - 1) * size
        results = records[start : start + size]
        for item in results:
            if isinstance(item, dict):
                version = _version(item)
                if version is not None:
                    item["version"] = version
        return {
            "results": results,
            "total": len(records),
            "next_page": current_page + 1 if start + size < len(records) else None,
        }

    def test_results_union(self, test_id: int) -> dict[str, Any]:
        """Возвращает результаты и комментарии записи тест-плана"""

        return self.client.request(
            "GET", EPs.tests_results_union.format(plan_test_id=test_id), operation="test_results_union"
        )

    def plan_progress(self, plan_id: int) -> dict[str, Any]:
        """Возвращает прогресс выполнения тест-плана"""

        return self.client.request("GET", EPs.testplan_progress.format(plan_id=plan_id), operation="plan_progress")

    def plan_statistics(self, plan_id: int) -> dict[str, Any]:
        """Возвращает статистику тест-плана"""

        return self.client.request("GET", EPs.testplan_statistics.format(plan_id=plan_id), operation="plan_statistics")

    def plan_copy(
        self, plan_ids: list[int], *, dst_plan_id: int | None = None, keep_assignee: bool = False
    ) -> dict[str, Any]:
        """Копирует тест-планы в новый или указанный родительский план"""

        body: dict[str, Any] = {
            "plans": [{"plan": int(plan_id)} for plan_id in plan_ids],
            "keep_assignee": keep_assignee,
        }
        if dst_plan_id is not None:
            body["dst_plan"] = dst_plan_id
        copied = self.client.request(
            "POST",
            EPs.testplans_copy,
            json=body,
            operation="plan_copy",
        )
        items = copied if isinstance(copied, list) else (copied or {}).get("results", [])
        new_ids = [int(item["id"]) for item in items if isinstance(item, dict) and item.get("id") is not None]
        source_ids = {int(plan_id) for plan_id in plan_ids}
        if not new_ids or len(set(new_ids)) != len(new_ids) or source_ids & set(new_ids):
            raise TestyError("upstream_error", "Testy returned an invalid plan copy result", operation="plan_copy")
        verified = all(self.plan_get(new_id).get("name") for new_id in new_ids)
        if verified and dst_plan_id is not None:
            verified = all(self._entity_id(self.plan_get(new_id).get("parent")) == dst_plan_id for new_id in new_ids)
        return {
            "source_plan_ids": [int(plan_id) for plan_id in plan_ids],
            "new_plan_ids": new_ids,
            "verification_status": "verified" if verified else "mismatch",
            "response": copied,
        }

    def project_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int | None = None
    ) -> dict[str, Any]:
        """Возвращает страницу доступных проектов с локальной фильтрацией по project_id"""

        if project_id is None:
            return self.client.paginate(
                EPs.projects,
                page=page,
                page_size=page_size,
                operation="project_list",
            )
        records = self._all_results(
            lambda current_page: self.client.paginate(
                EPs.projects,
                page=current_page,
                page_size=200,
                operation="project_list",
            )
        )
        matches = [
            item for item in records if isinstance(item, dict) and str(item.get("id")) == str(project_id)
        ]
        return {"results": matches, "total": len(matches), "next_page": None}

    def _plan_and_hierarchy(self, plan_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
        """Читает план и его иерархию по одному разу за операцию"""

        plan = self.plan_get(plan_id)
        return plan, self._plan_hierarchy(plan_id)

    def _review_records(
        self,
        plan_id: int,
        project_id: int,
        *,
        max_cases: int | None,
        hierarchy: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], bool]:
        """Отбирает первые уникальные кейсы поддерева и признак пропущенных записей"""

        if max_cases is None:
            unique: list[dict[str, Any]] = []
            seen_cases: set[int] = set()
            for record in self._plan_test_records(plan_id, project_id, hierarchy=hierarchy):
                if record.get("case") is None:
                    continue
                case_id = int(record["case"])
                if case_id in seen_cases:
                    continue
                seen_cases.add(case_id)
                unique.append(record)
            return unique, False
        records: list[dict[str, Any]] = []
        seen_record_ids: set[int] = set()
        seen_case_ids: set[int] = set()
        plan_ids = self._subtree_plan_ids(plan_id, hierarchy=hierarchy)
        for position, current_plan_id in enumerate(plan_ids):
            page = 1
            pages = 0
            seen_next_pages: set[str] = set()
            while True:
                payload = self.client.paginate(
                    EPs.testplans_union,
                    params={"project": project_id, "parent": current_plan_id},
                    page=page,
                    page_size=200,
                    operation="plan_tests_list",
                )
                pages += 1
                for record in payload.get("results") or []:
                    if record.get("case") is None:
                        continue
                    record_id = int(record["id"])
                    if record_id in seen_record_ids:
                        continue
                    seen_record_ids.add(record_id)
                    resolved_case_id = int(record["case"])
                    if resolved_case_id in seen_case_ids:
                        continue
                    if len(seen_case_ids) >= max_cases:
                        return records, True
                    seen_case_ids.add(resolved_case_id)
                    records.append(record)
                if len(seen_case_ids) >= max_cases:
                    skipped = bool(payload.get("next_page")) or position + 1 < len(plan_ids)
                    return records, skipped
                next_page = payload.get("next_page")
                if not next_page:
                    break
                marker = str(next_page)
                if marker in seen_next_pages:
                    raise TestyError("upstream_error", "Testy pagination did not advance", operation="pagination")
                seen_next_pages.add(marker)
                if pages >= MAX_PAGINATION_PAGES:
                    raise TestyError("upstream_error", "Testy pagination exceeded the safety limit", operation="pagination")
                page += 1
        return records, False

    def review_bundle(
        self,
        *,
        plan_test_id: int | None = None,
        case_id: int | None = None,
        max_cases: int | None = None,
        max_history_per_case: int | None = None,
        max_comments_per_test: int | None = None,
        include_attachments: bool = True,
    ) -> dict[str, Any]:
        """Собирает ограниченный набор данных для проверки ручных кейсов"""

        if plan_test_id is None:
            if case_id is None:
                raise TestyError("validation_error", "Provide plan_test_id or case_id", operation="review_bundle")
            plan_test_id = self.resolve_case_to_any_plan_test(case_id)
        target = self.plan_test_get(plan_test_id)
        plan_id = int(target["plan"])
        project_id = int(target["project"])
        plan, hierarchy = self._plan_and_hierarchy(plan_id)
        records, cases_truncated = self._review_records(
            plan_id, project_id, max_cases=max_cases, hierarchy=hierarchy
        )
        target_id = int(target["id"])
        target_in_page = any(int(record["id"]) == target_id for record in records)
        if not target_in_page:
            if target.get("case") is not None and any(
                record.get("case") is not None and int(record["case"]) == int(target["case"]) for record in records
            ):
                records = [
                    target if record.get("case") is not None and int(record["case"]) == int(target["case"]) else record
                    for record in records
                ]
            else:
                retained = records if max_cases is None else records[: max_cases - 1]
                records = [target, *retained]
            cases_truncated = True
        ordered_ids = _hierarchy_test_ids(hierarchy.get("data", []))
        order = {test_id: index for index, test_id in enumerate(ordered_ids)}
        records.sort(key=lambda record: order.get(int(record["id"]), len(order)))
        truncated = {
            "cases": cases_truncated,
            "history": False,
            "comments": False,
        }
        tests = []
        selected_records = records if max_cases is None else records[:max_cases]
        for record in selected_records:
            if not record.get("case"):
                continue
            case = self.case_get(int(record["case"]))
            if max_history_per_case is None:
                history = self._all_results(
                    lambda page, case_id=int(record["case"]): self.case_history(case_id, page=page, page_size=200)
                )
            else:
                history_page = self.case_history(int(record["case"]), page_size=max_history_per_case)
                history = history_page["results"]
                truncated["history"] |= bool(history_page["next_page"])
            if max_comments_per_test is None:
                comments = self._all_results(
                    lambda page, plan_test_id=int(record["id"]): self.comment_list(
                        plan_test_id, page=page, page_size=200
                    )
                )
            else:
                comments_page = self.comment_list(int(record["id"]), page_size=max_comments_per_test)
                comments = comments_page["results"]
                truncated["comments"] |= bool(comments_page["next_page"])
            if not include_attachments:
                case.pop("attachments", None)
                for step in case.get("steps") or []:
                    step.pop("attachments", None)
            tests.append({"plan_test": record, "case": case, "case_history": history, "comments": comments})
        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "project_id": project_id,
            "plan": plan,
            "target_plan_test": target,
            "target_case_id": int(target["case"]) if target.get("case") is not None else None,
            "hierarchy": hierarchy,
            "tests": tests,
            "truncated": truncated,
        }
