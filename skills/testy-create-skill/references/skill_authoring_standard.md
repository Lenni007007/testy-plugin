# Shipped Skill Authoring Standard

Normative rules for a capability created through `/skill:testy-create-skill`. The authoring `SKILL.md` holds the procedure; this file holds the rules that procedure enforces. This file ships inside the plugin as the reference of a contributor skill, but a consumer skill never depends on it: it carries every rule it needs in its own `SKILL.md` or `references/`.

## 1. Admission and ownership

A new skill enters the root `skills/` tree only when every statement below holds:

- it is meaningless without Testy objects or the Testy MCP server;
- it needs no file from this repository or a consuming repository; available instructions from the current project may inform a review but are optional context, never plugin assets or requirements;
- it owns a contract or a write sequence that no existing skill already owns;
- every operation it needs either exists in the current MCP catalog or can be added to the existing `testy-mcp` server.

A contributor skill is admitted by a different test: it exists to build, verify, or measure this plugin's own source, it must stay self-contained inside the plugin — it may require `testy-mcp/`, the shared `skills/` tree, and its own `references/`, but nothing outside the repository — and it declares its class in the frontmatter. Everything else in this section describes a consumer capability.

Ownership is exclusive. Before creating a skill, name the existing owners of the neighbouring surfaces and delegate to them instead of restating them:

| Surface | Owner |
| --- | --- |
| Testy case fields, status-label lifecycle, canonical links, offline-snapshot envelope | `testy-case-contract` |
| `auto_name` and status-label writes | `testy-autotest-metadata` |
| Case search by mode and automation-candidate reporting | `testy-case-search` |
| Manual-case review and its fix list | `testy-manual-review` |

When the new capability is the next stage of an existing workflow, that workflow's `Workflow` and `Related Sources` sections are updated in the same change. When the new capability needs a contract an existing skill owns, the new skill points to that owner.

A request that fails admission is answered with `blocked` and zero file changes:

| Code | Condition |
| --- | --- |
| `ambiguous_request` | the request cannot be pinned to one capability, one name, or one of the two "status" resources |
| `duplicate_owner` | `skills/<name>/` already exists, or an existing skill owns the contract or the write |
| `invalid_scope` | the request needs a second MCP server, another server key, or a direct HTTP path |
| `upstream_unsupported` | the Testy API cannot express the operation, so the capability cannot be built without a mock or a fallback |
| `gate_failed` | an authoring, release, or smoke gate stayed red |

The word "status" is always resolved into exactly one resource before any file is written:

- **case lifecycle labels** — project-scoped labels resolved by semantic role. The controlled candidate spellings are `manual_unreviewed` = `new` or `status:new`, `reviewed` = `rev` or `status:rev`, and `automation` = `auto` or `status:auto`; normalize only `str(name).strip().casefold()`, require exactly one match, and fail closed with `not_found` or `ambiguous` otherwise;
- **plan-test result status** — the project's result statuses, for example `Passed`, `Failed`, `Retest`.

A request that leaves both meanings possible is `ambiguous_request`. Authoring guidance must use the full project label dictionary and actual resolved names; it must not assume a universal prefix or select a first match.

## 2. Canon of a shipped skill

`skills/<name>/SKILL.md` follows one template. The gate enforces it; do not invent a variant.

### Frontmatter

Two classes of shipped skill exist, and the frontmatter declares which one is meant:

- **consumer** — a Testy-specific, repository-independent capability. Exactly three single-line fields, in this order:

```
---
name: <name>
description: Поставляется плагином Testy, нужен его MCP-сервер. <Назначение>. Используйте, когда <условия вызова>.
compatibility: Requires the testy plugin: <the MCP tools or resources it needs>.
---
```

- **contributor** — repository tooling that builds, verifies, or measures this plugin's own source. The same three fields plus one:

```
---
name: <name>
description: Инструмент репозитория исходников плагина Testy. <Назначение>. Используйте, когда <условия вызова>.
compatibility: Requires the testy-plugin source repository: <what it needs from the checkout>.
disable-model-invocation: true
---
```

`disable-model-invocation: true` is the only field that establishes the contributor class, and it is the reason the harness never offers such a skill for automatic invocation: only an explicit `/skill:<name>` runs it. Any other value leaves the class undeclared, so the field is not part of the frontmatter of any class and the gate reports it as `unsupported fields`.

- `name` equals the directory name, starts with `testy-`, matches `^[a-z0-9]+(?:-[a-z0-9]+)*$`, and is at most 64 characters.
- `description` is at most 1024 characters, starts with the provenance sentence of its class — `Поставляется плагином Testy, нужен его MCP-сервер.` for a consumer skill, `Инструмент репозитория исходников плагина Testy.` for a contributor one — and contains `Используйте, когда` followed by the trigger phrases. A read-only skill states `Только чтение.` in the description.
- `compatibility` starts with `Requires the testy plugin:` for a consumer skill and with `Requires the testy-plugin source repository:` for a contributor one, and names the requirement, for example the MCP server that provides the tools the skill calls or the checkout it reads.
- No other frontmatter field is allowed.

### Body

English, one `# <Title>`, then an ownership paragraph, then the canonical sections in this order:

```
# <Title>

<ownership paragraph: what this skill owns and what it must never do>

## Input
## Required Context      (optional)
## Testy access
## Workflow
## Output
## Rules
## Related Sources
```

No other `##` section is allowed, every required section is non-empty, and no heading repeats.

- `## Input` — the accepted inputs, and the ambiguities that must be refused instead of guessed.
- `## Required Context` — the reference files and project documents that must be read first, when the skill has any.
- `## Testy access` — the MCP tools used, the connection-context read, and the unconfigured stop path.
- `## Workflow` — the numbered procedure, executable top to bottom.
- `## Output` — the exact result shape, verbatim.
- `## Rules` — the prohibitions and the failure behaviour.
- `## Related Sources` — the sibling skills, reference files, and documents this skill points to.

### Testy access

This canon is the consumer canon: it exists because a consumer skill reaches Testy only through the plugin's MCP server. A contributor skill reaches the checkout instead, so its `## Testy access` states how it reads and drives the source — the gate command, the catalog import, the runner — and names no connection-context stop path.

- The first Testy call is `testy_config`. When it returns `configured: false`, the skill names `settings_template` and `setup_command`, tells the user to run the command, and stops; `missing` already lists what is absent without exposing values.
- Direct HTTP, a raw request tool, reading `.env`, reading the home settings file, reading environment variables, and a fixed project id are all prohibited. The settings chain belongs to the MCP server.
- A read-only skill uses only tools annotated `readOnlyHint=true`.
- Long standards, checklists, tables, and output formats live in `references/` and are referenced from `SKILL.md`, never inlined.

### Language of the user-facing output

Write `description` in Russian for both skill classes. Users see it in the `/skill:` menu. Keep the skill body and `compatibility` in English as source text.

Every consumer skill answers the user in **Russian**. That is the plugin's product language: the
user-facing text the server already returns — `first_message`, `help`, `configuration_hint` — is
Russian, and a skill that answers in another language forces the model to translate it and lose the
exact paths and commands. The skill states this once in `## Output`, with the sentence
`in Russian` (for example `Report in Russian, shaped by ...`), and then keeps the report layout.

The Russian rule covers the prose the agent writes for the user, not the values it passes or reads:
tool names, argument names, field names, status codes, error codes, commands, paths, IDs, and every
tool payload stay exactly as the tools return them. A JSON envelope, a label name, or a command line
inside the answer is never translated. A contributor skill is exempt: its output is repository
tooling for the maintainer, and it is English like the rest of the source.

### Inputs, paths, and assets

- Every input and every ambiguity is named explicitly; a missing value is asked for, never guessed or defaulted.
- Inputs are prose. The skill names them in `## Input`, the model resolves them from the request text, and the MCP tool schema is the validator: a value that needs real validation, such as a project status name, is passed to the tool as-is and checked there. A harness argument placeholder is prohibited, because it is a Claude Code or OMP extension that silently stays literal in the other harnesses: `$ARGUMENTS`, `$ARGUMENTS[N]`, `$N`, `$@`, and a `${CLAUDE_*}` variable are all prohibited, and the `arguments` check rejects each form it finds in the text. The harness-only frontmatter fields `argument-hint` and `arguments` are rejected by the `frontmatter` check.
- A caller-supplied path such as `--codebase <path>` is a valid input, but a shipped skill must not require a specific consumer tree, must not store its path, and must not store its contract inside the plugin.
- Reference files and scripts live inside the skill root (`references/`, `scripts/`), are referenced from `SKILL.md` by a path relative to the skill root, and no file under those directories may be unreferenced. Path traversal outside the skill root is prohibited.
- A consumer script is a Python file that imports only the standard library, uses no network module, and never talks to Testy or any HTTP endpoint: all its remote Testy operations are MCP calls. A contributor script is repository tooling — it may import its sibling scripts, the `testy_mcp` package, and the packages the checkout declares, because it builds and measures that checkout.
- Every sibling skill named in `SKILL.md` exists.

### Write safety

A skill whose workflow calls at least one tool without `readOnlyHint=true` is a write workflow and must state, in the file:

- explicit user authorization before the write;
- a fresh read of the current resource before writing;
- verification by re-reading the written resource;
- the stop-after-error behaviour;
- the partial-failure behaviour of a sequence of several verified tools;
- every safety argument the tool's schema requires — `expected_version`, `confirmation`, or a complete ID snapshot such as `expected_case_ids`.

Automatic retry after a `conflict` or a blocked result is prohibited. A skill that declares itself read-only must not call any write tool.

A read-only session is a separate stop path, not a failure: `testy_config` reports `access`, and when it is `read` the write tools are absent from the catalog and a named call answers `read_only`. A write skill states that it reports this mode, names `TESTY_MCP_ACCESS` in the settings file as the switch, and stops without trying another tool.

## 3. MCP extension cutover

`mcp-extension` is chosen only when the operation is missing or client-side orchestration cannot deliver one verified and idempotent write, a concurrency gate, or safe partial-failure behaviour. The cutover is complete or it is not shipped.

1. Confirm upstream Testy support through the existing endpoint and client patterns first. If the API cannot express the operation, answer `upstream_unsupported`; never build a mock, a no-op, or a fallback. A new endpoint belongs in `testy_mcp/_endpoints.py`; the transport changes only for general network semantics, never for one endpoint.
2. The subject-matter logic lives in exactly one `TestyService` method in `_service.py`. For a new tool the method name equals the tool name without `testy_`; for a changed tool the existing public name is preserved until every caller has moved. The method reuses `TestyClient.request`/`paginate`, the existing `_all_results`, version and confirmation helpers, and compound operations. The write path reads its precondition, preserves unrelated state, performs one minimal write or an explicitly documented sequence, re-reads the result, and returns a `verified`/`no_change`/`dry_run`/`blocked` contract.
3. `TestyService.capabilities()` gains `<domain>:<operation>` for every new public capability. A rule belongs in `server.INSTRUCTIONS` only when it applies to the whole server, not to one tool.
4. `server.tool_definitions()` registers `_tool("testy_<name>", ...)` with a closed `_schema(..., required)` and explicit `read_only`/`destructive`/`idempotent`; `open_world` stays false. `call_tool` gets exactly one dispatch key that maps to the service method. No second server and no other server key is created; the key stays `api`. The `read_only` annotation is the read/write boundary, not documentation: `TESTY_MCP_ACCESS=read` derives the visible catalog from it and refuses the rest, so an unannotated write tool becomes callable in read mode. Any tool that changes Testy keeps `read_only=False`, and a test asserts the read-only catalog equals the annotated set.
5. For a new tool `TestyMcpClient` gains the method `<tool name without testy_>(...)`. For a changed tool, run LSP references on the service and client symbols before editing, then migrate the client method and every caller in one clean cutover. The method builds only its declared arguments and calls `call_tool("testy_<name>", arguments)`. Compatibility aliases are prohibited.
6. `testy-mcp/tests/test_server.py` gains observable service tests (success, no-op or idempotency, input and error boundaries, write verification and partial failure where applicable), an MCP schema, annotation, and dispatch test, a public-client argument-mapping test, a capability assertion, and a secret-surface test for sensitive errors. Count-only and source-text tests are prohibited: the catalog is proven through `tools/list` and a real call.
7. After the suite is green, run the live smoke runner, which raises the current checkout as a STDIO MCP server, confirms the handshake package version and `tools/list` against the checkout catalog, and then calls the surface over the protocol:

```
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root .
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root . \
  --case-id <reversible case id> --allow-write
```

A read tool is called on a real safe input; a write tool is called with `dry_run` when it has one, then on a reversible write, repeated for idempotency or `no_change`, and the original state is restored and re-read. The runner prints one JSON object and exits 0 only for `status: verified`. Credentials and the reversible case id are never repository content: the runner reads them from a settings file outside the repository, from `TESTY_ENV_FILE`, or from the process environment, and it refuses a settings file that resolves inside the repository with `credential_scope`. When live Testy is unreachable or unconfigured, the same `tools/list` and call path still runs, the result is `gate_failed` with `mcp_smoke: blocked`, and no release commit or tag is created. A fixture never replaces the live smoke for a new MCP surface.
8. The package release updates `testy-mcp/pyproject.toml`, the package entry in `uv.lock`, the plugin and marketplace versions, the tool count and server description in both READMEs, and the current-release values in `CHANGELOG.md`, `AGENTS.md`, `README.md`, and `README.ru.md` in one commit. The README release-metadata check must confirm the handshake package identity.

## 4. Gate contract

`skills/testy-create-skill/scripts/skill_gate.py` is the machine gate. It uses only the standard library, reads the tool catalog by importing `tool_definitions()` from the current checkout with `TESTY_ENV_FILE` pointed at a missing path, and reads base snapshots through `git show <base-ref>:<path>` without importing or executing base code.

`skills/testy-create-skill/scripts/mcp_smoke.py` is the second authoring script and the only one that speaks the MCP protocol: it reuses the gate's catalog reader, drives the real STDIO server, and never writes a file. It takes its credentials and its reversible case id from outside the repository, prints one JSON object, and exits 0 only for `status: verified`. Its offline branches are covered by `skills/testy-create-skill/tests/test_mcp_smoke.py`.

```
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py catalog --repo-root .
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py check \
  --repo-root . --skill testy-<name> --scope skill-only --phase draft --base-ref HEAD
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py check \
  --repo-root . --skill testy-<name> --scope mcp-extension \
  --tool testy_<name> --capability <domain>:<operation> --phase draft --base-ref HEAD
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py check \
  --repo-root . --skill testy-<name> --scope <scope> [--tool testy_<name> --capability <domain>:<operation>] \
  --phase release --base-ref HEAD
```

`catalog` prints `{"status": "ready", "tools": [...]}`. `check` prints one JSON object and exits 0 only for `status: ready`, 1 for `status: blocked`:

```
{"status":"ready|blocked","phase":"draft|release","scope":"skill-only|mcp-extension","skill":"testy-<name>","tools":["testy_<name>"],"checks":["name","frontmatter","sections","arguments","assets","tool-catalog","mcp-surfaces","scripts","changed-paths","docs","versions","changelog"],"errors":[]}
```

Checks reported under each name:

A check applies to both classes unless the row says otherwise. `--repo-root` must be a git checkout of the plugin source with `testy-mcp/`; for any other directory the gate reports `blocked` with one clear error instead of raising `git`.

| Check | Contract |
| --- | --- |
| `name` | `testy-` prefix, kebab-case, at most 64 characters, `skills/<name>/SKILL.md` present, name declared by exactly one skill in the shared `skills/` tree |
| `frontmatter` | the three required fields, the description prefix and the compatibility prefix of the skill's class, `Используйте, когда`, and the 1024-character bound; `disable-model-invocation: true` for a contributor skill, and no other field |
| `sections` | one title, non-empty ownership paragraph, the canonical sections in order and no others, non-empty required sections; for a consumer skill also the `testy_config` stop path in `## Testy access` and no prohibited access pattern |
| `arguments` | no harness argument placeholder in the skill text — `$ARGUMENTS`, `$ARGUMENTS[N]`, `$N`, `$@`, or `${CLAUDE_*}`: inputs are prose and the MCP tool schema validates them |
| `assets` | every referenced `references/` and `scripts/` path exists inside the skill root, no traversal, no unreferenced file |
| `scripts` | Python only; for a consumer skill also standard library only and no network module |
| `tool-catalog` | every `testy_*` reference exists in the catalog; read-only claims use only read-only tools; a write workflow documents authorization, fresh read, verification, stop-after-error, partial failure, and every required safety argument |
| `mcp-surfaces` | for each `--tool`: declared and new or changed against `--base-ref`, closed schema, annotations set with `openWorldHint=false`, exactly one `call_tool` key mapping to exactly one existing `TestyService` method, exactly one public `TestyMcpClient` caller (new tool: the derived name; changed tool: the preserved name), the `--capability` pair in `capabilities()`, updated `tests/test_server.py` contracts, every MCP manifest still single-keyed on `api` (`.mcp.json` keeps `${CLAUDE_PLUGIN_ROOT}/testy-mcp`, `gemini-extension.json` keeps `${extensionPath}/testy-mcp`, `mcp.json` keeps the plugin-relative `./bin/testy-mcp-server` and the Agent Plugins `$schema` with no `PLUGIN_ROOT` or `${...}` in `env`, `plugin.json` matches the `.claude-plugin/plugin.json` version, `.claude-plugin/plugin.json` declares every `user_config` key it prompts for, and `.mcp.json` maps `TESTY_URL`, `TESTY_PROJECT_ID`, `TESTY_USERNAME`, `TESTY_PASSWORD`, and `TESTY_API_TOKEN` from `${user_config.*}` only), removed tools unreferenced, no alias or deprecated surface |
| `changed-paths` | `skill-only` never touches `.mcp.json`, `mcp.json`, `bin/**`, or `testy-mcp/**` except `testy-mcp/tests/**`; in `plugin.json` and `gemini-extension.json` only the `version` field may change; runtime/config changes remain forbidden; the release phase stays inside the scope's allowed paths |
| `docs` | the skill table row and the `$testy-<name>` mention in `README.md` and `README.ru.md` |
| `versions` | plugin patch raised by exactly 1, plugin and marketplace identity equal, `skill-only` package version and `uv.lock` unchanged, `mcp-extension` package patch raised by exactly 1 with a matching `uv.lock`, README and `pyproject.toml` tool counts equal to the catalog in **both** scopes, and the current-release values of `AGENTS.md`, `README.md`, and `README.ru.md` |
| `changelog` | the latest heading is the new plugin version, the entry states the plugin and package versions, and the tag `v<plugin version>` does not exist yet |

`--tool` and `--capability` are repeatable, must be given in matching pairs, and name the surfaces an `mcp-extension` release adds or changes. A runtime change that adds no tool — a shared `INSTRUCTIONS` line, an argument-validation fix — is still `mcp-extension`, because it moves the package, and is checked with no pair at all: the per-tool surface checks then have nothing to inspect and are skipped. `skill-only` rejects both flags.

The authoring gate is itself covered by `unittest` fixtures in `skills/testy-create-skill/tests/test_skill_gate.py`, and the package suite owns the catalog-to-dispatch invariant for every declared tool.

## 5. Release contract

| Scope | Version changes | Allowed diff |
| --- | --- | --- |
| `skill-only` | plugin patch +1 | `skills/**`, `README.md`, `README.ru.md`, `CHANGELOG.md`, `AGENTS.md`, `.gitignore`, `scripts/**`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `package.json`, `plugin.json` and `gemini-extension.json` (their `version` only), `extensions/**`, `.github/**`, `testy-mcp/tests/**` |
| `mcp-extension` | package patch +1 and plugin patch +1 | the `skill-only` set plus `.mcp.json`, `mcp.json`, `plugin.json`, `gemini-extension.json`, `bin/**`, `testy-mcp/pyproject.toml`, `testy-mcp/uv.lock`, `testy-mcp/testy_mcp/**` |

The allowed diff is checked with rename detection: a relocation inside the allowed paths counts as its new path only, so moving a file into `skills/` never reads as a change outside the scope, while a deletion without a counterpart is still a change and is checked. The draft-phase guard on `testy-mcp/**` keeps the expanded view, so a file moved out of the package cannot hide behind its old path.

The authoring workflow and its gate are themselves a shipped contributor skill under `skills/testy-create-skill/**`, so they need no separate allowance: a canon change ships in the same release commit as the skill it governs. A contributor skill still obeys the release rules — a user-visible change raises the plugin patch — and its diffs are ordinary `skills/**` diffs.

Test-only changes under `testy-mcp/tests/**` may accompany a `skill-only` release and do not change the package version or `uv.lock`. MCP runtime or package configuration changes remain `mcp-extension` changes and require both version bumps.

One release commit carries the version bumps, the `CHANGELOG.md` entry, the current-release values, and the shipped change. It is tagged with an annotated `v<plugin version>`; the tag is never moved, recreated, or reused, and the release is never pushed by this workflow.

The release-metadata check (`scripts/release_check.py`) runs before the commit: it verifies the plugin and marketplace identity, the handshake package version, the `uv.lock` package version, the tool count against `len(tool_definitions())` in `pyproject.toml` and both READMEs, and the current-release values of `CHANGELOG.md` and `AGENTS.md`.
