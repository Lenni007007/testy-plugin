---
name: testy-manual-review
description: 'Проверяет ручной тест в плане Testy или отдельный кейс. При `TESTY_MCP_ACCESS=read` не вносит правки. Используйте, когда нужно оценить тест-дизайн, сравнить кейсы или исправить замечания.'
compatibility: 'Requires the testy plugin: its MCP server provides the testy_* tools this skill calls.'
---

# Testy Manual Review

Review manual Testy cases with the Testy MCP server shipped in this plugin. The skill reads Testy only: do not modify cases, comments, labels, or attachments without the explicit authorization described in the standard. Report the case's actual labels as-is; the review does not inspect the automation codebase and does not propose metadata changes.

## Input

Accept either:

- a Testy **plan-test record ID** — the value shown for a testcase inside a test plan (for example `20271`);
- a **testcase ID** (for example `3685`).

Optionally, the request may name a `rules_root` directory with external review rules. When supplied, the directory must contain a non-empty `review_standard.md`; `calibration.md` is optional. The skill never assumes a default consumer path.

Resolve the input through `testy_review_bundle`: pass `plan_test_id` for one plan-test record, or `case_id` for one testcase, and always pass `max_cases=1`, because this skill loads the full plan comparison separately below. The bundle returns the selected record and a bounded plan membership; do not treat its `tests[]` slice as complete. For the default comparison, read every direct plan-test record with `testy_plan_tests_list` (`plan_id`, `project_id`, `direct=true`) and fetch each current case body with `testy_case_get`. Use a suite or explicit case set only when the user defines that scope. The bundle is not a project-wide loader.

When the input is a testcase ID and it appears in several plans, state which resolved plan was used.

## Required Context

Resolve the rule sources before forming findings:

- When the request supplies `rules_root`, read `<rules_root>/review_standard.md` and, when present, `<rules_root>/calibration.md`. These files replace the bundled references; do not merge them.
- Otherwise read `references/review_standard.md`. A project calibration, when needed, arrives only through `rules_root` as `calibration.md`.
- Read the `testy-case-contract` skill — canonical field meanings, status-label lifecycle, and user-facing links.

Available instructions for the reviewed project may be used only as confirmed additional evidence; no consumer checkout is required. No project calibration ships with the plugin: it is caller-supplied through `rules_root`.

## Testy access

`testy_config` returns the resolved connection context — the settings file that supplied values, the settings template path, the instance base URL, the default project id, and whether the integration is configured. It is the only source of the plugin's external parameters; never read `.env`, the home settings file, or environment variables from a skill.

Read `testy_config` before any Testy call. If `configured` is `false`, name the returned `settings_template` and `setup_command` and tell the user to run it; do not run a review with incomplete configuration.

Use `testy_review_bundle` for the selected record, target case, hierarchy, bounded membership, history, comments, and attachment metadata. For a complete default plan comparison, page `testy_plan_tests_list` with the selected `plan_id`, its `project_id`, and `direct=true`; retrieve case bodies with `testy_case_get`. Use the narrower reads for user-defined comparison scopes or project-wide analog search.

- `testy_plan_test_get` — one plan-test record;
- `testy_plan_tree` — the displayed plan hierarchy;
- `testy_plan_tests_list` — paginated plan membership;
- `testy_case_get`, `testy_case_history`, `testy_case_list` — case content, history, and project-wide case search;
- `testy_comment_list` — comments attached to a plan-test record.

Agent-side Testy access is this plugin only: never call Testy HTTP endpoints, never read `.env`, the home settings file, or environment variables, and never use a Testy client, script, or cache owned by the consuming repository. There is no fallback transport: when a tool is unavailable or fails, report that exact failure immediately and stop. Comments belong to the plan-test record, not to the testcase response.

## Workflow

1. Read the connection context with `testy_config`, resolve the supplied ID, and load the selected plan-test or testcase bundle with `max_cases=1`. For the default plan-wide comparison, page `testy_plan_tests_list` with its `plan_id`, `project_id`, and `direct=true` until `next_page` is empty — in plan-scoped mode `next_page` is the next page number, so repeat the same arguments with `page=<that number>` — then fetch every current case body with `testy_case_get`; keep bundle history and comment limits bounded unless more is explicitly needed.
2. Resolve the rule sources as described in Required Context, then read `testy-case-contract`; the resolved rules define findings, severities, and output, while the contract owns field meanings, lifecycle, and canonical links.
3. Treat the current case body as the specification and history or plan-test comments as context; report a conflict between them as a question to the owner.
4. Compare the target with every current direct case in the same Testy plan by default; use a suite or explicit case set only when the user defines that scope. Also find analogs outside the plan through project-wide case-name search using the `project_id` returned by `testy_review_bundle`; when the calibration applies, use its analog axes for the series comparison.
5. Assess title and scope, preconditions and data, steps and expected results, repeatability and cleanup, and applicable test-design techniques. Report the case's actual labels as-is; do not inspect the automation codebase and do not propose metadata changes.
6. Render the review in the mandatory layout, including for every finding that changes case or step text a bold step or case heading, a plain-Russian `Почему:` explanation above each changed field, and fenced `text` blocks with full proposed field values, then deliver findings as an interactive fix list and collect the user's selection before any write.
7. Before each write, perform a fresh read of the current case to obtain its `expected_version`; present the exact before/after text in the structured blocks, update only selected fields through `testy_case_update`, preserve step ids and attachments, verify each changed case with a GET, and report every applied change with a bold heading, inline-code field labels, a `Почему:` line above every changed field, and fenced `diff` blocks with removed and added lines visually highlighted per the resolved standard.
8. Closing the review itself — the project-resolved `manual_unreviewed` → `reviewed` transition and the plan-test status — belongs to the `testy-review-finish` skill and happens only on a separate request.
9. When the bundle cannot be loaded, report the exact failure and stop: a locally saved case or snapshot is not a substitute for the live bundle, and no review may be built from one.

When reporting a manual testcase link, build it from the resolved IDs and the configured instance: `<base_url>/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`, where `base_url` comes from `testy_config` and `project_id`/`plan_id` come from the selected record bundle — never from a fixed project number. When `base_url` is `null`, print the path alone (`/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`). Never present `/cases/<case_id>/` as the user-facing link; `/api/v2/cases/<case_id>/` is API-only.

## Output

Report in Russian. Use the exact report layout defined by the resolved review standard, including the case labels, plan comparison, analog comparison, findings, the conclusion, and the interactive fix-selection prompt. If the resolved standard omits a layout, use the bundled `references/review_standard.md` layout. Do not add a service preamble. After applying fixes, report changed steps and fields in the structured blocks defined by the resolved standard: bold step or case heading, inline-code field labels, a `Почему:` line above every changed field explaining the change in practical product terms, fenced `diff` blocks with removed and added lines visually highlighted, and fenced `text` blocks for unchanged fields of a shown step.

## Rules

- Never assume or hardcode a consumer rules path; use `rules_root` only when the request supplies it. A supplied directory that is missing, unreadable, or lacks a non-empty `review_standard.md` is an error: report it and stop. Do not merge external rules with the bundled files.
- Do not modify Testy records before the user explicitly selects fixes; apply only selected body edits through `testy_case_update`. Labels are reported read-only, and the review closure belongs to `testy-review-finish`.
- Keep proposed case text in bold-headed fenced `text` blocks and applied changes in bold-headed fenced `diff`/`text` blocks per the resolved standard; never render a step's proposed or changed text only as inline prose.
- Put a plain-Russian `Почему:` line above every changed field in both the proposed blocks and the applied `diff` blocks: explain why the change is needed through practical product behavior, not abstract quality wording or a copy of `Проблема`.
- Treat a finding the user declines or leaves unselected as an owner decision: record it once as waived, do not repeat it, and do not block review closure solely because it remains open.
- For a multi-case fix sequence, stop after the first failed write and report the confirmed partial completion; never retry automatically.
- If the live bundle or another required MCP call fails, report the exact error and stop; never substitute a snapshot or another transport.
## Related Sources

- caller-supplied `rules_root` — optional external `review_standard.md` and `calibration.md`; replaces the bundled references for that review
- `references/review_standard.md`
- caller-supplied `<rules_root>/calibration.md` — optional project vocabulary, reference model, baseline findings, and analog axes; never bundled
- `testy-case-contract` — canonical Testy field, lifecycle, and link contract
- instructions for the current project, only when available and used as confirmed additional evidence
- `testy-review-finish` — the plugin skill that closes a reviewed case through the project-resolved `manual_unreviewed` → `reviewed` transition and the plan-test status
- the plugin's own `README.md` (plugin installation, settings files, and Testy credentials)

