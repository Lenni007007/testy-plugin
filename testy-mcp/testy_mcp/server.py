#!/usr/bin/env python3
"""Предоставляет безопасные предметные операции Testy через локальный STDIO MCP-сервер"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager, suppress
from contextvars import copy_context
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version as package_version
from os import environ, getenv
from typing import Any

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server import Server, stdio
from mcp.shared.exceptions import MCPError

from testy_mcp import _configure as configure
from testy_mcp import _log
from testy_mcp import _progress as progress
from testy_mcp import _transport as transport
from testy_mcp._service import CASE_LIST_FIELDS, CASE_MUTABLE_FIELDS, CASE_STATS_GROUPS, TestyService
from testy_mcp._transport import TestyConfig, TestyError, load_project_env


PROCESS_SECRETS = {name: getenv(name) for name in ("TESTY_PASSWORD", "TESTY_API_TOKEN") if getenv(name)}
load_project_env(export_auxiliary=False)

INSTRUCTIONS = (
    "This server is the sole supported Testy interface; direct HTTP and compatibility fallbacks are prohibited. "
    "LANGUAGE: every user-facing sentence you write for this plugin is Russian. Tool payloads, identifiers, field "
    "names, commands, paths and tool results stay as they are; only your prose is Russian. The `first_message` and "
    "`help` values already come in Russian, so relay them verbatim instead of translating or paraphrasing them. "
    "SETUP, FIRST MESSAGE: on the first user turn about Testy, call `testy_config` first. Open with its "
    "`first_message` verbatim. If `configured` is false, briefly explain what the plugin is for when the user "
    "is getting started, relay `help` verbatim only for manual file setup, and stop ordinary work. "
    "For local setup even when unconfigured, "
    "use testy-admin. For stands, settings or diagnostics call testy_admin; a bare testy-admin invocation "
    "also opens administration, not the account list. Report opening only when opened is true and always "
    "return browser_url and how verbatim. "
    "For a new account call testy_account_add without arguments and show the one-use "
    "browser link. The user enters all fields there, never send credentials through chat or MCP. "
    "Check `pinned_to_dev_url` and `debug_dev` before "
    "using Testy data. If either is true, stop ordinary work: DEV is only for explicit MCP debugging, never "
    "evidence about production cases. Never switch instances or reuse case IDs across instances. "
    "Otherwise verify the intended working instance and project; the application under test may use a different stand. "
    "\n\nЗнакомство с Testy: после установки или на вопросы «что умеет плагин?», «что дальше?» и «как начать?» "
    "используй MCP-промпт `testy-onboarding` из меню команд клиента или одноимённый скилл, если промптов нет. "
    "Предложи один конкретный первый шаг. На просьбу «открой админку» используй промпт `testy-admin` "
    "или инструмент `testy_admin`.\n\n"
    "Don't give a tour on ordinary Testy requests. A complete "
    "configuration is not proof of live access: confirm access only after a successful live read. "
    "When a configuration_error includes a `help` field, relay it verbatim and stop. The user changes the "
    "settings, not the agent. "
    "PROFILE: the default catalog is `core`, the QA subset; `testy_config` reports the active "
    "`profile` and `tool_count`, and a tool outside it answers `unsupported`. Do not tell the user an "
    "operation is missing from the plugin before checking the profile: `TESTY_MCP_PROFILE=full` "
    "exposes the whole catalog. "
    "ACCESS MODE: when `testy_config` reports `access: read`, this session cannot change Testy. Write tools "
    "are not declared and are refused with read_only; do not craft a workaround, and tell the user the switch "
    "is TESTY_MCP_ACCESS in the settings file. "
    "Safety rules: never replace plan membership when asked to add cases; "
    "read the current resource before every write; for plan membership writes pass its complete case ID snapshot; "
    "verify every write by "
    "reading it again; comments belong to a plan-test record, not a testcase; "
    "do not download attachment binaries; never expose credentials. Use "
    "pagination for large plans. "
    "Archive, version restore, step removal, and label removal require an expected "
    "version and confirmation equal to the resource ID; the exceptions are "
    "testy_autotest_metadata_sync, which may remove only the project label resolved as "
    "the manual_unreviewed role, gated by the required replace_status_new boolean and its own immediate "
    "fresh-read concurrency check, and testy_case_review_finish, which may remove only that same "
    "role, gated by the required expected_version of the case it re-reads. "
    "Lifecycle labels are semantic roles resolved from the full project-scoped label dictionary: "
    "automation candidates are exactly auto or status:auto, manual_unreviewed candidates are exactly "
    "new or status:new, and reviewed candidates are exactly rev or status:rev. Missing or ambiguous "
    "role matches fail closed; no universal label prefix is assumed. "
    "Plan membership writes require the complete "
    "expected case ID list and confirmation equal to the plan ID. "
    "Result statuses are written through the project's shared status dictionary: pass a project status name or "
    "number to testy_result_create, testy_result_update, or testy_plan_test_status_set, and an unknown status is "
    "rejected with the list of available project statuses. Never infer apply_to_steps. On needs_confirmation ask once: "
    "«Проставить статус тесткейсу и всем шагам внутри?» Offer «Кейсу и всем шагам» (true), «Только тесткейсу» "
    "(false), «Отмена». Use native single choice (OMP: functions.ask) with no preselected answer, or ask in chat "
    "if unavailable. Repeat the same call with apply_to_steps only after a choice. Cancel or empty: stop. "
    "Unsupported Testy operations are "
    "rejected rather than guessed. "
    "Output size: prefer the native MCP call over a host shell command for any list whose payload can "
    "exceed about 32 KB (page_size above roughly 20 on cases with long text); a host that mounts tools as "
    "commands may fold a larger stdout and insert its truncation notice inside the stream, which breaks "
    "JSON parsing. Keep pages small, project fields with `fields`, and read the structured result instead. "
    "Concurrency: expected_version, expected_name, and the membership snapshots are checked against a fresh read "
    "immediately before the write, but Testy offers no conditional request, so two writes that pass that check "
    "within the same window both land. Treat these guards as drift detection between your read and your write, "
    "not as a distributed lock: never run two writers on the same resource, and re-read after every write."
)


PROFILES = ("full", "core")
# `core` is the default catalog: a fresh install should not hand the model 142 tools it will
# never use. `full` stays one variable away for the integrations that need every operation.
DEFAULT_PROFILE = "core"
FULL_PROFILE = "full"
PROFILE_ENV_NAME = "TESTY_MCP_PROFILE"
# Параллельные чтения ограничены: Testy — не наш сервис, и обрушивать его пачкой
# запросов из одного вызова нельзя.
READ_CONCURRENCY = 4

# Core profile: the tools the five consumer skills need, plus the
# capabilities/config/coverage/review/hierarchy/lifecycle-restore entries and the members,
# attribute, and additive plan-write operations a consumer skill needs. The literal is checked by
# tests/test_server.py.
CORE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "testy_attachment_delete",
        "testy_attachment_get",
        "testy_attachment_list",
        "testy_attachment_upload",
        "testy_attribute_create",
        "testy_automation_coverage",
        "testy_autotest_metadata_sync",
        "testy_capabilities",
        "testy_case_add_to_plans",
        "testy_case_archive",
        "testy_case_copy",
        "testy_case_create",
        "testy_case_delete",
        "testy_case_get",
        "testy_case_history",
        "testy_case_labels_add",
        "testy_case_labels_remove",
        "testy_case_list",
        "testy_case_restore",
        "testy_case_review_finish",
        "testy_case_search",
        "testy_case_snapshot",
        "testy_case_stats",
        "testy_case_tests",
        "testy_case_update",
        "testy_case_update_batch",
        "testy_case_version_restore",
        "testy_comment_create",
        "testy_comment_delete",
        "testy_comment_get",
        "testy_comment_list",
        "testy_comment_update",
        "testy_admin",
        "testy_account_add",
        "testy_account_list",
        "testy_account_use",
        "testy_config",
        "testy_overview",
        "testy_label_get",
        "testy_label_list",
        "testy_plan_cases_add",
        "testy_plan_cases_remove",
        "testy_plan_cases_replace",
        "testy_plan_create",
        "testy_plan_delete",
        "testy_plan_get",
        "testy_plan_list",
        "testy_plan_statuses",
        "testy_plan_test_get",
        "testy_plan_test_resolve_case",
        "testy_plan_test_status_set",
        "testy_plan_tests_list",
        "testy_plan_tree",
        "testy_project_members",
        "testy_result_create",
        "testy_result_delete",
        "testy_result_get",
        "testy_result_list",
        "testy_result_update",
        "testy_review_bundle",
        "testy_status_list",
        "testy_suite_create",
        "testy_suite_delete",
        "testy_suite_list",
        "testy_test_results_union",
        "testy_test_update",
        "testy_user_list",
    }
)


def select_tools(profile: str, access: str = transport.ACCESS_WRITE) -> tuple[types.Tool, ...]:
    """Строит каталог инструментов выбранного профиля один раз на процесс

    Режим доступа сужает каталог до инструментов с `readOnlyHint=true`: в режиме
    `read` изменяющий инструмент не объявляется вовсе, поэтому агент не может
    выбрать его по ошибке. Проверка в диспетчере и в транспорте остаётся второй
    линией защиты на случай прямого вызова по имени.

    Каталог из 142 описаний собирается дорого, а меняется только при смене профиля
    или режима, поэтому результат кэшируется и отдаётся неизменяемым: вызывающий не
    может испортить общий кэш.
    """

    if profile not in PROFILES:
        raise TestyError(
            "validation_error",
            f"Unknown Testy MCP profile: {profile}. Use one of: {', '.join(PROFILES)}",
            operation="profile",
        )
    return _select_tools(profile, access)


@lru_cache(maxsize=len(PROFILES) * len(transport.ACCESS_MODES))
def _select_tools(profile: str, access: str) -> tuple[types.Tool, ...]:
    """Возвращает закэшированный каталог: только чистое подмножество полного списка"""

    tools = tool_definitions()
    if profile != FULL_PROFILE:
        unknown = sorted(CORE_TOOL_NAMES - {tool.name for tool in tools})
        if unknown:
            raise TestyError(
                "configuration_error",
                f"Core profile names are missing from the catalog: {', '.join(unknown)}",
                operation="profile",
            )
        tools = tuple(tool for tool in tools if tool.name in CORE_TOOL_NAMES)
    if access == transport.ACCESS_READ:
        tools = tuple(tool for tool in tools if tool.annotations and tool.annotations.read_only_hint)
    return tools


def resolve_profile(cli_profile: str | None = None) -> str:
    """Выбирает профиль: явный аргумент, затем непустая переменная окружения, затем core"""

    if cli_profile is not None:
        return cli_profile
    value = (getenv(PROFILE_ENV_NAME) or "").strip()
    return value or DEFAULT_PROFILE


def resolve_access(cli_access: str | None = None) -> str:
    """Выбирает режим доступа: явный аргумент, файл или окружение, затем write

    Неизвестное значение в файле даёт `read` через `TestyConfig.access`, поэтому
    опечатка никогда не открывает записи. Явный `--access` проверяется при старте.
    """

    if cli_access is not None:
        return cli_access
    return TestyConfig.from_env().access


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """Собирает закрытую схему аргументов MCP-инструмента"""

    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


ID = {"type": "integer", "minimum": 1}
APPLY_TO_STEPS = {
    "type": "boolean",
    "description": "True for the case and all steps, false for the case only. Omit unless explicitly chosen. "
    "Do not combine with steps_results. On needs_confirmation ask the returned question with its choices; "
    "stop on cancellation or an empty answer.",
}
PAGE = {"type": "integer", "minimum": 1, "default": 1}
PAGE_SIZE = {"type": "integer", "minimum": 1, "maximum": 200, "default": 100}
VERSION = {"oneOf": [{"type": "string"}, {"type": "integer"}]}
# Every successful tool answer is `{ok: true, data, meta}`; a host validates
# `structuredContent` against this schema for a non-error result only.
SUCCESS_ENVELOPE_SCHEMA = {
    "type": "object",
    "required": ["ok", "data", "meta"],
    "properties": {
        "ok": {"const": True},
        "data": {},
        "meta": {"type": "object"},
    },
}
REVIEW_DEFAULTS = {
    "max_cases": 100,
    "max_history_per_case": 20,
    "max_comments_per_test": 50,
}

_STEP_PATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "step_id": ID,
        "patch": {
            "type": "object",
            "description": "Fields to merge into the step: name, scenario, expected, sort_order, and attachments as a list of positive attachment ids.",
        },
        "remove": {
            "type": "boolean",
            "default": False,
            "description": "Delete the step; requires confirmation equal to case_id and cannot be combined with patch or attachments.",
        },
        "attachments": {
            "oneOf": [
                {"type": "string", "enum": ["preserve", "clear"]},
                {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "enum": ["replace"]},
                        "ids": {"type": "array", "items": ID},
                    },
                    "required": ["mode", "ids"],
                    "additionalProperties": False,
                },
            ]
        },
    },
    "required": ["step_id"],
    "anyOf": [
        {"required": ["patch"]},
        {"properties": {"remove": {"const": True}}, "required": ["remove"]},
    ],
    "additionalProperties": False,
}


def _case_patch_properties() -> dict[str, Any]:
    """Собирает закрытый набор полей патча кейса из сервисного контракта CASE_MUTABLE_FIELDS"""

    properties: dict[str, Any] = {
        "name": {"type": ["string", "null"]},
        "suite": {"type": ["integer", "string", "object", "null"]},
        "setup": {"type": ["string", "null"]},
        "scenario": {"type": ["string", "null"]},
        "expected": {"type": ["string", "null"]},
        "teardown": {"type": ["string", "null"]},
        "estimate": {"type": ["number", "string", "null"]},
        "description": {"type": ["string", "null"]},
        "is_steps": {"type": "boolean"},
        "is_archive": {"type": "boolean"},
        "attributes": {
            "type": "object",
            "description": "Full replacement map {custom_attribute_name: value}; for type=0 values are strings or numbers. Attribute names must exist in the project dictionary.",
        },
        "attachments": {
            "type": "array",
            "description": "Replace the case attachments with these ids; `clear` may delete the attachment resource upstream.",
        },
        "labels": {"type": "array", "description": "Replace the case labels with these names or ids from the project dictionary."},
        "steps": {
            "type": "array",
            "description": "Full replacement list: include every existing step with its id, existing ids must stay, and an entry without id appends a new step.",
        },
        "auto_name": {"type": ["string", "null"]},
        "step_patches": {"type": "array", "minItems": 1, "items": _STEP_PATCH_SCHEMA},
    }
    missing = sorted(CASE_MUTABLE_FIELDS - set(properties))
    if missing:
        raise RuntimeError(f"Case patch schema misses mutable fields: {', '.join(missing)}")
    return properties


def _case_patch_schema() -> dict[str, Any]:
    """Собирает закрытую схему патча кейса, общую для одиночного и пакетного обновления"""

    return {"type": "object", "properties": _case_patch_properties(), "additionalProperties": False}


def _configured_project_id(service: TestyService) -> int | None:
    """Возвращает project id из разрешённой конфигурации сервиса, не догадываясь по данным ответа"""

    settings = getattr(service, "config", None)
    if callable(settings):
        try:
            resolved = settings()
        except Exception:
            resolved = None
        if isinstance(resolved, dict) and resolved.get("project_id") is not None:
            return resolved["project_id"]
    client_config = getattr(getattr(service, "client", None), "config", None)
    return getattr(client_config, "project_id", None)


def tool_title(name: str) -> str:
    """Строит человекочитаемое имя инструмента из программного

    Хосты показывают `title` в списке инструментов и в подтверждениях, поэтому он
    выводится из имени один раз и одинаково у всех инструментов: расхождение имён
    руками неизбежно разъехалось бы с каталогом.
    """

    words = name.removeprefix("testy_").split("_")
    return " ".join([words[0].capitalize(), *words[1:]])


def _tool(
    name: str,
    description: str,
    schema: dict[str, Any],
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
) -> types.Tool:
    """Создаёт описание MCP-инструмента с аннотациями безопасности и схемой ответа"""

    return types.Tool(
        name=name,
        title=tool_title(name),
        description=description,
        inputSchema=schema,
        # Declared so a host validates every successful response against the envelope it
        # actually gets. `data` stays open: its shape is per operation and per upstream
        # payload, and a wrong projection there would reject correct answers. Error
        # results keep `isError=true`, which hosts do not validate against this schema.
        outputSchema=SUCCESS_ENVELOPE_SCHEMA,
        annotations=types.ToolAnnotations(
            readOnlyHint=read_only,
            destructiveHint=destructive,
            idempotentHint=idempotent,
            openWorldHint=open_world,
        ),
    )


def _validate_arguments(name: str, arguments: dict[str, Any], tools: Sequence[types.Tool]) -> None:
    """Проверяет аргументы вызова по объявленной схеме инструмента

    Отказ обязан называть поле и правило: иначе агент видит только «не совпало со
    схемой» и вынужден угадывать, какой аргумент поправить, а чужие значения он
    придумать не может. Первая ошибка идёт в сообщение, полный список — в `data`.
    """

    selected = next((tool for tool in tools if tool.name == name), None)
    if selected is None:
        raise TestyError("unsupported", "Tool is not supported by this Testy capability matrix", operation=name)
    if name == "testy_review_bundle":
        has_plan_test = "plan_test_id" in arguments
        has_case = "case_id" in arguments
        if has_plan_test == has_case:
            raise TestyError(
                "validation_error",
                "Provide exactly one of plan_test_id or case_id",
                operation=name,
            )
    errors = sorted(Draft202012Validator(selected.input_schema).iter_errors(arguments), key=lambda item: list(item.path))
    if not errors:
        return
    if name == "testy_account_add":
        raise TestyError("validation_error", "Проверьте поля аккаунта. Пароль или токен вводите только в терминале", operation=name)
    described = [_describe_schema_error(error) for error in errors]
    raise TestyError(
        "validation_error",
        f"Tool arguments do not match the declared schema: {described[0]}",
        operation=name,
        data={"errors": described},
    )


def _describe_schema_error(error: Any) -> str:
    """Печатает путь аргумента и нарушенное правило ошибки схемы"""

    path = ".".join(str(part) for part in error.path) or "arguments"
    if error.validator == "required":
        missing = [str(name) for name in error.validator_value if name not in error.instance]
        return f"{path}: missing required {', '.join(missing)}"
    if error.validator == "additionalProperties":
        allowed = set((error.schema.get("properties") or {}))
        extra = sorted(set(error.instance) - allowed) if isinstance(error.instance, dict) else []
        return f"{path}: unsupported {', '.join(extra)}"
    return f"{path}: {error.message}"


ACCOUNT_FIELDS: dict[str, Any] = {
    "alias": {"type": "string", "title": "Имя аккаунта (латиница, цифры, точка, дефис, подчёркивание)"},
    "url": {"type": "string", "format": "uri", "title": "Адрес Testy"},
    "stand": {"type": "string", "title": "Имя сохранённого стенда вместо адреса"},
    "project_id": {"type": "string", "title": "Номер проекта"},
    "auth": {"type": "string", "enum": ["password", "token"], "title": "Способ входа"},
    "username": {"type": "string", "title": "Логин (оставьте пустым для токена)"},
    "access": {"type": "string", "enum": ["write", "read"], "default": "write", "title": "Доступ"},
}





@lru_cache(maxsize=1)
def tool_definitions() -> tuple[types.Tool, ...]:
    """Возвращает подтверждённый набор MCP-инструментов и их схемы

    Список из 142 описаний со схемами строится один раз: `list_tools` и
    `select_tools` вызываются на каждое соединение хоста, и пересборка каталога
    была чистой работой без результата.
    """

    list_schema = _schema({"project_id": ID, "page": PAGE, "page_size": PAGE_SIZE})
    return (
        _tool(
            "testy_capabilities",
            "List operations confirmed by the configured Testy integration.",
            _schema({}),
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "testy_test_run_list",
            "List one page of Testy test runs of a project. `plan_id` and `test_id` filter the page; "
            "`add_tests_count` makes upstream annotate how many tests could still be added.",
            _schema(
                {
                    "project_id": ID,
                    "plan_id": ID,
                    "test_id": ID,
                    "add_tests_count": {"type": "boolean", "default": False},
                    "page": PAGE,
                    "page_size": PAGE_SIZE,
                }
            ),
            read_only=True,
        ),
        _tool(
            "testy_test_run_get",
            "Get one Testy test run: id, name, status, project, and timestamps.",
            _schema({"run_id": ID}, ["run_id"]),
            read_only=True,
        ),
        _tool(
            "testy_test_run_create",
            "Create a test run. The name is checked against the runs of the project first, so a duplicate "
            "fails with `conflict` before any write; the created run is then read back and verified. "
            "`add_to_existing_run` reuses the run with that name instead of failing.",
            _schema(
                {
                    "payload": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "project": ID,
                            "status": {"type": "integer"},
                            "included_tests": {"type": "array", "items": ID},
                            "included_plans": {"type": "array", "items": ID},
                            "excluded_tests": {"type": "array", "items": ID},
                            "excluded_plans": {"type": "array", "items": ID},
                            "select_all": {"type": "boolean"},
                            "filter_conditions": {"type": "object"},
                            "add_to_existing_run": {"type": "boolean"},
                        },
                        "required": ["name"],
                    }
                },
                ["payload"],
            ),
        ),
        _tool(
            "testy_test_run_rename",
            "Rename a test run after checking that it still carries `expected_name`. With "
            "`merge_on_conflict` a name already used in the project merges the run away instead of failing, "
            "and the result then reports `partial_mutation` with the `merged_into` run id.",
            _schema(
                {
                    "run_id": ID,
                    "name": {"type": "string", "minLength": 1},
                    "expected_name": {"type": "string", "minLength": 1},
                    "merge_on_conflict": {"type": "boolean", "default": False},
                    "plan_id": ID,
                    "include_descendants": {"type": "boolean", "default": False},
                },
                ["run_id", "name", "expected_name"],
            ),
        ),
        _tool(
            "testy_test_run_add_tests",
            "Add tests to a test run. `payload` is the upstream selection (select_all or included_tests/"
            "included_plans with optional exclusions); `expected_tests_count` is the complete current count "
            "of the run and a mismatch fails with `conflict` before any write; `confirmation` must equal the "
            "run id. The count is read from the run list, because no route exposes run membership.",
            _schema(
                {
                    "run_id": ID,
                    "payload": {"type": "object"},
                    "expected_tests_count": {"type": "integer", "minimum": 0},
                    "confirmation": {"type": "string"},
                },
                ["run_id", "payload", "expected_tests_count", "confirmation"],
            ),
        ),
        _tool(
            "testy_test_run_remove_tests",
            "Remove tests from a test run. `dry_run` is required: true returns the preview from "
            "`/remove-tests-preview/` and changes nothing; false requires `confirmation` equal to the run id, "
            "re-checks `expected_tests_count`, and verifies the resulting count against the preview length.",
            _schema(
                {
                    "run_id": ID,
                    "payload": {"type": "object"},
                    "expected_tests_count": {"type": "integer", "minimum": 0},
                    "dry_run": {"type": "boolean"},
                    "confirmation": {"type": "string"},
                },
                ["run_id", "payload", "expected_tests_count", "dry_run"],
            ),
        ),
        _tool(
            "testy_test_run_delete",
            "Delete a test run. `dry_run` is required: true returns the preview from "
            "`/delete/preview/` and changes nothing; false requires `confirmation` equal to the run id and "
            "verifies the run is gone afterwards. The default run of a project is refused with `conflict` "
            "before the call, because upstream refuses to delete it.",
            _schema(
                {
                    "run_id": ID,
                    "dry_run": {"type": "boolean"},
                    "confirmation": {"type": "string"},
                },
                ["run_id", "dry_run"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_case_add_to_plans",
            "Add the selected cases of one project to one test plan without replacing its membership. `payload` "
            "carries `project`, `current_suite` and `included_cases`, the case ids to add; Testy requires "
            "`current_suite`, and it must be the suite those ids are selected from, so cases of several suites "
            "need one call per suite. "
            "`expected_case_ids` must be the complete current case id list of the plan and `confirmation` "
            "must equal the plan id; an archived case fails with `validation_error` before the call. An empty "
            "`included_cases` without `select_all` is refused, because upstream treats it as the whole suite. With "
            "`include_suite_tree` the upstream tree route is used, so whole suites can be selected.",
            _schema(
                {
                    "plan_id": ID,
                    "payload": {"type": "object"},
                    "expected_case_ids": {"type": "array", "items": ID},
                    "confirmation": {"type": "string"},
                    "include_suite_tree": {"type": "boolean", "default": False},
                },
                ["plan_id", "payload", "expected_case_ids", "confirmation"],
            ),
        ),
        _tool(
            "testy_case_bulk_copy",
            "Copy the selected cases to another suite or project with the upstream bulk route. `payload` "
            "carries `project`, `current_suite`, `included_cases` (the case ids to copy), `dst_project` and "
            "`dst_suite`, and upstream refuses a payload that misses them. An empty `included_cases` without "
            "`select_all` is refused here, because upstream would copy the whole current suite. Each copy is read "
            "back, and for explicitly listed `included_cases` the result maps the source id onto the copy when the "
            "names are unique; ambiguous sources are reported in `unmapped_source_ids`.",
            _schema(
                {
                    "payload": {"type": "object"},
                    "include_suite_tree": {"type": "boolean", "default": False},
                },
                ["payload"],
            ),
        ),
        _tool(
            "testy_suite_copy",
            "Copy one suite, optionally into another project or under another parent, and read every copy back. "
            "`confirmation` must equal the suite id.",
            _schema(
                {
                    "suite_id": ID,
                    "confirmation": {"type": "string"},
                    "dst_parent_id": ID,
                    "dst_project_id": ID,
                    "new_name": {"type": "string", "minLength": 1},
                },
                ["suite_id", "confirmation"],
            ),
        ),
        _tool(
            "testy_plan_test_bulk_update",
            "Bulk update of plan-test records. `payload` must name `project` and `plan_id`; selection keys such as "
            "`select_all` or `included_tests` are forwarded to upstream without local key validation, and a "
            "record already in the target plan is refused there as `conflicting_tests`. `dry_run` is required: "
            "true returns the preview and changes nothing; false needs `confirmation` equal to the `plan_id`.",
            _schema(
                {
                    "payload": {"type": "object"},
                    "dry_run": {"type": "boolean"},
                    "confirmation": {"type": "string"},
                    "include_suite_tree": {"type": "boolean", "default": False},
                },
                ["payload", "dry_run"],
            ),
        ),
        _tool(
            "testy_attribute_list",
            "List the custom attributes of a project with their type, choices, and the content types they apply to. `type` is returned as the upstream numeric type code (for example 0 or 1), not a display-name string. The response `data` is the upstream array of attributes itself: there is no `results` wrapper and no total, while `meta.next_page` stays null.",
            _schema({"project_id": ID}),
            read_only=True,
        ),
        _tool(
            "testy_attribute_content_types",
            "List the content types a custom attribute can be attached to.",
            _schema({}),
            read_only=True,
        ),
        _tool(
            "testy_attribute_create",
            "Create a custom attribute. The name is checked against the project dictionary first, so a duplicate "
            "fails with `conflict` before any write; the attribute is then read back and verified. The upstream "
            "payload uses an integer `type` id (for example `0`, not a string); for the current type=0 contract, "
            "case.attributes values are scalar strings or numbers keyed by custom attribute name, and empty "
            "`choices` means free input. Other numeric type meanings are upstream-defined and not inferred here. "
            "`applied_to.<content_type>` entries are object-valued objects such as `{is_required: bool, is_active: bool, suite_ids: [id]}`; "
            "a boolean `applied_to.<content_type>` value is invalid.",
            _schema(
                {
                    "payload": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "project": ID,
                            "type": {
                                "type": "integer",
                                "minimum": 0,
                                "description": "Upstream numeric attribute type id, for example 0; not a string.",
                            },
                            "choices": {"type": "array", "items": {"type": "string"}},
                            "applied_to": {
                                "type": "object",
                                "description": "Map content types to {is_required, is_active, suite_ids} objects.",
                            },
                        },
                        "required": ["name", "type", "applied_to"],
                    }
                },
                ["payload"],
            ),
        ),
        _tool(
            "testy_attribute_update",
            "Update a custom attribute after checking that it still carries `expected_name`; the resource exposes "
            "no version field, so the read name is the concurrency token. The updated attribute is read back.",
            _schema(
                {
                    "attribute_id": ID,
                    "patch": {"type": "object"},
                    "expected_name": {"type": "string", "minLength": 1},
                },
                ["attribute_id", "patch", "expected_name"],
            ),
        ),
        _tool(
            "testy_attribute_delete",
            "Delete a custom attribute; the caller needs upstream `delete_customattribute` permission, confirmation must equal "
            "attribute_id, and the attribute must be gone afterwards.",
            _schema(
                {"attribute_id": ID, "confirmation": {"type": "string"}},
                ["attribute_id", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_result_attributes_clear",
            "Delete the results of a plan whose attribute `attribute_name` equals `attribute_value`. `dry_run` is "
            "required: true counts the affected records locally, because upstream exposes no preview route; false "
            "requires `confirmation` equal to the plan id and re-checks that no affected result is left.",
            _schema(
                {
                    "plan_id": ID,
                    "attribute_name": {"type": "string", "minLength": 1},
                    "attribute_value": {"type": "string"},
                    "dry_run": {"type": "boolean"},
                    "confirmation": {"type": "string"},
                    "max_tests": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                },
                ["plan_id", "attribute_name", "attribute_value", "dry_run"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_notification_list",
            "List one page of the notifications of the signed-in account, newest first, with `unread`, `actor`, "
            "`timestamp`, `timeago`, and `message`.",
            _schema({"page": PAGE, "page_size": PAGE_SIZE}),
            read_only=True,
        ),
        _tool(
            "testy_notification_settings",
            "List the notification settings of the account: every action code with its verbose name and whether "
            "it is enabled. The response exposes `action_code`, `verbose_name`, and `enabled`, not the backend "
            "setting id required by some write routes.",
            _schema({}),
            read_only=True,
        ),
        _tool(
            "testy_notification_mark_as",
            "Mark notifications read or unread. Idempotent for an explicit non-empty `notification_ids` list; "
            "omitting the ids does not provide a reliable all-notifications mode because upstream may require the "
            "non-empty id list.",
            _schema(
                {
                    "unread": {"type": "boolean"},
                    "notification_ids": {"type": "array", "items": ID},
                },
                ["unread"],
            ),
            idempotent=True,
        ),
        _tool(
            "testy_notification_enable",
            "Enable the named notification action codes and read the settings back to prove the new state.",
            _schema({"settings": {"type": "array", "items": {"type": "string"}, "minItems": 1}}, ["settings"]),
        ),
        _tool(
            "testy_notification_disable",
            "Disable notification settings by forwarding `settings` unchanged to upstream and reading the settings "
            "back. This tool does not resolve action codes to backend setting ids.",
            _schema({"settings": {"type": "array", "items": {"type": "string"}, "minItems": 1}}, ["settings"]),
        ),
        _tool(
            "testy_me_get",
            "Get the profile of the signed-in Testy account.",
            _schema({}),
            read_only=True,
        ),
        _tool(
            "testy_me_update",
            "Update the profile of the signed-in account. Only `first_name` and `last_name` are accepted: email, "
            "activation flags, superuser flags, passwords, and avatars are refused with `validation_error` before "
            "any request, and the profile is read back afterwards.",
            _schema(
                {
                    "patch": {
                        "type": "object",
                        "properties": {
                            "first_name": {"type": "string"},
                            "last_name": {"type": "string"},
                        },
                        "additionalProperties": False,
                    }
                },
                ["patch"],
            ),
        ),
        _tool(
            "testy_me_config_get",
            "Get the UI configuration of the signed-in account.",
            _schema({}),
            read_only=True,
        ),
        _tool(
            "testy_me_config_update",
            "Patch the UI configuration of the signed-in account with the given object; the stored configuration "
            "is returned as upstream answers it.",
            _schema({"patch": {"type": "object"}}, ["patch"]),
        ),
        _tool(
            "testy_role_create",
            "Create a Testy role with the given permission ids; the role is read back and verified. The caller "
            "still needs the upstream `add_role` permission; capability listing does not grant that permission.",
            _schema(
                {
                    "name": {"type": "string", "minLength": 1},
                    "permissions": {"type": "array", "items": ID},
                },
                ["name", "permissions"],
            ),
        ),
        _tool(
            "testy_role_update",
            "Update a role after checking that it still carries `expected_name`; the role is read back.",
            _schema(
                {
                    "role_id": ID,
                    "patch": {"type": "object"},
                    "expected_name": {"type": "string", "minLength": 1},
                },
                ["role_id", "patch", "expected_name"],
            ),
        ),
        _tool(
            "testy_role_delete",
            "Delete a role; confirmation must equal role_id and the role must be gone afterwards.",
            _schema({"role_id": ID, "confirmation": {"type": "string"}}, ["role_id", "confirmation"]),
            destructive=True,
        ),
        _tool(
            "testy_role_assign",
            "Assign roles of a project to one user. `mode` is `add` for the POST semantics and `replace` for the PUT "
            "semantics; `expected_member_snapshot` is the complete user id list of the project and `confirmation` "
            "must equal the project id. The resulting roles are read back.",
            _schema(
                {
                    "project_id": ID,
                    "user_id": ID,
                    "roles": {"type": "array", "items": ID, "minItems": 1},
                    "mode": {"type": "string", "enum": ["add", "replace"], "default": "add"},
                    "expected_member_snapshot": {"type": "array", "items": ID},
                    "confirmation": {"type": "string"},
                },
                ["project_id", "user_id", "roles", "expected_member_snapshot", "confirmation"],
            ),
        ),
        _tool(
            "testy_role_unassign",
            "Remove the roles of one user in a project. `dry_run` is required: true reports the roles that would be "
            "removed (upstream has no preview route); false requires `confirmation` equal to the project id and "
            "verifies that the user carries no roles afterwards.",
            _schema(
                {
                    "project_id": ID,
                    "user_id": ID,
                    "dry_run": {"type": "boolean"},
                    "confirmation": {"type": "string"},
                },
                ["project_id", "user_id", "dry_run"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_group_create",
            "Create a user group with the given permission ids; the group is read back and verified.",
            _schema(
                {
                    "name": {"type": "string", "minLength": 1},
                    "permissions": {"type": "array", "items": ID},
                },
                ["name", "permissions"],
            ),
        ),
        _tool(
            "testy_group_update",
            "Update a group after checking that it still carries `expected_name`; the group is read back.",
            _schema(
                {
                    "group_id": ID,
                    "patch": {"type": "object"},
                    "expected_name": {"type": "string", "minLength": 1},
                },
                ["group_id", "patch", "expected_name"],
            ),
        ),
        _tool(
            "testy_group_delete",
            "Delete a user group; confirmation must equal group_id and the group must be gone afterwards.",
            _schema({"group_id": ID, "confirmation": {"type": "string"}}, ["group_id", "confirmation"]),
            destructive=True,
        ),
        _tool(
            "testy_project_access_request",
            "Ask for access to a project that is not readable. Needs no confirmation: it requests access, it does "
            "not grant it, and upstream refuses a duplicate request or an already readable project.",
            _schema({"project_id": ID, "reason": {"type": "string"}}, ["project_id"]),
        ),
        _tool(
            "testy_project_create",
            "Create a project and read it back; `name` is required and the remaining fields are forwarded to "
            "upstream.",
            _schema(
                {
                    "name": {"type": "string", "minLength": 1},
                    "description": {"type": "string"},
                    "is_private": {"type": "boolean"},
                    "settings": {"type": "object"},
                },
                ["name"],
            ),
        ),
        _tool(
            "testy_project_update",
            "Update a project after checking that it still carries `expected_name`; a private project that upstream "
            "refuses to change reports `project_change_forbidden`.",
            _schema(
                {
                    "project_id": ID,
                    "patch": {"type": "object"},
                    "expected_name": {"type": "string", "minLength": 1},
                },
                ["project_id", "patch", "expected_name"],
            ),
        ),
        _tool(
            "testy_project_delete",
            "Delete a project after taking a membership and counters snapshot; confirmation must equal project_id "
            "and the project must be gone afterwards.",
            _schema({"project_id": ID, "confirmation": {"type": "string"}}, ["project_id", "confirmation"]),
            destructive=True,
        ),
        _tool(
            "testy_instance_info",
            "Attest the live instance against the pinned upstream route fingerprint: the plugin version, the "
            "base URL, the default project, a version-like field of the system statistics if one exists, and "
            "`route_fingerprint` with the pinned `ref` and `sha256`, a `match` of `match`, `drift:added`, or "
            "`drift:removed`, and the mismatching probed paths. A non-`match` result is upstream drift, not a "
            "user-facing defect.",
            _schema({}),
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "testy_plan_breadcrumbs",
            'Get the breadcrumb chain of one Testy plan.',
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_ancestors",
            'Get the ancestor plans of one Testy plan.',
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_subtree",
            "Get the descendant tree of one Testy plan, including the plan itself and its `has_children` marker. "
            "The upstream marker can remain true for a leaf whose `children` array is empty; use the child list "
            "itself to determine the displayed depth.",
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_activity",
            'Get the activity feed of one Testy plan, or with `statuses_only` only the statuses it used. The response `data` is the upstream page object with `count`, `links`, `pages`, and `results`; records live under `data.results`, not at the top of `data`.',
            _schema({"plan_id": ID, "statuses_only": {"type": "boolean", "default": False, "description": "Return only the statuses used by the plan activity"}}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_histogram",
            'Get the result histogram of one Testy plan between `start_date` and `end_date`; upstream requires the date interval.',
            _schema({"plan_id": ID, "start_date": {"type": "string"}, "end_date": {"type": "string"}}, ["plan_id", "start_date", "end_date"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_statistics_project",
            'Get the project-level plan statistics in one level, grouped by status.',
            _schema({"project_id": ID}, ["project_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_assignee_progress",
            'Get assignee progress for child plans under `parent`; `parent` is the root of the plan subtree, and a leaf plan returns no rows even when it has records. Upstream requires the project, the parent plan, and the assignee.',
            _schema({"project_id": ID, "parent": ID, "assignee": ID}, ["project_id", "parent", "assignee"]),
            read_only=True,
        ),
        _tool(
            "testy_suite_union",
            'Get one upstream page of the Testy suite union for a project, or with `count_only` only its number. This wrapper requests `page_size=1` and exposes no `page`/`page_size` arguments; `count_only` reads the union `total` because the pinned `/suites/union-count/` route answers 404 on the live instance.',
            _schema({"project_id": ID, "count_only": {"type": "boolean", "default": False, "description": "Return only the number of suites in the project union"}}, []),
            read_only=True,
        ),
        _tool(
            "testy_project_get",
            'Get one Testy project.',
            _schema({"project_id": ID}, ["project_id"]),
            read_only=True,
        ),
        _tool(
            "testy_project_members",
            'List the members of one Testy project. A member list the caller may not read fails with `permission_denied`; returned roles may include their full permission objects, so the response can be large.',
            _schema({**list_schema["properties"], "project_id": ID}, ["project_id"]),
            read_only=True,
        ),
        _tool(
            "testy_project_progress",
            'Get project progress for plans that have test records. Plans without records are omitted from the upstream response; this is not a complete list of every project plan.',
            _schema({"project_id": ID}, ["project_id"]),
            read_only=True,
        ),
        _tool(
            "testy_user_get",
            'Get one Testy user. The user payload does not include project-membership roles; use `testy_project_members(project_id)` for roles and assignability in a project.',
            _schema({"user_id": ID}, ["user_id"]),
            read_only=True,
        ),
        _tool(
            "testy_suite_breadcrumbs",
            'Get the breadcrumb chain of one Testy suite. This response uses `title` for the suite name; other suite tools may use `name`.',
            _schema({"suite_id": ID}, ["suite_id"]),
            read_only=True,
        ),
        _tool(
            "testy_suite_ancestors",
            'Get the ancestor suites of one Testy suite.',
            _schema({"suite_id": ID}, ["suite_id"]),
            read_only=True,
        ),
        _tool(
            "testy_suite_subtree",
            'Get the descendant tree of one Testy suite, including the suite itself.',
            _schema({"suite_id": ID}, ["suite_id"]),
            read_only=True,
        ),
        _tool(
            "testy_suite_plans",
            'Get the plan ids that reference one Testy suite.',
            _schema({"suite_id": ID}, ["suite_id"]),
            read_only=True,
        ),
        _tool(
            "testy_label_get",
            'Get one Testy label by id.',
            _schema({"label_id": ID}, ["label_id"]),
            read_only=True,
        ),
        _tool(
            "testy_role_list",
            'List Testy roles. This instance-wide list has no `project_id` filter; project membership is read separately through `testy_project_members`.',
            _schema({"page": PAGE, "page_size": PAGE_SIZE}, []),
            read_only=True,
        ),
        _tool(
            "testy_role_get",
            'Get one Testy role with its permission ids.',
            _schema({"role_id": ID}, ["role_id"]),
            read_only=True,
        ),
        _tool(
            "testy_role_permissions",
            'List the instance-wide permission dictionary a role can carry: id, name, and codename. Different ids may share one codename, so codename alone is not a unique permission key and the response does not expose a project/global scope.',
            _schema({}, []),
            read_only=True,
        ),
        _tool(
            "testy_group_list",
            'List Testy user groups. This instance-wide list has no `project_id` filter; project membership is read separately through project-scoped tools.',
            _schema({"page": PAGE, "page_size": PAGE_SIZE}, []),
            read_only=True,
        ),
        _tool(
            "testy_group_get",
            'Get one Testy user group.',
            _schema({"group_id": ID}, ["group_id"]),
            read_only=True,
        ),
        _tool(
            "testy_case_search",
            'Search Testy cases on the server: the upstream route returns a nested tree of suites and cases and the tree is returned as it arrives, without local flattening.',
            _schema({"search": {"type": "string", "minLength": 1}, "project_id": ID}, ["search"]),
            read_only=True,
        ),
        _tool(
            "testy_overview",
            (
                "Describe everything the testy integration can do, grouped by area in fixed prose: cases, plans and "
                "their records, results and review, suites and dictionaries, comments and attachments, projects and "
                "access, plus the write-safety guarantees, the boundaries, the profiles, and one line per shipped "
                "consumer skill. Call "
                "this before answering any question about what the plugin or the server can do; do not inspect the "
                "repository or walk tools/list for that. It needs no credentials and makes no HTTP call. Use "
                "testy_capabilities instead only when exact operation names are required."
            ),
            _schema({}),
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "testy_admin",
            "Open local administration for Testy stands, accounts, settings and diagnostics. It may open the browser "
            "through browser_opener or an explicitly allowed desktop opener. Always show browser_url and how; never "
            "enter data or submit forms for the user. No Testy writes. Each new link ends the previous session.",
            _schema({}), read_only=True, destructive=False, idempotent=False,
        ),
        _tool(
            "testy_account_add",
            "Открывает одноразовую локальную веб-форму для добавления аккаунта Testy. Вызывайте без аргументов. "
            "Покажите пользователю browser_url на 10 минут, не открывайте ссылку сами. Все поля, включая пароль "
            "или токен, пользователь заполняет на странице, не в чате. Альтернатива: terminal_command на машине MCP. "
            "После сохранения проверьте testy_account_list. Доступно и в режиме read, не меняет данные Testy.",
            _schema({**ACCOUNT_FIELDS, "make_active": {"type": "boolean", "default": False}}),
            read_only=True, destructive=False, idempotent=False,
        ),
        _tool(
            "testy_account_list",
            "List saved account names, default selection and non-secret connection details without network calls.",
            _schema({}), read_only=True, idempotent=True,
        ),
        _tool(
            "testy_account_use",
            "Switch the current session to a saved account by name. Persist only on explicit request. Never pass credentials.",
            _schema({"alias": {"type": "string"}, "persist": {"type": "boolean"}}, ["alias"]),
            read_only=True, idempotent=True,
        ),
        _tool(
            "testy_config",
            (
                "Показать настройки Testy без секретов и обращения к серверу. `configured` означает, что заданы "
                "адрес, проект и данные для входа, но не подтверждает доступ. При `pinned_to_dev_url` или "
                "`debug_dev` остановите обычную работу. При первом обращении передайте `first_message` дословно. "
                "Если подключения нет, остановитесь; только по запросу о ручной настройке передайте `help` дословно. "
                "`settings_file` указывает загруженный файл, `settings_template` — путь по умолчанию, `setup_command` "
                "требует `--url` и `--project-id`. При `access=read` запись отключена, по умолчанию действует `write`."
            ),
            _schema({}),
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "testy_case_list",
            "List one page of Testy cases, ordered by case id. `suite_id` is not a recursive subtree filter: only "
            "cases directly on that suite are returned. `search` is a case-sensitive name substring; `labels` "
            "is a comma-separated union from the project label dictionary. When `project_id` is omitted, the "
            "configured project is used. `meta.next_page` is an upstream URL for plain paging and a page "
            "number when the plugin slices locally.",            _schema(
                {
                    **list_schema["properties"],
                    "suite_id": ID,
                    "search": {
                        "type": "string",
                        "description": "Case-sensitive name substring; set search_case_insensitive=true for Unicode casefolded matching",
                    },
                    "search_case_insensitive": {
                        "type": "boolean",
                        "default": False,
                        "description": "Match the case name substring with Unicode casefolding across the selected archive scope",
                    },
                    "search_backend": {
                        "type": "string",
                        "enum": ["local", "server"],
                        "default": "local",
                        "description": "'local' keeps plugin paging and casefolding; 'server' asks GET /api/v2/cases/search/ and returns its nested tree in results with next_page=null and backend=server",
                    },
                    "labels": {
                        "type": "string",
                        "description": "Project label names or IDs, comma-separated; unknown names or IDs fail with not_found",
                    },
                    "is_archive": {
                        "type": "boolean",
                        "default": False,
                        "description": "Include archived cases alongside active cases",
                    },
                    "archived_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "Return only archived cases; implies archived selection",
                    },
                    "fields": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(CASE_LIST_FIELDS)},
                        "description": "Project each returned case onto these keys",
                    },
                }
            ),
            read_only=True,
        ),
        _tool(
            "testy_case_stats",
            "Count the cases of a project grouped by one dimension: `label` counts every label of the project dictionary, including labels no case carries; `suite` counts only suites that have directly attached cases and does not include empty suites or descendant cases; `is_archive` includes archived cases and splits them into `archived` and `active`. `total` depends on `group_by`: it is the number of cases scanned, while label buckets count one case once per label and need not add up to `total`. Buckets are ordered by count descending, then by name.",
            _schema(
                {
                    "project_id": ID,
                    "group_by": {"type": "string", "enum": list(CASE_STATS_GROUPS), "default": "label"},
                    "suite_id": ID,
                }
            ),
            read_only=True,
        ),
        _tool(
            "testy_automation_coverage",
            "Calculate automated-case and functional coverage for a project.",
            _schema(
                {
                    "functional_coverage": {"type": "number", "minimum": 0, "maximum": 100},
                    "project_id": ID,
                },
                ["functional_coverage"],
            ),
            read_only=True,
        ),
        _tool(
            "testy_case_get",
            "Get one Testy case including steps and attachment metadata. `version` reads one displayed "
            "historical version instead of the current one.",
            _schema({"case_id": ID, "version": VERSION}, ["case_id"]),
            read_only=True,
        ),
        _tool(
            "testy_case_snapshot",
            "Get one Testy case wrapped in the canonical offline-snapshot envelope: fetched_at plus the full case payload.",
            _schema({"case_id": ID}, ["case_id"]),
            read_only=True,
        ),
        _tool(
            "testy_case_history",
            "Get immutable Testy case history. Each entry carries `user`, `version`, `action`, and `history_date` only: there is no field-level diff, so reconstruct changes by reading versions with `testy_case_get`. The response envelope is `{ok, data, meta}` with `data.results` and `data.next_page`; `next_page` is the upstream URL string or null.",
            _schema({"case_id": ID, "page": PAGE, "page_size": PAGE_SIZE}, ["case_id"]),
            read_only=True,
        ),
        _tool("testy_suite_get", "Get one Testy suite.", _schema({"suite_id": ID}, ["suite_id"]), read_only=True),
        _tool(
            "testy_plan_list",
            "List Testy plans. `search` matches the plan name on the server; `parameter` restricts the page to plans that carry the parameter id. The upstream list is ordered by plan name; this tool exposes no ordering argument, and the first returned plan may have no plan-test records.",
            _schema(
                {
                    **list_schema["properties"],
                    "search": {"type": "string"},
                    "parameter": ID,
                }
            ),
            read_only=True,
        ),
        _tool("testy_plan_get", "Get one Testy plan. The payload contains plan metadata, not its complete case membership; read membership with `testy_plan_tests_list` when the full current case set is required.", _schema({"plan_id": ID}, ["plan_id"]), read_only=True),
        _tool(
            "testy_plan_tree",
            "Get the plan hierarchy. Nodes without cases are omitted, the root plan is not included, the full "
            "depth is returned, and each `parent` is an object with `id` and `name`.",
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_tests_list",
            "List plan-test records of the whole project, or of one plan subtree; `direct` lists one plan only. "
            "`plan_id` or `project_id` is required. The response envelope keeps `data.results`/`data.next_page`/"
            "`data.total` beside `meta`. With `plan_id` status resolves locally; project-wide it is forwarded "
            "and the upstream `status` field itself may be null, so read `last_status_name`. Use `fields` for "
            "direct projections instead of downloading unused case payload.",
            _schema(
                {
                    "plan_id": {**ID, "description": "Plan whose subtree is read; omit to list the whole project"},
                    **list_schema["properties"],
                    "status": {"type": ["string", "integer"]},
                    "assignee": ID,
                    "search": {"type": "string"},
                    "ordering": {
                        "type": "string",
                        "enum": ["id", "-id", "name", "-name", "status", "-status", "assignee", "-assignee"],
                    },
                    "direct": {"type": "boolean"},
                    "fields": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["compact", "id", "case", "name", "plan", "status", "last_status", "last_status_name", "assignee", "assignee_username"]},
                        "description": "Project onto direct record keys; compact returns id, case (id and name), name, and plan and cannot be combined with other field names. Use last_status/last_status_name rather than upstream status, which may be null.",
                    },
                },
                [],
            ),
            read_only=True,
        ),
        _tool(
            "testy_plan_test_get",
            "Get a plan-test record.",
            _schema({"plan_test_id": ID}, ["plan_test_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_test_resolve_case",
            "Resolve a testcase to its record inside one plan.",
            _schema({"case_id": ID, "plan_id": ID}, ["case_id", "plan_id"]),
            read_only=True,
        ),
        _tool("testy_label_list", "List labels for the project from settings; filtering by label id is not supported.", list_schema, read_only=True),
        _tool(
            "testy_review_bundle",
            "Collect a bounded review bundle for one plan-test record or one testcase. The response contains `plan`, `target_plan_test`, `target_case_id`, `hierarchy`, and `tests[]` entries with plan-test data, case body, case history, and comments, plus `truncated`; tool defaults are `max_cases=100`, `max_history_per_case=20`, `max_comments_per_test=50`, and `include_attachments=true`. Passing null removes a corresponding bound and can load the full selected scope; this is a bounded plan-membership bundle, not a project-wide loader.",
            _schema(
                {
                    "plan_test_id": ID,
                    "case_id": ID,
                    "max_cases": {
                        "oneOf": [{"type": "integer", "minimum": 1, "maximum": 200}, {"type": "null"}],
                        "default": 100,
                    },
                    "max_history_per_case": {
                        "oneOf": [{"type": "integer", "minimum": 1, "maximum": 100}, {"type": "null"}],
                        "default": 20,
                    },
                    "max_comments_per_test": {
                        "oneOf": [{"type": "integer", "minimum": 1, "maximum": 100}, {"type": "null"}],
                        "default": 50,
                    },
                    "include_attachments": {"type": "boolean", "default": True},
                }
            ),
            read_only=True,
        ),
        _tool(
            "testy_case_create",
            "Create a Testy case from a complete payload. When `payload.steps` is supplied, every step must include `name`; upstream rejects a supplied step that omits it. A non-step case also needs its case-level `scenario`/`expected` fields for the upstream create contract.",
            _schema(
                {
                    "payload": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "project": ID,
                            "suite": {"type": ["integer", "string", "object"]},
                            "is_steps": {"type": "boolean"},
                            "steps": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "name": {"type": "string"},
                                        "scenario": {"type": "string"},
                                        "expected": {"type": "string"},
                                    },
                                    "additionalProperties": True,
                                },
                            },
                            "setup": {"type": "string"},
                            "description": {"type": "string"},
                            "attributes": {"type": "object"},
                            "labels": {"type": "array"},
                        },
                        "required": ["name", "suite"],
                        "additionalProperties": True,
                    }
                },
                ["payload"],
            ),
        ),
        _tool(
            "testy_case_update",
            "Apply an allowed patch with read-modify-write preservation; expected_version is required. "
            "`patch.attributes` is replaced as a whole under custom attribute name keys. Any update advances "
            "`current_version`; use `testy_case_version_restore` to restore the history itself. In "
            "`step_patches` a step carries `step_id`, a `patch` with `sort_order`, and an attachment mode: "
            "steps entries without id append new steps and existing ids must stay, while `steps` is a full list. "
            "`remove: true` with `confirmation equal to case_id` deletes a step, and `clear` may delete the "
            "attachment resource.",
            _schema(
                {
                    "case_id": ID,
                    "patch": _case_patch_schema(),
                    "expected_version": VERSION,
                    "dry_run": {"type": "boolean", "default": False},
                    "confirmation": {"type": "string"},
                },
                ["case_id", "patch", "expected_version"],
            ),
        ),
        _tool(
            "testy_case_update_batch",
            "Apply case updates sequentially and return a compact per-case diff; no rollback is attempted and processing stops at the first failure. Each item uses the same closed patch schema as `testy_case_update`, so unknown patch keys are rejected. On a failure, read `data.results`, `completed_case_ids`, and `failed_case_ids` from the error; step removal inside an update requires confirmation equal to the case id.",
            _schema(
                {
                    "updates": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "case_id": ID,
                                "patch": _case_patch_schema(),
                                "expected_version": VERSION,
                                "confirmation": {"type": "string"},
                            },
                            "required": ["case_id", "patch", "expected_version"],
                            "additionalProperties": False,
                        },
                    },
                    "dry_run": {"type": "boolean", "default": False},
                },
                ["updates"],
            ),
        ),
        _tool(
            "testy_case_archive",
            "Archive a case; confirmation must equal case_id.",
            _schema(
                {"case_id": ID, "expected_version": VERSION, "confirmation": {"type": "string"}},
                ["case_id", "expected_version", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_case_delete",
            "Delete a case after checking its current version; confirmation must equal case_id.",
            _schema(
                {"case_id": ID, "expected_version": VERSION, "confirmation": {"type": "string"}},
                ["case_id", "expected_version", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_case_restore",
            "Restore an archived case; confirmation must equal case_id.",
            _schema(
                {"case_id": ID, "expected_version": VERSION, "confirmation": {"type": "string"}},
                ["case_id", "expected_version", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_plan_create",
            "Create a Testy plan from a complete payload. `started_at` and `due_date` are required ISO-8601 datetimes; the tool supplies no defaults, so callers must choose both values.",
            _schema(
                {
                    "payload": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "project": ID,
                            "started_at": {"type": "string", "description": "ISO-8601 datetime."},
                            "due_date": {"type": "string", "description": "ISO-8601 datetime."},
                            "parent": ID,
                            "description": {"type": "string"},
                            "parameters": {"type": "array"},
                        },
                        "required": ["name", "project", "started_at", "due_date"],
                    }
                },
                ["payload"],
            ),
        ),
        _tool(
            "testy_plan_delete",
            "Delete a plan after checking its complete current membership; `expected_case_ids` must be the full current subtree membership, which is not returned by `testy_plan_get` or `testy_plan_copy`; confirmation must equal plan_id.",
            _schema(
                {
                    "plan_id": ID,
                    "expected_case_ids": {"type": "array", "items": ID},
                    "confirmation": {"type": "string"},
                },
                ["plan_id", "expected_case_ids", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_plan_cases_add",
            "Add cases to one plan without replacing its membership. Only case ids missing from the plan are "
            "posted, through the upstream add-to-testplans route, grouped by each case's own suite because that "
            "route requires `current_suite`. `expected_case_ids` is the complete current case id list of the plan "
            "and `confirmation` must equal plan_id; a changed membership fails with `conflict` before any write. "
            "The result reports `added_case_ids` and verifies that the previous membership survived as a subset.",
            _schema(
                {
                    "plan_id": ID,
                    "case_ids": {"type": "array", "items": ID, "minItems": 1},
                    "expected_case_ids": {"type": "array", "items": ID},
                    "confirmation": {"type": "string"},
                },
                ["plan_id", "case_ids", "expected_case_ids", "confirmation"],
            ),
            idempotent=True,
        ),
        _tool(
            "testy_plan_cases_remove",
            "Remove exactly the listed cases from a plan; confirmation must equal plan_id.",
            _schema(
                {
                    "plan_id": ID,
                    "case_ids": {"type": "array", "items": ID, "minItems": 1},
                    "expected_case_ids": {"type": "array", "items": ID},
                    "confirmation": {"type": "string"},
                },
                ["plan_id", "case_ids", "expected_case_ids", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_plan_cases_replace",
            "Replace all plan members; confirmation must equal plan_id.",
            _schema(
                {
                    "plan_id": ID,
                    "case_ids": {"type": "array", "items": ID},
                    "expected_case_ids": {"type": "array", "items": ID},
                    "confirmation": {"type": "string"},
                },
                ["plan_id", "case_ids", "expected_case_ids", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_case_labels_add",
            "Add labels by name without removing existing labels.",
            _schema(
                {
                    "case_id": ID,
                    "labels": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
                    "expected_version": VERSION,
                },
                ["case_id", "labels"],
            ),
            idempotent=True,
        ),
        _tool(
            "testy_case_labels_remove",
            "Remove labels by name from a case; confirmation must equal case_id.",
            _schema(
                {
                    "case_id": ID,
                    "labels": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
                    "expected_version": VERSION,
                    "confirmation": {"type": "string"},
                },
                ["case_id", "labels", "expected_version", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_autotest_metadata_sync",
            "Bind a case to its autotest in one verified write: set attributes.auto_name, ensure the "
            "project label resolved as the automation role, and, when replace_status_new is true and "
            "the case carries the manual_unreviewed role, replace it with the reviewed role; controlled "
            "candidate spellings are auto/status:auto, new/status:new, and rev/status:rev. Every other "
            "label is preserved, and missing or ambiguous project mappings block the write.",
            _schema(
                {
                    "case_id": ID,
                    "auto_name": {"type": "string", "minLength": 1},
                    "replace_status_new": {"type": "boolean"},
                },
                ["case_id", "auto_name", "replace_status_new"],
            ),
            idempotent=True,
            destructive=True,
        ),
        _tool(
            "testy_case_review_finish",
            "Finish the review of one case: resolve the project-scoped manual_unreviewed and reviewed "
            "roles, remove the former and add the latter by label id, and preserve every other label. "
            "Missing or ambiguous role mappings block the write.",
            _schema(
                {"case_id": ID, "expected_version": VERSION, "dry_run": {"type": "boolean"}},
                ["case_id", "expected_version"],
            ),
            destructive=True,
            idempotent=True,
        ),
        _tool(
            "testy_result_create",
            "Append a result. Use explicit steps_results or apply_to_steps; never guess the user's choice.",
            _schema(
                {
                    "plan_test_id": ID,
                    "status": {"type": ["string", "integer"]},
                    "comment": {"type": "string", "maxLength": 10000},
                    "apply_to_steps": APPLY_TO_STEPS,
                    "steps_results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"step": ID, "status": ID},
                            "required": ["step", "status"],
                            "additionalProperties": False,
                        },
                    },
                },
                ["plan_test_id", "status"],
            ),
        ),
        _tool(
            "testy_result_get",
            "Get one test result.",
            _schema({"result_id": ID}, ["result_id"]),
            read_only=True,
        ),
        _tool(
            "testy_result_update",
            "Update a result. For patch.status use explicit patch.steps_results or apply_to_steps; never guess.",
            _schema(
                {
                    "result_id": ID,
                    "apply_to_steps": APPLY_TO_STEPS,
                    "patch": {
                        "type": "object",
                        "properties": {
                            "status": {"type": ["string", "integer"]},
                            "comment": {"type": ["string", "null"], "maxLength": 10000},
                            "steps_results": {
                                "type": ["array", "null"],
                                "items": {
                                    "type": "object",
                                    "properties": {"step": ID, "status": ID},
                                    "required": ["step", "status"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                        "additionalProperties": False,
                    },
                    "expected_version": VERSION,
                },
                ["result_id", "patch"],
            ),
            destructive=True,
            idempotent=True,
        ),
        _tool(
            "testy_plan_test_status_set",
            "Set a plan-test status. Omit apply_to_steps to request a choice before writing; dry_run never asks.",
            _schema(
                {
                    "plan_test_id": ID,
                    "status": {"type": ["string", "integer"]},
                    "comment": {"type": "string", "maxLength": 10000},
                    "apply_to_steps": APPLY_TO_STEPS,
                    "dry_run": {"type": "boolean"},
                },
                ["plan_test_id", "status"],
            ),
            destructive=False,
            idempotent=True,
        ),
        _tool(
            "testy_result_delete",
            "Delete a test result after checking its current version; confirmation must equal result_id.",
            _schema(
                {"result_id": ID, "expected_version": VERSION, "confirmation": {"type": "string"}},
                ["result_id", "expected_version", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_comment_list",
            "List comments attached to an object. A soft-deleted comment stays in the response with the placeholder content `Comment was deleted`, `deleted_at` set, and `deleted: true`; such rows are never filtered out. The upstream response may omit `total`, so do not require that field to interpret an empty page.",
            _schema(
                {
                    "model": {"type": "string", "enum": ["testcase", "test", "testresult", "testplan"]},
                    "object_id": ID,
                    "page": PAGE,
                    "page_size": PAGE_SIZE,
                },
                ["model", "object_id"],
            ),
            read_only=True,
        ),
        _tool(
            "testy_comment_get",
            "Get one comment by id. A soft-deleted comment is returned with the placeholder content "
            "`Comment was deleted`, `deleted_at` set, and `deleted: true`.",
            _schema({"comment_id": ID}, ["comment_id"]),
            read_only=True,
        ),
        _tool(
            "testy_comment_create",
            "Add a comment to a Testy object.",
            _schema(
                {
                    "model": {"type": "string", "enum": ["testcase", "test", "testresult", "testplan"]},
                    "object_id": ID,
                    "content": {"type": "string", "minLength": 1, "maxLength": 10000},
                },
                ["model", "object_id", "content"],
            ),
        ),
        _tool(
            "testy_comment_update",
            "Edit the content of an existing comment.",
            _schema(
                {"comment_id": ID, "content": {"type": "string", "minLength": 1, "maxLength": 10000}},
                ["comment_id", "content"],
            ),
        ),
        _tool(
            "testy_comment_delete",
            "Delete a comment; confirmation must equal comment_id.",
            _schema(
                {"comment_id": ID, "confirmation": {"type": "string"}},
                ["comment_id", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_status_list",
            "List result statuses for a project.",
            list_schema,
            read_only=True,
        ),
        _tool(
            "testy_status_get",
            "Get one result status. Some global statuses do not carry a version field; when upstream omits it, this read cannot provide the `expected_version` needed by a subsequent status update.",
            _schema({"status_id": ID}, ["status_id"]),
            read_only=True,
        ),
        _tool(
            "testy_status_create",
            "Create a custom result status in a project.",
            _schema(
                {
                    "name": {"type": "string", "minLength": 1},
                    "color": {"type": "string"},
                    "project_id": ID,
                },
                ["name", "color"],
            ),
        ),
        _tool(
            "testy_status_update",
            "Update the name or color of a custom result status.",
            _schema(
                {
                    "status_id": ID,
                    "patch": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}, "color": {"type": "string"}},
                        "additionalProperties": False,
                    },
                    "expected_version": VERSION,
                },
                ["status_id", "patch"],
            ),
        ),
        _tool(
            "testy_status_delete",
            "Delete a custom result status; confirmation must equal status_id.",
            _schema(
                {"status_id": ID, "confirmation": {"type": "string"}},
                ["status_id", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_plan_statuses",
            "Get statuses currently set across the plan-test records of one plan; `plan_id` is required. There is no project-scoped variant. For a project-wide status report, call `testy_plan_tests_list` with `project_id`, no `plan_id`, `fields=[\"id\",\"plan\",\"last_status\",\"last_status_name\"]`, and page_size up to 200; count `last_status_name` from the returned direct projection. Do not use the projected `status` key: upstream may return it as null.",
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_test_update",
            "Update the assignee of a plan-test record. The resource key is `test_id` (the plan-test id), not `plan_test_id`; `assignee` is a user id from the global `testy_user_list`, so verify project membership with `testy_project_members` first; null clears it.",
            _schema(
                {"test_id": ID, "assignee": {"type": ["integer", "null"]}},
                ["test_id", "assignee"],
            ),
        ),
        _tool(
            "testy_suite_list",
            "List one upstream page of suites for a project. This tool has no name-search or subtree filter; resolve a suite name by paging the project list. Each suite exposes direct `cases_count` and subtree `total_cases_count`; use `total_cases_count` when the question asks for all descendants, and `cases_count` when it asks for cases directly attached to the named suite.",
            list_schema,
            read_only=True,
        ),
        _tool(
            "testy_suite_create",
            "Create a suite from a complete payload.",
            _schema(
                {
                    "payload": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "project": ID,
                            "parent": ID,
                            "description": {"type": "string"},
                        },
                        "required": ["name", "project"],
                    }
                },
                ["payload"],
            ),
        ),
        _tool(
            "testy_suite_update",
            "Update allowed suite fields: `name`, `description`, `parent`, `attributes`. Any other key is refused with `validation_error` before the request, and the updated suite is read back with `changed_fields`. Prefer `after`/`changed_fields` for normalized values; the raw upstream `response` may retain stale derived fields such as `suite_path`.",
            _schema(
                {
                    "suite_id": ID,
                    "patch": {
                        "type": "object",
                        "description": "Fields to change: name, description, parent, attributes",
                    },
                    "expected_version": VERSION,
                },
                ["suite_id", "patch"],
            ),
        ),
        _tool(
            "testy_suite_delete",
            "Delete a suite; confirmation must equal suite_id.",
            _schema(
                {"suite_id": ID, "confirmation": {"type": "string"}},
                ["suite_id", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_label_create",
            "Create a label in a project.",
            _schema(
                {"name": {"type": "string", "minLength": 1}, "color": {"type": "string"}, "project_id": ID},
                ["name", "color"],
            ),
        ),
        _tool(
            "testy_label_update",
            "Update the name or color of a label.",
            _schema(
                {
                    "label_id": ID,
                    "patch": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}, "color": {"type": "string"}},
                        "additionalProperties": False,
                    },
                    "expected_version": VERSION,
                },
                ["label_id", "patch"],
            ),
        ),
        _tool(
            "testy_label_delete",
            "Delete a label; confirmation must equal label_id.",
            _schema(
                {"label_id": ID, "confirmation": {"type": "string"}},
                ["label_id", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_parameter_list",
            "List the project-level parameter dictionary (not the parameters field of a specific plan; use "
            "testy_plan_get for that). project_id defaults to the configured project. The response includes "
            "resolved project_id, scope, authoritative=true, and total; results=[] with next_page=null and total=0 "
            "is authoritative for an empty project.",
            _schema({"project_id": ID, "page": PAGE, "page_size": PAGE_SIZE}),
            read_only=True,
        ),
        _tool(
            "testy_parameter_get",
            "Get one plan parameter.",
            _schema({"parameter_id": ID}, ["parameter_id"]),
            read_only=True,
        ),
        _tool(
            "testy_parameter_create",
            "Create a plan parameter from a complete payload. Before starting a lifecycle, verify that the project role has the permissions needed for every intended step, especially `delete_parameter` and `change_parameter`; creation can succeed without a reversible delete path.",
            _schema(
                {
                    "payload": {
                        "type": "object",
                        "properties": {
                            "data": {"type": ["object", "string"]},
                            "group_name": {"type": "string", "minLength": 1},
                            "project": ID,
                        },
                        "required": ["data", "group_name"],
                    }
                },
                ["payload"],
            ),
        ),
        _tool(
            "testy_parameter_update",
            "Update the data or group name of a parameter.",
            _schema(
                {
                    "parameter_id": ID,
                    "patch": {
                        "type": "object",
                        "properties": {
                            "data": {"type": ["object", "string"]},
                            "group_name": {"type": "string"},
                        },
                        "additionalProperties": False,
                    },
                    "expected_version": VERSION,
                },
                ["parameter_id", "patch"],
            ),
        ),
        _tool(
            "testy_parameter_delete",
            "Delete a parameter; confirmation must equal parameter_id and the caller must have the upstream `delete_parameter` permission. A parameter created by a caller without that permission cannot be cleaned up through this tool.",
            _schema(
                {"parameter_id": ID, "confirmation": {"type": "string"}},
                ["parameter_id", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_attachment_upload",
            "Upload a file (base64) into a project.",
            _schema(
                {
                    "project_id": ID,
                    "filename": {"type": "string", "minLength": 1},
                    "content": {"type": "string", "minLength": 1},
                    "content_type": {"type": "string", "minLength": 1},
                },
                ["project_id", "filename", "content", "content_type"],
            ),
        ),
        _tool(
            "testy_attachment_get",
            "Get one attachment. MIME is exposed as `file_extension`; `content_type` may be null, `name` and "
            "`filename` duplicate each other, and file contents are never downloaded.",
            _schema({"attachment_id": ID}, ["attachment_id"]),
            read_only=True,
        ),
        _tool(
            "testy_attachment_list",
            "List attachments for a project; MIME is exposed as `file_extension`, `content_type` may be null, "
            "`name` and `filename` duplicate each other, file contents are never downloaded. The plugin reads "
            "the full upstream attachment list once and slices it locally: `page` and `page_size` select the "
            "slice, `meta.total` is the number of attachments, `meta.next_page` is the next page number as an "
            "integer, and a page beyond the last one returns an empty list with the same total.",
            list_schema,
            read_only=True,
        ),
        _tool(
            "testy_attachment_delete",
            "Delete an attachment; confirmation must equal attachment_id.",
            _schema(
                {"attachment_id": ID, "confirmation": {"type": "string"}},
                ["attachment_id", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_case_copy",
            "Copy cases into the same or a target suite.",
            _schema(
                {
                    "case_ids": {"type": "array", "items": ID, "minItems": 1},
                    "dst_suite_id": ID,
                },
                ["case_ids"],
            ),
        ),
        _tool(
            "testy_case_version_restore",
            "Restore a case from a selected history version after version and confirmation checks.",
            _schema(
                {"case_id": ID, "version": ID, "expected_version": VERSION, "confirmation": {"type": "string"}},
                ["case_id", "version", "expected_version", "confirmation"],
            ),
            destructive=True,
        ),
        _tool(
            "testy_case_tests",
            "List plan-test records that contain a case. The search scope is the project from settings, and this tool has no `project_id` argument; it cannot inspect a case in another project. The response envelope is `{ok, data, meta}` with `data.results` and `data.next_page`, but no total in either `data` or `meta`; `next_page` is the upstream URL string or null.",
            _schema({"case_id": ID, "page": PAGE, "page_size": PAGE_SIZE}, ["case_id"]),
            read_only=True,
        ),
        _tool(
            "testy_result_list",
            "List one page of results for a plan-test record. The plugin reads the full upstream result "
            "list once and slices it locally: `page` and `page_size` (capped at 200) select the slice, "
            "`meta.total` is the number of results, `meta.next_page` is the next page number as an "
            "integer, and a page beyond the last one returns an empty list with the same `total` instead "
            "of an error. Every returned result carries `version` for a safe delete. `test_run_id` adds "
            "the upstream `test_runs` filter.",
            _schema({"test_id": ID, "test_run_id": ID, "page": PAGE, "page_size": PAGE_SIZE}, ["test_id"]),
            read_only=True,
        ),
        _tool(
            "testy_test_results_union",
            "Get the results of a plan-test record and the comments stored on those results. The response is a result collection; comments are represented by each result's `comment` field, and any count refers to results, not a separate comments array.",
            _schema({"test_id": ID}, ["test_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_progress",
            "Get plan progress as rows for child plans. It counts unique cases, while `testy_plan_statistics` "
            "aggregates the whole plan subtree and sums plan-test records by state; their totals can differ.",
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_statistics",
            "Aggregate the whole plan subtree and sum plan-test records by state. `testy_plan_progress` returns "
            "child-plan rows and counts unique cases, so its totals can differ from this record count.",
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_copy",
            "Copy plans into a new or target parent plan. The response verifies the new plan ids and parent, but does not include the copied case membership; read each new plan with `testy_plan_tests_list` when a complete membership snapshot is required.",
            _schema(
                {
                    "plan_ids": {"type": "array", "items": ID, "minItems": 1},
                    "dst_plan_id": ID,
                    "keep_assignee": {"type": "boolean"},
                },
                ["plan_ids"],
            ),
        ),
        _tool(
            "testy_user_list",
            "List the global Testy user directory; page and page_size are the only filters. It is not filtered by project membership and does not guarantee that a user can be assigned to a plan-test record in a specific project; use `testy_project_members(project_id)` before `testy_test_update`.",
            _schema({"page": PAGE, "page_size": PAGE_SIZE}),
            read_only=True,
        ),
        _tool(
            "testy_project_list",
            "List available projects. `cases_count` counts non-archived cases only; `is_visible` means listed "
            "to the current user, `is_private` means not public, and `is_manageable` means the current user may "
            "manage the project. When `project_id` is supplied the plugin scans the full project collection "
            "and returns that record with `total` 1 and a null `next_page`, regardless of its position on the "
            "requested page; an unknown id returns an honest empty list with `total` 0.",
            list_schema,
            read_only=True,
        ),
    )


def _success(
    data: Any,
    service: TestyService,
    project_id: int | None = None,
    operation: str | None = None,
) -> types.CallToolResult:
    """Собирает структурированный успешный ответ MCP"""

    if project_id is None:
        project_id = _configured_project_id(service)
    meta = {
        "project_id": project_id,
        "account": getattr(getattr(getattr(service, "client", None), "config", None), "account", None),
        "source": "live",
        "next_page": data.get("next_page") if isinstance(data, dict) else None,
    }
    if isinstance(data, dict):
        for key in ("total", "labels_resolved", "filters"):
            if key in data:
                meta[key] = data[key]
    if isinstance(data, dict) and data.get("verification_status") == "mismatch":
        body = {
            "ok": False,
            "code": "verification_failed",
            "operation": operation,
            "message": "Testy did not confirm the requested write",
            "retryable": False,
            "data": data,
            "meta": meta,
        }
        return types.CallToolResult(
            content=[types.TextContent(text=json.dumps(body, ensure_ascii=False))],
            structuredContent=body,
            isError=True,
        )
    body = {"ok": True, "data": data, "meta": meta}
    return types.CallToolResult(
        content=[types.TextContent(text=json.dumps(body, ensure_ascii=False))], structuredContent=body
    )


def _error(exc: TestyError) -> types.CallToolResult:
    """Собирает безопасный структурированный ответ с ошибкой"""

    body = exc.as_dict()
    return types.CallToolResult(
        content=[types.TextContent(text=json.dumps(body, ensure_ascii=False))], structuredContent=body, isError=True
    )


def _server_version() -> str:
    """Возвращает версию пакета, чтобы handshake не расходился с метаданными"""

    try:
        return package_version("testy-mcp")
    except PackageNotFoundError:
        return "0.0.0"


def _write_outcome_error(exc: TestyError, operation: str, recorded: bool) -> TestyError:
    """Описывает ошибку после состоявшегося изменяющего запроса как неопределённый исход"""

    if not recorded:
        return exc
    data = exc.data if isinstance(exc.data, dict) else {}
    if data.get("partial_mutation") in {"possible", "confirmed"}:
        if not exc.retryable:
            return exc
        message = str(exc.args[0]) if exc.args else exc.code
        return TestyError(
            exc.code,
            message,
            operation=exc.operation,
            resource=exc.resource,
            retryable=False,
            status_code=exc.status_code,
            data=dict(data),
        )
    observation = {
        key: data[key]
        for key in ("upstream_detail", "upstream_detail_truncated")
        if key in data
    }
    payload: dict[str, Any] = {
        "outcome": "unknown",
        "partial_mutation": "possible",
        "stage": "verification",
        "observed_code": exc.code,
        **observation,
    }
    if exc.operation is not None and exc.operation != operation:
        payload["observed_operation"] = exc.operation
    return TestyError(
        "verification_failed",
        "Testy did not confirm the write after a successful request",
        operation=operation,
        resource=exc.resource,
        retryable=False,
        status_code=exc.status_code,
        data=payload,
    )


def _progress_callback(ctx: Any, params: types.CallToolRequestParams) -> Callable[[int, int | None], None] | None:
    """Собирает отчёт о страницах, только если хост прислал progress token

    Отчёт идёт из рабочего потока, поэтому отправка ставится в очередь цикла
    событий: прямой вызов корутины из другого потока недопустим.
    """

    meta = getattr(params, "meta", None)
    token = meta.get("progress_token") if isinstance(meta, dict) else getattr(meta, "progress_token", None)
    session = getattr(ctx, "session", None)
    send = getattr(session, "report_progress", None)
    if token is None or send is None:
        return None
    loop = asyncio.get_running_loop()

    def report(page: int, total: int | None) -> None:
        message = f"page {page}" if total is None else f"page {page} of {total}"
        asyncio.run_coroutine_threadsafe(send(page, total, message), loop)

    return report


def _log_operation(name: str, started: float, recorded: bool) -> None:
    """Пишет в stderr одну строку об операции: имя, длительность, факт записи"""

    _log.logger().info(
        "tool %s",
        _log.describe({"operation": name, "ms": round((time.monotonic() - started) * 1000), "mutating": recorded}),
    )


def _with_profile(payload: dict[str, Any], profile: str, tools: Sequence[types.Tool]) -> dict[str, Any]:
    """Добавляет к обзору активный профиль, когда он сужен относительно полного"""

    if profile == FULL_PROFILE:
        return payload
    return {
        **payload,
        "active_profile": profile,
        "profile_note": (
            "The overview describes the whole integration; only active_tools are callable under "
            "the active profile."
        ),
        "active_tools": [tool.name for tool in tools],
    }


def _capabilities(
    service: TestyService,
    profile: str,
    tools: Sequence[types.Tool],
    access: str = transport.ACCESS_WRITE,
) -> dict[str, Any]:
    """Дополняет матрицу интеграции состоянием профиля и режима доступа"""

    payload = service.capabilities()
    if profile == FULL_PROFILE and access == transport.ACCESS_WRITE:
        return payload
    narrowed: dict[str, Any] = {**payload, "active_access": access}
    if profile != FULL_PROFILE:
        narrowed["active_profile"] = profile
        narrowed["active_tools"] = [tool.name for tool in tools]
        narrowed["profile_note"] = (
            "The capability matrix lists integration operations; only active_tools are callable "
            "under the active profile, which never widens permissions or confirmations."
        )
    if access != transport.ACCESS_WRITE:
        narrowed["access_note"] = (
            f"{transport.ACCESS_ENV_NAME}={access}: every operation that changes Testy is refused before "
            "the request leaves the process."
        )
    return narrowed


def _account_use(arguments: dict[str, Any], service: TestyService) -> dict[str, Any]:
    from testy_mcp import _accounts
    alias = arguments["alias"]
    registry = _accounts.load_registry()
    item = _accounts.lookup(registry, alias)
    config = _accounts.account_config(item, service.client.config.access)
    candidate = transport.TestyClient(config, debug_dev=service.client.debug_dev)
    try:
        candidate.authenticate()
        me = candidate.request("GET", "/api/v2/users/me/", operation="account_use")
        username = me.get("username") if isinstance(me, dict) else None
        if item.get("username") and username != item["username"]:
            raise TestyError("verification_failed", f"Account {alias} authenticated as a different username")
        old = service.client
        service.client = candidate
        old.close()
    except BaseException:
        candidate.close()
        raise
    if arguments.get("persist"):
        _accounts.set_active(alias)
    return {"alias": alias, "username": username, "base_url": config.base_url, "project_id": config.project_id,
            "access": config.access, "persisted": bool(arguments.get("persist"))}


_PROMPTS = {
    "testy-onboarding": types.Prompt(
        name="testy-onboarding", title="Знакомство с Testy",
        description="Онбординг плагина Testy: что умеет, как подключиться и с чего начать",
        arguments=[types.PromptArgument(name="task", description="Что вы хотите сделать в Testy? Не указывайте секреты.", required=False)],
    ),
    "testy-admin": types.Prompt(
        name="testy-admin", title="Админка Testy MCP",
        description="Открыть локальную админку Testy: стенды, аккаунты, настройки, диагностика",
    ),
    "testy-manual-review": types.Prompt(
        name="testy-manual-review", title="Ревью ручного кейса",
        description="Проверить ручной кейс Testy и выбрать правки",
        arguments=[types.PromptArgument(name="task", description="Номер кейса или записи в плане и условия ревью", required=False)],
    ),
}

_ONBOARDING = """Ответь по-русски. Сначала вызови testy_config и покажи first_message дословно.
Если configured равно false, предложи сказать «добавь аккаунт Testy» для открытия локальной формы или «открой админку Testy» для управления стендами и аккаунтами. Пароль или токен вводят только на локальной странице, не проси их в чате. Не повторяй уже показанные подсказки. Только по просьбе о ручной настройке файла приведи help целиком и дословно. На этом остановись.
Если включены debug_dev или pinned_to_dev_url, остановись: это режим отладки, не используй его для рабочих задач.
Если configured равно true, один раз вызови testy_overview. Кратко объясни назначение плагина. Перечисли по-русски все скиллы из overview.skills: имя и назначение каждого. Не перечисляй инструменты. Объясни, что можно открыть админку (testy_admin), а кейсы можно не только читать, но и редактировать (testy_case_update с expected_version).
Приведи 3–5 примеров запросов из overview.examples с учётом цели пользователя, active_profile и active_tools. При access=read скажи, что запись отключена настройкой TESTY_MCP_ACCESS, и не предлагай запросы на запись. За подробностями направь к скиллу testy-onboarding.
Предложи один первый запрос на чтение с учётом цели пользователя. Если цели нет, используй пример из приветствия: «Покажи один тест-кейс из моего проекта в Тейсти». Не повторяй его и не выполняй запрос. Никогда не проси секреты в чате."""

_ADMIN = """Вызови testy_admin. Если opened равно true, скажи, что админка открыта в браузере. Всегда передай пользователю browser_url и how дословно. Кратко поясни, что в админке можно управлять стендами и аккаунтами, менять настройки и запускать диагностику. Ссылка одноразовая и действует, пока работает MCP-сервер и её не заменила новая. Не вводи данные и не отправляй формы за пользователя, не проси пароль или токен в чате."""


_MANUAL_REVIEW = """Выполни скилл testy-manual-review по его стандарту и контракту testy-case-contract. Если скилл недоступен, следуй этим правилам.
Сначала вызови testy_config без аргументов, при первом обращении покажи пользователю поле first_message из ответа дословно. Без настройки или при debug_dev либо pinned_to_dev_url остановись. Уточни, если неясно, дан номер кейса или записи в плане. Используй только Testy MCP. Загрузи testy_review_bundle с max_cases=1, сравни с текущими кейсами плана (все страницы testy_plan_tests_list с direct=true и testy_case_get) или заданной выборки, найди аналоги через testy_case_list. При ошибке остановись. Не додумывай требования.
Покажи владельцу полный видимый отчёт в текущем чате, куда поступил запрос, даже если его передали из другого чата через handoff или agent mail. Файл в /tmp, ссылка или ответ отправителю по почте не заменяют отчёт и меню в текущем чате. Не завершай ревью ответом NO_REPLY.
Пиши по-русски: сначала короткий вывод о готовности, затем что мешает проверке, вопросы владельцу и что лишь улучшает текст. Без кодов приоритета и повторов. Для каждой правки дай номер, место и короткое название действия. Кратко укажи сравнение и фактические пометки.
До меню для каждого изменяемого поля укажи шаг, поле и «Почему:» с последствиями. Сразу друг за другом покажи «Сейчас:» и «Предлагаю:» с полным исходным и полным новым текстом в двух цитатах Markdown (>), без сокращений, многоточий и пересказа. Не помещай сравнение в код. Выдели жирным через ** только различающиеся фрагменты с обеих сторон каждой замены, вставки только в новом, удаления только в исходном. Общие скобки и кавычки оставляй вне выделения: «**Да**» → «**Нет**». Например, для [архив] и [список] покажи в отдельных цитатах \\[**архив**\\] и \\[**список**\\]. Неизменённое поле покажи один раз. Сохрани переносы и пустые строки, экранируй исходную разметку только для показа. Под «Для копирования:» дай чистый новый текст целиком в блоке text. В Testy передавай только выбранные изменения исходного текста без служебного выделения и экранирования, сохраняя собственную разметку поля.
Если правок нет, запрошен только отчёт или access=read, не предлагай запись и не открывай меню. В режиме чтения объясни TESTY_MCP_ACCESS. Иначе отправь отчёт промежуточным сообщением, затем в том же ходу до финального ответа вызови нативный инструмент множественного выбора. В OMP это functions.ask с аргументом html: <form><fieldset><legend>Какие правки применить в Testy?</legend><label><input type="checkbox" name="fixes" value="1">1. Шаг 2: указать имя записи в результате</label></fieldset></form>. Подставь по одному неотмеченному флажку на каждую правку с её номером и названием из отчёта. Не печатай форму или имитацию меню в чат. Только если такого инструмента нет, попроси номера текстом и жди явного ответа.
Отмена, ошибка, пустой или непонятный выбор завершают выбор без записи и повторного запроса. Ответ {"fixes":["2"]} разрешает только правку 2, если она была в меню. Применяй только выбранные правки текста: перед записью перечитай кейс, при расхождении запроси новый выбор. Вызови testy_case_update с expected_version и только выбранными полями patch, сохрани идентификаторы шагов и вложения. Проверь через testy_case_get, покажи версию и блоки diff с пояснениями. Не меняй пометки, статус и комментарии. Завершение ревью требует отдельной просьбы."""


async def _list_prompts(_: Any, __: types.PaginatedRequestParams | None) -> types.ListPromptsResult:
    return types.ListPromptsResult(prompts=list(_PROMPTS.values()))


async def _get_prompt(_: Any, params: types.GetPromptRequestParams) -> types.GetPromptResult:
    prompt = _PROMPTS.get(params.name)
    if prompt is None:
        raise MCPError(types.INVALID_PARAMS, f"Промпт не найден. Доступны: {', '.join(_PROMPTS)}.")
    text = _ADMIN
    if params.name in ("testy-onboarding", "testy-manual-review"):
        text = _ONBOARDING if params.name == "testy-onboarding" else _MANUAL_REVIEW
        if task := (params.arguments or {}).get("task", "").strip():
            text += f"\nЦель пользователя: {task}"
    return types.GetPromptResult(description=prompt.description, messages=[
        types.PromptMessage(role="user", content=types.TextContent(type="text", text=text))
    ])


def build_server(
    service_factory: Callable[[], TestyService] = TestyService,
    *,
    profile: str = DEFAULT_PROFILE,
    access: str = transport.ACCESS_WRITE,
) -> Server:
    """Создаёт MCP-сервер с внедряемой фабрикой сервиса, профилем и режимом доступа"""

    tools = select_tools(profile, access)
    read_only_catalog = {tool.name: bool(tool.annotations and tool.annotations.read_only_hint) for tool in tool_definitions()}
    read_only_catalog["testy_account_use"] = False
    read_only_catalog["testy_admin"] = False
    read_only_catalog["testy_account_add"] = False  # The listener belongs to the shared service.
    hidden_by_access = (
        {tool.name for tool in tool_definitions() if not tool.annotations.read_only_hint}
        if access == transport.ACCESS_READ
        else set()
    )
    shared_service = service_factory()
    operation_lock = asyncio.Lock()
    read_slots = asyncio.Semaphore(READ_CONCURRENCY)

    @asynccontextmanager
    async def lifespan(_: Server):
        """Закрывает общий сервис после завершения соединения MCP"""

        try:
            yield shared_service
        finally:
            shared_service.close()

    async def list_tools(_: Any, __: Any) -> types.ListToolsResult:
        """Возвращает инструменты активного профиля"""

        return types.ListToolsResult(tools=list(tools))

    def call_blocking(work: Callable[[], Any]) -> Any:
        """Готовит блокирующий вызов, который исполняется в рабочем потоке"""

        return work

    async def run_blocking(work: Callable[[], Any], owned: Callable[[], None] | None = None) -> Any:
        """Выполняет блокирующий вызов в потоке и закрывает владение после него

        Поток нельзя прервать снаружи, поэтому закрытие навешивается на завершение
        будущего, а не на текущий кадр: отменённый вызов дождётся своего потока и
        только тогда отпустит сессию, и никогда не закроет её под работающим запросом.
        """

        loop = asyncio.get_running_loop()
        # `to_thread` copies the context on purpose; a bare executor call would not, and
        # the mutation marker and the progress sink both live in context variables.
        context = copy_context()
        future = loop.run_in_executor(None, context.run, work)
        if owned is not None:

            def finish(_: Any) -> None:
                with suppress(BaseException):
                    owned()

            future.add_done_callback(finish)
        try:
            # Shielded: cancelling the call must not cancel the future that the worker
            # thread is still filling, or the done callback would close the session early.
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            with suppress(BaseException):
                await asyncio.wait([future])
            raise

    def close_owned(candidate: TestyService) -> None:
        """Закрывает только тот сервис, которым владеет вызов, а не общий"""

        if candidate is not shared_service:
            candidate.close()

    async def execute(
        name: str,
        work: Callable[[], Any],
        use: Callable[[TestyService], None],
    ) -> tuple[TestyService, Any]:
        """Выполняет вызов: чтение — в своём сервисе и параллельно, запись — под замком

        У чтения собственный клиент на вызов: `requests.Session` не потокобезопасен,
        а общий на все вызовы клиент означал бы, что параллельные чтения делят одно
        соединение. Запись идёт прежним путём — общий сервис и замок вокруг всего
        жизненного цикла, включая предварительное чтение ресурса.
        """

        if read_only_catalog[name]:
            async with read_slots:
                owned = service_factory()
                use(owned)
                # `run_blocking` owns the lifetime: it closes the per-call service on the
                # normal path and after a failure, and never before the worker returned.
                data = await run_blocking(work, lambda: close_owned(owned))
                return owned, data
        async with operation_lock:
            return shared_service, await run_blocking(work)

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        """Проверяет и выполняет один вызов MCP-инструмента"""

        arguments = params.arguments or {}
        name = params.name
        # The dispatcher below closes over this name: a read rebinds it to the service the
        # call owns, a write keeps the shared one behind the lock.
        service = shared_service

        def assign(candidate: TestyService) -> None:
            """Переключает сервис текущего вызова на собственный сервис чтения"""

            nonlocal service
            service = candidate

        if name in hidden_by_access:
            return _error(
                TestyError(
                    "read_only",
                    f"{name} changes Testy and this session is read-only; remove "
                    f"{transport.ACCESS_ENV_NAME}=read or set it to write in the settings file",
                    operation=name,
                )
            )
        try:
            _validate_arguments(name, arguments, tools)
        except TestyError as exc:
            return _error(exc)
        recorded = False
        try:
            dispatch = {
                "testy_capabilities": lambda: _capabilities(service, profile, tools, access),
                "testy_role_create": lambda: service.role_create(arguments["name"], arguments["permissions"]),
                "testy_role_update": lambda: service.role_update(
                    arguments["role_id"], arguments["patch"], expected_name=arguments["expected_name"]
                ),
                "testy_role_delete": lambda: service.role_delete(**arguments),
                "testy_role_assign": lambda: service.role_assign(
                    arguments["project_id"],
                    arguments["user_id"],
                    arguments["roles"],
                    mode=arguments.get("mode", "add"),
                    expected_member_snapshot=arguments["expected_member_snapshot"],
                    confirmation=arguments["confirmation"],
                ),
                "testy_role_unassign": lambda: service.role_unassign(
                    arguments["project_id"],
                    arguments["user_id"],
                    dry_run=arguments["dry_run"],
                    confirmation=arguments.get("confirmation"),
                ),
                "testy_group_create": lambda: service.group_create(arguments["name"], arguments["permissions"]),
                "testy_group_update": lambda: service.group_update(
                    arguments["group_id"], arguments["patch"], expected_name=arguments["expected_name"]
                ),
                "testy_group_delete": lambda: service.group_delete(**arguments),
                "testy_project_access_request": lambda: service.project_access_request(
                    arguments["project_id"], reason=arguments.get("reason")
                ),
                "testy_project_create": lambda: service.project_create(
                    arguments["name"],
                    **{
                        key: arguments[key]
                        for key in ("description", "is_private", "settings")
                        if key in arguments
                    },
                ),
                "testy_project_update": lambda: service.project_update(
                    arguments["project_id"], arguments["patch"], expected_name=arguments["expected_name"]
                ),
                "testy_project_delete": lambda: service.project_delete(**arguments),
                "testy_notification_list": lambda: service.notification_list(**arguments),
                "testy_notification_settings": lambda: service.notification_settings(),
                "testy_notification_mark_as": lambda: service.notification_mark_as(
                    unread=arguments["unread"], notification_ids=arguments.get("notification_ids")
                ),
                "testy_notification_enable": lambda: service.notification_enable(arguments["settings"]),
                "testy_notification_disable": lambda: service.notification_disable(arguments["settings"]),
                "testy_me_get": lambda: service.me_get(),
                "testy_me_update": lambda: service.me_update(arguments["patch"]),
                "testy_me_config_get": lambda: service.me_config_get(),
                "testy_me_config_update": lambda: service.me_config_update(arguments["patch"]),
                "testy_attribute_list": lambda: service.attribute_list(project_id=arguments.get("project_id")),
                "testy_attribute_content_types": lambda: service.attribute_content_types(),
                "testy_attribute_create": lambda: service.attribute_create(arguments["payload"]),
                "testy_attribute_update": lambda: service.attribute_update(
                    arguments["attribute_id"], arguments["patch"], expected_name=arguments["expected_name"]
                ),
                "testy_attribute_delete": lambda: service.attribute_delete(**arguments),
                "testy_result_attributes_clear": lambda: service.result_attributes_clear(
                    arguments["plan_id"],
                    attribute_name=arguments["attribute_name"],
                    attribute_value=arguments["attribute_value"],
                    dry_run=arguments["dry_run"],
                    confirmation=arguments.get("confirmation"),
                    max_tests=arguments.get("max_tests", 50),
                ),
                "testy_case_add_to_plans": lambda: service.case_add_to_plans(
                    arguments["plan_id"],
                    arguments["payload"],
                    expected_case_ids=arguments["expected_case_ids"],
                    confirmation=arguments["confirmation"],
                    include_suite_tree=arguments.get("include_suite_tree", False),
                ),
                "testy_case_bulk_copy": lambda: service.case_bulk_copy(
                    arguments["payload"], include_suite_tree=arguments.get("include_suite_tree", False)
                ),
                "testy_suite_copy": lambda: service.suite_copy(
                    arguments["suite_id"],
                    confirmation=arguments["confirmation"],
                    dst_parent_id=arguments.get("dst_parent_id"),
                    dst_project_id=arguments.get("dst_project_id"),
                    new_name=arguments.get("new_name"),
                ),
                "testy_plan_test_bulk_update": lambda: service.plan_test_bulk_update(
                    arguments["payload"],
                    dry_run=arguments["dry_run"],
                    confirmation=arguments.get("confirmation"),
                    include_suite_tree=arguments.get("include_suite_tree", False),
                ),
                "testy_test_run_list": lambda: service.test_run_list(**arguments),
                "testy_test_run_get": lambda: service.test_run_get(arguments["run_id"]),
                "testy_test_run_create": lambda: service.test_run_create(arguments["payload"]),
                "testy_test_run_rename": lambda: service.test_run_rename(
                    arguments["run_id"],
                    arguments["name"],
                    expected_name=arguments["expected_name"],
                    merge_on_conflict=arguments.get("merge_on_conflict", False),
                    plan_id=arguments.get("plan_id"),
                    include_descendants=arguments.get("include_descendants", False),
                ),
                "testy_test_run_add_tests": lambda: service.test_run_add_tests(
                    arguments["run_id"],
                    arguments["payload"],
                    expected_tests_count=arguments["expected_tests_count"],
                    confirmation=arguments["confirmation"],
                ),
                "testy_test_run_remove_tests": lambda: service.test_run_remove_tests(
                    arguments["run_id"],
                    arguments["payload"],
                    expected_tests_count=arguments["expected_tests_count"],
                    dry_run=arguments["dry_run"],
                    confirmation=arguments.get("confirmation"),
                ),
                "testy_test_run_delete": lambda: service.test_run_delete(
                    arguments["run_id"],
                    dry_run=arguments["dry_run"],
                    confirmation=arguments.get("confirmation"),
                ),
                "testy_plan_breadcrumbs": lambda: service.plan_breadcrumbs(**arguments),
                "testy_plan_ancestors": lambda: service.plan_ancestors(**arguments),
                "testy_plan_subtree": lambda: service.plan_subtree(**arguments),
                "testy_plan_histogram": lambda: service.plan_histogram(**arguments),
                "testy_plan_statistics_project": lambda: service.plan_statistics_project(**arguments),
                "testy_plan_assignee_progress": lambda: service.plan_assignee_progress(**arguments),
                "testy_suite_breadcrumbs": lambda: service.suite_breadcrumbs(**arguments),
                "testy_suite_ancestors": lambda: service.suite_ancestors(**arguments),
                "testy_suite_subtree": lambda: service.suite_subtree(**arguments),
                "testy_suite_plans": lambda: service.suite_plans(**arguments),
                "testy_project_get": lambda: service.project_get(**arguments),
                "testy_project_members": lambda: service.project_members(**arguments),
                "testy_project_progress": lambda: service.project_progress(**arguments),
                "testy_user_get": lambda: service.user_get(**arguments),
                "testy_label_get": lambda: service.label_get(**arguments),
                "testy_role_list": lambda: service.role_list(**arguments),
                "testy_role_get": lambda: service.role_get(**arguments),
                "testy_role_permissions": lambda: service.role_permissions(**arguments),
                "testy_group_list": lambda: service.group_list(**arguments),
                "testy_group_get": lambda: service.group_get(**arguments),
                "testy_case_search": lambda: service.case_search(**arguments),
                "testy_plan_activity": lambda: service.plan_activity(arguments["plan_id"], statuses_only=arguments.get("statuses_only", False)),
                "testy_suite_union": lambda: service.suite_union(project_id=arguments.get("project_id"), count_only=arguments.get("count_only", False)),
                "testy_instance_info": lambda: service.instance_info(),
                "testy_account_list": lambda: __import__("testy_mcp._accounts", fromlist=["list_accounts"]).list_accounts(),
                "testy_account_use": lambda: _account_use(arguments, service),
                "testy_admin": lambda: service.admin(profile=profile, access=access, tool_count=len(tools), version=_server_version()),
                "testy_account_add": lambda: service.account_add(
                    {k: v for k, v in arguments.items() if k in ACCOUNT_FIELDS}, make_active=arguments.get("make_active", False)
                ),
                "testy_config": lambda: {
                    **service.config(),
                    "access": access,
                    "profile": profile,
                    "tool_count": len(tools),
                },
                "testy_overview": lambda: _with_profile(service.overview(), profile, tools),
                "testy_case_list": lambda: service.case_list(**arguments),
                "testy_case_stats": lambda: service.case_stats(**arguments),
                "testy_automation_coverage": lambda: service.automation_coverage(
                    arguments["functional_coverage"], project_id=arguments.get("project_id")
                ),
                "testy_case_get": lambda: service.case_get(arguments["case_id"], version=arguments.get("version")),
                "testy_case_snapshot": lambda: service.case_snapshot(arguments["case_id"]),
                "testy_case_history": lambda: service.case_history(**arguments),
                "testy_suite_get": lambda: service.suite_get(arguments["suite_id"]),
                "testy_plan_list": lambda: service.plan_list(**arguments),
                "testy_plan_get": lambda: service.plan_get(arguments["plan_id"]),
                "testy_plan_tree": lambda: service.plan_tree(arguments["plan_id"]),
                "testy_plan_tests_list": lambda: service.plan_tests_list(**arguments),
                "testy_plan_test_get": lambda: service.plan_test_get(arguments["plan_test_id"]),
                "testy_plan_test_resolve_case": lambda: {
                    "plan_test_id": service.resolve_case_to_plan_test(
                        arguments["case_id"], plan_id=arguments["plan_id"]
                    )
                },
                "testy_label_list": lambda: service.label_list(**arguments),
                "testy_comment_list": lambda: service.comment_list(
                    arguments["object_id"],
                    model=arguments["model"],
                    page=arguments.get("page", 1),
                    page_size=arguments.get("page_size"),
                ),
                "testy_review_bundle": lambda: service.review_bundle(**(REVIEW_DEFAULTS | arguments)),
                "testy_case_create": lambda: service.case_create(arguments["payload"]),
                "testy_case_update": lambda: service.case_update(
                    arguments["case_id"],
                    arguments["patch"],
                    expected_version=arguments["expected_version"],
                    dry_run=arguments.get("dry_run", False),
                    confirmation=arguments.get("confirmation"),
                ),
                "testy_case_update_batch": lambda: service.case_update_batch(
                    arguments["updates"], dry_run=arguments.get("dry_run", False)
                ),
                "testy_case_archive": lambda: service.case_archive(**arguments),
                "testy_case_delete": lambda: service.case_delete(**arguments),
                "testy_case_restore": lambda: service.case_restore(**arguments),
                "testy_plan_create": lambda: service.plan_create(arguments["payload"]),
                "testy_plan_cases_add": lambda: service.plan_cases_add(
                    arguments["plan_id"],
                    arguments["case_ids"],
                    expected_case_ids=arguments["expected_case_ids"],
                    confirmation=arguments["confirmation"],
                ),
                "testy_plan_cases_remove": lambda: service.plan_cases_remove(**arguments),
                "testy_plan_cases_replace": lambda: service.plan_cases_replace(**arguments),
                "testy_plan_delete": lambda: service.plan_delete(
                    arguments["plan_id"],
                    expected_case_ids=arguments["expected_case_ids"],
                    confirmation=arguments["confirmation"],
                ),
                "testy_case_labels_add": lambda: service.case_labels_add(
                    arguments["case_id"], arguments["labels"], expected_version=arguments.get("expected_version")
                ),
                "testy_case_labels_remove": lambda: service.case_labels_remove(
                    arguments["case_id"],
                    arguments["labels"],
                    expected_version=arguments["expected_version"],
                    confirmation=arguments["confirmation"],
                ),
                "testy_autotest_metadata_sync": lambda: service.autotest_metadata_sync(
                    arguments["case_id"],
                    arguments["auto_name"],
                    replace_status_new=arguments["replace_status_new"],
                ),
                "testy_case_review_finish": lambda: service.case_review_finish(
                    arguments["case_id"],
                    expected_version=arguments["expected_version"],
                    dry_run=arguments.get("dry_run", False),
                ),
                "testy_result_create": lambda: service.result_create(**arguments),
                "testy_result_get": lambda: service.result_get(arguments["result_id"]),
                "testy_result_update": lambda: service.result_update(**arguments),
                "testy_result_delete": lambda: service.result_delete(**arguments),
                "testy_plan_test_status_set": lambda: service.plan_test_status_set(**arguments),
                "testy_comment_get": lambda: service.comment_get(arguments["comment_id"]),
                "testy_comment_create": lambda: service.comment_create(
                    arguments["model"], arguments["object_id"], arguments["content"]
                ),
                "testy_comment_update": lambda: service.comment_update(arguments["comment_id"], arguments["content"]),
                "testy_comment_delete": lambda: service.comment_delete(**arguments),
                "testy_status_list": lambda: service.status_list(**arguments),
                "testy_status_get": lambda: service.status_get(arguments["status_id"]),
                "testy_status_create": lambda: service.status_create(
                    arguments["name"], arguments["color"], project_id=arguments.get("project_id")
                ),
                "testy_status_update": lambda: service.status_update(
                    arguments["status_id"],
                    arguments["patch"],
                    expected_version=arguments.get("expected_version"),
                ),
                "testy_status_delete": lambda: service.status_delete(**arguments),
                "testy_plan_statuses": lambda: service.plan_statuses(arguments["plan_id"]),
                "testy_test_update": lambda: service.test_update(
                    arguments["test_id"], {"assignee": arguments["assignee"]}
                ),
                "testy_suite_list": lambda: service.suite_list(**arguments),
                "testy_suite_create": lambda: service.suite_create(arguments["payload"]),
                "testy_suite_update": lambda: service.suite_update(
                    arguments["suite_id"],
                    arguments["patch"],
                    expected_version=arguments.get("expected_version"),
                ),
                "testy_suite_delete": lambda: service.suite_delete(**arguments),
                "testy_label_create": lambda: service.label_create(
                    arguments["name"], arguments["color"], project_id=arguments.get("project_id")
                ),
                "testy_label_update": lambda: service.label_update(
                    arguments["label_id"],
                    arguments["patch"],
                    expected_version=arguments.get("expected_version"),
                ),
                "testy_label_delete": lambda: service.label_delete(**arguments),
                "testy_parameter_list": lambda: service.parameter_list(**arguments),
                "testy_parameter_get": lambda: service.parameter_get(arguments["parameter_id"]),
                "testy_parameter_create": lambda: service.parameter_create(arguments["payload"]),
                "testy_parameter_update": lambda: service.parameter_update(
                    arguments["parameter_id"],
                    arguments["patch"],
                    expected_version=arguments.get("expected_version"),
                ),
                "testy_parameter_delete": lambda: service.parameter_delete(**arguments),
                "testy_attachment_upload": lambda: service.attachment_upload(
                    arguments["project_id"],
                    arguments["filename"],
                    arguments["content"],
                    arguments["content_type"],
                ),
                "testy_attachment_get": lambda: service.attachment_get(arguments["attachment_id"]),
                "testy_attachment_list": lambda: service.attachment_list(**arguments),
                "testy_attachment_delete": lambda: service.attachment_delete(**arguments),
                "testy_case_copy": lambda: service.case_copy(
                    arguments["case_ids"], dst_suite_id=arguments.get("dst_suite_id")
                ),
                "testy_case_version_restore": lambda: service.case_restore_version(**arguments),
                "testy_case_tests": lambda: service.case_tests(
                    arguments["case_id"],
                    page=arguments.get("page", 1),
                    page_size=arguments.get("page_size"),
                ),
                "testy_result_list": lambda: service.result_list(
                    arguments["test_id"],
                    test_run_id=arguments.get("test_run_id"),
                    page=arguments.get("page", 1),
                    page_size=arguments.get("page_size"),
                ),
                "testy_test_results_union": lambda: service.test_results_union(arguments["test_id"]),
                "testy_plan_progress": lambda: service.plan_progress(arguments["plan_id"]),
                "testy_plan_statistics": lambda: service.plan_statistics(arguments["plan_id"]),
                "testy_plan_copy": lambda: service.plan_copy(
                    arguments["plan_ids"],
                    dst_plan_id=arguments.get("dst_plan_id"),
                    keep_assignee=arguments.get("keep_assignee", False),
                ),
                "testy_user_list": lambda: service.user_list(**arguments),
                "testy_project_list": lambda: service.project_list(**arguments),
            }
            if name not in dispatch:
                raise TestyError("unsupported", "Tool is not supported by this Testy capability matrix", operation=name)
            token = transport.begin_mutation_tracking()
            progress_token = progress.begin_progress(_progress_callback(ctx, params))
            started = time.monotonic()
            try:
                service, data = await execute(name, dispatch[name], assign)
            finally:
                recorded = transport.mutation_recorded()
                transport.end_mutation_tracking(token)
                progress.end_progress(progress_token)
                _log_operation(name, started, recorded)
            return _success(data, service, arguments.get("project_id"), name)
        except TestyError as exc:
            _log.logger().warning("tool %s failed", _log.describe({"operation": name, "code": exc.code}))
            return _error(_write_outcome_error(exc, name, recorded))
        except Exception:
            _log.logger().warning("tool %s failed", _log.describe({"operation": name, "code": "upstream_error"}))
            return _error(
                _write_outcome_error(
                    TestyError("upstream_error", "Testy operation failed", operation=name), name, recorded
                )
            )

    return Server(
        "testy-mcp",
        version=_server_version(),
        instructions=INSTRUCTIONS,
        lifespan=lifespan,
        on_list_prompts=_list_prompts,
        on_get_prompt=_get_prompt,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def _cli_parser() -> argparse.ArgumentParser:
    """Собирает CLI сервера: STDIO по умолчанию плюс configure и doctor"""

    parser = argparse.ArgumentParser(prog="testy-mcp-server", description="Serve the Testy MCP catalog over STDIO")
    parser.add_argument(
        "--version",
        action="version",
        version=_server_version(),
        help="Print the installed package version and exit without starting an MCP session",
    )
    parser.add_argument(
        "--debug-dev", action="store_true", help="Debug MCP only against TESTY_DEV_URL; never fall back to TESTY_URL",
    )
    parser.add_argument(
        "--profile",
        choices=list(PROFILES),
        default=None,
        help="Tool catalog to expose: full (default) or core. Overrides TESTY_MCP_PROFILE.",
    )
    parser.add_argument(
        "--access",
        choices=list(transport.ACCESS_MODES),
        default=None,
        help="Access mode: write (default) or read. read hides and refuses every tool that changes Testy.",
    )
    commands = parser.add_subparsers(dest="command")

    admin = commands.add_parser("admin", help="Открыть локальную админку Testy MCP")
    admin.add_argument("--json", action="store_true")
    admin.add_argument("--port", type=int, default=0)

    settings = commands.add_parser(
        "configure",
        help="Write the user settings file with 0600 permissions without echoing secrets",
    )
    settings.add_argument("--url", required=True, help="Base URL of the Testy instance")
    settings.add_argument(
        "--dev-url",
        default=None,
        help="Pin a separate debug settings file to DEV. MCP data requests then require --debug-dev",
    )
    settings.add_argument("--project-id", required=True, help="Default Testy project id")
    settings.add_argument("--username", default=None, help="Testy login; the password comes from the environment or a prompt")
    settings.add_argument("--path", default=None, help="Settings file to write; defaults to the per-user plugin.env")
    settings.add_argument("--password-stdin", action="store_true", help="Read the password from stdin instead of the environment or a prompt")
    settings.add_argument("--token-stdin", action="store_true", help="Read the API token from stdin instead of the environment or a prompt")
    settings.add_argument("--live", action="store_true", help="Verify the credentials against Testy after writing")
    settings.add_argument(
        "--access",
        choices=list(transport.ACCESS_MODES),
        default=None,
        help="Keep the stored access mode when omitted; read makes every later session read-only",
    )

    report = commands.add_parser("doctor", help="Report the resolved configuration and, with --live, its validity")
    report.add_argument("--path", default=None, help="Settings file to report; defaults to the per-user plugin.env")
    report.add_argument("--live", action="store_true", help="Read the signed-in Testy account to verify the credentials")

    edit = commands.add_parser(
        "settings",
        help="Create the settings file from the template when missing and open it in $EDITOR",
    )
    edit.add_argument("--path", default=None, help="Settings file to create or edit; defaults to the per-user plugin.env")
    edit.add_argument("--print", dest="print_only", action="store_true", help="Print the path and the template instead of opening an editor")

    account = commands.add_parser("account", help="Manage the JSON account registry")
    account_commands = account.add_subparsers(dest="account_command", required=True)
    add = account_commands.add_parser("add", help="Create or update an account")
    add.add_argument("alias", nargs="?")
    add.add_argument("--url")
    add.add_argument("--stand", help="Имя сохранённого стенда вместо URL")
    add.add_argument("--project-id")
    add.add_argument("--no-input", action="store_true", help="Не задавать вопросов, использовать флаги")
    add.add_argument("--username")
    credentials = add.add_mutually_exclusive_group()
    credentials.add_argument("--password-stdin", action="store_true")
    credentials.add_argument("--token-stdin", action="store_true")
    credentials.add_argument("--prompt-secret", action="store_true", help="Ignore saved credentials and prompt without echo")
    activation = add.add_mutually_exclusive_group()
    activation.add_argument("--make-active", action="store_true", help="Set the saved default account")
    activation.add_argument("--activate-if-empty", action="store_true", help="Select only if no default is saved")
    add.add_argument("--access", choices=list(transport.ACCESS_MODES))
    add.add_argument("--accounts-file")
    add.add_argument("--live", action="store_true")
    for command, help_text in (("list", "List accounts"), ("use", "Set active account"), ("rm", "Remove account")):
        sub = account_commands.add_parser(command, help=help_text)
        if command == "list":
            sub.add_argument("--accounts-file")
            sub.add_argument("--json", action="store_true")
        elif command == "use":
            sub.add_argument("alias")
            sub.add_argument("--accounts-file")
        else:
            sub.add_argument("alias")
            sub.add_argument("--confirm")
            sub.add_argument("--accounts-file")
    return parser


def _cli_profile(argv: list[str]) -> str | None:
    """Читает явно указанный профиль из аргументов командной строки"""

    return _cli_parser().parse_args(argv).profile


def _credentials_from_environment() -> dict[str, str]:
    """Берёт секреты из окружения процесса, никогда из argv и не из чужого файла настроек"""

    return {name: value for name, value in PROCESS_SECRETS.items() if isinstance(value, str)}


def _prompt_secret(name: str, label: str) -> str:
    """Запрашивает секрет у терминала без эха и отказывает вне интерактивной сессии"""

    if not sys.stdin.isatty():
        print(
            f"testy-mcp-server: {name} is not set and stdin is not a terminal; export {name} instead",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        return getpass.getpass(f"{label}: ")
    except (EOFError, KeyboardInterrupt):
        print(f"testy-mcp-server: {name} was not provided", file=sys.stderr)
        raise SystemExit(2)


def _read_secret_stdin(name: str) -> str:
    """Читает секрет одной строкой из stdin: так его передаёт менеджер секретов без argv"""

    value = sys.stdin.readline().rstrip("\r\n")
    if not value:
        print(f"testy-mcp-server: stdin carried no {name}", file=sys.stderr)
        raise SystemExit(2)
    return value


def _run_configure(arguments: argparse.Namespace) -> int:
    """Записывает настройки и печатает безопасный отчёт без секретов"""

    if arguments.password_stdin and arguments.token_stdin:
        print("testy-mcp-server: use either --password-stdin or --token-stdin", file=sys.stderr)
        return 2
    secrets = _credentials_from_environment()
    if arguments.password_stdin:
        secrets["TESTY_PASSWORD"] = _read_secret_stdin("TESTY_PASSWORD")
        secrets.pop("TESTY_API_TOKEN", None)
    elif arguments.token_stdin:
        secrets["TESTY_API_TOKEN"] = _read_secret_stdin("TESTY_API_TOKEN")
        secrets.pop("TESTY_PASSWORD", None)
        if arguments.username:
            print("testy-mcp-server: --token-stdin does not take --username", file=sys.stderr)
            return 2
    values = {
        "TESTY_URL": arguments.url.strip(),
        "TESTY_DEV_URL": (arguments.dev_url or "").strip(),
        "TESTY_PROJECT_ID": str(arguments.project_id).strip(),
        "TESTY_USERNAME": (arguments.username or "").strip(),
        "TESTY_PASSWORD": secrets.get("TESTY_PASSWORD", ""),
        "TESTY_API_TOKEN": secrets.get("TESTY_API_TOKEN", ""),
    }
    if arguments.access:
        # An omitted flag keeps whatever the file already says; configure never widens
        # a read-only session by itself.
        values[configure.ACCESS_FIELD] = arguments.access
    # Changing the stand is usually one field. Keep the credentials already in the
    # target file unless the caller supplied new ones, so `--url` does not force a
    # password prompt or a secret in argv for an unchanged account.
    target_path = configure._target_path(arguments.path)
    previous = configure.existing_values(target_path)
    token_requested = bool(secrets.get("TESTY_API_TOKEN")) or arguments.token_stdin
    password_requested = bool(secrets.get("TESTY_PASSWORD")) or arguments.password_stdin
    if not token_requested and not password_requested:
        previous_token = previous.get("TESTY_API_TOKEN", "")
        previous_password = previous.get("TESTY_PASSWORD", "")
        # An explicit login means a password account, so a stored token is not carried over.
        if values["TESTY_USERNAME"]:
            if not values["TESTY_PASSWORD"]:
                values["TESTY_PASSWORD"] = previous_password
        else:
            values["TESTY_USERNAME"] = previous.get("TESTY_USERNAME", "")
            # A token file stays a token file, a password file stays a password file.
            if previous_token and not previous_password:
                values["TESTY_API_TOKEN"] = previous_token
            elif previous_password and not values["TESTY_PASSWORD"]:
                values["TESTY_PASSWORD"] = previous_password
    if not values["TESTY_PASSWORD"] and not values["TESTY_API_TOKEN"]:
        if values["TESTY_USERNAME"]:
            values["TESTY_PASSWORD"] = _prompt_secret("TESTY_PASSWORD", "Testy password")
        else:
            values["TESTY_API_TOKEN"] = _prompt_secret("TESTY_API_TOKEN", "Testy API token")
    try:
        path = configure.write_settings(values, target=arguments.path)
    except TestyError as error:
        print(json.dumps({"status": "error", **error.as_dict()}), file=sys.stderr)
        return 2
    saved = {name: environ.get(name) for name in configure.SETTING_ENVIRONMENT}
    try:
        config = configure.load_file(path)
        report = configure.describe(config, path=path)
        if arguments.live:
            report["live"] = configure.live_check(config, path=path)
    finally:
        for name, value in saved.items():
            if value is None:
                environ.pop(name, None)
            else:
                environ[name] = value
    report["status"] = "configured"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["configured"] and report.get("live", {"ok": True})["ok"] else 1


def _run_doctor(arguments: argparse.Namespace) -> int:
    """Печатает разрешённую конфигурацию и, по запросу, результат живой проверки"""

    report = configure.doctor(target=arguments.path, live=arguments.live)
    report["status"] = "ok" if report["configured"] else "unconfigured"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["configured"]:
        return 1
    return 0 if report.get("live", {"ok": True})["ok"] else 1


def _run_settings(arguments: argparse.Namespace) -> int:
    """Создаёт файл настроек из шаблона и открывает его в редакторе

    Настройка — это правка одного-двух полей в текстовом файле, поэтому команда
    не спрашивает значения: она даёт файл и редактор. Значения принимает
    `configure` для неинтерактивных сценариев и передачи секрета пайпом.
    """

    try:
        path, created = configure.ensure_settings_file(arguments.path)
    except TestyError as error:
        print(json.dumps({"status": "error", **error.as_dict()}, ensure_ascii=False), file=sys.stderr)
        return 2
    content = path.read_text(encoding="utf-8")
    # `template` is what lets a caller tell an empty scaffold from a filled file:
    # the first run creates the commented template, so an untouched file reads as blank.
    report = {
        "status": "created" if created else "exists",
        "settings_path": str(path),
        "file_mode": f"{stat.S_IMODE(path.stat().st_mode):04o}",
        "template": created or not content.strip(),
        "configured": configure.is_configured(configure.setting_values(content)),
    }
    if arguments.print_only or not sys.stdin.isatty():
        # The file holds the password or token; printing it verbatim would leak it.
        report["content"] = configure.redact_content(content)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    editor = environ.get("EDITOR") or environ.get("VISUAL") or "vi"
    try:
        completed = subprocess.run([editor, str(path)], check=False)
    except FileNotFoundError:
        print(
            f"testy-mcp-server: editor {editor!r} was not found; edit {path} manually",
            file=sys.stderr,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    report["editor"] = editor
    report["editor_exit_code"] = completed.returncode
    report["status"] = "edited" if completed.returncode == 0 else "editor_failed"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if completed.returncode == 0 else 2


def _run_account(arguments: argparse.Namespace) -> int:
    from testy_mcp import _accounts
    try:
        path = arguments.accounts_file
        if arguments.account_command == "list":
            print(json.dumps(_accounts.list_accounts(path), ensure_ascii=False, indent=2))
            return 0
        if arguments.account_command == "use":
            _accounts.set_active(arguments.alias, path)
            print(json.dumps({"active": arguments.alias}))
            return 0
        if arguments.account_command == "rm":
            _accounts.remove_account(arguments.alias, arguments.confirm or "", path)
            print(json.dumps({"removed": arguments.alias}))
            return 0
        if arguments.stand and arguments.url:
            raise TestyError("validation_error", "Укажите --stand без --url")
        if not (arguments.alias and (arguments.url or arguments.stand) and arguments.project_id):
            if arguments.no_input or not sys.stdin.isatty() or arguments.password_stdin or arguments.token_stdin:
                raise TestyError("validation_error", "Укажите имя аккаунта, --url и --project-id или запустите мастер в терминале")
            from testy_mcp import _account_wizard

            return _account_wizard.run(arguments)
        if arguments.no_input and arguments.prompt_secret:
            raise TestyError("validation_error", "--no-input несовместим с --prompt-secret")
        item = {"alias": arguments.alias, "project_id": int(arguments.project_id)}
        if arguments.stand:
            item["stand"] = arguments.stand
        else:
            item["url"] = arguments.url
        if arguments.access:
            item["access"] = arguments.access
        if arguments.username:
            item["username"] = arguments.username
        if arguments.prompt_secret:
            if arguments.username:
                item["password"] = _prompt_secret("TESTY_PASSWORD", "Testy password")
            else:
                item["token"] = _prompt_secret("TESTY_API_TOKEN", "Testy API token")
        elif arguments.password_stdin:
            item["password"] = _read_secret_stdin("TESTY_PASSWORD")
        elif arguments.token_stdin:
            item["token"] = _read_secret_stdin("TESTY_API_TOKEN")
        else:
            secrets = _credentials_from_environment()
            entries = _accounts.load_registry(_accounts.registry_path(path))["accounts"]
            old: dict[str, Any] = next((
                entry for entry in entries
                if entry["alias"] == arguments.alias and entry.get("url") == arguments.url and entry.get("stand") == arguments.stand
            ), {})
            if arguments.username:
                previous = old.get("password") if old.get("username") == arguments.username else None
                password = secrets.get("TESTY_PASSWORD") or previous
                if not password and arguments.no_input:
                    raise TestyError("configuration_error", "Передайте пароль через --password-stdin")
                item["password"] = password or _prompt_secret("TESTY_PASSWORD", "Testy password")
            elif secrets.get("TESTY_API_TOKEN"):
                item["token"] = secrets["TESTY_API_TOKEN"]
            elif old:
                item.update({field: old[field] for field in ("username", "password", "token") if field in old})
            elif not arguments.no_input and sys.stdin.isatty():
                item["token"] = _prompt_secret("TESTY_API_TOKEN", "Testy API token")
            else:
                raise TestyError("configuration_error", "Credentials required: use --username with TESTY_PASSWORD, "
                                 "--token-stdin or TESTY_API_TOKEN")
        _accounts.add_or_update_account(item, path, make_active=arguments.make_active,
                                        activate_if_empty=arguments.activate_if_empty)
        report = _accounts.list_accounts(path)
        if arguments.live:
            registry = _accounts.load_registry(path)
            saved = _accounts.lookup(registry, arguments.alias)
            report["live"] = configure.live_check(_accounts.account_config(saved, registry=registry))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if arguments.live and not report["live"]["ok"] else 0
    except (EOFError, KeyboardInterrupt):
        print("\nОперация отменена.", file=sys.stderr)
        return 130
    except (TestyError, ValueError) as error:
        print(f"testy-mcp-server: {error}", file=sys.stderr)
        return 2


def _run_command(arguments: argparse.Namespace) -> int:
    """Выполняет подкоманду CLI до запуска STDIO"""

    if arguments.command == "admin":
        import threading

        profile = _entry_profile(arguments.profile)
        access = _entry_access(arguments.access)
        service = TestyService()
        try:
            result = service.admin(profile=profile, access=access, tool_count=len(select_tools(profile, access)),
                                   version=_server_version(), port=arguments.port)
            print(json.dumps(result, ensure_ascii=False) if arguments.json else result["browser_url"], flush=True)
            threading.Event().wait()
        except KeyboardInterrupt:
            return 0
        except (OSError, OverflowError):
            print("Не удалось открыть локальный порт админки", file=sys.stderr)
            return 2
        finally:
            service.close()
        return 0
    if arguments.command == "configure":
        return _run_configure(arguments)
    if arguments.command == "settings":
        return _run_settings(arguments)
    if arguments.command == "account":
        return _run_account(arguments)
    return _run_doctor(arguments)


def _entry_profile(cli_profile: str | None) -> str:
    """Выбирает профиль для процесса и завершает его кодом 2 при неизвестном значении"""

    profile = resolve_profile(cli_profile)
    if profile not in PROFILES:
        print(
            f"testy-mcp-server: unknown profile {profile!r}; use one of: {', '.join(PROFILES)}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return profile


def _entry_access(cli_access: str | None) -> str:
    """Выбирает режим доступа и завершает процесс кодом 2 при неизвестном значении"""

    access = resolve_access(cli_access)
    if access not in transport.ACCESS_MODES:
        print(
            f"testy-mcp-server: unknown access mode {access!r}; use one of: "
            f"{', '.join(transport.ACCESS_MODES)}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return access


async def main(profile: str | None = None, access: str | None = None, *, debug_dev: bool = False) -> None:
    """Запускает MCP-сервер поверх стандартных потоков процесса"""

    effective_access = _entry_access(access)

    def service_factory() -> TestyService:
        return TestyService(transport.TestyClient(transport.TestyConfig.from_env(access=effective_access), debug_dev=debug_dev))

    server = build_server(service_factory, profile=_entry_profile(profile), access=effective_access)
    async with stdio.stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main_sync(argv: list[str] | None = None) -> None:
    """Точка входа консольного скрипта testy-mcp-server"""

    arguments = _cli_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if arguments.command is not None:
        if arguments.debug_dev:
            raise SystemExit("--debug-dev is only valid for an MCP server session")
        raise SystemExit(_run_command(arguments))
    asyncio.run(main(arguments.profile, arguments.access, debug_dev=arguments.debug_dev))


if __name__ == "__main__":
    main_sync()
