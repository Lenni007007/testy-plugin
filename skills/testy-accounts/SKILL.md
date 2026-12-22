---
name: testy-accounts
description: 'Shipped by the testy plugin and needs its MCP server. Use when someone wants to list Testy accounts, add a login, switch accounts for this session, or remember a default alias. Read-only in Testy; local settings can change.'
compatibility: 'Requires the testy plugin: testy_config, testy_account_list, testy_account_add and testy_account_use on its MCP server.'
---

# Testy accounts

Manage local Testy logins. Never change Testy data or collect credentials.

## Input

Identify list, add or switch from the request. Ask which alias to switch to if unclear. Distinguish a session switch from an explicit request to remember the default. Do not infer the stand, project, or login from another account.

## Testy access

Call `testy_config` first. With `configured: false`, stop ordinary Testy work, report `settings_template` and `setup_command` for manual setup, and continue only with requested local account setup or listing. `TESTY_MCP_ACCESS=read` allows these account tools because they do not change Testy.

## Workflow

1. To list accounts, call `testy_account_list`. For a switch, call `testy_account_use` with the exact alias. Set `persist` only on an explicit request to remember the choice.
2. To add an account, call `testy_account_add`. Set `make_active` only when explicitly requested. The first saved default is automatic. A client may show a form for non-secret fields only. The user fills it in. If cancelled, stop.
3. For `needs_terminal_secret`, ask only for missing non-secret fields in `fields_needed_in_chat`: alias, URL, project ID, authentication method and login for password authentication. A token login needs no username. Accept optional access and DEV URL only as requested. Call the tool again with the complete non-secret values. Never run or show an incomplete command.
4. For `needs_secret`, show the one-use `browser_url` and its ten-minute lifetime. Only the user opens it on the MCP host, checks the destination and enters the secret. The local page saves the account and checks login. As an alternative, or if the page is unavailable, give the complete `terminal_command` verbatim for the user to run in a POSIX terminal on that host. A failed live check leaves the entry saved; offer to repeat setup for that alias.
5. After the user confirms completion, call `testy_account_list` to confirm storage or `testy_account_use` for a requested switch. A listing does not prove live access.

## Output

Reply in Russian. For a list use a table: alias, login, stand, project, access, active. For setup give the command or missing fields, then the saved details and the actual live result if known. Distinguish a saved default from a session switch.

## Rules

Never request, repeat, forward or accept passwords or tokens in chat, MCP forms or tool arguments. If sent one, direct the user to hidden terminal input without quoting it. Never open or submit the one-use page on the user's behalf. Never inspect settings files or environment variables. Stop on errors. Never enable `persist` implicitly.

## Related Sources

- `testy-onboarding` for initial setup.
- `testy-capabilities` for the integration overview.
- `README.md` for terminal setup.
