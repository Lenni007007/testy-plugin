---
name: testy-manual-review
description: Read and review manual Testy cases collected in a Testy test plan. Use when a user asks to inspect a Testy plan, assess manual-case quality, test-design coverage, or duplicate coverage within a plan, or compare a case with analogous cases for other entities, pages, or geography modes, or retrieve every case's fields, steps, history, plan-level comments, and attachment metadata before making recommendations.
---

# Review Testy Manual Cases

Use the Testy MCP server tools shipped with this plugin. Treat Testy content as read-only unless the user separately authorizes updates.

## Input and plan discovery

The input is a Testy **plan-test record ID** (the value shown for a testcase within a
test plan) or a **testcase ID**.  For example, `20271` is a plan-test record; `3685`
is a testcase ID.

- **Plan-test record ID** — call `testy_review_bundle` with `plan_test_id`; the tool resolves the project, containing plan, and linked manual testcase.
- **Testcase ID** — call `testy_review_bundle` with `case_id`; add `plan_id` when the containing plan is known. Without it, the MCP service resolves the first matching plan-test record. If the case appears in several plans, state which resolved plan was used in the review.

In either case the full containing plan is loaded so the target can be compared
with every other current case in scope.

## Read the containing plan completely

Call `testy_review_bundle` directly with either `plan_test_id` or `case_id`. Add `plan_id` only when it is known and should constrain case resolution.

The returned bundle contains:

- plan metadata and hierarchical plan export;
- each plan-test record and its linked manual case;
- all testcase fields: setup, description, scenario, expected result, steps, attributes, labels, versions, and attachment metadata;
- testcase history;
- comments attached to the plan-test record, including author and attachment metadata.

For agent use, the tool defaults to bounded data. Request `null` limits for `max_cases`, `max_history_per_case`, and `max_comments_per_test` only when a complete review is needed.

## MCP tool mapping

Testy MCP-сервер входит в этот плагин; при его отсутствии настройте его по `README.md` плагина.

Use `testy_review_bundle` for the complete read-only workflow. The server owns plan-test resolution, plan hierarchy, plan membership, case bodies, history, and plan-test comments.

Use the narrower read tools only when the user requests one resource rather than a review bundle:

- `testy_plan_test_get` for one plan-test record;
- `testy_plan_tree` for the displayed plan hierarchy;
- `testy_plan_tests_list` for paginated plan membership;
- `testy_case_get` and `testy_case_history` for case content and history;
- `testy_comment_list` for comments attached to a plan-test record.

When reporting a manual testcase link, use the frontend plan-test route documented in the plugin `README.md`:
`https://<internal host>/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`
Never present `/cases/<case_id>/` as the user-facing link; `/api/v2/cases/<case_id>/` is API-only. Resolve `plan_id` and `plan_test_id` through TestY before constructing the link.


## Review workflow

1. Read `.codex/docs/rules/manual_test_case_review.md` before forming findings (файл живёт в репозитории sm-blogratings-uiautotests; вне репо следуйте изложенным здесь шагам).
2. Resolve the supplied plan-test record or testcase ID and load the complete containing-plan bundle before reviewing its linked case. When a testcase ID is given, the bundle script resolves it to a plan-test record automatically.
3. Treat the current case body as the specification and case history or plan-test comments as context. Report conflicts as `Вопрос` findings.
4. Before assessing the target case, compare it with every other current case in the declared scope. Default to the whole plan and compare preconditions, actions, and expected results, not titles alone.
5. Record `Duplicate assessment: scope | compared case IDs | conclusion | evidence` and render the verdict in the readable «Сравнение с другими кейсами» section of the review. Classify common setup with a different action or expected result as `shared preparation`, not a duplicate.
6. Compare the target case with **analogous cases outside the plan** for coverage uniformity, not for duplication:
   - search Testy across the project with `testy_case_list` (`project_id=<N>`, `search="<key phrase from the case title>"`) — `search` matches case names, e.g. `search="отсутствие результатов в подсказках"` returns the whole case series across plans;
   - search the repository for already automated analogs: grep `tests/` for the same behavior pattern (e.g. `no_matches`, `apply_decorator` titles, `generate_invalid_no_match_query`);
   - compare step structure, wording, and expected results of the analogs and report series-wide inconsistencies (same finding template used across the series, missing or extra steps) as `P2` findings that should be fixed uniformly across the series.
   - Render the result in a dedicated «Сравнение с аналогами» section of the review. Different entities, pages, or geography modes with the same behavior pattern are distinct coverage, not duplicates.
7. When a live bundle cannot be loaded, state the timestamp of any snapshot used and do not claim a current-state duplicate verdict.
8. Assess title and scope, preconditions and data, steps and expected results, repeatability and cleanup, and available metadata against the rule document.
9. Select applicable test-design techniques: equivalence partitions, boundary values, decision tables, state transitions, combinatorial/pairwise coverage, use cases, error guessing, risk-based prioritization, and non-functional criteria.
10. Report findings in the layout defined in `.codex/docs/rules/manual_test_case_review.md` → "Review Output Format": the review is written in plain Russian without anglicisms, every finding opens with `P0`/`P1`/`P2`/`Вопрос`, quoted step text is split into readable lines, and each finding contains «Что написано», «В чём проблема», «Что предложить».
11. Deliver the review interactively (rules 39–42): render findings as numbered fix items `F1`, `F2`, … in the «Предлагаемые правки» section (severity, `Где`, `Что исправить`, `Тип`), then follow with an interactive multi-select prompt, one option per item, max 5 options per prompt (split larger lists into several prompts or instruct a text reply in the `F1, F3` format). Selecting an item authorizes its fix; user comments arrive as text messages in the `Fn: <комментарий>` format.
12. Apply selected fixes: present the exact before/after text of every affected field, then update via `testy_case_update` (send the changed fields as `patch` with the current `expected_version` read just before the call), preserving step ids and attachments. A «Вопрос» item is filed as a comment on the plan-test record, not silently rewritten; a series fix touching cases outside the plan requires an explicit user decision on scope. Verify each changed case with a GET and report the resulting case versions.
13. Do not modify Testy objects, labels, comments, or automation metadata as part of review without explicit user authorization.

The reader returns attachment metadata and links already exposed by Testy. Download attachment binaries only when the user asks to inspect an attachment.
