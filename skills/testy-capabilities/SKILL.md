---
name: testy-capabilities
description: 'Shipped by the testy plugin and needs its MCP server. Answer what the testy plugin and its Testy MCP server can do: one read of the fixed integration overview, grouped by area, with the write-safety guarantees, the boundaries, the active tool profile, and the shipped consumer skills. Read-only. Use when a user asks what the plugin can do, what is possible through testy-mcp, whether some Testy operation is supported, or wants the list of plugin capabilities.'
compatibility: 'Requires the testy plugin: the testy_overview and testy_config tools of the testy MCP server.'
---

# Testy Capabilities

Owns the answer to "what can this plugin do". It reports the integration's capabilities from the fixed
overview of the MCP server and never inspects the repository, the skill files, the manifests, or the
tool catalog by hand. It owns no Testy object and performs no write.

## Input

| Input | Value |
| --- | --- |
| scope | optional: `all`, one area the user named (`cases`, `plans`, `results`, `suites`, `attachments`, `access`, `connection`), or one capability the user asked about |
| depth | optional: `summary` (default) or `detail` when the user asks for the full list |

Resolve the scope from the wording. When the user names an operation the plugin does not have, report it as
unsupported instead of guessing a workaround: the overview's `boundaries` and `unsupported` entries are the
answer, and no direct HTTP path exists. Never invent an operation, a tool name, or a parameter.

## Testy access

Call `testy_config` first. The overview itself needs no credentials, but the call proves which profile the
current session serves, and the connection context decides whether Testy objects are reachable at all. When
`testy_config` returns `configured: false`, still answer the capability question from `testy_overview`, then
name `settings_template` and `setup_command` and stop: the user runs that command, not the agent.

Read the capabilities with `testy_overview`; it is read-only, idempotent, and makes no HTTP request. Use
`testy_capabilities` only when the user needs exact operation names or the machine matrix per domain.

## Workflow

1. Call `testy_config`. Keep `base_url`, `project_id`, `auth`, the tool profile, and `access`; never echo a secret.
2. Call `testy_overview` once. Do not read `README.md`, `AGENTS.md`, `skills/`, the manifests, or a
   `tools/list` dump to answer the question.
3. Answer from `groups`: one short block per area, each a bullet list of the reported capabilities, in the
   order the overview gives them. When the user asked about one area, answer only that block.
4. Add the `write_safety` bullets that apply to what you reported, so the user knows a write is verified and
   which arguments it requires. Add the relevant `boundaries` entries when the question is about limits.
5. State the active profile from `profile`/`active_profile`: `core` is the default and exposes the consumer
   subset, answering `unsupported` for the rest; `full` exposes the whole catalog. When `access` is `read`, say that
   the session is read-only: every changing operation is absent from the catalog and refused, and
   `TESTY_MCP_ACCESS` in the settings file is the switch. Name the consumer `skills` when the user asks
   what the plugin adds beyond raw Testy calls.
6. When `testy_config` reported `configured: false`, close with the unconfigured note described in
   `## Testy access` instead of offering to run an operation.

## Output

A prose answer **in Russian** (the plugin ships its user-facing output in Russian), plus this machine-readable envelope when the host needs one:

```
{"capabilities": [{"area": "<area>", "can": ["<capability>"]}], "write_safety": ["<guarantee>"], "boundaries": ["<limit>"], "profile": "full|core", "access": "read|write", "configured": true, "unsupported": ["<requested operation>"]}
```

`unsupported` lists only operations the user asked about and the plugin does not provide; it is empty
otherwise. Every string comes from `testy_overview`; do not paraphrase an entry into something broader.

## Rules

- Never answer a capability question from memory, from the repository files, or from a partial
  `tools/list`: the overview is the single source and it is stable between sessions.
- Never present `testy_capabilities` (the operation matrix) as the human-facing answer; it is raw data for
  exact names.
- Never claim an operation the overview does not list, and never offer a direct HTTP call as a fallback.
- Never expose `settings_file` contents, an environment value, or a credential while describing
  configuration.
- Never write, create, or modify a Testy object: this skill is read-only.
- When `configured: false`, always name `setup_command` and `settings_template` and leave the command to the user.

## Related Sources

- `testy-case-contract` — the canonical meaning of case fields, labels, and links when a capability question becomes a case question.
- `testy-case-search` — concrete case lookup once the user moves from "what can it do" to "find these cases".
- `README.md` (repository) — install and update flow for a human reader; the agent answers from the overview, not from it.
