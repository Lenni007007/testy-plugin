---
name: testy-onboarding
description: 'Помогает начать работу с плагином Testy. Только чтение. Используйте, когда после установки нужно понять назначение плагина, выбрать первый запрос или настроить подключение.'
compatibility: 'Requires the testy plugin: the testy_config and testy_overview tools of its MCP server.'
---

# Getting started with Testy

Help the user get from installation to a first useful request in chat. Installation gives the assistant Testy tools; it does not give the assistant access to a project.

The MCP prompt `testy-onboarding` is the equivalent entry point in clients with slash commands. The optional task describes the user's goal, not credentials.

## Input

Read the request as prose. Identify whether the user wants to get started, fix setup, or understand one area such as cases, plans, or reviews. Use the goal to choose the example, not to infer a project ID, stand, or credential.

## Testy access

For an onboarding request, call `testy_config` first. If `configured` is false, show the setup choices in `first_message` and stop. Relay `help` verbatim only for manual file setup. Use the path in `help`, which can differ from the default `settings_template`. For users who ask to configure from the terminal, `setup_command` is the command prefix; it needs `--url` and `--project-id`.

Use `active_profile` (or `full` if omitted) and, when present, `active_tools` to keep examples within the tools the user can actually call. Neither configuration nor the overview proves live access.

`access` tells you whether this session may change Testy: `read` keeps only lookup tools, and every write tool answers `read_only`. When it is `read`, say so plainly and point to `TESTY_MCP_ACCESS` in the settings file instead of offering a write. When the user asks how to limit the plugin, that key is the answer: `read` hides and refuses every changing operation, `write` is the default.

## Workflow

For a concrete request to open administration, manage accounts or add a second login, delegate to `testy-admin` instead of the general setup sequence, even before the first account is configured.

1. Start with `first_message` verbatim. For a new user, explain the purpose in one sentence: the plugin lets them ask the assistant to work with their Testy project from chat.
2. If unconfigured, offer «добавь аккаунт Testy» or «открой админку Testy» without repeating the greeting. Only if asked for manual setup, give `help` verbatim. Stop here. Also stop if `pinned_to_dev_url` or `debug_dev` is true.
3. If configured, call `testy_overview` once. Explain that users can open local administration and both read and edit cases (editing requires write access and a version check). List every consumer skill in `overview.skills` by exact name with one short sentence in Russian translating its `purpose`. Do not list tools. Give 3–5 ready-to-send requests from `overview.examples` tailored to the user's goal and access. In read mode explain which skills require write access and omit write examples. Treat example IDs as illustrative, never as the user's data.
4. End the configured branch with one ready-to-send prompt. If the user has no task in mind, use «Покажи один тест-кейс из моего проекта в Тейсти». If they have a task, pick a read-only first step towards it. Give the prompt rather than running it. Do not repeat the example already shown in `first_message`.

## Output

Reply in Russian: status → purpose → all consumer skills and their purposes → example requests → one first request unless already shown. For an unconfigured connection, give setup choices instead of the tour. Send users who ask for the full catalog to `testy-capabilities`.

## Rules

- This skill is read-only. The user edits settings; the assistant does not run setup or read settings files, `.env`, environment variables, or credential stores.
- Keep Testy access inside MCP. Do not invent operations, bypass the active profile, expose credentials, or claim access based on `configured` alone.
- For ordinary Testy work, skip this skill and follow the requested workflow, including the server's first-turn config check when applicable.

## Related Sources

- `testy-admin` to open administration or list, add or switch accounts.
- `testy-capabilities` for the full list of operations.
- `testy-case-search` to find cases; `testy-manual-review` to review one.
