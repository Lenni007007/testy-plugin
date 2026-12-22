---
name: testy-admin
description: 'Открывает админку Testy MCP: стенды, аккаунты, настройки и диагностика. Используйте, когда нужно открыть админку, настроить MCP, проверить подключение, посмотреть, добавить или переключить аккаунт.'
compatibility: 'Requires the testy plugin: testy_admin for local administration, testy_config, testy_account_list, testy_account_add and testy_account_use on its MCP server.'
---

# Testy administration

Open local administration or manage logins. Never change Testy data or collect credentials.

## Input

Identify administration, list, add or switch from the request. Ask which alias to switch to if unclear. Distinguish a session switch from an explicit request to remember the default. Do not infer the stand, project, or login from another account.

## Testy access

Follow the server's first-turn `testy_config` check. With `configured: false`, stop ordinary Testy work but continue local administration and account operations. Report `settings_template` and `setup_command` for manual setup only. `TESTY_MCP_ACCESS=read` permits local administration because it does not change Testy.

## Workflow

1. For a bare `/skill:testy-admin`, «открой админку», stands, MCP settings or diagnostics, immediately call `testy_admin`, even before the first login. Do not ask what to do or list accounts. Say the page opened in the browser only if `opened` is true. Always return `browser_url` and `how` verbatim, then stop. Each call replaces the previous session. Never enter data or submit forms for the user. Process options require a restart.
2. Only for an explicit list request («какие аккаунты», «покажи список»), call `testy_account_list` and show a table. For a switch, call `testy_account_use` with the exact alias. Set `persist` only on an explicit request to remember the choice.
3. To add an account, call `testy_account_add` without arguments. Only prefill non-secret fields the user supplied. Set `make_active` only on request. The first saved default is automatic.
4. For `needs_secret` show `browser_url`. The user has ten minutes to open it on the MCP host, check the destination, fill in all fields and save. For a remote host relay the forwarding instructions from `how`. Never open the page yourself.
5. If the user prefers a terminal or the tool returns `needs_terminal_secret`, give the returned `terminal_command` for the user to run on the MCP host. The wizard prompts for missing fields. Do not copy a masked command; offer `testy-mcp-server account add` if installed. Only on fallback, clarify missing non-secret fields if requested.
6. After confirmation call `testy_account_list` to verify storage without displaying the list, then `testy_account_use` only if the user requested a switch. A listing does not prove live access. A failed login leaves the entry saved; offer a fresh link for that account.

## Output

Reply in Russian. For a list use a table: alias, login, stand, project, access, active. For setup give the link or terminal alternative, then the saved details and the actual live result if known. Distinguish a saved default from a session switch.

## Rules

Never request, repeat, forward or accept passwords or tokens in chat, MCP forms or tool arguments. If sent one, direct the user to hidden terminal input without quoting it. Never open or submit the one-use page on the user's behalf. Never inspect settings files or environment variables. Stop on errors. Never enable `persist` implicitly.

## Related Sources

- `testy-onboarding` for initial setup.
- `testy-capabilities` for the integration overview.
- `README.md` for terminal setup.
