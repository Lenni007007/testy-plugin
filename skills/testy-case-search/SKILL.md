---
name: testy-case-search
description: Shipped by the testy plugin and needs its MCP server. Search Testy cases for one mode: `manual`, `auto`, or a project label named in the request. Manual and auto are semantic lifecycle roles resolved from the project's full label dictionary; project-label mode uses the exact requested project name. Reports case IDs, suites, titles, creators, and a cross-check with the automation codebase when it is present. Read-only.
compatibility: Requires the testy plugin: its MCP server provides the case, label, suite, history, and coverage tools this skill calls.
---

# Testy Case Search

Return Testy cases for one of three modes. This skill only reads Testy: never add, remove, or rewrite labels, cases, or plans.

## Input

Accept exactly one mode; every other parameter is optional and mode-scoped:

| Mode | Criterion | Author filter |
| --- | --- | --- |
| `manual` | has the project's uniquely resolved `manual_unreviewed` label, neither the uniquely resolved `reviewed` nor `automation` one | must not be the current user |
| `auto` | has the project's uniquely resolved `reviewed` label, not the `automation` one | not filtered |
| project label (`--label <name>`, or `--mode label --label <name>`) | has the label `<name>` exactly as the project spells it | not filtered |

The status words above name canonical roles, not fixed label names: the project defines which label plays each role, and `--label` takes a name from that same project dictionary. Archived cases (`is_archive`) are excluded in every mode.

| Parameter | Modes | Effect |
| --- | --- | --- |
| mode word (`manual`, `auto`, `label`, or `--mode <mode>`) | all | selects the criterion from the table above; the only parameter that changes the whole procedure |
| `--project <id>` or the project named in the request | all | the project the run is scoped to, passed explicitly as `project_id` to every tool call; without it every tool answers for the project `testy_config` reports, which need not be the one the user named |
| `--label <name>` | project label | the label name as the project dictionary spells it; no prefix is implied and none is added |
| `--suite-id <id>` or `--suite <name substring>` | all | restrict to one suite; the two forms are mutually exclusive |
| `--author <login>` | `manual` | the current user's Testy login used by the author filter |
| `--include-mine` | `manual` | disable that filter for `manual` |
| `--limit <n>` | all | cap the printed list; counting still covers the whole result |
| `--codebase <path>` | all | automation-codebase root for the binding cross-check; default is the working directory |
| `--decorator <name>` | all | decorator that binds a case to its autotest in that codebase; default `apply_decorator` |

Refuse an ambiguous request instead of guessing: no mode or more than one mode word, an unknown mode, the project-label mode without a label name or with a `manual`-only parameter, both suite forms at once, an author or `--include-mine` outside `manual`, or a `manual` run with neither the current user's login nor `--include-mine`. Name the exact missing input and ask for it: never drop a parameter, substitute a mode, or guess a suite or a label to make the run succeed.

### Resolving the mode

Resolve the mode from the request before running anything, in this order:

1. a label request — `--label <name>` or `--mode label` — selects the project-label mode; the name is taken from the project dictionary and is never prefixed or normalized;
2. an explicit mode word — `manual`, `auto`, `--mode manual`, `--mode auto`;
3. the intent, when no mode word is present:
   - "which cases to automate next", "automation candidates", or an unreviewed/manual intent → `manual`;
   - "which cases are waiting for an autotest", "reviewed cases", or a reviewed intent → `auto`;
   - "cases with the label <name>", "cases labelled <name>" → the project-label mode with that name;
4. otherwise ask which of the three modes to run and name all three criteria. Never run more than one mode in one response and never pick a mode silently.

Arguments reach the skill as free text: `/skill:testy-case-search manual --suite-id 41` and the same words in ordinary prose are equivalent inputs, because the harness appends them to the skill body verbatim. Read the mode, the label, the suite restriction, the author, and the limit out of that text yourself; no parameter is positional.

### Поиск по подстроке имени

Если запрос просит найти кейсы по части имени, используй `testy_case_list` с `search` и `search_case_insensitive: true`. Этот режим сопоставляет имя Unicode-регистронезависимо и нормализует `ё`/`е`; перебирать варианты регистра не нужно. `meta.filters` в ответе повторяет применённый поиск и область архива, поэтому контрольные подстроки не нужны. `is_archive: true` включает активные и архивные кейсы, а `archived_only: true` оставляет только архивные. Для вопроса о наличии кейсов в проекте сделай не больше двух поисковых запросов: один по активным кейсам и один с `archived_only: true`; затем, если нужен контекст размера области, выполни один `testy_case_stats(group_by="is_archive")`. Не перебирай регистр, синонимы, контрольные подстроки или варианты написания сверх пользовательского запроса.

## Required Context

Read before running:

- `references/case_search_standard.md` — the verified Testy behavior facts, the report standard, and the verification gates;
- the project instructions available in the working directory (`AGENTS.md` and the docs they route to) when the report or the automation order must match project-specific rules.

## Testy access

Read the connection context with `testy_config` before the first call. If `configured` is `false`, name the returned `settings_template` and tell the user to fill `TESTY_URL` and `TESTY_PROJECT_ID` there, then stop. Agent-side Testy access is this plugin only: never call Testy HTTP endpoints, never read `.env`, the home settings file, or environment variables, and never use a Testy client, script, or cache owned by the consuming repository. There is no fallback transport: when a tool is unavailable or fails, report that exact failure immediately and stop instead of completing the run another way.

- `testy_label_list` — the project label dictionary; resolve every label name in the request against it before calling `testy_case_list`, because the names are defined by the project and carry no prefix contract;
- `testy_suite_list` — resolve a suite name to its id inside that project;
- `testy_case_list` — one page of cases filtered by `labels` and `search`; page through it by incrementing `page` until `next_page` is empty;
- `testy_case_history` — the creator of a case, from the entry with `action == "Created"`;
- `testy_automation_coverage` — the aggregate share of cases carrying `auto_name`; it answers a different question than the binding cross-check and the two can disagree;
- `testy_case_stats` — the project-wide count by `label`, `suite`, or `is_archive` in one call; it is how an empty result is backed by the project's label distribution instead of a sweep of the whole project.

A name the project dictionary does not contain is not a filter to drop: `testy_case_list` rejects it with the exact `not_found` code and a `Labels not found: <name>` message. Report that code and message and stop; an unknown label never turns into an empty result.

## Workflow

1. Resolve the mode per the rules above and the project the run is scoped to; when the request names a project, pass its id as `project_id` to every tool call instead of letting the configured default decide.
2. Read the complete project label dictionary through `testy_label_list`. For `manual`, match `manual_unreviewed`; for `auto`, match `reviewed` and `automation`; each role must have exactly one candidate among `new`/`status:new`, `rev`/`status:rev`, and `auto`/`status:auto` after strip/casefold. Unknown or ambiguous role mapping is an error, not an empty result. In project-label mode, resolve the requested exact name there without adding a prefix.
3. Read the candidates through `testy_case_list`: pass the actual uniquely resolved project label name for the selected role or the requested project label, the suite filter when one is given, `page_size` up to 200, and the next page until `next_page` is empty. Keep the count of cases read with the probe label and report `labels_resolved`.
4. Filter locally, because a label filter is a union: drop archived cases and every case whose `labels` fail the mode criterion.
5. In `manual` without `--include-mine`, resolve each surviving candidate's creator through `testy_case_history` and drop the cases created by the current user, keeping their IDs for the report.
6. Cross-check the codebase with the bundled script: a candidate whose ID is already bound there is not a candidate. Report those separately as label lag, because the plugin's `testy-autotest-metadata` skill owns Testy metadata synchronization; this skill never relabels a case. When the codebase has no `tests/` tree, report the cross-check as skipped.
7. Render the report exactly as the standard in `references/case_search_standard.md` requires; the standard also defines the gates a result must pass before it is reported. Back an empty result with `testy_case_stats` (`group_by="label"`) in one call, never with a sweep of the whole project.
8. When the user chooses a case, hand its ID to the plugin's `testy-autotest-metadata` skill for the metadata binding; this skill never starts authoring and never writes to Testy.

## Output

Report in Russian, shaped by `references/case_search_standard.md`: the mode criterion actually applied, every lifecycle role and actual project label name/id resolved for that mode, the project and suite scope queried, the number of cases read with the probe label, the matches as `TC-<id> | <suite id and name> | <case title>`, the cross-check outcome, and, for an empty result, the distribution of the project's labels over the cases read, so an empty answer is never confused with "nothing left".

## Rules

- Never write to Testy: no label, case, or plan is added, removed, or rewritten, and the metadata binding belongs to `testy-autotest-metadata`.
- Never invent a label name, silently drop an unknown name, or guess a prefix: resolve against the full project dictionary with the controlled candidate spellings, and report the exact `not_found` or `ambiguous` failure when a role or requested name does not resolve uniquely.
- Never call a case unautomated from the label alone when the codebase cross-check found its binding ID; report both facts.
- Never report an empty result without the count of cases read and the label distribution behind it, and never page the whole project to obtain that distribution: `testy_case_stats` answers it in one call.
- Never let a run answer for the configured project when the request names another one: pass `project_id` explicitly, and report the project the answer is about.
- Never retry a failed call automatically, and never finish the run through another transport, client, or cache.

## Related Sources

- `references/case_search_standard.md`
- the bundled `scripts/case_bindings.py`
- the plugin's own `README.md` (plugin installation, settings chain, and Testy credentials)
- `testy-autotest-metadata` — the plugin skill that performs the verified metadata binding for a chosen case
- `testy-manual-review` — the plugin skill that reviews the quality of manual cases found by this search
