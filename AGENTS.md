# Plugin Repository Guidelines

## Scope
- This repository is the product home of the `testy` plugin for the `mlg-qa` marketplace: its skills, the `testy-mcp` pip package, and the plugin/marketplace manifests.
- It is self-contained. Nothing required by the plugin may live in another repository: a consumer adds this repository as a marketplace, installs the plugin, and gets everything from the installed copy.
- The repository root **is** the plugin directory. Agents working here edit the shipped product, not a copy of it.

- `.claude-plugin/marketplace.json` — единственный marketplace manifest; `source` is `"./"` because the root is the plugin. The `.claude-plugin` name is an ecosystem convention hardcoded in harnesses; do not rename it and do not add a second copy.
- `.claude-plugin/plugin.json` — plugin manifest (`name` `testy`, `version`). Bump `version` on any user-visible change; installed copies are version-keyed, so the same version never refreshes itself.
- `.mcp.json` — MCP server declaration. It bootstraps via `uvx --from ${OMP_PLUGIN_ROOT}/testy-mcp testy-mcp-server`; keep the `${OMP_PLUGIN_ROOT}` placeholder intact and keep `testy-mcp/` at the repository root. Inside a plugin the harness requires the dotfile name `.mcp.json` (a visible `mcp.json` is not read). The server key is `api`, not `testy`: the harness mounts tools as `mcp__<plugin>_<server-key>_<tool>`, so a `testy` key repeats the plugin name and yields `mcp__testy_testy_testy_*`, while `api` gives the readable `mcp__testy_api_testy_*`. Production runtime for this release is OMP; Claude Code MCP execution is not claimed without a separate compatibility validation.
- `skills/` — Testy-specific, repository-independent skills only. Admission criterion for a new skill: it is meaningless without Testy objects or the Testy MCP server, and it needs no repository-internal file. Procedures tied to a consuming codebase and general engineering guides belong to that project's own agent tooling, never here.
- `testy-mcp/` — the single canonical Testy MCP pip package and the source of truth for all Testy MCP code: both the STDIO server the plugin starts and the `testy_mcp` client imported by consuming repositories. It is installed by consumers either from the plugin cache via `uvx` or as a Python dependency from this directory.
- `README.md` — user-facing install, usage, and release doc (Russian). Update it whenever manifests, the skill set, or the install flow change.
- `AGENTS.md` — this file. It carries the marketplace/harness mechanics and the plugin rules in one place, because repository and plugin root coincide.

## Consumer contract
- A consumer may mount this repository as a git submodule, install the `testy-mcp` package from its `testy-mcp/` directory, and use the bundled skills from the plugin copy.
- Consequences that must hold for every change here:
  - the repository root stays the plugin directory (`skills/`, `.mcp.json`, `.claude-plugin/plugin.json`, no extra nesting);
  - `testy-mcp/` stays at the root, because consumers pin that package path;
  - this repository must not require files from a consuming codebase. Project-specific calibration remains in the project, is named by `TESTY_REVIEW_CALIBRATION`, and reaches skills through the `testy_config` tool.
- While this repository has no remote, consumers may use a local clone. Publishing means adding the remote and pushing tags; no layout change is involved.

## Release
- Versions are independent: plugin distribution version lives in `.claude-plugin/plugin.json` and the marketplace entry; package version lives in `testy-mcp/pyproject.toml`. This release uses plugin `0.2.20` and package `0.2.15`.
- Plugin-only, documentation, or skill changes bump only the plugin version. Any change under `testy-mcp/` bumps both the package and plugin versions.
- The plugin version controls the OMP install/cache identity (`<plugins cache>/mlg-qa___testy___<plugin version>/`); the MCP handshake reports the Python package version. For this release, cache/catalog identity is `0.2.20` and the handshake is `0.2.15`.
- Create an annotated tag `v<plugin version>` for the release and never retag a published tag (`v0.2.16`, `v0.2.17`, `v0.2.18`, `v0.2.19`). Run the machine-readable release check documented in `README.md`, then verify a fresh OMP session and update consumer submodule pointers to the tagged commit.
## Skill identity
- A skill ships as `skills/<name>/SKILL.md`, and the frontmatter `name` equals the directory name and follows the Agent Skills spec: lowercase letters, digits, and hyphens, at most 64 characters, no leading, trailing, or doubled hyphen; `description` stays within 1024 characters.
- Keep the plugin prefix in the skill name (`testy-manual-review`, `testy-case-search`). Namespacing is the harness's job where it exists (Claude Code renders `plugin:skill`, Gemini CLI `extension:skill`, Codex propagates the plugin namespace), so the prefix is redundant there, but OMP applies no namespace: the name is the only marker visible in the system prompt, `/skill:<name>`, and `skill://<name>`, and it keeps plugin skills from silently shadowing same-named repository skills.
- State provenance and environment requirements in the frontmatter, never only in the body: `description` is rendered next to the name by every harness, and `compatibility` is the spec field for requirements such as a plugin-provided MCP server.
- Long standards and checklists stay out of `SKILL.md`: keep the procedure there and put the normative text into the skill's `references/`.
