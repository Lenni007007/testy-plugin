---
name: testy-manual-review
description: Read and review manual Testy cases collected in a Testy test plan. Use when a user asks to inspect a Testy plan, assess manual-case quality, test-design coverage, or duplicate coverage within a plan, or compare a case with analogous cases for other entities, pages, or geography modes, or retrieve every case's fields, steps, history, plan-level comments, and attachment metadata before making recommendations.
---

# Testy Manual Review

Review manual Testy cases with the Testy MCP server shipped in this plugin. The skill reads Testy only: do not modify cases, comments, labels, or attachments without the explicit authorization described in the standard.

## Input

Accept either:

- a Testy **plan-test record ID** — the value shown for a testcase inside a test plan (for example `20271`);
- a **testcase ID** (for example `3685`).

Resolve the input through the MCP tool `testy_review_bundle`: pass `plan_test_id` for a plan-test record, or `case_id` for a testcase (add `plan_id` when the containing plan is known and must constrain resolution). The tool returns the plan, every plan-test record in it, case bodies, history, plan-test comments, and attachment metadata. Request unbounded limits (`null` for `max_cases`, `max_history_per_case`, `max_comments_per_test`) only when a complete review is needed.

When the input is a testcase ID and it appears in several plans, state which resolved plan was used.

## Required Context

Read before forming findings:

- `references/review_standard.md` — the review standard, severity scale, and the mandatory output format;
- `references/project_calibration.md` — the project's metadata conventions, vocabulary, automation cross-check, and known baseline findings.

Read the project instructions available in the working directory (`AGENTS.md` and the docs they route to) when the review must also match project-specific documentation rules.

## MCP tool mapping

Use `testy_review_bundle` for the whole read-only workflow: the server owns plan-test resolution, plan hierarchy, membership, case bodies, history, and plan-test comments. Use the narrower read tools only when the user asks for one resource rather than a review:

- `testy_plan_test_get` — one plan-test record;
- `testy_plan_tree` — the displayed plan hierarchy;
- `testy_plan_tests_list` — paginated plan membership;
- `testy_case_get`, `testy_case_history`, `testy_case_list` — case content, history, and project-wide case search;
- `testy_comment_list` — comments attached to a plan-test record.

Do not call Testy HTTP endpoints directly. Comments belong to the plan-test record, not to the testcase response.

## Workflow

1. Resolve the supplied ID and load the complete containing plan before reviewing its case.
2. Read both reference documents; the standard defines findings, severities, and the output layout, the calibration defines what counts as a deviation in this project.
3. Treat the current case body as the specification and history or plan-test comments as context; report a conflict between them as a question to the owner.
4. Compare the target with every other current case in the declared scope (default: the whole plan) and with analogous cases outside the plan found by project-wide case search.
5. Assess title and scope, preconditions and data, steps and expected results, repeatability and cleanup, metadata, and the applicable test-design techniques.
6. Render the review in the mandatory layout, then deliver findings as an interactive fix list and collect the user's selection before any write.
7. Apply only the selected fixes: present the exact before/after text, update through `testy_case_update` with the current `expected_version`, keep step ids and attachments, and verify each changed case with a GET.
8. When the bundle cannot be loaded live, state the timestamp of any snapshot you rely on and do not claim a current-state verdict.

When reporting a manual testcase link, use the frontend plan-test route
`https://<internal host>/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>` built from the resolved IDs. Never present `/cases/<case_id>/` as the user-facing link; `/api/v2/cases/<case_id>/` is API-only.

## Related Sources

- `references/review_standard.md`
- `references/project_calibration.md`
- `README.md` (plugin installation and Testy credentials)
