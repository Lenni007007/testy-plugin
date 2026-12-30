---
name: testy-review-finish
description: 'Завершает ревью кейса Testy. Используйте, когда нужно заменить метку `manual_unreviewed` на `reviewed`, отметить результат теста в плане и при необходимости добавить комментарий.'
compatibility: 'Requires the testy plugin: its MCP server provides the case, plan-test, status, and comment tools this skill calls.'
---

# Testy Review Finish

Close the review of one Testy case. This skill is the only owner of the review transition: it resolves the project-scoped manual_unreviewed and reviewed roles, removes the former label id, adds the latter label id, and preserves every unrelated label through `testy_case_review_finish`, then writes the review outcome into the plan-test record that holds the case. Never edit lifecycle labels by hand through `testy_case_update`, `testy_case_labels_add`, or `testy_case_labels_remove`.

## Input

| Input | Value |
| --- | --- |
| `case_id` | the Testy testcase whose review is being closed |
| status | the review outcome, given as `--passed`, `--failed`, `--retest`, any other `--<status>`, or `--status <name\|number>`; this is a project status name, never a fixed literal |
| `--comment <text>` | optional comment recorded on the plan-test record |

These inputs are request text: the skill resolves them from what the user wrote, and no argument placeholder is substituted for them. The status value is passed to `testy_plan_test_status_set` exactly as given and validated there against the project status dictionary; an unknown name or number is rejected with the list of available statuses, and the skill never substitutes a default such as `Passed`.

Refuse instead of guessing:

- Ask the user and stop when the case carries any label outside the resolved `manual_unreviewed` and `reviewed` roles. List those actual project label names and require an explicit confirmation before touching them.
- Ask a separate, explicit question when the case carries the resolved `automation` role, and recommend refusing the review finish: the autotest metadata already owns that label.
- Ask which plan to use when `testy_case_tests` returns more than one plan-test record; never pick one silently.
- Never invent a missing `case_id`, status, or plan.
- A case that already carries the resolved `reviewed` role is a `no_change` result — a success, not an error.

## Testy access

Read the connection context with `testy_config` before the first call. If `configured` is `false`, name the returned `settings_template` and `setup_command` and tell the user to run it, then stop. Agent-side Testy access is this plugin only: never issue direct HTTP requests, never read `.env`, the home settings file, or environment variables, and never use a Testy client, script, or cache owned by the consuming repository.

There is no fallback transport. When a tool is unavailable or fails, report that exact failure immediately and stop: never close the review through another tool, another client, or an HTTP call.

When `testy_config` reports `access: read`, this session cannot change Testy: closing a review is a write, the tools are not declared, and a named call answers `read_only`. Report that and name `TESTY_MCP_ACCESS` in the settings file as the switch; never attempt the transition anyway.

Call only these tools:

- `testy_case_get` — fresh read of the case; its `version` becomes the `expected_version` of the write.
- `testy_case_tests` — the plan-test records that contain the case.
- `testy_plan_test_get` — the chosen plan-test record.
- `testy_case_review_finish` — the review transition; takes the `expected_version` from the fresh read.
- `testy_plan_test_status_set` — the review outcome on the plan-test record.
- `testy_status_list` — the project status dictionary, to confirm a status name.
- `testy_comment_create` — the optional plan-test comment.

The server owns the write: it re-reads the case, checks the `expected_version` you pass, preserves every other label, and confirms the result by re-reading. Pass the `expected_version` taken from the fresh read of step 2.

## Workflow

1. Call `testy_config`. When `configured` is `false`, name `setup_command` and `settings_template`, then stop.
2. Fresh read the case with `testy_case_get`; record its `version` and its actual project label names.
3. Label gate: use the server's project-scoped semantic resolution. The expected transition removes the resolved `manual_unreviewed` label and adds the resolved `reviewed` label; show the user every unrelated actual label and require explicit confirmation, and ask a separate question when the resolved `automation` label is present. Missing or ambiguous role resolution blocks before any write.
4. Call `testy_case_tests(case_id)`. One record: use it. More than one: show the plans and ask. None: stop.
5. Obtain explicit authorization for labels, plan status and any comment before the first write. For a real write, preview `testy_plan_test_status_set` with `dry_run=true`. If it would write and the user hasn't specified the scope, ask once: «Проставить статус тесткейсу и всем шагам внутри?» Offer «Кейсу и всем шагам» (`apply_to_steps=true`), «Только тесткейсу» (`false`) and «Отмена». On cancellation or an empty answer stop before changing labels. Pass an explicit choice to both preview and write when already given. Never ask for a preview-only request.
6. Call `testy_case_review_finish(case_id, expected_version=<version from step 2>, dry_run=true)`, then the same call without `dry_run`. When the user asked for a preview only, stop after `dry_run`.
7. Call `testy_plan_test_status_set` with the selected plan-test ID, requested status and `apply_to_steps` if chosen. If the preview returned `no_change` but the write now returns `needs_confirmation`, ask the question in step 5 before proceeding. On a `validation_error`, show the available statuses from the message and stop.
8. When `--comment` was given, call `testy_comment_create(model="test", object_id=<plan_test_id>, content=<text>)`.
9. Report and stop on the first error, naming which steps are verified and which are not (partial failure), with no automatic retry.

## Output

Report in Russian, quoting the tool payload verbatim. Verified result, printed as returned by the tools:

```
{"status":"verified","case_id":<id>,"plan_test_id":<id>,"plan_id":<id>,"labels":[...],"removed":["<manual_unreviewed project label>"],"added":["<reviewed project label>"],"plan_status":{"status_name":"<имя>","result_id":<id>,"previous_status":<id|null>},"comment_id":<id|null>,"proof":"review finish proof: case=<id>; labels=<...>; version=<token>"}
```

Blocked result, built from the MCP error and printed as one JSON object:

```
{"status":"blocked","code":"<код ошибки|needs_confirmation|ambiguous_plan|ambiguous_labels>","message":"<безопасное сообщение>","case_id":<id|null>,"plan_test_id":<id|null>,"steps":[{"step":"labels|plan_status|comment","state":"verified|not_applied|unknown"}]}
```

## Rules

- Never write without explicit authorization; state the three writes and get it before the first call.
- Never retry automatically after a `conflict` or a blocked result: re-read the case and ask the user, because the fresh read no longer matches.
- Never change lifecycle labels through `testy_case_update`, `testy_case_labels_add`, or `testy_case_labels_remove`.
- Never guess the plan or the status: an ambiguous plan or an unknown status is a question, not a default.
- Preserve every unrelated label; the review transition touches only the resolved manual_unreviewed and reviewed label ids.
- Report the partial state after a failure: name each step as verified, not applied, or unknown, and stop there.
- Claim `verified` only after the tool's own verification by re-reading the written resource; never fill in a version or proof line the tool did not return.

## Related Sources

- `testy-case-contract` — the label lifecycle this transition follows
- `testy-autotest-metadata` — the next stage: binding the case to its autotest
- `testy-manual-review` — the review this skill closes
- `testy-case-search` — finds the cases that reach review
- the plugin's own `README.md` — installation, settings chain, and Testy credentials
