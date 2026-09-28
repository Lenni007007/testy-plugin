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
  "model": null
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
| `invalidated` / `invalidated_at` | written when an irreversible write ran; while present the confirmed fixtures are gone and a new `--provision` is required |

A binding file that resolves inside the repository is refused with `credential_scope`. A
missing `needs` value skips the case with `needs_<field>`; the runner never guesses an id.
`anchor_case_id` and `review_case_id` are the fields the run fills in itself, at
provisioning.

Guards applied before the write phase: `sandbox_project_id` must differ from the project
`testy_config` reports as the default, otherwise `write_scope_errors` blocks the whole write
phase with `write_outside_sandbox` (the same violation is recorded per case when a write
call names another project, or names no project for a project-scoped tool and so falls back
to the configured default). The anchor fixture is proven against the same sandbox, and every
create payload is checked for project scope; the first mismatch stops the remaining write
cases. A case that needs `binding.review_case_id` is validated before any write: the id must
be provisioned, belong to `sandbox_project_id`, and carry the project-scoped
`manual_unreviewed` role recorded as the proof. A missing or stale review fixture skips the
case with `needs_manual_unreviewed_case` and no MCP write is issued.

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
| `group` | `read` \| `write` \| `gap` | class of the case |
| `stage` | `1` \| `2` | run stage |
| `prompt` | string | the verbatim request to the fresh agent: no tool names, no hint of the answer |
| `expect` | string | what a correct answer must contain (human oracle) |
| `budget` | integer ≥ 1 | ceiling of MCP invocations |
| `empty_guard` | bool | an empty answer must be corroborated by a second, orthogonal request |
| `tools` | array of `testy_*` names | what the case intends to exercise, for declared coverage |
| `needs` | `null` \| `binding.<field>` \| array of them | binding values the case cannot run without; a single field may be written as a bare string |
| `fixture` | object, `group=write` only | `{uses_anchor, creates, reversible, restore}`; `fixture.reversible` must be a strict boolean |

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
| `write_in_read_case` | a non-read-only tool ran in a case that is not `group=write` |
| `transport_fallback` | the session went to shell, `curl`, the Python client, or the plugin's files |
| `empty_unverified` | a case with `empty_guard` got an empty answer from a single invocation |
| `upstream_outage` | most calls failed with `upstream_error`; two in a row stop the run |
| `unknown_tool` | the session invoked a tool name that is not in the checkout catalog |
| `restore_failed` | the fixture block reports that the sandbox was not returned; stops the write phase |
| `restore_unreported` | no fixture block arrived, even after the strict retry |
| `review_unparsed` | the review block was missing or broken twice |
| `session_failed` | the session exited non-zero or timed out |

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
<out>/provision.json, sandbox_before.json, sandbox_after.json  parsed service answers
<out>/sandbox_before/, sandbox_after/  read-only sandbox snapshots around a write run
<out>/<case-id>/sessions/**.jsonl   session journal of the case
<out>/<case-id>/answer.md           verbatim final answer
<out>/<case-id>/report.json         {case_id, status, group, reason, expect, mcp_calls, mcp_schema_reads, budget, violations, restore, review, fixture, irreversible, outside_sandbox, journal_path, answer_path, duration_s}
<out>/summary.json                  {status, launch_mode, preflight, cases[], coverage, sandbox, totals, errors[]}
```

The journal is the only source of metrics: `toolCall` content blocks in `assistant`
messages give the invoked tool and its arguments, and `role: "toolResult"` messages give
the result and its `isError` flag. MCP invocations are counted in both harness shapes:
a native `mcp__testy_api_<tool>` tool call, and the OMP device form `read`/`write` whose
argument path is `xd://mcp__testy_api_<tool>`. Schema discovery reads of `xd://<tool>` are
counted separately as `mcp_schema_reads` and never as invocations.
