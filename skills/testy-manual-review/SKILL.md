---
name: testy-manual-review
description: Shipped by the testy plugin and needs its MCP server. Read and review one manual Testy plan-test record or testcase. Use when a user asks to inspect one review record, assess test-design quality, or compare a case with analogous cases for other entities, pages, or project-specific variants. The bundle does not provide a plan-wide or project-wide comment list.
compatibility: Requires the testy plugin: its MCP server provides the testy_* tools this skill calls.
---

# Testy Manual Review

Review manual Testy cases with the Testy MCP server shipped in this plugin. The skill reads Testy only: do not modify cases, comments, labels, or attachments without the explicit authorization described in the standard.

## Input

Accept either:

- a Testy **plan-test record ID** — the value shown for a testcase inside a test plan (for example `20271`);
- a **testcase ID** (for example `3685`).

Resolve the input through the MCP tool `testy_review_bundle`: pass `plan_test_id` for one plan-test record, or `case_id` for one testcase. The bundle returns the selected plan-test, its case body, the plan and hierarchy, a bounded `tests[]` membership set (default `max_cases=100`), per-case history (default `max_history_per_case=20`), plan-test comments (default `max_comments_per_test=50`), and attachment metadata unless `include_attachments=false`. It is not a project-wide loader; use `testy_plan_tests_list` or `testy_case_list` for comparison data outside the bounded plan set. Passing null for a bound requests the unbounded selected scope and may produce a large response.

When the input is a testcase ID and it appears in several plans, state which resolved plan was used.

## Required Context

Read before forming findings:

- `references/review_standard.md` — the review standard, severity scale, and the mandatory output format;
- `references/a client project-calibration.md` — the bundled project calibration: metadata conventions, vocabulary, automation cross-check, analog axes, and known baseline findings. It is part of this skill; read it directly, and never look for a calibration path in `testy_config` or in the environment. When the reviewed project is not `a client project`, say so and apply only the general rules of the standard.

Read the project instructions available in the working directory (`AGENTS.md` and the docs they route to) when the review must also match project-specific documentation rules.

## MCP tool mapping

`testy_config` returns the resolved connection context — the settings file that supplied values, the settings template path, the instance base URL, the default project id, and whether the integration is configured. It is the only source of the plugin's external parameters; never read `.env`, the home settings file, or environment variables from a skill.

Read `testy_config` before any Testy call. If `configured` is `false`, tell the user to fill `TESTY_URL` and `TESTY_PROJECT_ID` in the returned `settings_template` and do not run a review with incomplete configuration.

Use `testy_review_bundle` for the one-record read-only workflow: the server owns target resolution, case body, a bounded plan-membership slice, history, record comments, and attachment metadata. The bundle is not a project-wide loader. Use the narrower read tools when the user asks for a comparison set or one resource rather than the selected bounded bundle:

- `testy_plan_test_get` — one plan-test record;
- `testy_plan_tree` — the displayed plan hierarchy;
- `testy_plan_tests_list` — paginated plan membership;
- `testy_case_get`, `testy_case_history`, `testy_case_list` — case content, history, and project-wide case search;
- `testy_comment_list` — comments attached to a plan-test record.

Agent-side Testy access is this plugin only: never call Testy HTTP endpoints, never read `.env`, the home settings file, or environment variables, and never use a Testy client, script, or cache owned by the consuming repository. There is no fallback transport: when a tool is unavailable or fails, report that exact failure immediately and stop. Comments belong to the plan-test record, not to the testcase response.

## Workflow

1. Read the connection context with `testy_config`, resolve the supplied ID, and load the selected plan-test or testcase context plus the bounded plan membership returned by the bundle; do not request null limits or a wider comparison set unless the user explicitly asks for it.
2. Read the review standard and the bundled calibration; the standard defines findings, severities, and the output layout, the calibration defines what counts as a deviation in this project.
3. Treat the current case body as the specification and history or plan-test comments as context; report a conflict between them as a question to the owner.
4. Compare the target with other cases only when the user declares a comparison scope; the bundle supplies a bounded membership set, not the whole project. Find analogous cases outside that scope with project-wide case search.
5. Assess title and scope, preconditions and data, steps and expected results, repeatability and cleanup, metadata, and the applicable test-design techniques.
6. Render the review in the mandatory layout, then deliver findings as an interactive fix list and collect the user's selection before any write.
7. Apply only the selected fixes: present the exact before/after text, update case bodies through `testy_case_update` with the current `expected_version`, keep step ids and attachments, and verify each changed case with a GET.
8. Delegate every metadata-binding fix — `auto_name` and the project-resolved lifecycle roles — to the `testy-autotest-metadata` skill after the user's explicit authorization; never repair a binding with `testy_case_update` or the low-level label tools. Closing the review itself — the project-resolved `manual_unreviewed` → `reviewed` transition and the plan-test status — belongs to the `testy-review-finish` skill.
9. When the bundle cannot be loaded, report the exact failure and stop: a locally saved case or snapshot is not a substitute for the live bundle, and no review may be built from one.

When reporting a manual testcase link, build it from the resolved IDs and the configured instance: `<base_url>/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`, where `base_url` comes from `testy_config` and `project_id`/`plan_id` come from the selected record bundle — never from a fixed project number. When `base_url` is `null`, print the path alone (`/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`). Never present `/cases/<case_id>/` as the user-facing link; `/api/v2/cases/<case_id>/` is API-only.

## Related Sources

- `references/review_standard.md`
- `references/a client project-calibration.md` — the bundled project calibration
- `testy_config` (loaded settings file, settings template, instance base URL, default project id, configured flag)
- `testy-autotest-metadata` — the plugin skill that owns the verified metadata-binding write
- `testy-review-finish` — the plugin skill that closes a reviewed case through the project-resolved manual_unreviewed → reviewed transition and the plan-test status
- the plugin's own `README.md` (plugin installation, settings files, and Testy credentials)

