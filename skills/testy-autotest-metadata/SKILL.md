---
name: testy-autotest-metadata
description: 'Shipped by the testy plugin and needs its MCP server. Bind a Testy case to its autotest in one verified write: set the auto_name attribute, resolve and apply the project automation role, and, on request, replace the project manual_unreviewed role with the reviewed role while preserving every unrelated label. Use when a user asks to bind an autotest to a case, update auto_name, complete the automation transition, or verify autotest metadata after automation.'
compatibility: 'Requires the testy plugin: its MCP server provides the testy_autotest_metadata_sync tool this skill calls.'
---

# Testy Autotest Metadata

Synchronize the autotest metadata of one Testy case through a single verified write. This skill is the only owner of that write: never reach for `testy_case_update`, `testy_case_labels_add`, or `testy_case_labels_remove` to change `auto_name` or lifecycle labels by hand.

## Input

Accept exactly three inputs and refuse the request when one is missing instead of guessing it:

| Input | Value |
| --- | --- |
| `case_id` | the Testy testcase ID being automated |
| `auto_name` | the autotest function name bound to the case, non-blank, stored exactly as given |
| `replace_status_new` | explicit `true` or `false` — a semantic decision about the manual_unreviewed → reviewed transition |

`replace_status_new` is a caller decision, not a label name and not an inference: `true` means the case left manual review, so an existing project label resolved as `manual_unreviewed` is replaced by the label resolved as `reviewed`. When the case does not carry the resolved manual_unreviewed id, `true` changes nothing beyond the rest of the sync and the result reports `status_new_replaced: false`.

## Testy access

Read the connection context with `testy_config` before the first call. If `configured` is `false`, give the user the returned `setup_command` (it writes `settings_template` with `TESTY_URL`, `TESTY_PROJECT_ID`, and credentials) and stop. Agent-side Testy access is this plugin only: never call Testy HTTP endpoints, never read `.env`, the home settings file, or environment variables, and never use a Testy client, script, or cache owned by the consuming repository.

There is no fallback transport. When the tool is unavailable, returns `configuration_error`, or fails, report that exact failure immediately and stop: never finish the sync through another tool, another client, or an HTTP call.

When `testy_config` reports `access: read`, the session cannot change Testy: this write is unavailable, the tool is not declared, and a named call answers `read_only`. Say that plainly, name `TESTY_MCP_ACCESS` in the settings file as the switch, and stop; never attempt the write anyway.

Call only `testy_autotest_metadata_sync` with the three inputs. The server owns everything else: the immediate fresh read, the concurrency token, resolution of all three lifecycle roles against the complete project label dictionary, complete label preservation, the single write, and the final comparison.

### Откат привязки

Если привязку нужно отменить, до записи сохрани версию, которую вернул свежий `testy_case_get`, а затем вызови `testy_case_version_restore` с этой версией, актуальным `expected_version` и `confirmation`, равным `case_id`. Восстановление создаёт новую версию с прежним содержимым; старый номер версии не возвращается и не переиспользуется.

## Workflow

1. Resolve the three inputs; ask for the missing ones when the request is incomplete.
2. Read `testy_config`.
3. Call `testy_autotest_metadata_sync` once.
4. On success, report the structured result verbatim: `status`, `case_id`, `auto_name`, the final project label `labels` as returned, `status_new_replaced`, `changed_fields`, `version`, and the returned `proof` line.
5. On an error, normalize it and stop.

## Output

Report in Russian, quoting the tool payload verbatim. Verified result, printed as returned by the tool:

```
{"status":"verified","case_id":<id>,"auto_name":"<name>","labels":[...],"status_new_replaced":true|false,"changed_fields":[...],"version":<token>,"proof":"metadata sync proof: ..."}
```

Blocked result, built from the MCP error and printed as one JSON object:

```
{"status":"blocked","case_id":<input id>,"code":"<error code>","message":"<safe message>","retryable":true|false}
```

Follow either result with the canonical proof line for a verified sync, or with `metadata sync blocked: <exact safe external failure>` for a blocked one. The safe external failure is the error's `message`; when the error carries service `data`, preserve its `stage`, `partial_mutation`, and safe role-resolution details, and when it carries no service `data` — a schema-level validation error, for example — use the message as it arrives and never invent diagnostics.

## Rules

- Never retry a blocked result, and never retry after a `conflict`: the case changed under the caller, so re-read the case and ask the user before another attempt.
- Never claim completion after a blocked result, and never report a `partial_mutation` value the error did not carry.
- Never widen the write: this tool removes only the resolved manual_unreviewed label id, and only when `replace_status_new` is true and the case carries that id.
- Never edit the case through any other tool to "finish" a blocked sync.
- Report the returned `version` as the case's version after the sync; a missing version is a server-side verification failure, not something to fill in.

## Related Sources

- the plugin's own `README.md` (plugin installation, settings chain, and Testy credentials)
- `testy-case-search` — finds the candidates whose metadata this skill binds
- `testy-review-finish` — closes the review of the case before this binding
- `testy-manual-review` — reviews case quality and delegates metadata binding here
