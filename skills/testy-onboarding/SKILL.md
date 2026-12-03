---
name: testy-onboarding
description: 'Shipped by the testy plugin and needs its MCP server. Give a user who has just installed the plugin the starting briefing: whether Testy is connected, the exact steps to connect it when it is not, what the plugin can do, and the one next action. Read-only. Use when a user asks how to start with the testy plugin, what to configure first, why Testy is not connected, or what the plugin is for.'
compatibility: 'Requires the testy plugin: the testy_config and testy_overview tools of its MCP server.'
---

# Testy Onboarding

Owns the first-contact briefing for this plugin: connection state, the exact setup steps when Testy is not reachable, a short map of what the plugin does, and one next action. It reports the resolved configuration without exposing values and never writes to Testy; a configuration change belongs to the user, and case work belongs to the other consumer skills.

## Input

Accept the request as prose and resolve one of two situations from it:

| Situation | What the user said |
| --- | --- |
| first contact | they just installed the plugin, ask what to do next, or ask why nothing works |
| re-orientation | they want the current state, the active profile, or a reminder of the setup steps |

Optional `focus` narrows the answer to one area of the integration (`cases`, `plans`, `results`, `suites`, `attachments`, `access`, `connection`). When the request names no situation, treat it as first contact. Never invent an instance address, a project id, a credential, or a tool; a value the tools do not report is a gap, not a guess.

## Testy access

Call `testy_config` first, before any other call. It is read-only, needs no credentials, and returns the resolved connection context: `configured`, `base_url`, `project_id`, `auth`, `missing`, `settings_file`, `settings_template`, `setup_command`, `edit_command`, and a ready `first_message` sentence.

- When `configured` is `false`: lead with the `first_message` text, then give the setup steps below, then stop. Do not attempt any Testy call: every one of them fails with `configuration_error`. The user performs the setup, never the agent.
- When `configured` is `true`: lead with the `first_message` text, then read `testy_overview` once and answer from its groups.

`testy_overview` is the only source for what the plugin can do: it needs no credentials, makes no HTTP request, and is stable between runs. Do not read the repository, the skill files, the manifests, or a `tools/list` dump to answer that question.

Never read `.env`, the home settings file, environment variables, or a credential store, and never echo a secret. Agent-side Testy access is this plugin only; there is no direct HTTP path.

## Workflow

1. Call `testy_config` and keep `configured`, `base_url`, `project_id`, `auth`, `profile`-relevant fields, and `missing`.
2. Open the answer with `first_message` verbatim. It already states the connection state in one sentence, so the user learns the situation before reading anything else.
3. When `configured` is `false`, give the setup block from `## Output` and finish. Name the settings file exactly as `settings_template` reports it, name the four keys, and state that the session must be restarted afterwards because a complete configuration is not hot-swapped.
4. When `configured` is `true`, call `testy_overview` and summarise `groups` as one short block per area, in the order the overview gives them. When `focus` names one area, report only that block.
5. Report the active profile: `overview.active_profile` when the overview carries it, otherwise `full` — the overview only adds that field for a narrowed profile. `full` exposes the whole catalog, `core` the consumer subset. Under `core`, name an operation outside the profile as unavailable instead of offering a workaround.
6. Add the write-safety guarantees that apply to what you reported, and the `boundaries` entries when the user asks about limits.
7. Close with exactly one next action: run the setup for an unconfigured instance, or name the most useful shipped skill for the request — for example `testy-case-search` to find cases, `testy-manual-review` to review one, or `testy-capabilities` for the full capability list. Never offer several actions at once.

## Output

The answer is prose **in Russian** (the plugin ships its user-facing output in Russian), in this order:

1. the `first_message` sentence, verbatim;
2. for an unconfigured instance, this block, with the paths the tools reported; `testy_config`
   publishes `edit_command`, so name that command verbatim when it is present:

```
Подключение Тейсти:
1. Откройте <settings_template> в любом редакторе — файл создаётся с шаблоном при первом старте, права 0600.
2. Заполните TESTY_URL (адрес стенда), TESTY_PROJECT_ID и либо TESTY_USERNAME с TESTY_PASSWORD,
   либо TESTY_API_TOKEN вместо пары.
3. Если задан TESTY_DEV_URL, он перекрывает TESTY_URL и удерживает плагин только на этом контуре.
4. Перезапустите сессию и проверьте через testy_config.
Проектный .env в рабочем каталоге тоже подходит и сохраняет репозитории изолированными.
```

3. for a configured instance, one short block per area from `testy_overview.groups`, then the profile line;
4. the write-safety bullets that apply and, when asked, the relevant boundaries;
5. one next action.

When a host needs a machine-readable envelope, append:

```
{"configured": true, "base_url": "<url>", "project_id": 13, "auth": "password|token|none", "profile": "<overview.active_profile, else full>", "missing": [], "next_action": "<one action>"}
```

## Rules

- Never write, create, modify, or delete a Testy object: this skill is read-only.
- Never run, simulate, or rephrase the setup command as something the agent executes: the user runs it.
- Never expose a credential value, a settings-file secret, an environment variable, or a token, and never read those files.
- Never answer the capability question from memory, from the repository, or from a partial `tools/list`: `testy_overview` is the single source.
- Never invent an instance, a project id, a profile, or a tool name; when a value is absent, say it is missing.
- Never insist on the setup text after the first turn of an already-configured session, and never repeat the briefing when the user asks an ordinary Testy question.
- Never claim an operation the overview does not list, and never offer a direct HTTP call as a fallback.

## Related Sources

- `testy-capabilities` — the full capability answer once the user moves past the briefing.
- `testy-case-search` — the concrete first case lookup for a configured instance.
- `testy-case-contract` — the canonical meaning of case fields, labels, and links.
- `README.md` (repository) — the human install and update flow.
