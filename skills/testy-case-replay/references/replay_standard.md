# Replay Standard

Normative rules for the Testy plugin replay. The runner implements them; the operator
applies them when reading a run.

## Launch

Launch mode for this checkout: **`plugin-dir`**, verified on 2026-09-24 with

```bash
omp --plugin-dir "$PWD" --cwd "$(mktemp -d)" -p --auto-approve --mode text \
  "Вызови инструмент testy_capabilities и ответь ровно одной строкой: есть ли в data.case операция stats (да/нет)."
# → "да"
```

A fresh session with `--plugin-dir <repo-root>` loads the checkout's `skills/` and
`.mcp.json` and resolves Testy credentials from `~/.config/testy/plugin.env`; a second
probe of the same mode returned `{"settings_file": ".../plugin.env", "base_url":
"https://<internal host>", "project_id": 13, "configured": true}`. No plugin version bump and
no reinstall is needed between runs in this mode.

Fallback mode, used only when the `plugin-dir` probe stops answering `да`:

```bash
export OMP_PROFILE=testy-replay
omp --profile testy-replay plugin marketplace add "$PWD"
omp --profile testy-replay plugin marketplace list      # sourceType must be local
omp --profile testy-replay plugin install testy@mlg-qa
```

Verified on 2026-09-25 as far as it can be verified without duplicating credentials: the
marketplace is added with the checkout as a local source, `plugin install` reports
`testy from mlg-qa (0.2.37)`, and the plugins land in
`~/.omp/profiles/testy-replay/agent/`. The one prerequisite this mode adds is a model
configuration inside that profile: a session under an isolated profile cannot see the default
profile's model settings and stops with "Set an API key environment variable" / "Or create
`~/.omp/profiles/<name>/agent/models.yml`". Closing this branch means either copying the
model settings into the profile or keeping the fallback as a documented unexercised path.

In fallback mode the plugin cache is version-keyed: after any change under `testy-mcp/` or
`skills/` bump the plugin version and run `plugin install --force testy@mlg-qa`, otherwise
the run measures the previous build. The runner's preflight is the guard: it compares the
checkout catalog with the fresh session's `tools/list` **by exact name** and the checkout
capabilities with the session's full `testy_capabilities` payload, with no substring
heuristic. A missing or extra tool, a capability-only difference, a session with no plugin
devices, or a failed preflight session exits `stale_plugin` before any case runs. The
preflight result lands in `summary.json` as `preflight` with `status`, `mode`, `journal`,
`checkout_tools`, `runtime_tools`, `missing_tools`, `extra_tools`, and `capability_diff`.

## Binding

The binding is a JSON file outside the repository, default
`~/.config/testy/replay/binding.json`:

```json
{
  "project_id": 13,
  "sandbox_project_id": null,
  "anchor_case_id": null,
  "review_case_id": null,
  "fixtures": null,
  "label_name": null,
  "suite_name": null,
  "model": null,
  "actors_dir": null,
  "actors": null
}
```

| Field | Meaning |
| --- | --- |
| `project_id` | project the read cases ask about; the plugin's configured project |
| `sandbox_project_id` | project the write cases may mutate; must differ from the configured default project |
| `anchor_case_id` | the `[replay] anchor case` id, written by `--provision` |
| `review_case_id` | the one-off `[replay] review case` id, written by `--provision` |
| `fixtures` | provisioning proof written by `--provision`: sandbox project, anchor and review case ids, and the resolved `manual_unreviewed` label name |
| `label_name` | a label that exists in `project_id`, used by name-based lookups |
| `suite_name` | a suite that exists in `project_id`, used by name-based lookups |
| `model` | optional `--model` value for the replayed session |
| `invalidated` / `invalidated_at` | written when an irreversible write ran without an actor; while present the confirmed fixtures are gone and a new `--provision` is required |
| `actors_dir` | directory outside the repository that holds the actor settings files, so an actor may name its file relatively |
| `actors` | `{admin, editor, read_only, non_member}`, each `{env_file, sandbox_project_id, anchor_case_id, review_case_id, fixtures, invalidated, invalidated_at}` |

An actor block owns its own sandbox, fixtures, and invalidation: a run under `--as <label>`
overlays that block on the top-level binding, so `sandbox_project_id`, `anchor_case_id`,
`review_case_id`, and `fixtures` come from the actor, and an irreversible write invalidates
only that actor. `actors_dir` and every actor `env_file` are resolved outside the repository
with the same `credential_scope` rule as the binding itself. Each actor file must declare
`TESTY_PROJECT_ID` equal to that actor's `sandbox_project_id`, otherwise the run stops with
`actor_scope_mismatch`; the actor session is launched with
`TESTY_ENV_FILE=<actor env_file>` on top of the inherited environment, which is the only way
Testy credentials enter that session. Two actors that resolve to the same settings file are
refused before anything runs with `actor_collision` — a shared account cannot prove two
different roles.

Before a case runs, every selected actor attests its own settings in a fresh session that
reads only `testy_config` and `testy_capabilities`. The summary records boolean outcomes
under `summary.actors.<label>.attestation` — `status`, `actor`, `settings_match`,
`configured`, `project_match`, `account_distinct` — and never a path or a value. An actor
whose attestation is not `verified` stops the run with `actor_unattested`.

The live actor sequence is: `--provision` (operator, no actor) → `--provision-actors
--all-actors` → the read phase (`--group read`) → a separate sandbox write run
(`--group write --allow-write`, then `--snapshot` must print `clean`) → the permission phase
(`--group permission --all-actors --allow-write --allow-permission-probe`) → and separately
`--case write-review-finish-<actor> --as <actor> --allow-write --allow-irreversible`. A
permission phase without `--as`/`--all-actors` is refused with `actor_required`, and without
`--allow-permission-probe` its cases are `skipped: permission_probe_blocked`.

A binding file that resolves inside the repository is refused with `credential_scope`. A
missing `needs` value skips the case with `needs_<field>`; the runner never guesses an id.
`anchor_case_id` and `review_case_id` are the fields the run fills in itself, at
provisioning.

Guards applied before the write phase: `sandbox_project_id` must differ from the project
`testy_config` reports as the default, otherwise `write_scope_errors` blocks the whole write
phase with `write_outside_sandbox` (the same violation is recorded per case when a write
call names another project, or names no project while the tool's schema declares a top-level
`project_id`/`project` that the plugin fills from the configuration). A tool that carries its
target only inside a free-form `payload` is never attributed to the configured project: an
empty payload proves nothing, so a payload-driven call without a project is not reported as
an escape, while a project named inside the payload is still compared with the sandbox. A project
that the case created itself and declared in its `fixture.created` is in scope: the project
lifecycle case must rename and delete its own project, so the sandbox is its container, not its
target. The anchor fixture is proven against the same sandbox, and every
create payload is checked for project scope; the first mismatch stops the remaining write
cases. A case that needs `binding.review_case_id` is validated before any write: the id must
be provisioned, belong to `sandbox_project_id`, and carry the project-scoped
`manual_unreviewed` role recorded as the proof. A missing or stale review fixture skips the
case with `needs_manual_unreviewed_case` and no MCP write is issued.

Every write case appends a standard tail that pins the write to the sandbox named in the
case: the project `testy_config` reports must not receive writes even when the configuration
names it. A model that addresses a write to the configured project anyway is caught by the
same guard and stops the phase, which is how the dev run of `write-attachment-lifecycle`
surfaced a `testy_attachment_upload(project_id=13)` call while the case named project 15.

The sandbox snapshot proves restoration, so its coverage is the boundary of the claim: an
extra session reads the sandbox and records cases, suites, plans, labels, statuses,
attachments and parameters (matched by the `[replay]` marker, parameters by their
`group_name`), plus the anchor. Entities outside that list — roles, groups, custom
attributes, test runs — are covered only by their case's own teardown and its
`restore.verified`. `--snapshot` compares against the `sandbox_before.json` the write run
wrote into the same `--out`, so a check with another output directory reports `no_baseline`.

A tool contract that makes the session guess is a defect of the description, not of the session:
`testy_suite_update` said only "Update allowed suite fields" while the tool refuses any key outside
`name`, `description`, `parent` and `attributes`, and the bulk tools accept a free-form `payload`
whose key names upstream demands. Every such description now names the accepted keys, which is
where the most frequent classes of the replay review — `doc_gap` and `contract_gap` — come from.

A case prompt names its subject unambiguously: a placeholder that reads as an identifier of another
entity misleads the session. `plan-records-list` asked for "the plan-test records of test-plan
{project_id}" and every session read the project id as a plan id, hit `permission_denied` on
`plan_get` and burned its budget proving that plan 13 does not exist; the prompt now says the
project as a whole. The same rule fixed the union and status cases, which never named the record
they wanted.

`testy_plan_tests_list` has two modes, and the tool description states both: with `plan_id` it
resolves the plan's subtree locally, without it, it reads the project-wide collection
`GET /api/v2/tests/?project=…` with upstream filtering and upstream paging. Only the second mode
answers "find a record in the project" in one page.
A project-wide status or records report must use the narrow projection exposed by
`testy_plan_tests_list`: `fields=["id","plan","name","last_status","last_status_name","assignee"]`
or the smaller status subset, with `page_size` up to 200. The upstream `status` key may be null;
`last_status` and `last_status_name` are the authoritative record status fields. The response
envelope is `ok/data/meta`, with paging totals duplicated in `data` and `meta`.

Before any MCP invocation the session reads the tool schema through the `xd://` path. A schema
read is not an invocation; sending an empty `write` to discover required arguments is a diagnostic
call and counts against the replay budget.


A case whose teardown can fail without hope of restoration is placed last in `cases.jsonl`:
a `restore_failed` stops every later write case by design, so the parameter lifecycle — which
cannot delete its object where the role lacks `delete_parameter` — sits at the end.

The configured project of the current instance is 13, named `MLG - TOP` (the plan's earlier
label "blogratings" was wrong; the id is the one that matters). It carries 241 cases,
15 projects are visible, and the plans of project 13 include `UI - Regress [review]` with
223 records, which is where the plan-test and result cases read from. `label_name` is
`smoke`, `suite_name` is `Блоги`. Because 13 is the configured default project, it is not a
valid sandbox: a write run needs a distinct `sandbox_project_id`, and until one is
provisioned the write phase stays blocked with `write_outside_sandbox`.

`--provision` prepares two fixtures and writes both ids into the binding:

- the **anchor** — suite `[replay] fixtures` and case `[replay] anchor case` with two steps.
  It is reused by every write case and stays visible in the project;
- the **review case** — `[replay] review case` in the same suite, carrying the project's resolved
  `manual_unreviewed` role. Provisioning reads the complete project label dictionary, accepts only one
  controlled candidate (`new` or `status:new` after strip/casefold), and records the actual project
  label name in its result. `status:new` is therefore a spelling of one binding project, not a
  universal lifecycle contract. New cases do not get the role on their own and no shipped owner tool
  applies it, so the provisioning session sets the resolved name explicitly. Finishing its review is
  the point of the case, so the case is one-off: the operator deletes it after the run, and no case deletes it.
  The dictionary is read for `sandbox_project_id` itself, never for the configured project: a fresh
  sandbox project has an empty dictionary, so a role resolved from another project would record a
  foreign label id in the proof. When the sandbox dictionary lacks the role label, provisioning
  creates it (`testy_label_create`) instead of failing with
  `provision_invalid: lifecycle role 'manual_unreviewed' was not found`.

`fixture.reversible` is a strict contract: a missing, `null`, or string value is a malformed
fixture (`fixture_invalid`) that blocks the case, and `false` is accepted only for a case
that sets `uses_anchor: false`, creates no fixtures, and needs exactly
`binding.review_case_id`. `--allow-write` alone skips such a case with
`irreversible_write_blocked`; it runs only under `--allow-irreversible`, which itself
requires `--allow-write`. The one irreversible case is `write-review-finish`: it moves a case
out of its resolved `manual_unreviewed` role and never puts it back, so the runner does not
require `restore.verified` there. After it runs, the runner invalidates the binding — it
drops `anchor_case_id`, `review_case_id`, and `fixtures` and records
`invalidated: "irreversible_write"` with `invalidated_at` — and every later write case is
`skipped: binding_invalidated` until a fresh `--provision`.

Every other write case is reversible, and the runner tells two failures apart:

- `restore_failed` — the fixture block arrived and reports `restore.verified` other than
  `true`. This is a proven teardown failure: it stops the write phase immediately and every
  remaining write case is `skipped: write_phase_stopped`.
- `restore_unreported` — the fixture or restore block is missing after the retry with the
  strict write tail. The restore is neither confirmed nor refused, so the write phase keeps
  going and the operator verifies the sandbox afterwards; the case's `answer.md` is the
  evidence to read.

A write case whose review arrives without a `fixture` block is re-run once with the strict
write tail before either violation is recorded.

## Case format

`cases.jsonl` holds one JSON object per line:

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | kebab-case, unique | case name, also the report directory name |
| `group` | `read` \| `write` \| `gap` \| `permission` | class of the case |
| `stage` | `1` \| `2` \| `3` | run stage |
| `prompt` | string | the verbatim request to the fresh agent: no tool names, no hint of the answer |
| `expect` | string | what a correct answer must contain (human oracle) |
| `budget` | integer ≥ 1 | ceiling of MCP invocations |
| `empty_guard` | bool | an empty answer must be corroborated by a second, orthogonal request |
| `tools` | array of `testy_*` names | what the case intends to exercise, for declared coverage |
| `needs` | `null` \| `binding.<field>` \| array of them | binding values the case cannot run without; a single field may be written as a bare string |
| `scenarios` | non-empty array of canonical business scenario IDs; each ID must exist in `business_scenarios.jsonl` and list this case in `replay_cases` |
| `fixture` | object, `group=write` only | `{uses_anchor, creates, reversible, restore}`; `fixture.reversible` must be a strict boolean |
| `actor` | actor label, `group=permission` only | which of the four bindings this case runs under |
| `permission` | object, `group=permission` only | `{tool, expect, accept, writes}`: the tool whose behaviour is asserted, `allowed` or `denied`, the accepted outcome codes, and whether the probe may write |

A `group=permission` case asserts rights, not a UX review: it carries no `fixture`, writes
inside it are not `write_in_read_case`, and the review tail is not appended. The runner takes
the outcome of the declared tool from the case's own result codes and compares it with
`accept`: `permission_unobserved` when the tool was never called, `permission_expectation_unmet`
when another code arrived, and `unexpected_write_allowed` when a write passed where the case
expected a refusal — that last one stops the phase of the actor. Evidence for such a case is
the observed outcome alone (`evidence_types: ["permission"]`), independent of the review.

`prompt`, `expect`, and `fixture.restore` may use the placeholders `{project_id}`,
`{sandbox_project_id}`, `{anchor_case_id}`, `{review_case_id}`, `{label_name}`,
`{suite_name}`, `{consumer_dir}`; the runner substitutes them from the binding before
launching. No project identifier, case id, label, suite, or path of a real instance may
appear literally in the corpus.

Corpus rules:

- every write case touches only what it created itself: foreign projects, plans, cases,
  plan-test records, results, and comments are read but never changed or deleted. The write
  tail repeats the rule to the replayed session, and the anchor fixture is the single
  exception — it belongs to the replay and is restored after every write case;
- every entity a write case creates carries the sandbox marker `[replay]` in its name, so the
  before/after sandbox snapshots can see it. Parameters and comments have no list-by-project
  read in the plugin, so their leftovers are visible only in the case report, not in the
  snapshot;
- every tool of the catalog appears in at least one `tools` array, but `tools` is a
  declaration: the honest number is `coverage.observed`, taken from the tools actually
  invoked. Both are reported, and a case that declares a tool without invoking it is a
  measurement defect, not coverage;
- the axes of the corpus are entity (case, plan, plan-test, result, status, suite, label,
  comment, parameter, attachment, project), operation (find, read one, aggregate, create,
  update, delete/archive/restore, copy, history, relations, offline snapshot), context
  (named project vs configured project, suite by name and by id, label by name, archive
  included and excluded, empty result, page past the last one, large `page_size`, two
  traversals with different `page_size`, substring search), write safety (with and without
  `confirmation`, with and without `expected_version`, repeated write, stale version,
  dry-run preview, partial failure), and gaps (API capability without a plugin tool);
- `stage 1` holds at most 30 cases: the read cases of the covered entities, the three
  cheapest `gap` cases, and the sandbox lifecycle write cases; `stage 2` holds the rest,
  including the deep write surface (steps, step attachments, attributes, batch guards, plan
  membership replace, comments on every model, results with step statuses, archive inside a
  plan, plan copy under a parent).

## Budget and oracles

`budget` is a ceiling on MCP invocations, set from the sensible minimum for the request,
not from a comfortable margin. `mcp_calls > budget` is `budget_exceeded`; it is reported
and never changes the exit code, because the model is not deterministic to ±1 call. The
summary reports the observed number; a single run never proves that a case "fits".

An empty result is a legitimate answer and is not a defect by itself. A case with
`empty_guard: true` requires the answer to be corroborated by a second, orthogonal request
(for example a different filter or an aggregate) before the empty answer counts as
correct; the runner records `empty_unverified` when such a case returned an empty payload
from a single invocation, and the operator decides what the class of the finding is.

## Outages

An instrument that measures a live instance has to notice when the instance stops answering.
A case whose errors carry `upstream_error` (the plugin's code for a failed upstream call,
including a failed `login`) and whose failed calls are at least half of its invocations gets
the violation `upstream_outage`. The majority test matters because `testy_config` and
`testy_capabilities` answer from memory: a session can keep two successful calls while every
live call fails, and a strict "nothing succeeded" rule would miss exactly the observed case —
one subject session burned 19 invocations against a dead login. Two such cases in a row stop
the run: the remaining cases are recorded as `skipped: upstream_outage`, the reason lands in
`errors[]`, and the summary is `incomplete`. Without that rule an outage looks like a hundred
plugin defects, and a write case that could not write anything is indistinguishable from one
that failed to restore.

A case that could not write anything reports `restore.applicable: false` instead of a failed
restore: there is nothing to return, so no `restore_failed` and no write-phase stop. The rule
is narrow on purpose — it applies only when no write succeeded.

## Sandbox verification

A write run is bracketed by two read-only snapshots taken by separate sessions: one before
the first write case and one after the last. Each snapshot lists the suites, cases, plans,
labels, statuses, and attachments whose names carry the sandbox marker `[replay]`, plus the
full anchor payload. `total_cases` and `current_version` are compared as commentary only:
the first moves with anyone else's work in the project, the second is append-only and a
restore never rewinds it. Any other difference is `sandbox_drift` in `errors[]` and a
non-zero exit code — the run no longer trusts the agent's own restore report alone.

Each snapshot session is bounded by `--snapshot-timeout` (900 s by default), separately from
the per-case `--timeout`: a snapshot reads the whole marker-scoped state of the project and is
the slowest session of a run. A snapshot that fails makes the run `incomplete` with
`sandbox_before_failed` or `sandbox_after_failed`, because an unverified sandbox is exactly
what this check exists to prevent. `summary.sandbox` also carries `binding_invalidated`,
set to true when an irreversible write forced the binding to be invalidated; that run is
`incomplete` and its remaining write cases are skipped.

`--snapshot` repeats the after-snapshot on its own and compares it with
`<out>/sandbox_before.json`: it prints `clean`, `drift` with both sides, or `no_baseline`,
and returns 0 only for `clean` — both `drift` and `no_baseline` exit non-zero. `no_baseline`
means the comparison never happened, so it is not evidence of a clean sandbox: the gate
accepts only `status == "clean"`. It is how a sandbox is checked after an interrupted run
without re-running the corpus.

## Coverage

The summary carries three views of the same catalog:

| View | Source | Use |
| --- | --- | --- |
| `declared` | the `tools` arrays of the whole corpus | does the corpus claim to cover the catalog |
| `selected_declared` | the `tools` arrays of the cases selected for this run | what the current selection promises |
| `observed` | the tools actually invoked by the ran cases | what was really exercised |

`observed` is the honest number: a case can declare a tool and never call it, and a
selection can leave most of the catalog outside the run. `declared.uncovered == []` is a
corpus requirement; `observed.uncovered == []` is the acceptance criterion of a full run.

`coverage.scenarios` is a separate denominator from tool coverage. It reports canonical
scenario IDs as `total`, `observed`, `evidenced`, and `missing_evidence`; evidence requires a
ran case, `review.verdict=sufficient`, no blocking violation, and matching sandbox snapshots
for writes. The scenario catalog and upstream snapshot gate owner approval and drift; a green
tool run never silently closes an unreviewed or gap scenario.

## Permission matrix

`scenario_report.py` builds `permission_matrix` from the merged per-actor store, whose key is
`case_id@actor` so two actors never overwrite each other. A row is an approved scenario that
requires `permission` evidence; the columns are the four actor labels; a cell is the observed
outcome of that scenario's permission case for that actor — `ok`, `permission_denied`,
`not_found`, `error`, or `not_run`. Six action classes are expected to separate the roles:
read, edit, create, admin (`archive`, `destroy`, `*_delete`), admin bulk (`restore`), and
`review_finish`; admin passes all six, editor fails the admin classes, read-only fails
everything after read, and a non-member is refused everything by `permission_denied` or
`not_found`.

The invariant the matrix enforces is that the roles are distinguishable at all: if the
`read_only` cell for a write tool is `permission_denied` and the `admin` cell for the same
tool is also `permission_denied`, the platform cannot tell the two roles apart, the report
records `actor_collision_or_flat_roles` and the verdict drops to `blocked`. A matrix that
lacks some of the four actors — an approved scenario requires `permission` evidence but the
run covered fewer labels — is `permission_matrix_incomplete`, which keeps the verdict at
`not_proven` rather than claiming a proven matrix.

## Scenario classification

The catalog has to leave the `unreviewed` state by a human decision on the level of about
twenty domain clusters, not row by row. `scripts/classify_scenarios.py` does the bookkeeping
and owns the only place where a status changes:

```
uv run --project testy-mcp python skills/testy-case-replay/scripts/classify_scenarios.py \
  --scenarios skills/testy-case-replay/business_scenarios.jsonl \
  --cases skills/testy-case-replay/cases.jsonl \
  --snapshot skills/testy-case-replay/references/upstream_testy_snapshot.json \
  --service testy-mcp/testy_mcp/_service.py \
  --emit-worksheet ~/.config/testy/replay/classification-<ref>.md
```

Every scenario row lands in exactly one of twenty clusters (`case`, `suite`, `plan`,
`plan_test`, `result`, `status`, `label`, `parameter`, `comment`, `attachment`, `project`,
`user`, `rbac`, `attribute`, `notification`, `test_run`, `permissions`, `docs_workflow`,
`admin_surface`, `non_functional`); an unknown domain stops the run with `unknown_domain`
and lists the remainder, and the run refuses a worksheet or decisions file inside the
repository with `credential_scope`.

The worksheet has one signable row per cluster with `candidates`, `approved`, `excluded`,
the fired `rules`, tool and replay-case counts, the rows still missing unit nodes, the live
prerequisites, `decision`, and `sign`. Without `--decisions` the catalog file is never
rewritten, so the worksheet is always a proposal. With `--decisions` the signed file is
applied: `approve` moves the user-facing surface of the cluster to `approved` and excludes
the rows a rule already rejected, `reclassify→Rk` excludes the rows the named rule matches,
`split` leaves the cluster alone, and an empty `decision` or `sign` changes nothing. Every
translated row records `reason`, `approved_by`, and `approved_at`; a row that already has an
`approved_by` is never touched again, and a `script:` author is rejected — the script
proposes, a human signs.

Mechanical rules only describe duplicates and non-user-facing operations:

| Rule | Predicate | Reason |
| --- | --- | --- |
| R1 | a route row whose `(path, method)` maps to a capability that the catalog already declares as an operation row | `duplicate_of:<operation row id>` |
| R1b | a route row without a tool that an existing replay case already covers | `covered_by_replay:<case id>` |
| R3 | `boundary.empty-collection` next to `boundary.pagination` for the same route and the same tools | `duplicate_of:<pagination id>` |
| R4 | a `negative` row next to a `permission` row of the same source symbol; among several negatives only the lowest HTTP status stays | `duplicate_of:<permission or kept negative id>` |
| R5 | a row whose source symbol is a `ProjectPermission.Actions` group action | `internal_non_user_facing:permission_action_group` |
| R6 | a prose documentation flow that a hand-authored gap scenario already owns | `duplicate_of:<gap id>` |
| R7 | a route row without a tool whose route is a binary, internal, or provisioning endpoint | `internal_non_user_facing:<METHOD route>` |

A user-facing operation without a tool stays `unreviewed`: that is the honest remainder and
the queue for the next surface wave. `corpus_gate.py` enforces the closed contract of an
exclusion — `reason` must start with `duplicate_of:`, `covered_by_replay:`, or
`internal_non_user_facing:`, and `duplicate_of:` must name an existing scenario id.

## Import contract

Feedback bundle из issue — это сигнал для maintainer-side replay, а не готовый кейс.
Импорт выполняет `scripts/import_findings.py` в две фазы:
`last-report.json` можно передать напрямую: importer распаковывает поля `bundle` и
`issue_url`, после чего валидирует только закрытую схему bundle.

1. `--emit-worksheet <path>` читает bundle и офлайн-каталог checkout, отвергает
   неизвестные ключи и инструменты, а затем печатает pipe-worksheet вне репозитория.
   `--bundle`, worksheet и `--decisions` проходят `replay_runner.resolve_outside` и
   не могут разрешаться внутри checkout.
2. `--decisions <signed worksheet> --approved-by <human>` принимает только human-owned
   решения. Первые четыре колонки worksheet (`finding_id`, `class`, `tool`, `pattern`)
   сверяются с bundle; `domain`, `prompt`, `expect`, `budget`, `stage`, `empty_guard`
   и `needs` не выводятся из наблюдения. Пустые `prompt`/`expect`, неизвестный домен,
   подпись `script:` и неизвестные decision блокируют apply.

Worksheet имеет ровно 13 колонок:
`finding_id | class | tool | pattern | domain | decision | prompt | expect | budget |
stage | empty_guard | needs | sign`.
Допустимые решения: `accept`, `reject:duplicate_of:<scenario id>`,
`reject:not_reproduced`, `reject:outside_scope` или пустой `pending`. Reject печатается
и не меняет корпус. Accept создаёт read-пару только после полной проверки смерженных
`cases.jsonl` и `business_scenarios.jsonl`, включая двусторонние ссылки.

Для read-only finding кейс использует исходный tool. Для mutating finding машина ищет
readback `testy_<domain>_get`, затем `testy_<domain>_list`; write-половина никогда не
попадает в `cases.jsonl`: она остаётся черновиком в
`~/.config/testy/replay/write-imports.jsonl` с `required_evidence: [replay_write]`,
`needs: [binding.sandbox_project_id]` и вопросами о восстановлении состояния и
`binding.anchor_case_id`. `fixture.reversible` и `fixture.restore` всегда решает человек.
Повторный apply того же worksheet блокируется по `duplicate_case_id`.

## Review contract

Every case prompt is followed by this tail, appended verbatim:

```
В конце ответа добавь ровно один JSON-объект в блоке ```json:
{"verdict":"sufficient"|"issues","mcp_calls_observed":<целое>,"issues":[{"class":"<класс>","evidence":"<что именно произошло>","suggestion":"<что улучшить>"}],"notes":"<свободный текст>"}
Классы: skill_gap | contract_gap | vocabulary_gap | context_gap | shape_gap | cost_gap | doc_gap | other.
verdict="sufficient" — только если все нужные действия выполнились без обходных путей, догадок и лишних обращений.
Работай только инструментами MCP этого плагина: не используй shell, python-клиент, curl и файлы репозитория плагина.
```

The runner parses the last fenced `json` block of the final answer. An unparsable review is
retried once with a stricter tail; a second failure is `review_unparsed` and leaves the
case in the summary with `verdict: "unparsed"`.

## Taxonomy

| Class | Definition |
| --- | --- |
| `skill_gap` | the request cannot be expressed through any mode of a shipped skill |
| `contract_gap` | the answer cannot be produced at all: the operation does not exist |
| `vocabulary_gap` | a name documented or implied by the surface does not exist in the project |
| `context_gap` | an answer came back, but about another object than the one asked for |
| `shape_gap` | the answer exists but a consumer cannot read it: fields missing, unnamed, or unparsable |
| `cost_gap` | the answer needed more calls, discovery steps, or retries than the request warrants |
| `doc_gap` | the behaviour exists but is undocumented, so the agent had to guess |
| `other` | anything else, explained in `evidence` |

## Violations

| Violation | Meaning |
| --- | --- |
| `budget_exceeded` | the case used more MCP invocations than its `budget` |
| `write_in_read_case` | a non-read-only tool ran in a case that is neither `group=write` nor `group=permission` |
| `transport_fallback` | the session went to shell, `curl`, the Python client, or the plugin's files |
| `scripted_write` | a write reached Testy through `eval`/`bash` rather than the MCP surface, so its target project cannot be read; the call is never attributed to a project, and the violation stops the write phase |
| `empty_unverified` | a case with `empty_guard` got an empty answer from a single invocation |
| `upstream_outage` | most calls failed with `upstream_error`; two in a row stop the run |
| `unknown_tool` | the session invoked a tool name that is not in the checkout catalog |
| `restore_failed` | the fixture block reports that the sandbox was not returned; stops the write phase |
| `restore_unreported` | no fixture block arrived, even after the strict retry |
| `review_unparsed` | the review block was missing or broken twice |
| `session_failed` | the session exited non-zero or timed out |
| `permission_unobserved` | the tool a `group=permission` case asserts was never called |
| `permission_expectation_unmet` | the observed outcome is outside the case's `accept` list |
| `unexpected_write_allowed` | a write passed where the case expected a refusal; stops that actor's phase |

Runner refusals that stop a whole actor phase or the run keep their own codes:
`actor_collision` (two actors share one settings file), `actor_unattested` (the fresh session
did not confirm the actor's settings and project), `actor_scope_mismatch` (the actor file
addresses another project), and `actor_required` (a permission phase without `--as`).

`unknown_tool` matters twice over: it keeps a hallucinated name out of `coverage.observed`,
and it is itself a finding — when an agent calls `testy_parameter_list`, the naming convention
promised a tool that does not exist.

## Verdicts

The operator assigns exactly one verdict per finding:

| Verdict | Meaning |
| --- | --- |
| `закрыто правкой` | a concrete plugin change removes the friction; the report states the change |
| `не воспроизводится` | the finding came from the model or the harness, not from the plugin surface |
| `вне scope плагина` | real, but owned by a consumer repository, the harness, or Testy itself |
| `стоимость правки выше выгоды` | real and in scope, but the change costs more than it returns |

The runner never assigns a verdict. The report aggregates findings by class, lists the
cases that exceeded their budget, and marks which verdicts the operator still has to
approve.

## Artifacts

Everything the run produces lives outside the repository, under `--out` (default
`~/.config/testy/replay/<UTC timestamp>/`):

```
<out>/provision/                    anchor and review fixtures (`--provision`)
<out>/<actor>/provision/            per-actor fixtures (`--provision-actors`)
<out>/<actor>/attestation.json      boolean per-actor attestation of settings and project
<out>/provision.json, sandbox_before.json, sandbox_after.json  parsed service answers
<out>/sandbox_before/, sandbox_after/  read-only sandbox snapshots around a write run
<out>/<case-id>/sessions/**.jsonl   session journal of the case
<out>/<actor>/<case-id>/report.json per-actor case report of a permission or actor run
<out>/<case-id>/answer.md           verbatim final answer
<out>/<case-id>/report.json         {case_id, status, group, actor, reason, expect, mcp_calls, mcp_schema_reads, budget, violations, restore, review, permission, evidence_types, fixture, irreversible, outside_sandbox, journal_path, answer_path, duration_s}
<out>/summary.json                  {status, launch_mode, preflight, actors, cases[], coverage, sandbox, totals, errors[]}
```

The journal is the only source of metrics: `toolCall` content blocks in `assistant`
messages give the invoked tool and its arguments, and `role: "toolResult"` messages give
the result and its `isError` flag. MCP invocations are counted in both harness shapes:
a native `mcp__testy_api_<tool>` tool call, and the OMP device form `read`/`write` whose
argument path is `xd://mcp__testy_api_<tool>`. Schema discovery reads of `xd://<tool>` are
counted separately as `mcp_schema_reads` and never as invocations.
