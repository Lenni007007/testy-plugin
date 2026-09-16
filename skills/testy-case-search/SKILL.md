---
name: testy-case-search
description: Shipped by the testy plugin and needs its MCP server. Search Testy cases for one mode: `manual` or `auto`, passed as the first argument or with `--mode`. Use when a user asks which Testy cases to automate next, which reviewed cases should get an autotest, or wants a Testy case list by status. Reports case IDs, suites, titles, creators, and a cross-check with the automation codebase when it is present. Read-only.
compatibility: Requires the testy plugin: its testy-mcp package provides the testy_mcp client the bundled script imports, and its MCP server provides the case tools.
---

# Testy Case Search

Return Testy cases for one of two modes. This skill only reads Testy: never add, remove, or rewrite labels, cases, or plans.

## Modes

| Mode | Labels | Author |
| --- | --- | --- |
| `manual` | has `status:new`, no `status:rev`, no `status:auto` | must not be the current user |
| `auto` | has `status:rev`, no `status:auto` | not filtered |

Archived cases (`is_archive`) are excluded in both modes.

## Invocation

Pass exactly one mode, as the first argument or with `--mode`:

```
testy-case-search <mode>
testy-case-search --mode <mode>
```

Every other parameter is optional and mode-scoped:

| Parameter | `manual` | `auto` | Effect |
| --- | --- | --- | --- |
| `<mode>` / `--mode <mode>` | required | required | selects the criterion from the table above; the only parameter that changes the whole procedure |
| `--suite-id <id>` | yes | yes | restrict to one suite; mutually exclusive with `--suite` |
| `--suite <name substring>` | yes | yes | resolve the suite by name in the configured project |
| `--author <username>` | yes | no | override the current user used by the `manual` author filter; mutually exclusive with `--include-mine` |
| `--include-mine` | yes | no | disable that filter for `manual` |
| `--format {markdown,json}` | yes | yes | `json` for machine use, `markdown` (default) for the user |
| `--limit <n>` | yes | yes | cap the printed list; counting still covers the whole result |
| `--codebase <path>` | yes | yes | automation-codebase root for the cross-check; default is the current directory |
| `--decorator <name>` | yes | yes | name of the decorator that binds a case to its autotest in that codebase; default `apply_decorator` |

Usage errors are refused with exit code `2`: no mode or both mode forms, an unknown mode, both suite selectors, an author or `--include-mine` in `auto`, or a missing `TESTY_USERNAME` in `manual` without `--author`/`--include-mine`. Report that error as-is: never drop a parameter, substitute a mode, or guess a suite to make the run succeed.

### Resolving the mode

Resolve the mode from the request before running anything, in this order:

1. an explicit mode word — `manual`, `auto`, `--mode manual`, `--mode auto`;
2. the intent, when no mode word is present:
   - "which cases to automate next", "automation candidates", `status:new` → `manual`;
   - "which cases are waiting for an autotest", "reviewed cases", `status:rev` → `auto`;
3. otherwise ask which of the two modes to run and name both criteria. Never run both modes in one response and never pick a mode silently.

Arguments reach the skill as free text: `/skill:testy-case-search manual --suite-id 41` and the same words in ordinary prose are equivalent inputs, because the harness appends them to the skill body verbatim, with no positional or flag substitution. Only the bundled script validates them.

## Required Context

Read before running:

- `references/case_search_standard.md` — the verified Testy behavior facts, the report standard, and the verification gates;
- the project instructions available in the working directory (`AGENTS.md` and the docs they route to) when the report or the automation order must match project-specific rules.

## Running the script

The search runs through the bundled `scripts/search_cases.py` (resolve it against this skill's directory). Run it from the automation project root, so the cross-check sees that project's `tests/` tree, with any Python that can import the plugin's own `testy_mcp` package: the interpreter of a project virtualenv where the package is installed, or ephemerally `uv run --with-editable "<plugin root>/testy-mcp" python "<skill root>/scripts/search_cases.py" <mode>` (the `testy-mcp` package directory sits next to `skills/` in the plugin root). Settings are taken from the plugin's documented settings chain; `--codebase <path>` points the cross-check at another checkout. When no `tests/` tree exists under the codebase root, the script reports the cross-check as skipped and keeps every candidate.

## Workflow

1. Resolve the mode per the rules above.
2. Run the bundled script from the project root with the resolved mode and only the parameters the matrix allows for it:
   - `scripts/search_cases.py <mode>`
   - `scripts/search_cases.py --mode <mode>`
   - `--suite-id`, `--suite`, `--limit`, `--format json`, and `--codebase` apply to both modes; `--author` and `--include-mine` are `manual`-only.
3. The script selects cases by the mode table, excludes archived cases, and cross-checks the automation codebase when present:
   - collect Testy IDs from the project's binding decorator (`@apply_decorator(..., <id>)` by default) under `tests/`;
   - a match already present in the codebase is not a candidate: report it separately as label lag, because the project's own authoring skills own Testy metadata synchronization; this skill never relabels a case.
4. Render the report exactly as the standard in `references/case_search_standard.md` requires; the standard also defines the gates a result must pass before it is reported.
5. When the user chooses a case, hand its ID to the project's Testy authoring skill; this skill never starts authoring and never writes to Testy.

## Related Sources

- `references/case_search_standard.md`
- the bundled `scripts/search_cases.py`
- the plugin's own `README.md` (plugin installation, settings chain, and Testy credentials)
- `testy-manual-review` — the plugin skill that reviews the quality of manual cases found by this search
