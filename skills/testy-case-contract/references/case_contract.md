# Testy Case Contract

Normative contract for a Testy case payload, its status labels, its canonical links, and the offline-snapshot envelope. Everything a Testy-linked autotest author needs about reading a case is defined here and nowhere else.

## Case fields

`testy_case_get` returns the flat case object. The fields and their authoring meaning:

| Field | Meaning |
| --- | --- |
| `id` | the Testy testcase ID; the value a Testy-linked autotest carries in its decorator |
| `name` | the case meaning; also the autotest function name |
| `suite` | `{id, name, ...}` — the owning suite; `suite.name` is the feature-area signal |
| `is_steps` | `true` when the case carries explicit steps |
| `setup` | precondition text |
| `description` | the case's stated purpose; a second precondition signal |
| `scenario` | the scenario text used when the case has no explicit steps |
| `expected` | the expected result used when the case has no explicit steps |
| `teardown` | cleanup text |
| `steps[]` | explicit steps, each `{id, name, scenario, expected, sort_order, attachments}` |
| `attributes` | parameters and test data; custom attribute values use the custom attribute name as the key |
| `current_version` | the case version token |
| `url` | the API URL `/api/v2/cases/<id>/`; API-only, never a user-facing link |
| `project` | the project ID |
| `is_archive` | `true` when the case is archived |
| `attachments` | case-level attachment metadata |

## Author signals

| Signal | Meaning |
| --- | --- |
| `name` | the case meaning and the autotest function name |
| `setup`, `description` | preconditions |
| `steps[].scenario` | actions |
| `steps[].expected` | expected results |
| `attributes` | parameters and test data |

Step structure:

- `is_steps == true`: one normalized step per Testy step, keeping the exact `name`, `scenario`, and `expected` text.
- `is_steps == false`: `scenario` and `expected` collapse into a single normalized step, and the interpretation is flagged as an ambiguity.

Never invent steps, expected results, parameters, or preconditions the payload does not contain.

## Label lifecycle

Testy returns the full project-scoped label dictionary as `id`/`name` definitions. The three lifecycle entries below are semantic roles, not universal names. Resolve all three roles from that dictionary before matching, filtering, or reporting one; normalize only `str(name).strip().casefold()`. Do not infer a role from a prefix or from a label belonging to another project.

| Role | Candidate spellings | State |
| --- | --- | --- |
| `manual_unreviewed` | `new`, `status:new` | manual case, not reviewed |
| `reviewed` | `rev`, `status:rev` | reviewed |
| `automation` | `auto`, `status:auto` | automated |

Each role must resolve to exactly one project label. Zero matches block with `not_found`; more than one match blocks with `ambiguous`; the resolver never picks the first or last match. Labels outside the candidate spellings are unrelated and must be preserved. Returned writes report the project's actual label names.

`attributes.auto_name` holds the autotest function name bound to the case. Lifecycle labels have exactly two writers, and both preserve every unrelated label:

- the `testy-autotest-metadata` skill through `testy_autotest_metadata_sync` writes `auto_name` and the automation role; when `replace_status_new` is true, it replaces the manual_unreviewed role with the reviewed role;
- the `testy-review-finish` skill through `testy_case_review_finish` writes the manual_unreviewed → reviewed transition alone without touching `auto_name`.

No other tool or skill edits these roles by hand: `testy_case_update`, `testy_case_labels_add`, and `testy_case_labels_remove` are never used for lifecycle labels.

## Canonical links

Built from `base_url` (`testy_config`) and the project ID; never a fixed project number.

- testcase: `<base_url>/projects/<project_id>/suites/<suite_id>?ordering=name&page=1&page_size=10&dataView=tree&test_case=<case_id>`
- plan-test record: `<base_url>/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`

`/cases/<case_id>/` is not a user-facing link; `/api/v2/cases/<case_id>/` is API-only.

## Snapshot envelope

`testy_case_snapshot` is the only producer:

```json
{"fetched_at": "<YYYY-MM-DDTHH:MM:SSZ>", "case": { "...full case payload..." }}
```

`fetched_at` is the real moment the case was read, recorded by the tool. Save the tool's JSON verbatim; never hand-build the envelope and never recompute `fetched_at` (an mtime or a copy time is not the fetch time).

A snapshot is offline evidence only: it does not prove current parity, coverage, or metadata. Interpret the wrapped `case` with this same contract. No second producer exists: a consuming repository cannot generate the envelope, and an unavailable `testy_case_snapshot` is reported as a failure, never replaced by a hand-built file or a stale copy.

## Write contract

This contract is normative for any skill or caller that changes a case through the MCP server; the
`testy-case-contract` skill itself only reads and describes.

- Order for changing an existing case: read → `testy_case_update` → `testy_case_archive` / `testy_case_restore` → `testy_case_delete`. `testy_case_create` starts a new one.
- Before every write of an existing case, read it again, take the current `version` or `current_version`, and pass it as `expected_version`. Never reuse a token from an older snapshot: it is a concurrency check against the fresh read, and a stale token fails with `conflict`.
- A destructive call also needs `confirmation` equal to the object ID: delete, archive, restore, version restore, and step removal through `step_patches` with `remove: true`.
- `testy_case_update` replaces the whole `attributes` dictionary; it never merges. Read the current attributes first and pass the complete new dictionary, or unrelated values are lost.
- Step removal requires `confirmation` equal to `case_id` together with the current `expected_version`, and a single call must not combine `remove` with `patch` or with attachments.
- Every write is verified by reading the resource again; a `verification_status` other than `verified` is reported, never retried automatically.
- Any update advances `current_version` and appends history. Restoring the attribute dictionary does not restore that history; use `testy_case_version_restore` only when the case version itself must return to an earlier state.
- A sequence of writes stops at the first error and reports what was applied and what was not; no automatic retry after `conflict`.
