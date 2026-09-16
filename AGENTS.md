# Plugin Repository Guidelines

## Scope
- This repository is the product home of the `testy` plugin for the `mlg-qa` marketplace: its skills, the `testy-mcp` pip package, and the plugin/marketplace manifests.
- It is self-contained. Nothing required by the plugin may live in another repository: a consumer adds this repository as a marketplace, installs the plugin, and gets everything from the installed copy.
- The repository root **is** the plugin directory. Agents working here edit the shipped product, not a copy of it.

## Layout
- `.claude-plugin/marketplace.json` — the only marketplace manifest; `source` is `"./"` because the root is the plugin. The `.claude-plugin` name is an ecosystem convention hardcoded in harnesses (OMP accepts only `.omp-plugin/marketplace.json` and `.claude-plugin/marketplace.json`); do not rename it and do not add a second copy.
- `plugin.json` — plugin manifest (`name` `testy`, `version`). Bump `version` on any user-visible change; installed copies are version-keyed, so the same version never refreshes itself.
- `.mcp.json` — MCP server declaration. It bootstraps via `uvx --from ${OMP_PLUGIN_ROOT}/testy-mcp testy-mcp-server`; keep the `${OMP_PLUGIN_ROOT}` placeholder intact and keep `testy-mcp/` at the repository root. Inside a plugin the harness requires the dotfile name `.mcp.json` (a visible `mcp.json` is not read). The server key is `api`, not `testy`: the harness mounts tools as `mcp__<plugin>_<server-key>_<tool>`, so a `testy` key repeats the plugin name and yields `mcp__testy_testy_testy_*`, while `api` gives the readable `mcp__testy_api_testy_*`.
- `skills/` — Testy-specific, repository-independent skills only. Admission criterion for a new skill: it is meaningless without Testy objects or the Testy MCP server, and it needs no repository-internal file. Repository-dependent procedures (`create-test`, `test-edit`, `create-mock`, `create-soft-assert`, `run-test-headed`, `mock-info`) and general engineering guides (`playwright-best-practices`, `pytest-patterns`, `verification-gates`) belong to the consuming repository's `.codex/skills`, never here.
- `testy-mcp/` — the single canonical Testy MCP pip package and the source of truth for all Testy MCP code: both the STDIO server the plugin starts and the `testy_mcp` client imported by consuming repositories. It is installed by consumers either from the plugin cache via `uvx` or as a Python dependency from this directory.
- `README.md` — user-facing install, usage, and release doc (Russian). Update it whenever manifests, the skill set, or the install flow change.
- `AGENTS.md` — this file. It carries the marketplace/harness mechanics and the plugin rules in one place, because repository and plugin root coincide.

## Consumer contract
- Repository `sm-blogratings-uiautotests` mounts this repository as a git submodule at `plugins/testy`, installs the package with `-e ./plugins/testy/testy-mcp` from its `requirements.txt`, copies `plugins/testy/testy-mcp/` in its `Dockerfile`, and checks out submodules in its Azure pipeline.
- Consequences that must hold for every change here:
  - the repository root stays the plugin directory (`skills/`, `.mcp.json`, `plugin.json` at the root, no extra nesting);
  - `testy-mcp/` stays at the root, because the submodule path plus that prefix is what consumers pin;
  - nothing in this repository may reference paths inside the consuming repository (`.codex/`, `tests/`, `page_objects/`, `framework_mocks/`). A project calibration never ships here: it stays with the project that owns it, is named by the `TESTY_REVIEW_CALIBRATION` setting, and reaches skills through the `testy_config` tool.
- While this repository has no remote, consumers pin the local clone path. Publishing means adding the remote and pushing tags; no layout change is involved.

## Release
- Bump both `plugin.json` and `testy-mcp/pyproject.toml` on every user-visible change, then tag the commit `v<plugin version>`.
- The plugin version controls the installed path (`<plugins cache>/mlg-qa___testy___<version>/`), and `uvx` caches its environment per path. Without a bump, a consumer that re-installs the same version can keep starting the old server build; the handshake then reports the previous version.
- Verify a release by installing it into a clean harness session: the plugin cache directory carries the new version, `testy_capabilities` answers, and `tools/list` plus the handshake version match the release.

## Skill identity
- A skill ships as `skills/<name>/SKILL.md`, and the frontmatter `name` equals the directory name and follows the Agent Skills spec: lowercase letters, digits, and hyphens, at most 64 characters, no leading, trailing, or doubled hyphen; `description` stays within 1024 characters.
- Keep the plugin prefix in the skill name (`testy-manual-review`, `testy-case-search`). Namespacing is the harness's job where it exists (Claude Code renders `plugin:skill`, Gemini CLI `extension:skill`, Codex propagates the plugin namespace), so the prefix is redundant there, but OMP applies no namespace: the name is the only marker visible in the system prompt, `/skill:<name>`, and `skill://<name>`, and it keeps plugin skills from silently shadowing same-named repository skills.
- State provenance and environment requirements in the frontmatter, never only in the body: `description` is rendered next to the name by every harness, and `compatibility` is the spec field for requirements such as a plugin-provided MCP server.
- Long standards and checklists stay out of `SKILL.md`: keep the procedure there and put the normative text into the skill's `references/`.
