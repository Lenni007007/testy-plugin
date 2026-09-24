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

In fallback mode the plugin cache is version-keyed: after any change under `testy-mcp/` or
`skills/` bump the plugin version and run `plugin install --force testy@mlg-qa`, otherwise
the run measures the previous build. The runner's preflight is the guard: a fresh session
must answer `testy_capabilities` with `stats` in `data.case`, and a stale build exits
`stale_plugin` before any case runs.

## Binding

The binding is a JSON file outside the repository, default
`~/.config/testy/replay/binding.json`:

```json
{
  "project_id": 13,
  "sandbox_project_id": 13,
  "anchor_case_id": null,
  "review_case_id": null,
  "label_name": null,
  "suite_name": null,
  "consumer_dir": null,
  "model": null
}
```

| Field | Meaning |
| --- | --- |
| `project_id` | project the read cases ask about; the plugin's configured project |
| `sandbox_project_id` | project the write cases may mutate; today the same project 13 |
| `anchor_case_id` | the `[replay] anchor case` id, written by the run at provisioning |
| `review_case_id` | optional existing case carrying `status:new` for the review-finish case |
| `label_name` | a label that exists in `project_id`, used by name-based lookups |
| `suite_name` | a suite that exists in `project_id`, used by name-based lookups |
| `consumer_dir` | absolute path of a consumer checkout with an autotest tree, for `cwd=consumer` cases |
| `model` | optional `--model` value for the replayed session |

A binding file that resolves inside the repository is refused with `credential_scope`. A
missing `needs` value skips the case with `needs_<field>`; the runner never guesses an id.
`anchor_case_id` is the one field the run fills in itself, at provisioning.

The sandbox project of the current instance is 13, named `MLG - TOP` (the plan's earlier
label "blogratings" was wrong; the id is the one that matters). It carries 241 cases,
15 projects are visible, and the plans of project 13 include `UI - Regress [review]` with
223 records, which is where the plan-test and result cases read from. `label_name` is
`smoke`, `suite_name` is `Блоги`.

`fixture.reversible: false` marks the one write case whose end state is the point of the
case: `write-review-finish` moves a case out of `status:new` and never puts it back, so the
runner does not require `restore.verified` there. Every other write case is reversible, and
the runner tells two failures apart:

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
| `cwd` | `temp` \| `consumer` | working directory of the fresh session |
| `tools` | array of `testy_*` names | what the case exercises, for coverage accounting |
| `needs` | `null` \| `binding.<field>` \| array of them | binding values the case cannot run without |
| `fixture` | object, `group=write` only | `{uses_anchor, creates, reversible, restore}` |

`prompt`, `expect`, and `fixture.restore` may use the placeholders `{project_id}`,
`{sandbox_project_id}`, `{anchor_case_id}`, `{review_case_id}`, `{label_name}`,
`{suite_name}`, `{consumer_dir}`; the runner substitutes them from the binding before
launching. No project identifier, case id, label, suite, or path of a real instance may
appear literally in the corpus.

Corpus rules:

- every tool of the catalog appears in at least one `tools` array; `summary.json.coverage`
  proves it and reports the remainder;
- the axes of the corpus are entity (case, plan, plan-test, result, status, suite, label,
  comment, parameter, attachment, project), operation (find, read one, aggregate, create,
  update, delete/archive/restore, copy, history, relations, offline snapshot), context
  (named project vs configured project, suite by name and by id, label by name, archive
  included and excluded, empty result, page past the last one, large `page_size`, two
  traversals with different `page_size`, substring search), write safety (with and without
  `confirmation`, with and without `expected_version`, repeated write, stale version,
  partial failure), and gaps (API capability without a plugin tool);
- `stage 1` holds at most 30 cases: the read cases of the covered entities, the three
  cheapest `gap` cases, and the sandbox write cases; `stage 2` holds the rest.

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
<out>/<case-id>/sessions/**.jsonl   session journal of the case
<out>/<case-id>/answer.md           verbatim final answer
<out>/<case-id>/report.json         {case_id, status, mcp_calls, budget, violations, review, journal_path, answer_path, duration_s}
<out>/summary.json                  {status, out, cases[], coverage, totals, errors[]}
```

The journal is the only source of metrics: `toolCall` content blocks in `assistant`
messages give the invoked tool and its arguments, and `role: "toolResult"` messages give
the result and its `isError` flag. MCP invocations are counted in both harness shapes:
a native `mcp__testy_api_<tool>` tool call, and the OMP device form `read`/`write` whose
argument path is `xd://mcp__testy_api_<tool>`. Schema discovery reads of `xd://<tool>` are
counted separately as `mcp_schema_reads` and never as invocations.
