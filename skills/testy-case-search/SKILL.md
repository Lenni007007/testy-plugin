---
name: testy-case-search
description: Shipped by the testy plugin and needs its MCP server. Search Testy cases for one mode: `manual` or `auto`. Use when a user asks which Testy cases to automate next, which reviewed cases should get an autotest, or wants a Testy case list by status. Reports case IDs, suites, titles, creators, and a cross-check with the automation codebase when it is present. Read-only.
compatibility: Requires the testy plugin: its MCP server provides the case, history, and coverage tools this skill calls.
---

# Testy Case Search

Return Testy cases for one of two modes. This skill only reads Testy: never add, remove, or rewrite labels, cases, or plans.

## Modes

| Mode | Labels | Author |
| --- | --- | --- |
| `manual` | has `status:new`, no `status:rev`, no `status:auto` | must not be the current user |
| `auto` | has `status:rev`, no `status:auto` | not filtered |

Archived cases (`is_archive`) are excluded in both modes.

## Request parameters

Accept exactly one mode; every other parameter is optional and mode-scoped:

| Parameter | `manual` | `auto` | Effect |
| --- | --- | --- | --- |
| mode word (`manual`, `auto`, or `--mode <mode>`) | required | required | selects the criterion from the table above; the only parameter that changes the whole procedure |
| `--suite-id <id>` or `--suite <name substring>` | yes | yes | restrict to one suite; the two forms are mutually exclusive |
| `--author <login>` | yes | no | the current user's Testy login used by the author filter |
| `--include-mine` | yes | no | disable that filter for `manual` |
| `--limit <n>` | yes | yes | cap the printed list; counting still covers the whole result |
| `--codebase <path>` | yes | yes | automation-codebase root for the binding cross-check; default is the working directory |
| `--decorator <name>` | yes | yes | decorator that binds a case to its autotest in that codebase; default `apply_decorator` |

Refuse an ambiguous request instead of guessing: no mode or both mode words, an unknown mode, both suite forms at once, an author or `--include-mine` in `auto`, or a `manual` run with neither the current user's login nor `--include-mine`. Name the exact missing input and ask for it: never drop a parameter, substitute a mode, or guess a suite to make the run succeed.

### Resolving the mode

Resolve the mode from the request before running anything, in this order:

1. an explicit mode word — `manual`, `auto`, `--mode manual`, `--mode auto`;
2. the intent, when no mode word is present:
   - "which cases to automate next", "automation candidates", `status:new` → `manual`;
   - "which cases are waiting for an autotest", "reviewed cases", `status:rev` → `auto`;
3. otherwise ask which of the two modes to run and name both criteria. Never run both modes in one response and never pick a mode silently.

Arguments reach the skill as free text: `/skill:testy-case-search manual --suite-id 41` and the same words in ordinary prose are equivalent inputs, because the harness appends them to the skill body verbatim. Read the mode, the suite restriction, the author, and the limit out of that text yourself; no parameter is positional.

## Required Context

Read before running:

- `references/case_search_standard.md` — the verified Testy behavior facts, the report standard, and the verification gates;
- the project instructions available in the working directory (`AGENTS.md` and the docs they route to) when the report or the automation order must match project-specific rules.

## Testy access

Read Testy only through the plugin's MCP tools. Agent-side Testy access is this plugin only: never call Testy HTTP endpoints, never read `.env`, the home settings file, or environment variables, and never use a Testy client, script, or cache owned by the consuming repository. There is no fallback transport: when a tool is unavailable or fails, report that exact failure immediately and stop instead of completing the run another way.

- `testy_config` — the configured project id, needed when a suite is named rather than identified by id;
- `testy_suite_list` — resolve a suite name to its id inside that project;
- `testy_case_list` — one page of cases filtered by `labels` and `search`; page through it by incrementing `page` until `next_page` is empty;
- `testy_case_history` — the creator of a case, from the entry with `action == "Created"`;
- `testy_automation_coverage` — the aggregate share of cases carrying `auto_name`; it answers a different question than the binding cross-check and the two can disagree.

## Codebase bindings

The binding cross-check runs through the bundled `scripts/case_bindings.py` (resolve it against this skill's directory). It uses only the standard library, so any Python 3 interpreter runs it:

```
python3 "<skill root>/scripts/case_bindings.py" --codebase <project root> [--decorator <name>]
```

It prints JSON: the Testy case IDs bound in that codebase's `tests/` tree, and `"tests_dir": false` when the tree is absent. Run it from the automation project root so the default `--codebase` sees that project's tests.

## Workflow

1. Resolve the mode per the rules above.
2. Read the candidates through `testy_case_list`: the probe label (`status:new` for `manual`, `status:rev` for `auto`), the suite filter when one is given, `page_size` up to 200, and the next page until `next_page` is empty. Keep the count of cases read with the probe label.
3. Filter locally, because a label filter is a union: drop archived cases and every case whose `labels` fail the mode criterion.
4. In `manual` without `--include-mine`, resolve each surviving candidate's creator through `testy_case_history` and drop the cases created by the current user, keeping their IDs for the report.
5. Cross-check the codebase with the bundled script: a candidate whose ID is already bound there is not a candidate. Report those separately as label lag, because the plugin's `testy-autotest-metadata` skill owns Testy metadata synchronization; this skill never relabels a case. When the codebase has no `tests/` tree, report the cross-check as skipped.
6. Render the report exactly as the standard in `references/case_search_standard.md` requires; the standard also defines the gates a result must pass before it is reported.
7. When the user chooses a case, hand its ID to the plugin's `testy-autotest-metadata` skill for the metadata binding; this skill never starts authoring and never writes to Testy.

## Related Sources

- `references/case_search_standard.md`
- the bundled `scripts/case_bindings.py`
- the plugin's own `README.md` (plugin installation, settings chain, and Testy credentials)
- `testy-autotest-metadata` — the plugin skill that performs the verified metadata binding for a chosen case
- `testy-manual-review` — the plugin skill that reviews the quality of manual cases found by this search
