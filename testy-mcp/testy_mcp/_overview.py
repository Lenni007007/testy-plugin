"""Хранит заранее написанный обзор интеграции для ответа на «что умеет плагин»

Обзор отвечает на вопрос человека, а матрица `capabilities()` — на вопрос агента о
точных именах операций. Описания скиллов и примеры запросов для профиля core
не зависят от настроек подключения и не требуют доступа к проекту.
"""

from __future__ import annotations

from typing import Final


OVERVIEW: Final[dict[str, object]] = {
    "kind": "testy-integration-overview",
    "scope": (
        "Everything reachable through the testy MCP server, consumer skills and sample requests for core. "
        "Read this before answering a question about what the plugin or the server can do; read "
        "testy_capabilities only when exact operation names are needed."
    ),
    "groups": [
        {
            "area": "Cases",
            "can": [
                "list, filter by project label, search by name, and page through cases",
                "count cases by label, suite, or archive state",
                "read one case, its version history, and the autotests bound to it",
                "create, update one or many, copy, bulk-copy, archive, restore, and delete",
                "restore an earlier version of a case",
                "add and remove case labels without touching unrelated labels",
                "attach cases to plans",
                "read or export one case as an offline snapshot",
                "bind a case to its autotest and run the manual-to-reviewed transition",
            ],
        },
        {
            "area": "Plans and their records",
            "can": [
                "list, read, and page plans; read the plan tree, subtree, breadcrumbs, and ancestors",
                "read progress, plan statistics, project statistics, activity, histogram, and assignee progress",
                "create, copy, and delete plans",
                "add, remove, or replace plan membership; a replacement needs the complete case ID snapshot",
                "read plan-test records, resolve the record of one case, and list their results",
                "reassign a plan-test record, set its result status, and bulk-update several records",
            ],
        },
        {
            "area": "Results, statuses, and review",
            "can": [
                "list, read, create, update, and delete plan-test results",
                "clear one result attribute across a record",
                "create, update, and delete the project result-status dictionary",
                "read a complete review payload for one case",
                "close a review: reviewed role, passed-or-failed status, optional comment",
            ],
        },
        {
            "area": "Suites, dictionaries, and parameters",
            "can": [
                "read suites, their subtree, ancestors, breadcrumbs, and the plans they belong to",
                "create, update, copy, and delete suites; union suites into one view",
                "read project labels and statuses",
                "create, update, and delete case attributes and their content types",
                "create, update, and delete plan parameters",
            ],
        },
        {
            "area": "Comments, attachments, and test runs",
            "can": [
                "list, read, create, update, and delete comments on a plan-test record",
                "upload, list, read, and delete attachments; attachment binaries are never downloaded",
                "list, read, create, rename, and delete test runs",
                "add tests to a run and remove them from it",
            ],
        },
        {
            "area": "Projects, people, and access",
            "can": [
                "list and read projects, their members, and their progress",
                "create, update, and delete projects, and file an access request",
                "list and read users and groups",
                "read role permissions; create, update, and delete roles",
                "assign and unassign a user's roles in a project",
                "read notifications and their settings, mark them, and enable or disable them",
                "read the current profile and its UI configuration",
                "report automation coverage for a project",
            ],
        },
        {
            "area": "Connection and self-description",
            "can": [
                "report the resolved non-secret settings and every missing one",
                "open local administration for stands, accounts, connection settings and diagnostics",
                "report the operation matrix of the integration",
                "attest the live instance against the pinned upstream route fingerprint",
            ],
        },
    ],
    "write_safety": [
        "every write reads the current resource first and is verified by reading it again",
        "case update, delete, archive, version restore, step removal, and label removal need expected_version",
        "destructive calls also need a confirmation equal to the resource id",
        "plan membership writes need the complete expected case ID snapshot",
        "an unknown status name is rejected with the project's available statuses instead of being guessed",
        "lifecycle labels are resolved by semantic role from the full project label dictionary; zero matches is not_found and several are ambiguous, never a first match",
    ],
    "boundaries": [
        "this server is the only supported Testy interface; direct HTTP is not available through it",
        "unsupported operations are refused rather than guessed; user management is declared unsupported",
        "attachment binaries are listed and described, never downloaded",
        "credentials are never returned by any tool",
    ],
    "profiles": {
        "full": "every tool the server declares",
        "core": (
            "default catalog for the consumer skills: cases, plans and their membership, plan-test "
            "records, results, comments, attachments, labels, statuses, overview, review, and config. "
            "A tool outside the profile answers unsupported before any Testy call."
        ),
    },
    "access": {
        "write": "the default: read and write operations are offered",
        "read": (
            "only readOnlyHint tools are declared, and every write tool answers read_only before any "
            "Testy call, even when the caller names it directly. Set TESTY_MCP_ACCESS=read in the "
            "settings file or pass --access read."
        ),
    },
    "prompts": ["testy-onboarding", "testy-admin", "testy-manual-review"],
    "skills": [
        {"name": "testy-admin", "purpose": "open local admin and manage stands, accounts, settings and diagnostics"},
        {"name": "testy-onboarding", "purpose": "explain setup, introduce the skills and suggest useful requests"},
        {"name": "testy-capabilities", "purpose": "answer what the plugin and this server can do"},
        {"name": "testy-case-search", "purpose": "find cases by lifecycle mode or by project label"},
        {"name": "testy-case-contract", "purpose": "the canonical case contract: fields, labels, links, offline snapshot"},
        {"name": "testy-manual-review", "purpose": "review manual test design and compare cases for duplicates"},
        {"name": "testy-review-finish", "purpose": "close a review: lifecycle role, plan-test status, comment"},
        {"name": "testy-autotest-metadata", "purpose": "bind a case to its autotest in one verified write"},
    ],
    "examples": [
        "Найди кейсы с меткой manual в моём проекте (testy-case-search)",
        "Покажи состав тест-плана 123 (testy_plan_tests_list)",
        "Разбери шаги и ожидаемые результаты кейса 3685 (testy_review_bundle)",
        "Проверь, нет ли в плане 123 дублей кейса 3685 и все ли шаги описаны (testy-manual-review)",
        "Заверши ревью кейса 3685 в плане 123: поставь метку reviewed и результат Passed (testy-review-finish)",
        "Отредактируй кейс 3685: уточни ожидаемый результат шага 3, проверив версию (testy_case_update)",
        "Свяжи кейс 3685 с автотестом test_login (testy-autotest-metadata)",
        "Открой админку Testy (testy-admin)",
    ],
}
