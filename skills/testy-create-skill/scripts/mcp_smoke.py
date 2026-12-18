#!/usr/bin/env python3
"""Автономная проверка MCP-поверхности Testy на живом инстансе без кредов в репозитории"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import skill_gate  # noqa: E402

from mcp.client.session import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402


SMOKE_CASE_ID_ENV = "TESTY_SMOKE_CASE_ID"
STEPS_CASE_ID_ENV = "TESTY_SMOKE_STEPS_CASE_ID"
ENV_FILE_NAME = "TESTY_ENV_FILE"
MCP_PROFILE_VARIABLE = "TESTY_MCP_PROFILE"
SMOKE_MCP_PROFILE = "full"
MCP_ACCESS_VARIABLE = "TESTY_MCP_ACCESS"
SMOKE_MCP_ACCESS = "write"
READ_TOOL = "testy_status_list"
REVIEW_TOOL = "testy_case_review_finish"
UPDATE_TOOL = "testy_case_update"
VERSION_RESTORE_TOOL = "testy_case_version_restore"
LIFECYCLE_ROLE_CANDIDATES = {
    "manual_unreviewed": ("new", "status:new"),
    "reviewed": ("rev", "status:rev"),
}
CONFIGURATION_FIELDS = ("TESTY_URL", "TESTY_PROJECT_ID", "TESTY_USERNAME", "TESTY_PASSWORD", "TESTY_API_TOKEN")


class SmokeError(RuntimeError):
    """Представляет безопасную ошибку проверки с машиночитаемым кодом"""

    def __init__(self, code: str, message: str, *, errors: list[str] | None = None) -> None:
        """Создаёт ошибку проверки без значений кредов"""

        super().__init__(message)
        self.code = code
        self.message = message
        self.errors = errors or []


def inside_repository(path: Path, repo_root: Path) -> Path | None:
    """Возвращает путь внутри репозитория или None, если файл лежит снаружи"""

    try:
        return path.expanduser().resolve().relative_to(repo_root.expanduser().resolve())
    except ValueError:
        return None


def resolve_credential_source(
    *,
    repo_root: Path,
    environ: dict[str, str],
    explicit_env_file: str | None,
    home_path: Path,
    fallback_path: Path,
) -> tuple[Path, str]:
    """Выбирает единственный файл настроек для дочернего сервера и запрещает файл внутри репозитория"""

    if explicit_env_file is not None:
        candidate, label = Path(explicit_env_file), "--env-file"
    elif environ.get(ENV_FILE_NAME):
        candidate, label = Path(environ[ENV_FILE_NAME]), ENV_FILE_NAME
    elif home_path.is_file():
        candidate, label = home_path, "home settings file"
    else:
        return fallback_path, "environment"
    resolved = candidate.expanduser().resolve()
    if not resolved.is_file():
        raise SmokeError("configuration_error", f"{label} points at a missing file: {resolved}")
    contained = inside_repository(resolved, repo_root)
    if contained is not None:
        raise SmokeError(
            "credential_scope",
            f"{label} resolves inside the repository ({contained}); keep Testy credentials outside {repo_root}",
        )
    return resolved, label


def missing_settings_path() -> Path:
    """Возвращает заведомо отсутствующий путь настроек, чтобы сервер не читал файл из репозитория"""

    for attempt in range(10):
        candidate = Path(tempfile.gettempdir()) / f"testy-mcp-smoke-missing-{os.getpid()}-{attempt}.env"
        if not candidate.exists():
            return candidate
    raise SmokeError("configuration_error", "Unable to reserve a missing settings path for the smoke run")


def scope_violation(settings_file: Any, repo_root: Path) -> str | None:
    """Проверяет файл настроек, который реально прочитал сервер"""

    if not isinstance(settings_file, str) or not settings_file:
        return None
    resolved = Path(settings_file).expanduser().resolve()
    contained = inside_repository(resolved, repo_root)
    if contained is None:
        return None
    return f"the MCP server read credentials from {resolved}, inside the repository ({contained})"


def configuration_message(config: dict[str, Any]) -> str:
    """Собирает инструкцию для неподготовленного окружения без раскрытия значений"""

    template = config.get("settings_template")
    missing = ", ".join(CONFIGURATION_FIELDS)
    return (
        "Testy is not configured: TESTY_URL and TESTY_PROJECT_ID are required. "
        f"Fill {template} (chmod 600) or export {missing} in the environment. "
        "Never place a settings file inside the repository."
    )


def version_token(entity: dict[str, Any]) -> Any:
    """Читает признак версии сущности тем же приоритетом, что TestyService._version"""

    for key in ("version", "current_version", "updated_at", "modified"):
        if entity.get(key) is not None:
            return entity[key]
    return None


def label_names(payload: dict[str, Any]) -> list[str]:
    """Возвращает отсортированные имена меток из кейса или ответа инструмента"""

    values = payload.get("labels") or []
    names = [item.get("name") if isinstance(item, dict) else item for item in values]
    return sorted(str(name) for name in names if name is not None)


def _normalize_label_name(value: object) -> str:
    """Нормализует имя метки только для controlled role matching"""

    return str(value).strip().casefold()


def resolve_lifecycle_label(labels: list[dict[str, Any]], role: str) -> str:
    """Возвращает фактическое имя единственной project label для роли"""

    aliases = LIFECYCLE_ROLE_CANDIDATES.get(role)
    if aliases is None:
        raise SmokeError("label_resolution", f"unknown lifecycle role {role!r}")
    candidates = {_normalize_label_name(alias) for alias in aliases}
    available = [
        item
        for item in labels
        if isinstance(item, dict) and item.get("id") is not None and item.get("name") is not None
    ]
    matches = [item for item in available if _normalize_label_name(item["name"]) in candidates]
    if len(matches) == 1:
        return str(matches[0]["name"])
    code = "not_found" if not matches else "ambiguous"
    matched_names = ", ".join(str(item["name"]) for item in matches) or "none"
    available_names = ", ".join(str(item["name"]) for item in available) or "none"
    qualifier = "was not found" if not matches else "is ambiguous"
    raise SmokeError(
        code,
        f"lifecycle role {role!r} {qualifier}; candidate spellings: {', '.join(aliases)}; "
        f"matched project labels: {matched_names}; available project labels: {available_names}",
    )


def resolve_lifecycle_labels(labels: list[dict[str, Any]]) -> dict[str, str]:
    """Разрешает роли, необходимые для review round trip"""

    return {role: resolve_lifecycle_label(labels, role) for role in LIFECYCLE_ROLE_CANDIDATES}


def review_precondition(before_names: list[str], manual_label: str, reviewed_label: str) -> str | None:
    """Требует состояние кейса, которое переводит инструмент завершения ревью"""

    if manual_label not in before_names:
        return f"the target case must carry {manual_label} before the {REVIEW_TOOL} round trip"
    if reviewed_label in before_names:
        return f"the target case must not carry {reviewed_label} before the {REVIEW_TOOL} round trip"
    return None


def restore_actions(before_names: list[str], manual_label: str, reviewed_label: str) -> list[str]:
    """Возвращает детерминированный план возврата меток к состоянию до проверки"""

    actions: list[str] = []
    if manual_label in before_names:
        actions.append(f"add {manual_label}")
    if reviewed_label not in before_names:
        actions.append(f"remove {reviewed_label}")
    return actions


def steps_precondition(case: dict[str, Any]) -> str | None:
    """Требует кейс с шагами, в котором удаление одного шага остаётся допустимым"""

    if case.get("is_steps") is not True:
        return f"the target case must be a steps case before the {UPDATE_TOOL} round trip"
    steps = case.get("steps")
    if not isinstance(steps, list) or len(steps) < 2:
        return f"the target case must carry at least two steps before the {UPDATE_TOOL} round trip"
    return None


def step_snapshot(steps: Any) -> list[tuple[Any, Any]]:
    """Возвращает пары sort_order и id шагов в порядке следования"""

    if not isinstance(steps, list):
        return []
    ordered = sorted(
        (step for step in steps if isinstance(step, dict)),
        key=lambda step: (
            step.get("sort_order") if isinstance(step.get("sort_order"), int) else 0,
            step.get("id") or 0,
        ),
    )
    return [(step.get("sort_order"), step.get("id")) for step in ordered]


def catalog_errors(declared: list[str], listed: list[str]) -> list[str]:
    """Сравнивает объявленный каталог checkout с ответом tools/list живого сервера"""

    errors: list[str] = []
    missing = sorted(set(declared) - set(listed))
    extra = sorted(set(listed) - set(declared))
    duplicates = sorted({name for name in listed if listed.count(name) > 1})
    if missing:
        errors.append(f"tools/list is missing: {', '.join(missing)}")
    if extra:
        errors.append(f"tools/list has undeclared tools: {', '.join(extra)}")
    if duplicates:
        errors.append(f"tools/list repeats: {', '.join(duplicates)}")
    return errors


def smoke_environment(base: dict[str, str]) -> dict[str, str]:
    """Фиксирует полный профиль и полный доступ для дочернего сервера, не доверяя окружению"""

    return {
        **base,
        MCP_PROFILE_VARIABLE: SMOKE_MCP_PROFILE,
        MCP_ACCESS_VARIABLE: SMOKE_MCP_ACCESS,
    }


async def _call(session: ClientSession, name: str, arguments: dict[str, Any], *, timeout: float) -> Any:
    """Вызывает инструмент по протоколу и возвращает предметные данные или ошибку инструмента"""

    result = await asyncio.wait_for(session.call_tool(name, arguments), timeout)
    body = result.structured_content
    if result.is_error or not isinstance(body, dict) or body.get("ok") is not True:
        payload = body if isinstance(body, dict) else {}
        raise SmokeError(str(payload.get("code") or "tool_error"), str(payload.get("message") or f"{name} failed"))
    return body["data"]


async def _project_label_dictionary(session: ClientSession, project_id: Any, *, timeout: float) -> list[dict[str, Any]]:
    """Читает полный словарь меток выбранного проекта"""

    labels: list[dict[str, Any]] = []
    page = 1
    while True:
        payload = await _call(
            session,
            "testy_label_list",
            {"project_id": project_id, "page": page, "page_size": 200},
            timeout=timeout,
        )
        labels.extend(item for item in payload.get("results") or [] if isinstance(item, dict))
        if not payload.get("next_page"):
            return labels
        page += 1


async def _review_round_trip(
    session: ClientSession, case_id: int, *, project_id: Any, timeout: float
) -> dict[str, Any]:
    """Проводит обратимый переход меток и возвращает исходное состояние кейса"""

    case = await _call(session, "testy_case_get", {"case_id": case_id}, timeout=timeout)
    if project_id is not None and str(case.get("project")) != str(project_id):
        raise SmokeError(
            "precondition_failed",
            f"case {case_id} belongs to project {case.get('project')}, not the configured {project_id}",
        )
    label_project_id = case.get("project")
    if isinstance(label_project_id, dict):
        label_project_id = label_project_id.get("id")
    roles = resolve_lifecycle_labels(
        await _project_label_dictionary(session, label_project_id, timeout=timeout)
    )
    manual_label = roles["manual_unreviewed"]
    reviewed_label = roles["reviewed"]
    before = label_names(case)
    problem = review_precondition(before, manual_label, reviewed_label)
    if problem is not None:
        raise SmokeError("precondition_failed", problem)
    token = version_token(case)
    if token is None:
        raise SmokeError("precondition_failed", f"case {case_id} returned no version token")
    preview = await _call(
        session, REVIEW_TOOL, {"case_id": case_id, "expected_version": token, "dry_run": True}, timeout=timeout
    )
    if preview.get("status") != "dry_run":
        raise SmokeError("gate_failed", f"{REVIEW_TOOL} dry_run answered {preview.get('status')!r}")
    if preview.get("removed") != [manual_label] or preview.get("added") != [reviewed_label]:
        raise SmokeError(
            "gate_failed",
            f"{REVIEW_TOOL} dry_run resolved {preview.get('removed')!r} -> {preview.get('added')!r}, "
            f"expected {manual_label!r} -> {reviewed_label!r}",
        )
    applied = await _call(session, REVIEW_TOOL, {"case_id": case_id, "expected_version": token}, timeout=timeout)
    applied_labels = label_names(applied)
    if applied.get("status") != "verified" or manual_label in applied_labels or reviewed_label not in applied_labels:
        raise SmokeError("gate_failed", f"{REVIEW_TOOL} did not verify the transition for case {case_id}")
    repeated = await _call(
        session, REVIEW_TOOL, {"case_id": case_id, "expected_version": applied.get("version")}, timeout=timeout
    )
    if repeated.get("status") != "no_change":
        raise SmokeError("gate_failed", f"{REVIEW_TOOL} repeat answered {repeated.get('status')!r}, not no_change")
    current = applied.get("version")
    if manual_label in before:
        added = await _call(
            session,
            "testy_case_labels_add",
            {"case_id": case_id, "labels": [manual_label], "expected_version": current},
            timeout=timeout,
        )
        current = added.get("version")
    if reviewed_label not in before:
        removed = await _call(
            session,
            "testy_case_labels_remove",
            {
                "case_id": case_id,
                "labels": [reviewed_label],
                "expected_version": current,
                "confirmation": str(case_id),
            },
            timeout=timeout,
        )
        current = removed.get("version")
    restored = await _call(session, "testy_case_get", {"case_id": case_id}, timeout=timeout)
    after = label_names(restored)
    if after != before:
        raise SmokeError(
            "restore_failed",
            f"case {case_id} was left as {after} instead of {before}; restore it manually before any other change",
            errors=[f"case {case_id}: labels {after}, expected {before}"],
        )
    return {
        "tool": REVIEW_TOOL,
        "case_id": case_id,
        "labels_before": before,
        "labels_after_restore": after,
        "resolved_roles": roles,
        "dry_run": preview.get("status"),
        "applied": applied.get("status"),
        "repeat": repeated.get("status"),
        "restore_actions": restore_actions(before, manual_label, reviewed_label),
        "restored": True,
    }


async def _steps_round_trip(
    session: ClientSession, case_id: int, *, project_id: Any, timeout: float
) -> dict[str, Any]:
    """Проводит обратимое удаление шага и возвращает исходное состояние кейса"""

    case = await _call(session, "testy_case_get", {"case_id": case_id}, timeout=timeout)
    if project_id is not None and str(case.get("project")) != str(project_id):
        raise SmokeError(
            "precondition_failed",
            f"case {case_id} belongs to project {case.get('project')}, not the configured {project_id}",
        )
    problem = steps_precondition(case)
    if problem is not None:
        raise SmokeError("precondition_failed", problem)
    token = version_token(case)
    if token is None:
        raise SmokeError("precondition_failed", f"case {case_id} returned no version token")
    current_version = case.get("version")
    if current_version is None:
        current_version = case.get("current_version")
    if not isinstance(current_version, int) or isinstance(current_version, bool):
        raise SmokeError("precondition_failed", f"case {case_id} returned no integer version to restore")
    before = step_snapshot(case.get("steps"))
    removed_id = before[-1][1]
    patch = {"step_patches": [{"step_id": removed_id, "remove": True}]}
    preview = await _call(
        session,
        UPDATE_TOOL,
        {"case_id": case_id, "patch": patch, "expected_version": token, "dry_run": True},
        timeout=timeout,
    )
    if preview.get("verification_status") != "dry_run":
        raise SmokeError(
            "gate_failed", f"{UPDATE_TOOL} dry_run answered {preview.get('verification_status')!r}"
        )
    marked = ((preview.get("diff") or {}).get("steps") or {}).get("items", {}).get(str(removed_id), {})
    if marked.get("removed") is not True:
        raise SmokeError("gate_failed", f"{UPDATE_TOOL} dry_run did not mark step {removed_id} as removed")
    applied = await _call(
        session,
        UPDATE_TOOL,
        {"case_id": case_id, "patch": patch, "expected_version": token, "confirmation": str(case_id)},
        timeout=timeout,
    )
    if applied.get("verification_status") != "verified":
        raise SmokeError("gate_failed", f"{UPDATE_TOOL} did not verify the removal for case {case_id}")
    removed_case = await _call(session, "testy_case_get", {"case_id": case_id}, timeout=timeout)
    expected_after = [item for item in before if item[1] != removed_id]
    after_removal = step_snapshot(removed_case.get("steps"))
    if after_removal != expected_after or [item[0] for item in after_removal] != list(
        range(1, len(after_removal) + 1)
    ):
        raise SmokeError(
            "gate_failed",
            f"case {case_id} kept steps {after_removal} after removing {removed_id}, expected {expected_after}",
        )
    restored = await _call(
        session,
        VERSION_RESTORE_TOOL,
        {
            "case_id": case_id,
            "version": current_version,
            "expected_version": applied.get("version"),
            "confirmation": str(case_id),
        },
        timeout=timeout,
    )
    if restored.get("verification_status") != "verified":
        raise SmokeError(
            "restore_failed",
            f"case {case_id} was not restored to version {current_version}; restore it manually before any "
            "other change",
        )
    final = await _call(session, "testy_case_get", {"case_id": case_id}, timeout=timeout)
    after_restore = step_snapshot(final.get("steps"))
    if after_restore != before:
        raise SmokeError(
            "restore_failed",
            f"case {case_id} was left with steps {after_restore} instead of {before}; restore it manually "
            "before any other change",
            errors=[f"case {case_id}: steps {after_restore}, expected {before}"],
        )
    return {
        "tool": UPDATE_TOOL,
        "case_id": case_id,
        "steps_before": before,
        "removed_step_id": removed_id,
        "steps_after_removal": after_removal,
        "steps_after_restore": after_restore,
        "dry_run": preview.get("verification_status"),
        "applied": applied.get("verification_status"),
        "restored": True,
    }


async def _probe(session: ClientSession, options: argparse.Namespace, result: dict[str, Any], declared: list[str]) -> None:
    """Выполняет фазы проверки внутри живой MCP-сессии"""

    handshake = await asyncio.wait_for(session.initialize(), options.timeout)
    result["checks"].append("handshake")
    server = getattr(handshake, "server_info", None)
    result["server"] = {
        "name": getattr(server, "name", None),
        "version": getattr(server, "version", None),
        "protocol_version": getattr(handshake, "protocol_version", None),
    }
    result["proof"].append(f"handshake: {result['server']['name']} {result['server']['version']}")
    listed = [tool.name for tool in (await session.list_tools()).tools]
    result["checks"].append("tools_list")
    result["catalog"]["listed"] = len(listed)
    mismatches = catalog_errors(declared, listed)
    if mismatches:
        raise SmokeError("gate_failed", "tools/list does not match the checkout catalog", errors=mismatches)
    result["checks"].append("catalog")
    result["proof"].append(f"tools/list: {len(listed)} tools match the checkout catalog")
    config = await _call(session, "testy_config", {}, timeout=options.timeout)
    result["checks"].append("config")
    result["credentials"]["settings_file"] = config.get("settings_file")
    violation = scope_violation(config.get("settings_file"), options.repo_root)
    if violation is not None:
        raise SmokeError("credential_scope", violation)
    if not config.get("configured"):
        raise SmokeError("configuration_error", configuration_message(config))
    result["proof"].append(f"testy_config: configured project {config.get('project_id')}")
    statuses = await _call(session, READ_TOOL, {}, timeout=options.timeout)
    names = [str(item.get("name")) for item in (statuses or {}).get("results") or []]
    if not names:
        raise SmokeError("gate_failed", f"{READ_TOOL} returned no project statuses")
    result["checks"].append("read")
    result["read"] = {"tool": READ_TOOL, "statuses": len(names)}
    result["proof"].append(f"live read: {READ_TOOL} returned {len(names)} project statuses")
    case_id = options.case_id
    if case_id is not None and not options.allow_write:
        raise SmokeError(
            "needs_authorization",
            f"case {case_id} was named for the write check; pass --allow-write to authorize "
            "the reversible transition and its restore",
        )
    steps_case_id = options.steps_case_id
    if steps_case_id is not None and not options.allow_write:
        raise SmokeError(
            "needs_authorization",
            f"case {steps_case_id} was named for the step removal check; pass --allow-write to authorize "
            "the reversible removal and its restore",
        )
    if options.allow_write:
        if case_id is None and steps_case_id is None:
            raise SmokeError(
                "validation_error",
                "--allow-write needs --case-id or --steps-case-id naming a reversible case",
            )
        if case_id is not None:
            result["write"] = await _review_round_trip(
                session, case_id, project_id=config.get("project_id"), timeout=options.timeout
            )
            result["write"]["authorization"] = f"--allow-write --case-id {case_id}"
            result["checks"].append("write")
            result["proof"].append(
                f"reversible write: {REVIEW_TOOL} case={case_id} dry_run/applied/repeat = "
                f"{result['write']['dry_run']}/{result['write']['applied']}/{result['write']['repeat']}, restored"
            )
        if steps_case_id is not None:
            result["steps_write"] = await _steps_round_trip(
                session, steps_case_id, project_id=config.get("project_id"), timeout=options.timeout
            )
            result["steps_write"]["authorization"] = f"--allow-write --steps-case-id {steps_case_id}"
            result["checks"].append("steps_write")
            result["proof"].append(
                f"reversible step removal: {UPDATE_TOOL} case={steps_case_id} dry_run/applied = "
                f"{result['steps_write']['dry_run']}/{result['steps_write']['applied']}, restored"
            )


def _flatten(error: BaseException) -> str:
    """Возвращает читаемое сообщение для одиночного исключения или группы anyio"""

    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_flatten(item) for item in error.exceptions)
    return f"{type(error).__name__}: {error}"


async def run_smoke(options: argparse.Namespace) -> dict[str, Any]:
    """Выполняет проверку и возвращает машиночитаемый результат"""

    repo_root = options.repo_root
    result: dict[str, Any] = {
        "status": "blocked",
        "code": None,
        "message": None,
        "mcp_smoke": "blocked",
        "checks": [],
        "server": None,
        "catalog": {"declared": 0, "listed": 0},
        "credentials": {"source": None, "settings_file": None},
        "read": None,
        "write": None,
        "steps_write": None,
        "proof": [],
        "errors": [],
    }
    try:
        declared = [item["name"] for item in skill_gate.collect_tool_catalog(repo_root)]
        result["catalog"]["declared"] = len(declared)
        settings_path, source = resolve_credential_source(
            repo_root=repo_root,
            environ=dict(os.environ),
            explicit_env_file=options.env_file,
            home_path=options.home_config,
            fallback_path=missing_settings_path(),
        )
        result["credentials"]["source"] = source
    except SmokeError as error:
        result["code"] = error.code
        result["message"] = error.message
        result["errors"] = error.errors or [error.message]
        return result
    child_env = smoke_environment({**os.environ, ENV_FILE_NAME: str(settings_path)})
    params = StdioServerParameters(command=sys.executable, args=["-m", "testy_mcp.server", "--debug-dev"], env=child_env)
    failure: SmokeError | None = None
    try:
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            try:
                await _probe(session, options, result, declared)
            except SmokeError as error:
                failure = error
            except asyncio.TimeoutError:
                failure = SmokeError(
                    "timeout", f"the MCP session did not answer within {options.timeout} seconds"
                )
    except SmokeError as error:
        failure = error
    except BaseException as error:
        failure = SmokeError("gate_failed", f"the MCP session failed: {_flatten(error)}")
    if failure is not None:
        result["code"] = failure.code
        result["message"] = failure.message
        result["errors"] = failure.errors or [failure.message]
        return result
    result["status"] = "verified"
    result["code"] = None
    result["message"] = None
    result["mcp_smoke"] = "verified"
    return result



def build_parser() -> argparse.ArgumentParser:
    """Собирает разбор аргументов командной строки"""

    parser = argparse.ArgumentParser(description="Verify the live Testy MCP surface without storing credentials")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--env-file", default=None, help="settings file outside the repository")
    parser.add_argument("--case-id", type=int, default=None)
    parser.add_argument("--steps-case-id", type=int, default=None)
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--timeout", type=float, default=60.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Запускает проверку и печатает один JSON-объект"""

    options = build_parser().parse_args(argv)
    options.repo_root = Path(options.repo_root).resolve()
    options.home_config = Path(
        os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    ) / "testy" / "plugin.env"
    if options.case_id is None:
        raw_case_id = os.environ.get(SMOKE_CASE_ID_ENV)
        if raw_case_id and raw_case_id.isdigit():
            options.case_id = int(raw_case_id)
    if options.steps_case_id is None:
        raw_steps_case_id = os.environ.get(STEPS_CASE_ID_ENV)
        if raw_steps_case_id and raw_steps_case_id.isdigit():
            options.steps_case_id = int(raw_steps_case_id)
    if options.timeout <= 0:
        print(json.dumps({"status": "blocked", "code": "validation_error", "message": "--timeout must be positive"}))
        return 1
    try:
        result = asyncio.run(run_smoke(options))
    except SmokeError as error:
        result = {
            "status": "blocked",
            "code": error.code,
            "message": error.message,
            "mcp_smoke": "blocked",
            "checks": [],
            "errors": error.errors or [error.message],
        }
    print(json.dumps(result, ensure_ascii=False, sort_keys=False))
    return 0 if result.get("status") == "verified" else 1


if __name__ == "__main__":
    sys.exit(main())
