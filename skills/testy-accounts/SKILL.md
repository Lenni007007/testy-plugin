---
name: testy-accounts
description: 'Поставляется плагином Testy, нужен его MCP-сервер. Управляет локальными настройками подключения. В Testy доступно только чтение. Используйте, когда нужно открыть админку Testy, настроить стенды или MCP, проверить подключение, показать или добавить аккаунты, переключить аккаунт на время сеанса или выбрать основной.'
compatibility: 'Requires the testy plugin: testy_config, testy_admin, testy_account_list, testy_account_add and testy_account_use on its MCP server.'
---

# Testy accounts

Manage local Testy logins. Never change Testy data or collect credentials.

## Input

Identify administration, list, add or switch from the request. Ask which alias to switch to if unclear. Distinguish a session switch from an explicit request to remember the default. Do not infer the stand, project, or login from another account.

## Testy access

Call `testy_config` first. With `configured: false`, stop ordinary Testy work, report `settings_template` and `setup_command` for manual setup, and continue only with requested local account setup or listing. `TESTY_MCP_ACCESS=read` allows these account tools because they do not change Testy.

## Workflow

For administration, stands, MCP settings or diagnostics, call `testy_admin` even before the first login. If `opened` is true, say that the admin page opened in the browser; still give `browser_url` and `how` verbatim. If it is false, give `browser_url` and `how` verbatim. Opening is allowed to the tool, but never enter data or submit forms for the user. Each call replaces the old session. The user manages local configuration; process options require a restart.

1. To list accounts, call `testy_account_list`. For a switch, call `testy_account_use` with the exact alias. Set `persist` only on an explicit request to remember the choice.
2. To add an account, call `testy_account_add` without arguments. Only prefill non-secret fields the user supplied. Set `make_active` only on request. The first saved default is automatic.
3. For `needs_secret` show `browser_url`. The user has ten minutes to open it on the MCP host, check the destination, fill in all fields and save. For a remote host relay the forwarding instructions from `how`. Never open the page yourself.
4. If the user prefers a terminal or the tool returns `needs_terminal_secret`, give the returned `terminal_command` for the user to run on the MCP host. The wizard prompts for missing fields. Do not copy a masked command; offer `testy-mcp-server account add` if installed. Only on fallback, clarify missing non-secret fields if requested.
5. After confirmation call `testy_account_list` to verify storage, then `testy_account_use` only if the user requested a switch. A listing does not prove live access. A failed login leaves the entry saved; offer a fresh link for that account.

## Output

Reply in Russian. For a list use a table: alias, login, stand, project, access, active. For setup give the link or terminal alternative, then the saved details and the actual live result if known. Distinguish a saved default from a session switch.

## Rules

Never request, repeat, forward or accept passwords or tokens in chat, MCP forms or tool arguments. If sent one, direct the user to hidden terminal input without quoting it. Never open or submit the one-use page on the user's behalf. Never inspect settings files or environment variables. Stop on errors. Never enable `persist` implicitly.

## Related Sources

- `testy-onboarding` for initial setup.
- `testy-capabilities` for the integration overview.
- `README.md` for terminal setup.
