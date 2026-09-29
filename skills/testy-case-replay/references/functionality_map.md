# Functionality Map

What the instance exposes, what the plugin covers, and where the two diverge. Built from
three sources: the endpoint constants (`testy-mcp/testy_mcp/_endpoints.py`), the HTTP calls
of `TestyService` (`testy-mcp/testy_mcp/_service.py`), the tool catalog of the checkout
(`tool_definitions()` via `skill_gate.py` catalog, 74 tools), and an authenticated route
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
| — | instance attestation | `GET` probes of the pinned collection routes plus `GET /api/v2/system/statistics/` | `testy_instance_info` | read-only; a non-`match` fingerprint is upstream drift, not a plugin defect | covered |

## Case

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| case | add to plans | `POST /api/v2/cases/add-to-testplans/`, `/add-to-testplans-tree/` | `testy_case_add_to_plans` | `expected_case_ids` snapshot of the plan + `confirmation` equal to the plan id; an archived selected case is `validation_error` before the call | covered |
| case | bulk copy | `POST /api/v2/cases/bulk-copy/`, `/bulk-copy-tree/` | `testy_case_bulk_copy` | every copy is read back; the source→copy map is built by unique names and ambiguous sources land in `unmapped_source_ids` | covered |
| suite | copy | `POST /api/v2/suites/copy/` | `testy_suite_copy` | `confirmation` equal to the suite id; every copy is read back | covered |
| plan-test | bulk update | `PUT /api/v2/tests/bulk-update/`, `/bulk-update-tree/` | `testy_plan_test_bulk_update` | required `dry_run` through `POST /api/v2/tests/bulk-update/excluded-results/`, then `confirmation` equal to the plan id; the route has no rollback | covered |
| case | server search | `GET /api/v2/cases/search/` | `testy_case_search` | the upstream nested tree is returned as it arrives, without local flattening; `testy_case_list(search_backend="server")` returns the same tree with `backend: server` | covered |
| case | list | `GET /api/v2/cases/` | `testy_case_list` | unknown label name or numeric id → `not_found` before any lookup; plain paging returns an upstream URL `next_page`, local `search_case_insensitive`/`archived_only` slices return an integer `next_page` | covered |
| case | stats | `GET /api/v2/cases/` (all pages) | `testy_case_stats` | — | covered |
| case | automation coverage | composite over `case_list` | `testy_automation_coverage` | requires `functional_coverage` | covered |
| case | read one | `GET /api/v2/cases/{id}/` | `testy_case_get` | optional `version` reads one displayed historical version | covered |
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
| plan | list | `GET /api/v2/testplans` | `testy_plan_list` | `search` and `parameter` filter the server page | covered |
| plan | read one | `GET /api/v2/testplans/{id}/` | `testy_plan_get` | — | covered |
| plan | tree | `GET /plugins/test-plan-exporter/api/plan/{id}/tests/hierarchy/` | `testy_plan_tree` | — | covered |
| plan | records list | `GET /api/v2/testplans/union` | `testy_plan_tests_list` | local integer `next_page` slice over the resolved records; `status` resolves the project dictionary, `assignee`, `search`, and `ordering` filter and sort that list | covered |
| plan | create | `POST /api/v2/testplans/` | `testy_plan_create` | — | covered |
| plan | delete | `DELETE /api/v2/testplans/{id}/` | `testy_plan_delete` | `expected_case_ids` + `confirmation` | covered |
| plan | copy | `POST /api/v2/testplans/copy/` | `testy_plan_copy` | — | covered |
| plan | cases add | `PATCH /api/v2/testplans/{id}/` | `testy_plan_cases_add` | `expected_case_ids` + `confirmation` | covered |
| plan | cases remove | `PATCH /api/v2/testplans/{id}/` | `testy_plan_cases_remove` | `expected_case_ids` + `confirmation` | covered |
| plan | cases replace | `PATCH /api/v2/testplans/{id}/` | `testy_plan_cases_replace` | `expected_case_ids` + `confirmation` | covered |
| plan | progress | `GET /api/v2/testplans/{id}/progress/` | `testy_plan_progress` | — | covered |
| plan | statistics | `GET /api/v2/testplans/{id}/statistics/` | `testy_plan_statistics` | — | covered |
| plan | statuses | `GET /api/v2/testplans/{id}/statuses/` | `testy_plan_statuses` | — | covered |
| plan | tests of a plan | `GET /api/v2/testplans/{id}/tests/` | `testy_plan_tests_list` | the union route covers it | covered |
| plan | breadcrumbs | `GET /api/v2/testplans/{id}/breadcrumbs/` | `testy_plan_breadcrumbs` | — | covered |
| plan | ancestors | `GET /api/v2/testplans/{id}/ancestors/` | `testy_plan_ancestors` | — | covered |
| plan | subtree | `GET /api/v2/testplans/{id}/descendants-tree/` | `testy_plan_subtree` | — | covered |
| plan | activity | `GET /api/v2/testplans/{id}/activity/` | `testy_plan_activity` | `statuses_only` reads `/activity/statuses/` | covered |
| plan | histogram | `GET /api/v2/testplans/{id}/histogram/` | `testy_plan_histogram` | upstream requires `start_date` and `end_date` | covered |
| plan | project statistics | `GET /api/v2/testplans/statistics/` | `testy_plan_statistics_project` | upstream requires `project` or `parent` | covered |
| plan | assignee progress | `GET /api/v2/testplans/assignee-progress/` | `testy_plan_assignee_progress` | upstream requires `project`, `parent`, and `assignee` | covered |

## Plan-test (record) and result

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| plan-test | read one | `GET /api/v2/tests/{id}/` | `testy_plan_test_get` | — | covered |
| plan-test | resolve case | `GET /api/v2/testplans/union` | `testy_plan_test_resolve_case` | — | covered |
| plan-test | assignee update | `PATCH /api/v2/tests/{id}/` | `testy_test_update` | — | covered |
| plan-test | status set | `PATCH`/`POST /api/v2/results/` | `testy_plan_test_status_set` | `dry_run`, `no_change` short-circuit | covered |
| plan-test | results union | `GET /api/v2/tests/{id}/results-union/` | `testy_test_results_union` | — | covered |
| plan-test | bulk update | `PATCH /api/v2/tests/bulk-update/` | — | — | declared-unused |
| result | list | `GET /api/v2/results/` | `testy_result_list` | reads the full upstream list once and slices locally with an integer `next_page`; every result carries `version` | covered |
| result | read one | `GET /api/v2/results/{id}/` | `testy_result_get` | — | covered |
| result | create | `POST /api/v2/results/` | `testy_result_create` | — | covered |
| result | update | `PATCH /api/v2/results/{id}/` | `testy_result_update` | — | covered |
| result | delete | `DELETE /api/v2/results/{id}/` | `testy_result_delete` | `expected_version` + `confirmation` | covered |
| plan-test | project-wide list | `GET /api/v2/tests/?project=…` | `testy_plan_tests_list` without `plan_id` | the collection demands `project`, and upstream applies `status`, `assignee`, `search`, `ordering` and its own paging, so a project-wide search costs one page instead of walking every plan; `direct` is refused in this mode | covered |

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
| suite | cases of a suite | `GET /api/v2/suites/{id}/cases/` | `testy_case_list` | `suite_id` restricts the page | covered |
| suite | breadcrumbs | `GET /api/v2/suites/{id}/breadcrumbs/` | `testy_suite_breadcrumbs` | — | covered |
| suite | ancestors | `GET /api/v2/suites/{id}/ancestors/` | `testy_suite_ancestors` | — | covered |
| suite | subtree | `GET /api/v2/suites/{id}/descendants-tree/` | `testy_suite_subtree` | — | covered |
| suite | plans of a suite | `GET /api/v2/suites/{id}/plans/` | `testy_suite_plans` | returns the `plan_ids` list | covered |
| suite | project union | `GET /api/v2/suites/union/` | `testy_suite_union` | `count_only` reads `count` from the union response, because `/suites/union-count/` answers 404 on the live instance | covered |
| attribute | list | `GET /api/v2/custom-attributes/` | `testy_attribute_list` | `project_id` filter | covered |
| attribute | content types | `GET /api/v2/custom-attributes/content-types/` | `testy_attribute_content_types` | — | covered |
| attribute | create | `POST /api/v2/custom-attributes/` | `testy_attribute_create` | the name is checked against the project dictionary first, so a duplicate is `conflict`; the attribute is read back | covered |
| attribute | update | `PATCH /api/v2/custom-attributes/{id}/` | `testy_attribute_update` | `expected_name`, because the resource exposes no version field; the result is read back | covered |
| attribute | delete | `DELETE /api/v2/custom-attributes/{id}/` | `testy_attribute_delete` | `confirmation` equal to the attribute id and a read that proves it is gone | covered |
| result | clear by attribute | `DELETE /api/v2/results/attributes/` | `testy_result_attributes_clear` | required `dry_run` counted locally (upstream has no preview route), then `confirmation` equal to the plan id and a re-read that proves nothing is left | covered |
| label | list | `GET /api/v2/labels/` | `testy_label_list` | — | covered |
| label | read one | `GET /api/v2/labels/{id}/` | `testy_label_get` | — | covered |
| label | create | `POST /api/v2/labels/` | `testy_label_create` | — | covered |
| label | update | `PATCH /api/v2/labels/{id}/` | `testy_label_update` | — | covered |
| label | delete | `DELETE /api/v2/labels/{id}/` | `testy_label_delete` | `confirmation` | covered |
| comment | list | `GET /api/v2/comments/` | `testy_comment_list` | — | covered |
| comment | read one | `GET /api/v2/comments/{id}/` | `testy_comment_get` | a soft-deleted comment keeps the placeholder content and `deleted: true` | covered |
| comment | create | `POST /api/v2/comments/` | `testy_comment_create` | — | covered |
| comment | update | `PUT /api/v2/comments/{id}/` | `testy_comment_update` | — | covered |
| comment | delete | `DELETE /api/v2/comments/{id}/` | `testy_comment_delete` | `confirmation` | covered |
| parameter | list | `GET /api/v2/parameters/` | `testy_parameter_list` | `project_id` filter | covered |
| parameter | read one | `GET /api/v2/parameters/{id}/` | `testy_parameter_get` | — | covered |
| parameter | create | `POST /api/v2/parameters/` | `testy_parameter_create` | — | covered |
| parameter | update | `PATCH /api/v2/parameters/{id}/` | `testy_parameter_update` | — | covered |
| parameter | delete | `DELETE /api/v2/parameters/{id}/` | `testy_parameter_delete` | `confirmation` | covered |
| attachment | list | `GET /api/v2/attachments/` | `testy_attachment_list` | reads the full upstream list once and slices locally with an integer `next_page` | covered |
| attachment | read one | `GET /api/v2/attachments/{id}/` | `testy_attachment_get` | — | covered |
| attachment | upload | `POST /api/v2/attachments/` (multipart) | `testy_attachment_upload` | — | covered |
| attachment | delete | `DELETE /api/v2/attachments/{id}/` | `testy_attachment_delete` | `confirmation` | covered |
| attachment | download binary | `GET /api/v2/attachments/{id}/download/` | — | prohibited by the server instructions | absent |
| project | list | `GET /api/v2/projects/` | `testy_project_list` | `project_id` filters the full available collection, not one page | covered |
| project | read one | `GET /api/v2/projects/{id}/` | `testy_project_get` | — | covered |
| project | members | `GET /api/v2/projects/{id}/members/` | `testy_project_members` | a member list the caller may not read fails with `permission_denied` | covered |
| project | progress | `GET /api/v2/projects/{id}/progress/` | `testy_project_progress` | — | covered |
| user | read one | `GET /api/v2/users/{id}/` | `testy_user_get` | — | covered |
| role | list | `GET /api/v2/roles/` | `testy_role_list` | — | covered |
| role | read one | `GET /api/v2/roles/{id}/` | `testy_role_get` | returns the permission ids of the role | covered |
| role | permission dictionary | `GET /api/v2/roles/permissions/` | `testy_role_permissions` | — | covered |
| group | list | `GET /api/v2/groups/` | `testy_group_list` | — | covered |
| group | read one | `GET /api/v2/groups/{id}/` | `testy_group_get` | — | covered |
| project | cases of a project | `GET /api/v2/projects/{id}/cases/` | — | `testy_case_list(project_id=...)` covers it | absent |

## Test runs

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| test run | list | `GET /api/v2/testrun/` | `testy_test_run_list` | `plan_id`, `test_id`, and `add_tests_count` filters | covered |
| test run | read one | `GET /api/v2/testrun/{id}/` | `testy_test_run_get` | — | covered |
| test run | create | `POST /api/v2/testrun/` | `testy_test_run_create` | the name is checked against the project first, so a duplicate is `conflict` before any write; the run is read back and verified | covered |
| test run | rename | `POST /api/v2/testrun/{id}/rename/` | `testy_test_run_rename` | `expected_name`; `merge_on_conflict` merges the run away and the result is `partial_mutation` with `merged_into` | covered |
| test run | add tests | `POST /api/v2/testrun/{id}/add-tests/` | `testy_test_run_add_tests` | `expected_tests_count` snapshot + `confirmation` equal to the run id | covered |
| test run | remove tests | `POST /api/v2/testrun/{id}/remove-tests/` | `testy_test_run_remove_tests` | required `dry_run` through `/remove-tests-preview/` first, then `expected_tests_count` + `confirmation`; the resulting count is verified against the preview length | covered |
| test run | remove preview | `POST /api/v2/testrun/{id}/remove-tests-preview/` | `testy_test_run_remove_tests` (`dry_run=true`) | — | covered |
| test run | delete | `DELETE /api/v2/testrun/{id}/` | `testy_test_run_delete` | required `dry_run` through `/delete/preview/` first, then `confirmation`; the default run of a project is refused with `conflict` before the call and the run must be gone afterwards | covered |
| test run | delete preview | `GET /api/v2/testrun/{id}/delete/preview/` | `testy_test_run_delete` (`dry_run=true`) | — | covered |
| test run | membership read | — | — | `tests_count` from `testy_test_run_list` is the only run membership signal the API exposes; there is no route for the tests of a run, so the concurrency snapshot is the count, not a test id list | absent |

Run membership deserves an explicit note: `add-tests` and `remove-tests` take the same selection payload as creation
(`select_all`, `included_tests`, `included_plans`, and the exclusions), while the only readable membership signal is the
`tests_count` annotation on the list serializer. The plugin therefore takes the complete count as its concurrency
snapshot and verifies the count after the write instead of pretending to compare test id lists.

**Live status: the `testrun` subsystem is absent from the checked instance.** Every probed path under
`/api/v2/testrun/` answers `404 text/html`, including the collection itself, so the whole Test Runs surface is
declared by the pinned upstream commit but not served by `https://<internal host>`. The route fingerprint reports
exactly this as `drift:removed` for `/api/v2/testrun/`, which keeps the join report at `not_proven` instead of
calling the missing tools a plugin defect. The tools stay in the catalog because the pinned denominator and the
shipped package must expose the same surface; they cannot be verified live until the instance is upgraded.

## Notifications and profile

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| notification | list | `GET /api/v2/notifications/` | `testy_notification_list` | — | covered |
| notification | settings | `GET /api/v2/notifications/settings/` | `testy_notification_settings` | action codes with `enabled` | covered |
| notification | mark as | `POST /api/v2/notifications/mark-as/` | `testy_notification_mark_as` | idempotent target state; no confirmation needed | covered |
| notification | enable | `POST /api/v2/notifications/enable/` | `testy_notification_enable` | settings are read back to prove the new state | covered |
| notification | disable | `POST /api/v2/notifications/disable/` | `testy_notification_disable` | settings are read back to prove the new state | covered |
| notification | record mutation | `POST`/`PUT`/`PATCH`/`DELETE /api/v2/notifications/{id}/` | — | records are generated by the system; no tool is exposed | api-only |
| notification | websocket | `ws /api/v2/ws/notifications/{user_id}/` | — | STDIO MCP has no push channel; REST covers the read | absent |
| me | read one | `GET /api/v2/users/me/` | `testy_me_get` | — | covered |
| me | update | `PATCH /api/v2/users/me/` | `testy_me_update` | only `first_name` and `last_name`; email, activation and superuser flags, passwords, and avatars are refused with `validation_error` before any request | covered |
| me | config read | `GET /api/v2/users/me/config/` | `testy_me_config_get` | — | covered |
| me | config update | `PATCH /api/v2/users/me/config/` | `testy_me_config_update` | whole patch object is forwarded as upstream expects | covered |
| me | avatar | `POST`/`DELETE /api/v2/users/me/avatar/` | — | binary upload and credential-adjacent surface, refused by the server instructions | absent |
| user | change password | `POST /api/v2/users/change-password/` | — | credentials are never written by the plugin | absent |

## RBAC and project administration

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| role | list | `GET /api/v2/roles/` | `testy_role_list` | — | covered |
| role | read one | `GET /api/v2/roles/{role_id}/` | `testy_role_get` | — | covered |
| role | permission dictionary | `GET /api/v2/roles/permissions/` | `testy_role_permissions` | the dictionary that `permissions` ids are checked against | covered |
| role | create | `POST /api/v2/roles/` | `testy_role_create` | the created role is read back and compared | covered |
| role | update | `PATCH /api/v2/roles/{role_id}/` | `testy_role_update` | `expected_name` must match the role as it is now, otherwise `conflict` | covered |
| role | delete | `DELETE /api/v2/roles/{role_id}/` | `testy_role_delete` | `confirmation` equals `role_id`; the role must be gone afterwards | covered |
| role | assign | `POST`/`PUT /api/v2/roles/assign/` | `testy_role_assign` | `expected_member_snapshot` is the complete user id list of the project, `confirmation` equals `project_id`, `mode` chooses add (`POST`) or replace (`PUT`) | covered |
| role | unassign | `POST /api/v2/roles/unassign/` | `testy_role_unassign` | `dry_run` reports the roles that would be removed, since upstream has no preview route; the real run needs `confirmation` equal to `project_id` and proves the user carries no roles afterwards | covered |
| group | list | `GET /api/v2/groups/` | `testy_group_list` | — | covered |
| group | read one | `GET /api/v2/groups/{group_id}/` | `testy_group_get` | — | covered |
| group | create | `POST /api/v2/groups/` | `testy_group_create` | the created group is read back and compared | covered |
| group | update | `PATCH /api/v2/groups/{group_id}/` | `testy_group_update` | `expected_name` must match, otherwise `conflict` | covered |
| group | delete | `DELETE /api/v2/groups/{group_id}/` | `testy_group_delete` | `confirmation` equals `group_id`; the group must be gone afterwards | covered |
| project | create | `POST /api/v2/projects/` | `testy_project_create` | the created project is read back and compared | covered |
| project | update | `PATCH /api/v2/projects/{project_id}/` | `testy_project_update` | `expected_name` must match, otherwise `conflict`; `ForbidProjectChangeOnPrivateProject` surfaces as `project_change_forbidden` | covered |
| project | delete | `DELETE /api/v2/projects/{project_id}/` | `testy_project_delete` | membership and counters are snapshotted first, `confirmation` equals `project_id`, the project must be gone afterwards | covered |
| project | access request | `POST /api/v2/projects/{project_id}/access/` | `testy_project_access_request` | no confirmation: it asks for access, it does not grant it, and upstream refuses a duplicate request or an already readable project | covered |
| project | members | `GET /api/v2/projects/{project_id}/members/` | `testy_project_members` | the snapshot that `testy_role_assign` is checked against | covered |
| project | progress | `GET /api/v2/projects/{project_id}/progress/` | `testy_project_progress` | — | covered |
| user | manage (create, update, delete) | `POST`/`PATCH`/`DELETE /api/v2/users/{id}/` | — | provisioning surface: accounts are created by the instance, not by the plugin | absent |

Роль участника в проекте меняется только через `testy_role_assign` и `testy_role_unassign`;
прямого маршрута на членство upstream не публикует, а `members/` служит снимком для сверки.

## Composite and review

| Entity | Operation | Path + verb | Plugin tool | Safety contract | Status |
| --- | --- | --- | --- | --- | --- |
| review | bounded bundle | composite over plan-test, results, comments | `testy_review_bundle` | bounded defaults | covered |

## Instance surface without a plugin tool

Authenticated probe of paths no tool calls.

| Path | Code | Reading |
| --- | --- | --- |
| `GET /api/v2/suites/{id}/cases/` | 200 | a readable suite→cases route exists; `testy_case_list` covers the same data through its suite filter |
| `GET /api/v2/attachments/{id}/download/` | 404 html | no download route |
| `GET /api/v2/plans/` | 404 html | plans live under `testplans` |

Every other probed path now has a tool and moved into its entity table above: user detail
(`testy_user_get`), role and group collections (`testy_role_list`, `testy_group_list`),
project detail (`testy_project_get`), plan→tests (`testy_plan_tests_list`), the test
collection (`testy_plan_tests_list`), the parameter collection (`testy_parameter_list`),
case history (`testy_case_history`).

`testy_capabilities` declares `"unsupported": ["user_manage"]`, and that is accurate for
management only: user directory listing is covered by `testy_user_list`.

## Route fingerprint

The pinned numerator of the live instance is `references/upstream_route_fingerprint.json`
(`b7dd0ee5`, 15 collection routes plus the two control paths `/api/v2/plans/` and
`/api/v2/this-route-does-not-exist-xyz/`). `testy_instance_info` probes that exact list with the
discriminator above and returns `route_fingerprint` with `ref`, `sha256`, `match`, and the
mismatching paths. The file is generated by `scripts/upstream_inventory.py --fingerprint` and is
shipped in the package as `testy_mcp/upstream_route_fingerprint.json`; the two copies must stay
byte-identical, which the replay test suite enforces. A live probe of the pinned instance matched
every path, so `match` is the expected value; `drift:added` or `drift:removed` means the instance
moved away from the snapshot and the join report drops to `not_proven` instead of calling it a defect.

The replay runner reads `testy_instance_info` in its preflight session and copies the
fingerprint mismatches into every run summary as `upstream_drift`
(`live_route_removed:`, `live_route_added:`, `live_route_changed:`), so the live drift of
the instance reaches `scenario_report.py` through the summaries it already joins.

## Known divergences

1. `testplans.tests_bulk_update` is declared in `_endpoints.py` and called by nothing: the
   route exists (`PATCH /api/v2/tests/bulk-update/` → 405 on `GET`, so the view is there) and
   no tool or service method uses it. Bulk plan-test updates must be looped through
   `testy_test_update`.
2. `GET /api/v2/parameters/` requires the project filter; `testy_parameter_list` supplies it,
   so `testy_parameter_get` no longer depends on guessing an id when the project is enumerated.
3. `testy_case_review_finish` moves the project-resolved `manual_unreviewed` label to the project-resolved
   `reviewed` label by id and never writes the plan-test status; that write belongs to
   `testy_plan_test_status_set`. The role names come from the full project label dictionary, not a universal prefix.
4. `testy_user_list` supplies the readable user directory needed to turn the numeric
   `assignee` accepted by `testy_test_update` into a discoverable user id.
