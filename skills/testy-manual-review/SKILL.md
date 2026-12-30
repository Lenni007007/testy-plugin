---
name: testy-manual-review
description: 'Проверяет ручной тест в плане Testy или отдельный кейс. При `TESTY_MCP_ACCESS=read` не вносит правки. Используйте, когда нужно оценить тест-дизайн, сравнить кейсы или исправить замечания.'
compatibility: 'Requires the testy plugin: its MCP server provides the testy_* tools this skill calls.'
---

# Testy Manual Review

Review manual cases through Testy MCP. A review is not permission to write. Show the report first, then collect explicit choices with the client tool before ending the turn.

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
6. Deliver the full Russian report to the owner in the **current chat** where the review request arrived, whether directly, by handoff or by agent mail from another chat. Send a visible assistant message (OMP: commentary), then immediately run **Selection** here in the same turn before the final answer. A file in `/tmp`, a link, private reasoning or a mail reply to the sender cannot replace the report or the native menu. Never end the review with `NO_REPLY`.
7. Only for approved edits follow the write contract in `testy-case-contract`. Re-read each case with `testy_case_get`; if the reviewed version or text changed, stop and obtain a new selection against the updated preview. Build `testy_case_update` from the fresh case and only the selected changes, with its `expected_version`. Use `patch` for case fields and targeted `patch.step_patches` for steps. Preserve IDs, attachments and every unselected value, even in the same field. Verify with `testy_case_get` and report confirmed changes and versions. Stop on the first failure or unverified result; report partial completion, never retry.
8. Never change comments, labels, attributes, attachments or plan status through this selection. Closing a review requires a separate explicit request to `testy-review-finish`.

### Selection

This interaction and write boundary applies even with external rules. Only concrete, independently applicable body edits with an exact preview are selectable. Questions, destructive operations and changes outside the agreed scope need separate decisions.

- No applicable edits: finish without a menu. With no findings say «Правки не требуются». For `access=read` or an explicit report-only request, show suggestions without a menu or writes. Explain read mode with `TESTY_MCP_ACCESS`.
- With edits, write access and a native multi-select tool available, **call** the host's native checkbox tool after the visible report and before the final answer, even for one edit. In OMP call `functions.ask` with one `html` argument as below. This is a tool payload, never chat output. Use one unchecked checkbox per edit in report order, the same `name`, unique values and the exact numbered Russian titles from the report. Escape dynamic HTML. No buttons, defaults, radio groups, Markdown checklists or `multi` flag. Keep all choices together where supported.

```json
{"html":"<form><fieldset><legend>Какие правки применить в Testy?</legend><label><input type='checkbox' name='fixes' value='1'>1. Шаг 2: указать имя записи в результате</label><label><input type='checkbox' name='fixes' value='2'>2. Название: убрать повтор</label></fieldset></form>"}
```

- Wait for submission. Once submitted, consume that result without reopening the menu. `{"fixes":["2"]}` approves only the title in this example. For a single checkbox accept its submitted value as a scalar. Cancellation, timeout, failure, missing or empty selection or an unknown value authorizes **no writes**. Never infer consent from free text, an earlier batch, or a request to review. If the host limits options, collect all batches before writing; cancellation aborts the whole selection.
- Only when the client lacks native multi-select, ask «Какие правки применить в Testy? Напишите номера через запятую или „нет“» and stop until an explicit, unambiguous reply. Do not simulate a menu or use this fallback after cancellation.
- A requested revision needs a new preview and selection. Leave unchecked edits alone; don't repeat them or treat silence as a waiver. Respect explicit waivers unless new evidence emerges or the user asks.

When reporting a manual testcase link, build it from the resolved IDs and the configured instance: `<base_url>/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`, where `base_url` comes from `testy_config` and `project_id`/`plan_id` come from the selected record bundle — never from a fixed project number. When `base_url` is `null`, print the path alone (`/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`). Never present `/cases/<case_id>/` as the user-facing link; `/api/v2/cases/<case_id>/` is API-only.

## Output

Report in Russian, in plain language without a service preamble. Use the resolved layout (if absent, use only the layout in `references/review_standard.md`). Lead with readiness and what blocks the check; distinguish optional wording changes in words, not priority codes. Give each edit one numbered action title, location, practical reason and exact replacement. Before the menu, show every changed field under its own label and `Почему:`. Then put `Сейчас:` and `Предлагаю:` in that order over adjacent, wrapping Markdown blockquotes with the complete original and complete proposal. No paraphrases, ellipses or code formatting in these comparisons. Bold only differing fragments on each side with `**`: all replacements, additions only in the proposal, deletions only in the original. Preserve literal markup and line breaks; escape Markdown for display only. Show unchanged fields once. Follow the pair with `Для копирования:` and a fenced `text` block containing the exact raw proposal. Use only raw selected edits in Testy, never display escapes or highlighting. After verification show fenced `diff` results. The actual choice is a tool call, not a report section.

## Rules

- Never assume a consumer rules path. If a supplied `rules_root` is unreadable or lacks a non-empty `review_standard.md`, report it and stop. Do not merge review criteria.
- If a required MCP call fails, report the exact error and stop. Never substitute a snapshot or another transport.
## Related Sources

- caller-supplied `rules_root` — optional external `review_standard.md` and `calibration.md`; replaces the bundled references for that review
- `references/review_standard.md`
- caller-supplied `<rules_root>/calibration.md` — optional project vocabulary, reference model, baseline findings, and analog axes; never bundled
- `testy-case-contract` — canonical Testy field, lifecycle, and link contract
- instructions for the current project, only when available and used as confirmed additional evidence
- `testy-review-finish` — the plugin skill that closes a reviewed case through the project-resolved `manual_unreviewed` → `reviewed` transition and the plan-test status
- the plugin's own `README.md` (plugin installation, settings files, and Testy credentials)

