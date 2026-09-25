#!/usr/bin/env python3
"""Предоставляет безопасные предметные операции Testy через локальный STDIO MCP-сервер"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version as package_version
from typing import Any

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server import Server, stdio

from testy_mcp._service import CASE_LIST_FIELDS, CASE_STATS_GROUPS, TestyService
from testy_mcp._transport import TestyError, load_project_env


load_project_env()

INSTRUCTIONS = (
    "This server is the sole supported Testy interface; direct HTTP and compatibility fallbacks are prohibited. "
    "Safety rules: never replace plan membership when asked to add cases; "
    "read the current resource before every write; for plan membership writes pass its complete case ID snapshot; "
    "verify every write by "
    "reading it again; comments belong to a plan-test record, not a testcase; "
    "do not download attachment binaries; never expose credentials. Use "
    "pagination for large plans. "
    "Archive, version restore, step removal, and label removal require an expected "
    "version and confirmation equal to the resource ID; the exceptions are "
    "testy_autotest_metadata_sync, which may remove only status:new, gated by the required "
    "replace_status_new boolean and its own immediate fresh-read concurrency check, and "
    "testy_case_review_finish, which may remove only status:new, gated by the required "
    "expected_version of the case it re-reads. "
    "Plan membership writes require the complete "
    "expected case ID list and confirmation equal to the plan ID. "
    "Result statuses are written through the project's shared status dictionary: pass a project status name or "
    "number to testy_result_create, testy_result_update, or testy_plan_test_status_set, and an unknown status is "
    "rejected with the list of available project statuses. Unsupported Testy operations are "
    "rejected rather than guessed."
)


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """Собирает закрытую схему аргументов MCP-инструмента"""

    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


ID = {"type": "integer", "minimum": 1}
PAGE = {"type": "integer", "minimum": 1, "default": 1}
PAGE_SIZE = {"type": "integer", "minimum": 1, "maximum": 200, "default": 100}
VERSION = {"oneOf": [{"type": "string"}, {"type": "integer"}]}
REVIEW_DEFAULTS = {
    "max_cases": 100,
    "max_history_per_case": 20,
    "max_comments_per_test": 50,
}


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
    """Создаёт описание MCP-инструмента с аннотациями безопасности"""

    return types.Tool(
        name=name,
        description=description,
        inputSchema=schema,
        annotations=types.ToolAnnotations(
            readOnlyHint=read_only,
            destructiveHint=destructive,
            idempotentHint=idempotent,
            openWorldHint=open_world,
        ),
    )


def _validate_arguments(name: str, arguments: dict[str, Any], tools: list[types.Tool]) -> None:
    """Проверяет аргументы вызова по объявленной схеме инструмента"""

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
    if next(Draft202012Validator(selected.input_schema).iter_errors(arguments), None) is not None:
        raise TestyError("validation_error", "Tool arguments do not match the declared schema", operation=name)


def tool_definitions() -> list[types.Tool]:
    """Возвращает подтверждённый набор MCP-инструментов и их схемы"""

    list_schema = _schema({"project_id": ID, "page": PAGE, "page_size": PAGE_SIZE})
    return [
        _tool(
            "testy_capabilities",
            "List operations confirmed by the configured Testy integration.",
            _schema({}),
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "testy_config",
            (
                "Return the resolved non-secret Testy configuration: the settings file that supplied values, the "
                "settings template path, the instance base URL, the default project id, and whether the integration "
                "is configured."
            ),
            _schema({}),
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "testy_case_list",
            "List one page of Testy cases. `suite_id` restricts the page to one suite; `search` is a "
            "case-sensitive substring of the case name only, and on an empty first page it is retried once "
            "with ё replaced by е; `labels` takes comma-separated names or IDs from the project label "
            "dictionary and several labels are combined as a union, while an unknown name fails with "
            "`not_found`; `is_archive` includes archived cases in the selection, while `archived_only` "
            "returns only archived cases. `page_size` is capped at 200 and the page is always ordered by "
            "case id, so paging through `page` returns every matching case exactly once. `meta.next_page` "
            "is a full URL and empty on the last page; a `page` beyond the last one returns an empty list "
            "with `meta.total` instead of an error. `meta.total` is the number of cases matching the filters, "
            "`meta.labels_resolved` names each requested label, and `fields` projects every case onto the "
            "listed keys.",
            _schema(
                {
                    **list_schema["properties"],
                    "suite_id": ID,
                    "search": {
                        "type": "string",
                        "description": "Case-sensitive name substring; an empty first page retries once with ё replaced by е",
                    },
                    "labels": {
                        "type": "string",
                        "description": "Project label names or IDs, comma-separated; unknown names fail with not_found",
                    },
                    "is_archive": {
                        "type": "boolean",
                        "default": False,
                        "description": "Include archived cases in the selection",
                    },
                    "archived_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "Return only archived cases; the upstream selection includes archived cases first",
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
            "Count the cases of a project grouped by one dimension: `label` counts every label of the "
            "project dictionary, including labels no case carries; `suite` counts suites that hold cases and "
            "does not include archived cases; `is_archive` includes archived cases and splits them into "
            "`archived` and `active`. `total` depends on `group_by`: it is the number of cases scanned, while "
            "label buckets count one case once per label and need not add up to `total`. Buckets are ordered "
            "by count descending, then by name.",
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
            "Get one Testy case including steps and attachment metadata.",
            _schema({"case_id": ID}, ["case_id"]),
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
            "Get immutable Testy case history.",
            _schema({"case_id": ID, "page": PAGE, "page_size": PAGE_SIZE}, ["case_id"]),
            read_only=True,
        ),
        _tool("testy_suite_get", "Get one Testy suite.", _schema({"suite_id": ID}, ["suite_id"]), read_only=True),
        _tool("testy_plan_list", "List Testy plans.", list_schema, read_only=True),
        _tool("testy_plan_get", "Get one Testy plan.", _schema({"plan_id": ID}, ["plan_id"]), read_only=True),
        _tool(
            "testy_plan_tree",
            "Get the plan hierarchy. Nodes without cases are omitted, the root plan is not included, the full "
            "depth is returned, and each `parent` is an object with `id` and `name`.",
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_plan_tests_list",
            "List plan-test records of the whole plan subtree, or of one plan when direct is true. "
            "`fields` projects each record; compact is id, case (id and name), name, and plan. "
            "Large pages without a projection may be truncated by the caller.",
            _schema(
                {
                    "plan_id": ID,
                    **list_schema["properties"],
                    "direct": {"type": "boolean"},
                    "fields": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["compact", "id", "case", "name", "plan", "status"]},
                        "description": "Project records onto these keys; compact returns id, case (id and name), name, and plan",
                    },
                },
                ["plan_id"],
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
            "Collect review data for one plan-test record or one testcase with bounded defaults.",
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
            "Create a Testy case from a complete payload.",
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
            "Use step_patches for one-step edits or to delete a step with remove: true — a removal requires "
            "confirmation equal to case_id and renumbers the remaining steps from 1; dry_run inspects the "
            "compact diff without PUT; steps entries without id append new steps (existing ids must stay). "
            "The attributes object is replaced as a whole, not merged; unknown patch keys are rejected.",
            _schema(
                {
                    "case_id": ID,
                    "patch": {
                        "type": "object",
                        "properties": {
                            "name": {"type": ["string", "null"]},
                            "description": {"type": ["string", "null"]},
                            "setup": {"type": ["string", "null"]},
                            "scenario": {"type": ["string", "null"]},
                            "expected": {"type": ["string", "null"]},
                            "teardown": {"type": ["string", "null"]},
                            "estimate": {"type": ["number", "string", "null"]},
                            "attributes": {"type": "object"},
                            "labels": {"type": "array"},
                            "steps": {"type": "array"},
                            "step_patches": {
                                "type": "array",
                                "minItems": 1,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "step_id": ID,
                                        "patch": {"type": "object"},
                                        "remove": {"type": "boolean", "default": False},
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
                                },
                            }
                        },
                        "additionalProperties": False,
                    },
                    "expected_version": VERSION,
                    "dry_run": {"type": "boolean", "default": False},
                    "confirmation": {"type": "string"},
                },
                ["case_id", "patch", "expected_version"],
            ),
        ),
        _tool(
            "testy_case_update_batch",
            "Apply case updates sequentially and return a compact per-case diff; no rollback is attempted. "
            "Step removal inside an update requires confirmation equal to the case id.",
            _schema(
                {
                    "updates": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "case_id": ID,
                                "patch": {"type": "object"},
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
            "Create a Testy plan from a complete payload.",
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
            "Delete a plan after checking its complete current membership; confirmation must equal plan_id.",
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
            "Add cases after checking the caller's expected plan membership; confirmation must equal plan_id.",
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
            "Bind a case to its autotest in one verified write: set attributes.auto_name, apply status:auto, and, "
            "when replace_status_new is true and the case carries status:new, replace it with status:rev; every "
            "other label is preserved and a concurrent change blocks the write.",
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
            "Finish the review of one case: remove status:new, add status:rev, and preserve every other label.",
            _schema(
                {"case_id": ID, "expected_version": VERSION, "dry_run": {"type": "boolean"}},
                ["case_id", "expected_version"],
            ),
            destructive=True,
            idempotent=True,
        ),
        _tool(
            "testy_result_create",
            "Append a test result with optional per-step statuses to a plan-test record.",
            _schema(
                {
                    "plan_test_id": ID,
                    "status": {"type": ["string", "integer"]},
                    "comment": {"type": "string", "maxLength": 10000},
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
            "Update the status, comment, or step statuses of a test result.",
            _schema(
                {
                    "result_id": ID,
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
            "Set the current status of a plan-test record to a named project status.",
            _schema(
                {
                    "plan_test_id": ID,
                    "status": {"type": ["string", "integer"]},
                    "comment": {"type": "string", "maxLength": 10000},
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
            "List comments attached to an object. Deleted comments remain in the response as the placeholder "
            "`Comment was deleted` with `deleted_at` set; they are not filtered out.",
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
            "Get one result status.",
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
            "Get statuses currently set across plan-test records.",
            _schema({"plan_id": ID}, ["plan_id"]),
            read_only=True,
        ),
        _tool(
            "testy_test_update",
            "Update the assignee of a plan-test record. `assignee` is a user id from `testy_user_list`; null clears it.",
            _schema(
                {"test_id": ID, "assignee": {"type": ["integer", "null"]}},
                ["test_id", "assignee"],
            ),
        ),
        _tool(
            "testy_suite_list",
            "List suites for a project.",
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
            "Update allowed suite fields.",
            _schema(
                {"suite_id": ID, "patch": {"type": "object"}, "expected_version": VERSION},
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
            "Create a plan parameter from a complete payload.",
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
            "Delete a parameter; confirmation must equal parameter_id.",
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
            "`name` and `filename` duplicate each other, file contents are never downloaded, and page/page_size "
            "are applied by the plugin with meta.total returned.",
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
            "List plan-test records that contain a case. The search scope is the project from settings; filtering "
            "by label id is not supported by `testy_label_list`.",
            _schema({"case_id": ID, "page": PAGE, "page_size": PAGE_SIZE}, ["case_id"]),
            read_only=True,
        ),
        _tool(
            "testy_result_list",
            "List results for a plan-test record.",
            _schema({"test_id": ID, "page": PAGE, "page_size": PAGE_SIZE}, ["test_id"]),
            read_only=True,
        ),
        _tool(
            "testy_test_results_union",
            "Get results and comments of a plan-test record.",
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
            "Copy plans into a new or target parent plan.",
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
            "List users available for assigning a plan-test record; page and page_size are the only filters.",
            _schema({"page": PAGE, "page_size": PAGE_SIZE}),
            read_only=True,
        ),
        _tool(
            "testy_project_list",
            "List available projects. `cases_count` counts non-archived cases only; `is_visible` means listed "
            "to the current user, `is_private` means not public, and `is_manageable` means the current user may "
            "manage the project. When `project_id` is supplied, filtering is local in the plugin and returns one record.",
            list_schema,
            read_only=True,
        ),
    ]


def _success(
    data: Any,
    service: TestyService,
    project_id: int | None = None,
    operation: str | None = None,
) -> types.CallToolResult:
    """Собирает структурированный успешный ответ MCP"""

    if project_id is None and isinstance(data, dict):
        project = data.get("project_id", data.get("project"))
        project_id = project.get("id") if isinstance(project, dict) else project
    meta = {
        "project_id": project_id or service.client.config.project_id,
        "source": "live",
        "next_page": data.get("next_page") if isinstance(data, dict) else None,
    }
    if isinstance(data, dict):
        for key in ("total", "labels_resolved"):
            if key in data:
                meta[key] = data[key]
    if isinstance(data, dict) and data.get("verification_status") == "mismatch":
        body = {
            "ok": False,
            "code": "verification_failed",
            "operation": operation,
            "message": "Testy did not confirm the requested write",
            "retryable": True,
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


def build_server(service_factory: Callable[[], TestyService] = TestyService) -> Server:
    """Создаёт MCP-сервер с внедряемой фабрикой сервиса"""

    service = service_factory()
    operation_lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_: Server):
        """Закрывает сервис после завершения соединения MCP"""

        try:
            yield service
        finally:
            service.close()

    async def list_tools(_: Any, __: Any) -> types.ListToolsResult:
        """Возвращает доступные MCP-инструменты"""

        return types.ListToolsResult(tools=tool_definitions())

    async def call_tool(_: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        """Проверяет и выполняет один вызов MCP-инструмента"""

        arguments = params.arguments or {}
        name = params.name
        tools = tool_definitions()
        try:
            _validate_arguments(name, arguments, tools)
        except TestyError as exc:
            return _error(exc)
        try:
            dispatch = {
                "testy_capabilities": lambda: service.capabilities(),
                "testy_config": lambda: service.config(),
                "testy_case_list": lambda: service.case_list(**arguments),
                "testy_case_stats": lambda: service.case_stats(**arguments),
                "testy_automation_coverage": lambda: service.automation_coverage(
                    arguments["functional_coverage"], project_id=arguments.get("project_id")
                ),
                "testy_case_get": lambda: service.case_get(arguments["case_id"]),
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
                "testy_result_create": lambda: service.result_create(
                    arguments["plan_test_id"],
                    arguments["status"],
                    comment=arguments.get("comment"),
                    steps_results=arguments.get("steps_results"),
                ),
                "testy_result_get": lambda: service.result_get(arguments["result_id"]),
                "testy_result_update": lambda: service.result_update(
                    arguments["result_id"],
                    arguments["patch"],
                    expected_version=arguments.get("expected_version"),
                ),
                "testy_result_delete": lambda: service.result_delete(**arguments),
                "testy_plan_test_status_set": lambda: service.plan_test_status_set(
                    arguments["plan_test_id"],
                    arguments["status"],
                    comment=arguments.get("comment"),
                    dry_run=arguments.get("dry_run", False),
                ),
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
            async with operation_lock:
                data = await asyncio.to_thread(dispatch[name])
            return _success(data, service, arguments.get("project_id"), name)
        except TestyError as exc:
            return _error(exc)
        except Exception:
            return _error(TestyError("upstream_error", "Testy operation failed", operation=name))

    return Server(
        "testy-mcp",
        version=_server_version(),
        instructions=INSTRUCTIONS,
        lifespan=lifespan,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


async def main() -> None:
    """Запускает MCP-сервер поверх стандартных потоков процесса"""

    server = build_server()
    async with stdio.stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main_sync() -> None:
    """Точка входа консольного скрипта testy-mcp-server"""

    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
