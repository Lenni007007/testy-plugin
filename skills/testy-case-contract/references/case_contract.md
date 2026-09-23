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
| `attributes` | parameters and test data (for example `auto_name`) |
| `labels` | `[{id, name, color}]` — the status and topic labels |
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

The three names below are canonical roles, not fixed label names: each names the part a project label plays, and the project defines which label plays it. Resolve label names against the project through `testy_label_list` before matching, filtering, or reporting one; never assume a prefix, and never treat a name the project does not define as a label.

| Label | State |
| --- | --- |
| `status:new` | manual case, not reviewed |
| `status:rev` | reviewed |
| `status:auto` | automated |

`attributes.auto_name` holds the autotest function name bound to the case. Status labels have exactly two writers, and both preserve every other label:

- the `testy-autotest-metadata` skill through `testy_autotest_metadata_sync` writes `auto_name` and the autotest state: it ensures `status:auto` and, on explicit request, replaces `status:new` with `status:rev`;
- the `testy-review-finish` skill through `testy_case_review_finish` writes the review transition alone: it removes `status:new` and adds `status:rev` without touching `auto_name`.

No other tool or skill edits these by hand: `testy_case_update`, `testy_case_labels_add`, and `testy_case_labels_remove` are never used for the status labels.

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
