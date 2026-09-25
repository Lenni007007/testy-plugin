# Functionality Map

What the instance exposes, what the plugin covers, and where the two diverge. Built from
three sources: the endpoint constants (`testy-mcp/testy_mcp/_endpoints.py`), the HTTP calls
of `TestyService` (`testy-mcp/testy_mcp/_service.py`), the tool catalog of the checkout
(`tool_definitions()` via `skill_gate.py catalog`, 72 tools), and an authenticated route
probe against the instance.

Status vocabulary:

| Status | Meaning |
| --- | --- |
| `covered` | the operation has a plugin tool with the needed safety contract |
| `covered-with-gap` | the tool exists, but something around it is missing or undocumented |
| `api-only` | the route exists and no plugin tool calls it |
| `declared-unused` | declared in `_endpoints.py` and called by nothing |
| `absent` | the route does not exist |

## Probe method

Authenticated `GET`, one request per path, session established with `POST /auth/login/`
(`200`) from a settings file that lives outside the repository; credentials are never read
into this repository and never printed by the probe.

Discriminator — the same one the anonymous probe used, now confirmed against a logged-in
session: a control path with no route (`/api/v2/this-route-does-not-exist-xyz/`) answers
`404` with `text/html`, while every real route answers with `application/json` whatever its
code. So `404 + html` means no route; `400`, `404`-json, `405`, and `200` all mean the route
exists and answered — an empty result, a missing required filter, a wrong verb, or data.

| Path | Code | Reading |
| --- | --- | --- |
| `/api/v2/this-route-does-not-exist-xyz/` | 404 html | control: no route |
| `/api/v2/projects/` , `/api/v2/projects/13/` | 200 | project collection and detail are readable |
| `/api/v2/users/` , `/api/v2/users/1/` | 200 | user collection and detail are readable |
| `/api/v2/groups/` , `/api/v2/roles/` | 200 | group and role collections are readable |
| `/api/v2/suites/741/cases/` | 200 | the suite→cases route exists and answers |
| `/api/v2/testplans/233/tests/` | 200 | the plan→tests route exists and answers |
| `/api/v2/parameters/` | 400 json | the parameter collection exists; a filter is required |
| `/api/v2/comments/` | 400 json | the comment collection exists; a filter is required |
| `/api/v2/suites/` , `/api/v2/tests/` , `/api/v2/results/` , `/api/v2/labels/` , `/api/v2/statuses/` , `/api/v2/attachments/` , `/api/v2/cases/` | 404 json | collection exists; DRF needs a scope parameter |
| `/api/v2/projects/13/cases/` | 404 html | no such route |
| `/api/v2/cases/11203/versions/` , `/steps/` , `/attachments/` , `/labels/` | 404 html | no such routes |
| `/api/v2/attachments/6243/download/` | 404 html | no download route |
| `/api/v2/plans/` | 404 html | plans live under `testplans` |

The user, group, and role collections answer `200`, so reading the directory is permitted
even though `testy_capabilities` declares `"unsupported": ["user_manage"]`: management is out
of scope, reading is not. That is what makes the missing user list a plugin gap rather than
an upstream limit.

## Auth and transport

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| auth | login | `POST /auth/login/` | — | transport bootstrap, not a data write | covered |
| — | capabilities | — | `testy_capabilities` | — | covered |
| — | config | — | `testy_config` | — | covered |

## Case

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| case | list | `GET /api/v2/cases/` | `testy_case_list` | — | covered |
| case | stats | `GET /api/v2/cases/` (all pages) | `testy_case_stats` | — | covered |
| case | automation coverage | composite over `case_list` | `testy_automation_coverage` | requires `functional_coverage` | covered |
| case | read one | `GET /api/v2/cases/{id}/` | `testy_case_get` | — | covered |
| case | offline snapshot | `GET /api/v2/cases/{id}/` | `testy_case_snapshot` | — | covered |
| case | history | `GET /api/v2/cases/{id}/history/` | `testy_case_history` | — | covered |
| case | create | `POST /api/v2/cases/` | `testy_case_create` | — | covered |
| case | update | `PUT /api/v2/cases/{id}/` | `testy_case_update` | `expected_version` required | covered |
| case | batch update | `PUT` per case | `testy_case_update_batch` | sequential, no rollback | covered |
| case | archive | `POST /api/v2/cases/{id}/archive/` | `testy_case_archive` | `expected_version` + `confirmation` | covered |
| case | restore | `POST /api/v2/cases/archive/restore/` | `testy_case_restore` | `expected_version` + `confirmation` | covered |
| case | delete | `DELETE /api/v2/cases/{id}/` | `testy_case_delete` | `expected_version` + `confirmation` | covered |
| case | copy | `POST /api/v2/cases/copy/` | `testy_case_copy` | — | covered |
| case | version restore | `POST /api/v2/cases/{id}/version/restore/` | `testy_case_version_restore` | `version` + `expected_version` + `confirmation` | covered |
| case | plans of a case | `GET /api/v2/cases/{id}/tests/` | `testy_case_tests` | — | covered |
| case | labels add | `PUT /api/v2/cases/{id}/` | `testy_case_labels_add` | — | covered |
| case | labels remove | `PUT /api/v2/cases/{id}/` | `testy_case_labels_remove` | `expected_version` + `confirmation` | covered |
| case | autotest metadata sync | `PUT` + read back | `testy_autotest_metadata_sync` | `replace_status_new` required | covered |
| case | review finish | `PUT` + read back | `testy_case_review_finish` | `expected_version`; does not write the plan-test status | covered-with-gap |
| case | steps | embedded in the update payload | `testy_case_update` (`step_patches`) | step removal needs `confirmation` | covered |
| case | single version read | `GET /api/v2/cases/{id}/versions/` | — | — | absent |
| case | steps collection | `GET /api/v2/cases/{id}/steps/` | — | — | absent |
| case | attachments of a case | `GET /api/v2/cases/{id}/attachments/` | — | — | absent |
| case | labels of a case | `GET /api/v2/cases/{id}/labels/` | — | — | absent |

## Plan

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| plan | list | `GET /api/v2/testplans` | `testy_plan_list` | — | covered |
| plan | read one | `GET /api/v2/testplans/{id}/` | `testy_plan_get` | — | covered |
| plan | tree | `GET /plugins/test-plan-exporter/api/plan/{id}/tests/hierarchy/` | `testy_plan_tree` | — | covered |
| plan | records list | `GET /api/v2/testplans/union` | `testy_plan_tests_list` | — | covered |
| plan | create | `POST /api/v2/testplans/` | `testy_plan_create` | — | covered |
| plan | delete | `DELETE /api/v2/testplans/{id}/` | `testy_plan_delete` | `expected_case_ids` + `confirmation` | covered |
| plan | copy | `POST /api/v2/testplans/copy/` | `testy_plan_copy` | — | covered |
| plan | cases add | `PATCH /api/v2/testplans/{id}/` | `testy_plan_cases_add` | `expected_case_ids` + `confirmation` | covered |
| plan | cases remove | `PATCH /api/v2/testplans/{id}/` | `testy_plan_cases_remove` | `expected_case_ids` + `confirmation` | covered |
| plan | cases replace | `PATCH /api/v2/testplans/{id}/` | `testy_plan_cases_replace` | `expected_case_ids` + `confirmation` | covered |
| plan | progress | `GET /api/v2/testplans/{id}/progress/` | `testy_plan_progress` | — | covered |
| plan | statistics | `GET /api/v2/testplans/{id}/statistics/` | `testy_plan_statistics` | — | covered |
| plan | statuses | `GET /api/v2/testplans/{id}/statuses/` | `testy_plan_statuses` | — | covered |
| plan | tests of a plan | `GET /api/v2/testplans/{id}/tests/` | — | the union route covers it | api-only |

## Plan-test (record) and result

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| plan-test | read one | `GET /api/v2/tests/{id}/` | `testy_plan_test_get` | — | covered |
| plan-test | resolve case | `GET /api/v2/testplans/union` | `testy_plan_test_resolve_case` | — | covered |
| plan-test | assignee update | `PATCH /api/v2/tests/{id}/` | `testy_test_update` | — | covered |
| plan-test | status set | `PATCH`/`POST /api/v2/results/` | `testy_plan_test_status_set` | `dry_run`, `no_change` short-circuit | covered |
| plan-test | results union | `GET /api/v2/tests/{id}/results-union/` | `testy_test_results_union` | — | covered |
| plan-test | bulk update | `PATCH /api/v2/tests/bulk-update/` | — | — | declared-unused |
| result | list | `GET /api/v2/results/` | `testy_result_list` | — | covered |
| result | read one | `GET /api/v2/results/{id}/` | `testy_result_get` | — | covered |
| result | create | `POST /api/v2/results/` | `testy_result_create` | — | covered |
| result | update | `PATCH /api/v2/results/{id}/` | `testy_result_update` | — | covered |
| result | delete | `DELETE /api/v2/results/{id}/` | `testy_result_delete` | `expected_version` + `confirmation` | covered |
| test | collection | `GET /api/v2/tests/` | — | — | api-only |

## Dictionary entities

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| status | list | `GET /api/v2/statuses/` | `testy_status_list` | — | covered |
| status | read one | `GET /api/v2/statuses/{id}/` | `testy_status_get` | — | covered-with-gap |
| status | create | `POST /api/v2/statuses/` | `testy_status_create` | — | covered |
| status | update | `PATCH /api/v2/statuses/{id}/` | `testy_status_update` | — | covered |
| status | delete | `DELETE /api/v2/statuses/{id}/` | `testy_status_delete` | `confirmation` | covered |
| suite | list | `GET /api/v2/suites/` | `testy_suite_list` | — | covered-with-gap |
| suite | read one | `GET /api/v2/suites/{id}/` | `testy_suite_get` | — | covered |
| suite | create | `POST /api/v2/suites/` | `testy_suite_create` | — | covered |
| suite | update | `PATCH /api/v2/suites/{id}/` | `testy_suite_update` | — | covered |
| suite | delete | `DELETE /api/v2/suites/{id}/` | `testy_suite_delete` | `confirmation` | covered |
| suite | cases of a suite | `GET /api/v2/suites/{id}/cases/` | — | `testy_case_list(suite_id=...)` covers it | api-only |
| label | list | `GET /api/v2/labels/` | `testy_label_list` | — | covered |
| label | read one | `GET /api/v2/labels/{id}/` | — | read internally by create/update/delete | api-only |
| label | create | `POST /api/v2/labels/` | `testy_label_create` | — | covered |
| label | update | `PATCH /api/v2/labels/{id}/` | `testy_label_update` | — | covered |
| label | delete | `DELETE /api/v2/labels/{id}/` | `testy_label_delete` | `confirmation` | covered |
| comment | list | `GET /api/v2/comments/` | `testy_comment_list` | — | covered |
| comment | read one | `GET /api/v2/comments/{id}/` | — | read internally by update/delete | api-only |
| comment | create | `POST /api/v2/comments/` | `testy_comment_create` | — | covered |
| comment | update | `PUT /api/v2/comments/{id}/` | `testy_comment_update` | — | covered |
| comment | delete | `DELETE /api/v2/comments/{id}/` | `testy_comment_delete` | `confirmation` | covered |
| parameter | list | `GET /api/v2/parameters/` | — | no tool lists parameters | api-only |
| parameter | read one | `GET /api/v2/parameters/{id}/` | `testy_parameter_get` | — | covered-with-gap |
| parameter | create | `POST /api/v2/parameters/` | `testy_parameter_create` | — | covered |
| parameter | update | `PATCH /api/v2/parameters/{id}/` | `testy_parameter_update` | — | covered |
| parameter | delete | `DELETE /api/v2/parameters/{id}/` | `testy_parameter_delete` | `confirmation` | covered |
| attachment | list | `GET /api/v2/attachments/` | `testy_attachment_list` | — | covered |
| attachment | read one | `GET /api/v2/attachments/{id}/` | `testy_attachment_get` | — | covered-with-gap |
| attachment | upload | `POST /api/v2/attachments/` (multipart) | `testy_attachment_upload` | — | covered |
| attachment | delete | `DELETE /api/v2/attachments/{id}/` | `testy_attachment_delete` | `confirmation` | covered |
| attachment | download binary | `GET /api/v2/attachments/{id}/download/` | — | prohibited by the server instructions | absent |
| project | list | `GET /api/v2/projects/` | `testy_project_list` | — | covered |
| project | read one | `GET /api/v2/projects/{id}/` | — | no tool reads a single project | api-only |
| project | cases of a project | `GET /api/v2/projects/{id}/cases/` | — | `testy_case_list(project_id=...)` covers it | absent |

## Composite and review

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| review | bounded bundle | composite over plan-test, results, comments | `testy_review_bundle` | bounded defaults | covered |

## Instance surface without a plugin tool

Authenticated probe of paths no tool calls.

| Path | Code | Reading |
| --- | --- | --- |
| `GET /api/v2/users/` | 200 | a readable user collection exists |
| `GET /api/v2/users/{id}/` | 200 | a readable user detail exists |
| `GET /api/v2/groups/` | 200 | a readable group collection exists |
| `GET /api/v2/roles/` | 200 | a readable role collection exists |
| `GET /api/v2/projects/{id}/` | 200 | a readable project detail exists |
| `GET /api/v2/suites/{id}/cases/` | 200 | a readable suite→cases route exists |
| `GET /api/v2/testplans/{id}/tests/` | 200 | a readable plan→tests route exists |
| `GET /api/v2/tests/` | 404 json | a test collection exists |
| `GET /api/v2/parameters/` | 400 json | a parameter collection exists; a filter is required |
| `GET /api/v2/cases/{id}/versions/` | 404 html | no per-version route; history covers it |
| `GET /api/v2/attachments/{id}/download/` | 404 html | no download route |
| `GET /api/v2/plans/` | 404 html | plans live under `testplans` |

`testy_capabilities` declares `"unsupported": ["user_manage"]`, and that is accurate for
management only: the user, group, and role directories are readable, so a tool that lists the
users of a project is a plugin gap, not an upstream limit.

## Known divergences

1. `testplans.tests_bulk_update` is declared in `_endpoints.py` and called by nothing: the
   route exists (`PATCH /api/v2/tests/bulk-update/` → 405 on `GET`, so the view is there) and
   no tool or service method uses it. Bulk plan-test updates must be looped through
   `testy_test_update`.
2. `GET /api/v2/parameters/` exists and no tool lists parameters, so `testy_parameter_get`
   needs an id that no plugin tool can discover; `testy_parameter_create` returns one, and
   the plan parameter of a test plan is otherwise invisible.
3. `capabilities()` in `_service.py` omits four operations whose tools exist:
   `status.get`, `suite.list`, `parameter.get`, `attachment.get`. A consumer that reads
   `capabilities()` as the contract will not find them.
4. `testy_case_review_finish` moves the case labels `status:new` → `status:rev` and never
   writes the plan-test status; that write belongs to `testy_plan_test_status_set`. The
   split is documented in the shipped skills, not in the tool description.
5. The user directory is readable while `testy_test_update` takes a bare numeric `assignee`
   with no dictionary: `testy_user_list` (or the user ids in `testy_config`) is what turns
   "who can be the assignee" from a guess into a lookup.
