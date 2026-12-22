---
name: testy-onboarding
description: 'Поставляется плагином Testy, нужен его MCP-сервер. Помогает начать работу с плагином Testy. Только чтение. Используйте, когда после установки нужно понять назначение плагина, выбрать первый запрос, заполнить настройки или выяснить, почему не удаётся подключиться.'
compatibility: 'Requires the testy plugin: the testy_config and testy_overview tools of its MCP server.'
---

# Getting started with Testy

Help the user get from installation to a first useful request in chat. Installation gives the assistant Testy tools; it does not give the assistant access to a project.

The MCP prompt `testy-onboarding` is the equivalent entry point in clients with slash commands. The optional task describes the user's goal, not credentials.

## Input

Read the request as prose. Identify whether the user wants to get started, fix setup, or understand one area such as cases, plans, or reviews. Use the goal to choose the example, not to infer a project ID, stand, or credential.

## Testy access

For an onboarding request, call `testy_config` first. If `configured` is false, show the setup choices in `first_message` and stop. Relay `help` verbatim only for manual file setup. Use the path in `help`, which can differ from the default `settings_template`. For users who ask to configure from the terminal, `setup_command` is the command prefix; it needs `--url` and `--project-id`.

If configured, call `testy_overview` once. Its `groups` describe the full integration. Use `active_profile` (or `full` if omitted) and, when present, `active_tools` to keep examples within the tools the user can actually call. Neither call checks live access.

`access` tells you whether this session may change Testy: `read` keeps only lookup tools, and every write tool answers `read_only`. When it is `read`, say so plainly and point to `TESTY_MCP_ACCESS` in the settings file instead of offering a write. When the user asks how to limit the plugin, that key is the answer: `read` hides and refuses every changing operation, `write` is the default.

## Workflow

For account management or a second login, delegate to `testy-accounts` instead of the general setup sequence, even before the first account is configured.

1. Start with `first_message` verbatim. For a new user, explain the purpose in one sentence: the plugin lets them ask the assistant to work with their Testy project from chat.
2. If unconfigured, let the user choose the local account form or administration. Only if they ask to edit the file, give `help` verbatim. Do not repeat the settings or ask for credentials. Stop ordinary work if the server reports a DEV pin or debug mode.
3. If configured, give up to two examples of useful tasks supported by the active profile, tailored to the request. For a first visit, use concrete actions: find cases by label, see what is in a test plan, or review a case the user links. Mention the profile in plain language: `core` is the default and keeps the tools for everyday QA work; `full` is the complete tool catalog. Explain write safeguards only if relevant to the task.
4. End the configured branch with one ready-to-send prompt. If the user has no task in mind, use «Покажи один тест-кейс из моего проекта в Тейсти». If they have a task, pick a read-only first step towards it. Give the prompt rather than running it. Do not repeat the example already shown in `first_message`.

## Output

Reply in Russian: status, then purpose and setup or a short description of useful tasks, then the first request. For a narrow question, keep only the parts that answer it. Send users who ask for the full catalog to `testy-capabilities`.

## Rules

- This skill is read-only. The user edits settings; the assistant does not run setup or read settings files, `.env`, environment variables, or credential stores.
- Keep Testy access inside MCP. Do not invent operations, bypass the active profile, expose credentials, or claim access based on `configured` alone.
- For ordinary Testy work, skip this skill and follow the requested workflow, including the server's first-turn config check when applicable.

## Related Sources

- `testy-accounts` to list, add or switch accounts.

- `testy-capabilities` for the full list of operations.
- `testy-case-search` to find cases; `testy-manual-review` to review one.
