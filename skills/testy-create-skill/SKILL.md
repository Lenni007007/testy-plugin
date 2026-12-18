---
name: testy-create-skill
description: 'Repository tooling for the testy plugin source. Turn one user request into one shipped Testy capability — a consumer skill and, only when the current catalog cannot serve the request, the minimal extension of the single testy-mcp server — and carry it through the machine gates to a release commit and an annotated tag. Use when a request must become a shipped Testy capability, or when an existing MCP surface must grow one.'
compatibility: 'Requires the testy-plugin source repository: the git checkout with testy-mcp/, plus uv, git, and Python 3.12 for the repository checks.'
disable-model-invocation: true
---

# Testy Create Skill

Turn one user request into one shipped Testy capability: a consumer skill under `skills/` and, only when the current catalog cannot serve the request, the minimal extension of the single `testy-mcp` server that skill needs. The workflow owns the whole cutover — skill, MCP service, server, client, tests, package and plugin versions, release commit and annotated tag.

Run it only inside the `testy-plugin` source repository, invoked explicitly as `/skill:testy-create-skill <request>`. It is a contributor skill, not a consumer skill: it ships inside the plugin but is hidden from automatic invocation by `disable-model-invocation: true`, so it runs only when the user asks for it by the explicit command. The built-in `manage_skill`/`learn` helpers are not a substitute: they write to `~/.omp/agent/managed-skills`, emit a reduced frontmatter, and cannot edit an authored skill.

## Input

Accept a free-form request and, when the user gives one, an explicit name:

| Input | Value |
| --- | --- |
| request | the capability to ship: what the user does, with which Testy objects, and what the result must prove |
| name | optional explicit `testy-<capability>` identifier |

Derive the name when the request carries none: exactly one `testy-<capability>` identifier in kebab-case, matching `^[a-z0-9]+(?:-[a-z0-9]+)*$` and at most 64 characters. Never derive two names and never rename an existing skill.

Resolve the request before touching a file, and stop with `blocked` when it cannot be resolved:

- the request names no single capability, or its inputs, result, and read/write nature cannot be stated;
- `skills/<name>/` already exists — that name has an owner; report `duplicate_owner` and never fall back to updating it in place;
- the word "status" is the only specification of the resource and both Testy meanings are possible: project-scoped case lifecycle labels resolved by semantic role (`manual_unreviewed`, `reviewed`, `automation`, with controlled candidate spellings) and plan-test result status (`Passed`, `Failed`, `Retest`, or a project status). Name both resources and ask which one is meant before writing anything;
- the request asks for a second MCP server, another server key, or a direct HTTP path — the plugin extends only the existing Testy server `api`;
- the requested operation has no Testy API support.

## Required Context

Read before step 1:

- `AGENTS.md` at the repository root — marketplace and harness mechanics, the release rules, and the skill identity rules;
- `references/skill_authoring_standard.md` — the admission and ownership gates, the canon of a shipped skill, the MCP cutover contract, the gate contract, and the release contract.

## Testy access

The source of truth for what Testy can do is the current checkout, not the plugin mounted in this session: the mounted copy can lag the working branch. Read the catalog of the checkout with the gate command and use it for every tool decision:

```
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py catalog --repo-root .
```

It prints `{"status": "ready", "tools": [{"name": ..., "description": ..., "required": [...], "properties": [...], "read_only": ..., "destructive": ..., "idempotent": ..., "open_world": ...}]}` and imports `tool_definitions()` from `<repo-root>/testy-mcp` with `TESTY_ENV_FILE` pointed at a missing path, so it reads no credentials and creates no settings file. Build the mapping `user operation → existing testy_* tool → required inputs → readOnly/destructive/idempotent` from that output.

The authored skill itself never calls Testy directly. It reaches Testy only through the plugin's MCP tools and reads its connection context with `testy_config`.

If `testy_config` reports `access: read`, stop before any write, including a reversible smoke write. Tell the user that `TESTY_MCP_ACCESS` controls access; do not override it to run a write. The smoke runner uses `--debug-dev` and needs a separate `TESTY_DEV_URL`. Never substitute production credentials or a production case for a missing debug target.

## Workflow

1. Read `AGENTS.md` and `references/skill_authoring_standard.md`. Accept the request, resolve the name, the inputs, the result, and the read/write nature. Refuse `duplicate_owner` when `skills/<name>/` exists.
2. Run the `catalog` command above and build the operation table. Compare every needed operation against the catalog.
3. Apply the admission and ownership gate from the standard. Answer `blocked` when the capability is not Testy-specific, needs a consumer-repository file, or duplicates an existing owner.
4. Choose the implementation scope:
   - `skill-only` — every operation is already covered by an existing tool with the needed safety contract;
   - `mcp-extension` — the operation is missing, or client-side orchestration cannot deliver one verified and idempotent write, a concurrency gate, or safe partial-failure behaviour. Extend the existing `testy-mcp` server with a full canonical cutover; never add a second server.
5. Reuse existing owners first: metadata binding through `testy_autotest_metadata_sync`, the current plan-test status through `testy_plan_test_status_set`, a complete review payload through `testy_review_bundle`, an offline case envelope through `testy_case_snapshot`. In `mcp-extension` the new compound tool gets one subject-matter owner method in `TestyService`; no skill-side copy of that logic.
6. Create `skills/<name>/SKILL.md` per the standard. Declare the inputs as prose in `## Input` and let the MCP tool schema validate them: never place a harness argument placeholder — the Claude Code named-argument and indexed forms, a `${CLAUDE_*}` variable, or the OMP command form — in the skill text, because only Claude Code and the OMP command layer substitute it and every other harness leaves it literal. The standard lists the exact rejected spellings. Add `references/<topic>_standard.md` only for normative rules, tables, or an output format, and `scripts/*.py` only for deterministic local processing of non-Test data: standard library only, no Testy or HTTP access, invoked by a path relative to the skill root. Every remote Testy operation stays an MCP call.
7. Read the neighbouring `skills/*/SKILL.md`. When the new owner becomes the next stage of an existing workflow, update that skill's `Workflow` and `Related Sources`. When the contract belongs to `testy-case-contract`, or a write belongs to `testy-autotest-metadata`, the new skill delegates instead of restating normative text or a write sequence.
8. Run the draft gate with the chosen scope:

```
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py check \
  --repo-root . --skill testy-<name> --scope skill-only --phase draft --base-ref HEAD
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py check \
  --repo-root . --skill testy-<name> --scope mcp-extension \
  --tool testy_<name> --capability <domain>:<operation> --phase draft --base-ref HEAD
```

Fix every reported error and re-run until `status` is `ready`. Then update the release surface: both `README.md` and `README.ru.md` (skill table row, `$testy-<name>` mention, the tool count when it changed, and the current-release values), `CHANGELOG.md`, and `AGENTS.md`. `skill-only` raises only the plugin patch; `mcp-extension` raises the package patch and the plugin patch, updates `testy-mcp/uv.lock`, the `testy-mcp/pyproject.toml` tool count, and the server and client documentation.
9. Run the release gate, then the authoring-gate unit tests, the package suite, and the release-metadata check:

```
uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py check \
  --repo-root . --skill testy-<name> --scope <scope> [--tool testy_<name> --capability <domain>:<operation>] \
  --phase release --base-ref HEAD
uv run --project testy-mcp python -m unittest discover -s skills/testy-create-skill/tests -p 'test_*.py'
cd testy-mcp && uv run --extra dev pytest tests -q && cd ..
git diff --check
```

Then run the release-metadata check verbatim. For `mcp-extension` run the live smoke runner, which drives the checkout as a STDIO MCP server over the protocol:

```
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root .
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root . \
  --case-id <reversible case id> --allow-write
```

It reads credentials and the reversible case id only from outside the repository — a settings file, `TESTY_ENV_FILE`, or the environment — and refuses a settings file inside the repository. With no reachable Testy it reports `gate_failed` and `mcp_smoke: blocked`. Only with every gate green, including the smoke, create one release commit and the annotated tag `v<plugin version>`; never push.

## Output

A verified capability is one JSON object:

```
{"status":"verified","skill":"testy-<name>","scope":"skill-only|mcp-extension","path":"skills/testy-<name>/SKILL.md","tools":["testy_<tool>"],"plugin_version":"<version>","package_version":"<version>","mcp_smoke":"verified|not-required","commit":"<sha>","tag":"v<version>","proof":["draft-gate","authoring-tests","package-tests","release-gate"]}
```

A blocked request is one JSON object and no file change:

```
{"status":"blocked","code":"ambiguous_request|duplicate_owner|invalid_scope|upstream_unsupported|gate_failed","message":"<exact reason>","skill":"<name or null>","missing_capabilities":[],"mcp_smoke":"blocked|not-required"}
```

`mcp_smoke` is `not-required` for `skill-only`. For `mcp-extension` it is `verified` only after the live MCP smoke of the new or changed tool succeeded: raise the checkout as a STDIO MCP server, confirm the handshake package version and `tools/list`, call a read tool on a safe input, and call a write tool with `dry_run` first and then on a reversible write with a repeat for `no_change` and a restore of the original state. When live Testy is unreachable, run the same `tools/list` and call path against a FakeClient fixture for diagnosis and report `gate_failed` with `mcp_smoke: blocked`; a fixture never replaces the live smoke, and no release commit or tag is created.

## Rules

- Never write a file before the request is resolved: an unresolved request is `blocked`, not a draft.
- Never create a second MCP server, a second server key, or a direct HTTP fallback, and never mock, stub, or no-op a Testy operation.
- Never guess a missing input, a project id, or which "status" resource the user meant.
- Never rely on a harness argument placeholder in a shipped skill: inputs are prose, the MCP tool schema is the validator, and the `arguments` check rejects the Claude Code, OMP, and `${CLAUDE_*}` forms listed in the standard.
- Never ship a write capability without the write-safety contract of the standard: explicit user authorization, a fresh read of the current version before the write, verification by re-reading the written resource, the stop-after-error behaviour, the partial-failure behaviour of the sequence, and every safety argument the tool schema requires.
- Never keep a compatibility alias, a deprecated schema, or a skill-side copy of logic that moved into `TestyService`: a cutover migrates every caller.
- Never bump a version without a green release gate, and never move, recreate, or reuse a published tag.
- Never let a contributor capability pass as a consumer one or the reverse: an authoring or repository-measurement skill keeps `disable-model-invocation: true` and is invoked only as `/skill:<name>`, while a consumer capability never carries that field.
- Report the gate output verbatim; never summarize a red gate as ready.

## Related Sources

- `references/skill_authoring_standard.md`
- `AGENTS.md` (marketplace mechanics, release rules, skill identity)
- `README.md` and `README.ru.md` (install, settings chain, release and update flow)
- `testy-mcp/testy_mcp/server.py` (the canonical tool catalog, closed schemas, annotations, and dispatch shapes)
