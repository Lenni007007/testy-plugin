# Plugin `testy` Guidelines

## Scope
- Governs everything under `plugins/testy/`: skills, the `testy-mcp` pip package, and the plugin manifests.
- Shared marketplace/harness rules live in the parent `plugins/AGENTS.md`; this file only adds testy-specific rules.

## Layout
- `plugin.json` — plugin manifest (name `testy`, version). Bump `version` on any user-visible change.
- `.mcp.json` — MCP server declaration. It bootstraps via `uvx --from ${OMP_PLUGIN_ROOT}/testy-mcp testy-mcp-server`; keep the `${OMP_PLUGIN_ROOT}` placeholder intact. Inside a plugin, the harness requires the dotfile name `.mcp.json` (a visible `mcp.json` is not read). The server key is `api`, not `testy`: the harness mounts tools as `mcp__<plugin>_<server-key>_<tool>`, so a `testy` key repeats the plugin name and yields `mcp__testy_testy_testy_*`, while `api` gives the readable `mcp__testy_api_testy_*`.
- `skills/` — autonomous skills only (`testy-manual-review`, `testy-create-bug`, `playwright-best-practices`, `pytest-patterns`, `verification-gates`). Repo-dependent skills (create-test, test-edit, create-mock, create-soft-assert, run-test-headed, mock-info, search-testy-cases) stay in `.codex/skills` and must not be copied here.
- Long standards and checklists stay out of `SKILL.md`: keep the procedure there and put the normative text into the skill's `references/` (see `testy-manual-review/references/`). Project-specific calibration belongs to a separate reference file, not to the portable standard.
- `testy-mcp/` — the single canonical Testy MCP pip package and the source of truth for all Testy MCP code; the repository installs it as an editable dependency (`-e ./plugins/testy/testy-mcp` in `requirements.txt`).
- `README.md` — user-facing install/usage doc (Russian). Update it whenever manifests, skill set, or install flow change.

## Rules
- Skill directories named `testy-*` must have a matching `name:` in their `SKILL.md` frontmatter; generic-knowledge skills stay unprefixed.
- Skills shipped here must stay autonomous: no references to repository-internal paths (`.codex/`, `tests/`, `page_objects/`, `framework_mocks/`) as required inputs. Point readers at the plugin `README.md` or inline the needed context instead.
- After changing the `testy-mcp` server code, bump the package version in `testy-mcp/pyproject.toml` and the plugin version in `plugin.json`.
