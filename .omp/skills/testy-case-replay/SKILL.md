---
name: testy-case-replay
description: Repository-local measurement workflow that replays the Testy plugin MCP surface as a corpus of user-level cases, each in a fresh OMP session, and reports where the plugin falls short. Use explicitly in the testy-plugin source repository.
compatibility: Requires the testy-plugin source repository, OMP, uv, and Python 3.12; a live Testy instance is required for a run.
disable-model-invocation: true
---

# Testy Case Replay

Measure the shipped plugin the way a consumer meets it: a fresh OMP session gets one
user-level request, reaches Testy only through the plugin's MCP tools, and ends with a
structured review of the surface it just used. The runner is an instrument, not a judge:
it records metrics, violations, and the agent's own review; verdicts are written by the
operator afterwards.

Run it only inside the `testy-plugin` source repository, invoked explicitly as
`/skill:testy-case-replay <request>`. It is developer tooling, not a consumer skill: it
lives in `.omp/skills/`, the installed plugin discovers only the root `skills/` tree, and
it is never added to the README skill table.

## Input

Accept a free-form request and resolve it to one of three scopes:

| Input | Value |
| --- | --- |
| scope | the whole corpus (default), one case id, or one stage number |
| binding | path to the binding file outside the repository; default `~/.config/testy/replay/binding.json` |
| out | artifact directory outside the repository; default `~/.config/testy/replay/<UTC timestamp>/` |
| write | whether `group=write` cases may run; off unless the request explicitly allows writes |

A request that names a case id runs `--case <id>`; a request that names a stage runs
`--stage <n>`; a request that asks for reads only keeps `--allow-write` off. Everything
else is the whole corpus with writes allowed only when the request says so.

## Testy access

The replayed session reaches Testy only through the plugin's MCP tools; the corpus prompt
is the only instruction it receives. The runner never calls Testy itself, never imports
`testy_mcp`, and never opens an HTTP connection: it starts OMP and reads the session
journal.

Credentials, the binding, and every artifact stay outside the repository. A binding file
that resolves inside the repository is refused with `credential_scope`, the same rule the
authoring smoke runner applies. The corpus carries no project identifier: it names
`{project_id}`, `{sandbox_project_id}`, `{anchor_case_id}`, `{review_case_id}`,
`{label_name}`, `{suite_name}`, and `{consumer_dir}`, and the runner substitutes them from
the binding before launching a session.

## Workflow

0. Confirm the launch mode of a fresh session once and record it in
   `references/replay_standard.md`. With `--plugin-dir <repo-root>` a fresh session loads
   the checkout directly; otherwise the checkout is installed into an isolated
   `OMP_PROFILE` and the runner launches `--profile testy-replay`. In profile mode every
   change under `testy-mcp/` or `skills/` needs a plugin version bump and
   `plugin install --force`, because the plugin cache is version-keyed. Before any case the
   preflight compares the checkout catalog with the fresh session's `tools/list` by exact
   name and the checkout capabilities with the session's full `testy_capabilities`; a
   missing or extra tool or any capability difference exits `stale_plugin`.
1. Read `references/functionality_map.md` for what the instance exposes and what the
   plugin covers; treat a map row marked `[unverified]` as a hypothesis.
2. Resolve the binding and check `needs` per case; a missing value skips the case with
   `needs_<field>` instead of guessing an identifier.
3. Provision both fixtures before the first write case with `--provision`: the anchor
   (suite `[replay] fixtures` and case `[replay] anchor case` with two steps) and the
   review case carrying the project-resolved `manual_unreviewed` role. Provisioning
   validates the complete project label dictionary and records the proof — sandbox
   project, anchor and review case ids, resolved role name — in the binding; an unusable
   dictionary or fixture is `provision_invalid`, and a missing or stale review fixture
   skips a dependent case with `needs_manual_unreviewed_case` without any write. The
   anchor is reused and stays visible; one-off fixtures are created and removed inside the
   run, and a write case never touches an entity it did not create.
4. Run the corpus: `uv run --project testy-mcp python
   .omp/skills/testy-case-replay/scripts/replay_runner.py --repo-root . --cases
   .omp/skills/testy-case-replay/cases.jsonl --binding <file> --out <dir>
   [--stage <n>] [--case <id>]... [--allow-write] [--allow-irreversible]`. A write run is
   bracketed by two read-only sandbox snapshots, and a difference between them fails the
   run; an interrupted run is re-checked with `--snapshot`, whose gate passes only on
   `status == "clean"` — `no_baseline` is not proof of a clean sandbox. `--allow-write`
   alone skips an irreversible case with `irreversible_write_blocked`;
   `--allow-irreversible` requires `--allow-write`, and once an irreversible case runs the
   runner invalidates the binding and every later write case is `binding_invalidated` until
   a fresh `--provision`.
5. Read `<out>/summary.json`: per-case `status`, `reason`, `mcp_calls`, `violations`, and
   `review`; per-case detail in `<out>/<id>/report.json` and the verbatim answer in
   `<out>/<id>/answer.md`. Read `coverage.observed` for what was really exercised and
   `sandbox` for the before/after state and `binding_invalidated`.
6. Turn the reviews into a verdict table: `закрыто правкой` with the exact fix,
   `не воспроизводится`, `вне scope плагина`, or `стоимость правки выше выгоды`, plus the
   aggregate per class and the cases that left their budget. Findings with `закрыто
   правкой` are the input of the next task; this skill does not change the plugin.

## Output

The runner prints one JSON object to stdout and exits 0 only for a complete run:

```
{"status":"complete","out":"<dir>","launch_mode":"plugin-dir","preflight":{"status":"verified"},"cases":[{"case_id":"...","status":"ran|skipped|failed","mcp_calls":0,"budget":0,"violations":[],"review":{"verdict":"sufficient|issues"}}],"coverage":{"tools_total":74,"declared":{"covered":[],"uncovered":[]},"selected_declared":{"covered":[],"uncovered":[]},"observed":{"covered":[],"uncovered":[]}},"sandbox":{"before":{},"after":{},"binding_invalidated":false},"totals":{"mcp_calls":0,"violations":0,"skipped":0,"failed":0},"errors":[]}
```

`status` is `complete` when every selected case finished or was skipped by an explicit
reason — `needs_*`, `needs_authorization`, `irreversible_write_blocked`,
`write_phase_stopped`, `binding_invalidated`, or `upstream_outage` — and `incomplete` with
`errors[]` when a case failed to launch, a preflight refused the run, a write escaped the
sandbox, the binding was invalidated by an irreversible write, or the sandbox drifted.
Violations never
change the exit code: they are a measurement, not a runner failure. Coverage is reported in
three views — `declared` (the corpus), `selected_declared` (this selection), and `observed`
(the tools actually invoked) — and only `observed` says what the run really exercised.

## Rules

- Never put a credential, a project id, a case id, or an artifact inside the repository;
  the corpus is project-free and the binding lives outside.
- Never run a `group=write` case without `--allow-write`, and never write outside the
  sandbox project and the replay fixtures. The write phase is refused outright with
  `write_outside_sandbox` when `sandbox_project_id` equals the configured default project,
  and the same violation stops the run when a write call names another project.
- Never run an irreversible case without both `--allow-write` and `--allow-irreversible`;
  `--allow-write` alone skips it with `irreversible_write_blocked`. After such a case runs,
  the binding is invalidated on purpose and the remaining write cases are
  `binding_invalidated` until a fresh `--provision`.
- Never change or delete a foreign entity: a write case touches only what it created, and the
  anchor fixture is the one exception that the replay owns and restores.
- Never trust the agent's restore report alone: the before/after sandbox snapshots are the
  independent check, and a difference between them fails the run.
- Never read an outage as a result: a case whose every live call failed with `upstream_error`
  is `upstream_outage`, two such cases in a row stop the run, and the summary is `incomplete`.
- Never leave a one-off fixture behind: a failed teardown is `restore_failed` and stops
  the write phase immediately.
- Never let the runner call Testy directly or fall back to shell, `curl`, the Python
  client, or the repository files: the measurement is the plugin's MCP surface only.
- Never treat a violation or a review as a verdict: the runner measures, the operator
  decides.
- Never re-read a case's journal by hand to overturn a metric; fix the runner instead.

## Related Sources

- `references/replay_standard.md` — launch mode, binding, case format, budget and oracles, review contract, taxonomy, verdicts, artifacts
- `references/functionality_map.md` — instance surface, plugin coverage, and known gaps
- `cases.jsonl` — the corpus
- `scripts/replay_runner.py` — the runner
- `.omp/skills/testy-create-skill/scripts/mcp_smoke.py` — the credential-scope rule reused here
