# Plugin Repository Guidelines

## Scope
- This repository is the product home of the `testy` plugin for the `mlg-qa` marketplace: its skills, the `testy-mcp` pip package, and the plugin/marketplace manifests.
- It is self-contained. Nothing required by the plugin may live in another repository: a consumer adds this repository as a marketplace, installs the plugin, and gets everything from the installed copy.
- The repository root **is** the plugin directory. Agents working here edit the shipped product, not a copy of it.

- `.claude-plugin/marketplace.json` — единственный marketplace manifest; `source` is `"./"` because the root is the plugin. The `.claude-plugin` name is an ecosystem convention hardcoded in harnesses; do not rename it and do not add a second copy.
- `.claude-plugin/plugin.json` — plugin manifest (`name` `testy`, `version`). Bump `version` on any user-visible change; installed copies are version-keyed, so the same version never refreshes itself.
- `.mcp.json` — MCP server declaration. It bootstraps via `uvx --from ${OMP_PLUGIN_ROOT}/testy-mcp testy-mcp-server`; keep the `${OMP_PLUGIN_ROOT}` placeholder intact and keep `testy-mcp/` at the repository root. Inside a plugin the harness requires the dotfile name `.mcp.json` (a visible `mcp.json` is not read). The server key is `api`, not `testy`: the harness mounts tools as `mcp__<plugin>_<server-key>_<tool>`, so a `testy` key repeats the plugin name and yields `mcp__testy_testy_testy_*`, while `api` gives the readable `mcp__testy_api_testy_*`. Production runtime for this release is OMP; Claude Code MCP execution is not claimed without a separate compatibility validation.
- `skills/` — Testy-specific, repository-independent skills only. Admission criterion for a new skill: it is meaningless without Testy objects or the Testy MCP server, and it needs no repository-internal file. Procedures tied to a consuming codebase and general engineering guides belong to that project's own agent tooling, never here. A project calibration is the single allowed exception to the repository-independence rule: it ships inside the skill that reads it (`skills/<name>/references/`), because a skill must never depend on a file it cannot ship, and the reading skill must declare the calibration's project and treat the calibrated rules as not applicable elsewhere.
- `testy-mcp/` — the single canonical Testy MCP pip package and the source of truth for all Testy MCP code: both the STDIO server the plugin starts and the `testy_mcp` client imported by consuming repositories. It is installed by consumers either from the plugin cache via `uvx` or as a Python dependency from this directory.
- `README.md` — user-facing install, usage, and release doc (Russian). Update it whenever manifests, the skill set, or the install flow change.
- `CHANGELOG.md` — user-facing version history (Russian). Every release adds an entry here in the same commit as the version bump.
- `AGENTS.md` — this file. It carries the marketplace/harness mechanics and the plugin rules in one place, because repository and plugin root coincide.

## Consumer contract
- A consumer adds this repository as a marketplace and installs the `testy` plugin; the installed copy is then the single source it runs — skills from `skills/`, the MCP server from `testy-mcp/`. A consumer that needs the Python client directly installs the `testy-mcp` package from that same `testy-mcp/` directory.
- Consequences that must hold for every change here:
  - the repository root stays the plugin directory (`skills/`, `.mcp.json`, `.claude-plugin/plugin.json`, no extra nesting);
  - `testy-mcp/` stays at the root, because consumers pin that package path;
  - this repository must not require files from a consuming codebase: a project calibration ships inside the skill that needs it (`skills/testy-manual-review/references/`), and skills reach Testy only through the MCP tools.
- Publishing means adding the remote and pushing `main` with tags; installs then use the marketplace URL instead of a local path, and no layout change is involved.

## Release
- Versions are independent: plugin distribution version lives in `.claude-plugin/plugin.json` and in the marketplace entry; package version lives in `testy-mcp/pyproject.toml`. Current release: plugin `0.2.25`, package `0.2.19`.
- Any user-facing change bumps the plugin version: skills, documentation, manifests, layout. Any change under `testy-mcp/` bumps the package version **and** the plugin version.
- A release is one commit: it raises the versions, adds the `CHANGELOG.md` entry, and passes the machine-readable release check documented in `README.md`.
- Tag the release commit with an annotated `v<plugin version>`. A published tag is never moved, re-created, or reused — a further change gets a new version and a new tag (`v0.2.16` … `v0.2.25` are published).
- The plugin version controls the OMP install/cache identity (`<plugins cache>/mlg-qa___testy___<plugin version>/`); the MCP handshake reports the Python package version, so install/catalog identity and handshake legitimately differ (`0.2.25` and `0.2.19` for the current release).
- After publishing, verify the release by installing it from the marketplace URL in a fresh OMP session.

## Skill identity
- A skill ships as `skills/<name>/SKILL.md`, and the frontmatter `name` equals the directory name and follows the Agent Skills spec: lowercase letters, digits, and hyphens, at most 64 characters, no leading, trailing, or doubled hyphen; `description` stays within 1024 characters.
- Keep the plugin prefix in the skill name (`testy-manual-review`, `testy-case-search`, `testy-autotest-metadata`). Namespacing is the harness's job where it exists (Claude Code renders `plugin:skill`, Gemini CLI `extension:skill`, Codex propagates the plugin namespace), so the prefix is redundant there, but OMP applies no namespace: the name is the only marker visible in the system prompt, `/skill:<name>`, and `skill://<name>`, and it keeps plugin skills from silently shadowing same-named repository skills.
- State provenance and environment requirements in the frontmatter, never only in the body: `description` is rendered next to the name by every harness, and `compatibility` is the spec field for requirements such as a plugin-provided MCP server.
- Long standards and checklists stay out of `SKILL.md`: keep the procedure there and put the normative text into the skill's `references/`.

## Repository-local skill authoring
- Every new shipped skill is created through `/skill:testy-create-skill <request>` — the repository-local authoring workflow in `.omp/skills/testy-create-skill/`. It is developer tooling, not a consumer skill: it never appears in the README skill table, and an installed plugin never discovers it, because the plugin provider loads only the root `skills/` tree.
- The workflow reuses the current MCP catalog of the checkout first. When the request needs an operation the catalog does not cover, it extends only the existing server `api` with a full cutover — `TestyService`, `tool_definitions()`, `call_tool` dispatch, `TestyMcpClient`, `tests/test_server.py`, `capabilities()`, and the package and plugin versions. A second MCP server, a second server key, and a direct HTTP fallback are never created.
- Both scopes — `skill-only` and `mcp-extension` — must pass the draft and release gates of `.omp/skills/testy-create-skill/scripts/skill_gate.py`, the authoring-gate unit tests, the package suite, and the README release-metadata check before the release commit and the annotated tag. The normative rules live in `.omp/skills/testy-create-skill/references/skill_authoring_standard.md`.
