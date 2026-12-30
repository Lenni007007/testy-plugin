# testy

QA skills and an MCP server for a self-hosted [Testy](https://testy.example) test-management
instance. Distributed as a plugin from the `mlg-qa` marketplace.

**Русская версия: [README.ru.md](README.ru.md).**

Machine-readable summary for agents: [llms.txt](llms.txt).

## Requirements

| Need | Why |
|---|---|
| `git` | the marketplace is a git repository |
| `uv` on `PATH` | `bin/testy-mcp-server` runs `uvx --from <plugin>/testy-mcp testy-mcp-server`; without `uv` the plugin installs but the server never starts |
| Python 3.12+ | the `testy-mcp` package requires it; `uv` fetches an interpreter when none is present |
| network to GitHub | `marketplace add`, `update`, and `upgrade` |
| Testy credentials | the plugin starts without them, but reaches the API only after the settings file is filled |

The repository is public, so nobody has to be given access to it: `marketplace add` clones it
anonymously into the plugin cache. Copying the checkout is never part of setup.

## Install with an agent

Paste this into any agent. It detects the host itself, so one text fits every harness:

```text
Install the `testy` plugin for me from https://github.com/Lenni007007/testy-plugin

Get the package first. Only OMP and Claude Code install it; on every other host clone it:
`git clone --depth 1 https://github.com/Lenni007007/testy-plugin "$P"` into a directory that
suits that host (for example `~/.codex/plugins/testy`), where `$P` is that directory.

Pick the path for the host you are running in, and do not guess:
- OMP or Claude Code: `omp plugin marketplace add Lenni007007/testy-plugin` then
  `omp plugin install testy@mlg-qa` (Claude: `/plugin marketplace add`, `/plugin install testy@mlg-qa`).
  Always keep the `@mlg-qa` qualifier: the bare name `testy` is an unrelated npm package.
- Codex: no `plugin` subcommand exists. Register `codex mcp add testy --env
  TESTY_ENV_FILE=~/.config/testy/plugin.env -- "$P/bin/testy-mcp-server"` and copy
  `"$P"/skills/testy-*` into `~/.codex/skills/`.
- Hermes: no plugin installer exists. Use `hermes mcp add`, and put `$P/skills` into
  `skills.external_dirs` in `~/.hermes/config.yaml` instead of copying.
- OpenClaw: `openclaw plugins install --link "$P" --force --accept-capabilities`.
- Cursor or VS Code / Copilot: both install the bundle from a marketplace or a source folder.
- None of these fit: write one `mcpServers` entry with an absolute
  `uvx --from "$P/testy-mcp" testy-mcp-server`, and copy `"$P"/skills/testy-*` where the host
  looks for skills.

`$P` is that installed or cloned plugin directory — for OMP, for example,
`~/.omp/plugins/cache/plugins/mlg-qa___testy___*/`. Requirements: `uv` on PATH, Python 3.12+.
Never place credentials in the repository or in argv.

Then run `testy-mcp-server doctor --live` and report the result. Tell me which path you took.
Finish with `testy-onboarding` to show my connection status and one first step.
```

<details>
<summary>The same by hand</summary>

```bash
# OMP
omp plugin marketplace add Lenni007007/testy-plugin
omp plugin marketplace update mlg-qa
omp plugin install testy@mlg-qa

# Claude Code
/plugin marketplace add Lenni007007/testy-plugin
/plugin install testy@mlg-qa

# Codex (verified on codex-cli 0.111.0: it has no `plugin` subcommand, so register the
# server and copy the skills it discovers in $CODEX_HOME/skills)
P=$(ls -d ~/.omp/plugins/cache/plugins/mlg-qa___testy___* | sort -V | tail -1)
codex mcp add testy --env TESTY_ENV_FILE=~/.config/testy/plugin.env -- "$P/bin/testy-mcp-server"
cp -r "$P"/skills/testy-* ~/.codex/skills/
# The launcher builds the Python package on the first start, which can exceed Codex's
# 10-second MCP default: add `startup_timeout_sec = 90.0` under `[mcp_servers.testy]`.

# Gemini CLI
gemini extensions install https://github.com/Lenni007007/testy-plugin

# OpenClaw (detects the bundle: skills + the `api` MCP server)
openclaw plugins install --link "$P" --force --accept-capabilities
openclaw plugins inspect testy          # Format: bundle / Bundle capabilities: skills, mcpServers

# Hermes (no plugin installer: MCP entry plus a shared skills directory)
hermes mcp add testy --command "$P/bin/testy-mcp-server" \
  --env TESTY_ENV_FILE=~/.config/testy/plugin.env --args
# It asks "Enable all tools? [Y/n/select]", naming the active catalog size in the prompt
# (67 under the default profile). Answer Y. There is no non-interactive flag.
# Instead of copying the skills, point Hermes at the same folder in ~/.hermes/config.yaml:
#   skills: {external_dirs: ["$P/skills"]}

# Cursor and VS Code / Copilot: install the bundle itself, not loose server entries.
# Cursor  -- Customize > Plugins > install from source, or a team/imported marketplace
# VS Code -- Chat: Install Plugin from Source, or chat.plugins.marketplaces in Settings
# Both read the portable plugin.json + skills/ + mcp.json, so the pinned contour and the
# 10 skills arrive together. A hand-written mcp.json is the fallback when neither is available:
```

</details>

`testy@mlg-qa` is the only correct target. Installing by the bare plugin name resolves to
the unrelated npm package `testy@0.0.8`, and `omp plugin doctor` then reports `No omp
manifest (not an omp plugin)`: the skills and the MCP server never load. Always keep the
marketplace qualifier, and check the installed version with `omp plugin list` — it must
show `testy@mlg-qa (0.2.107)`.

### Written by hand, without a plugin

If a host can only take a raw MCP entry, the server is one `mcp.json` object. These go to
`~/.cursor/mcp.json` (Cursor) and `~/.copilot/mcp-config.json` (VS Code Copilot); both read
the top-level `mcpServers` key. In VS Code, a workspace-root `.mcp.json` is shared instead.

```json
{
  "mcpServers": {
    "testy": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "<path to the plugin>/testy-mcp", "testy-mcp-server"],
      "env": { "TESTY_ENV_FILE": "~/.config/testy/plugin.env" }
    }
  }
}
```

A relative `./bin/testy-mcp-server` is the portable form that the plugin bundle itself uses;
it resolves against the plugin root, not the editor's working directory, so keep the absolute
`uvx` form in a hand-written file. Neither editor expands `${PLUGIN_ROOT}` in a user-level
configuration.

## Onboarding after installation

The plugin does not send a message on its own. The installation request above asks the agent to start onboarding.
At any time, ask «Что умеет плагин Testy и с чего начать?». In clients without MCP prompts, such as Codex,
use this question or the `testy-onboarding` skill.

Once configured, onboarding explains all eight consumer skills and suggests 3–5 requests, such as
“Check case 3685 for duplicates in plan 123” or “Edit the expected result of step 3 in case 3685.”
Invoke `/skill:testy-admin` without arguments in OMP to open local administration.
In the dark interface, use the pencil to edit, the trash can to delete, and the star to set the default account.

For «Знакомство с Testy», replace `<server>` with the server name shown in your client:

- OMP: `/<server>:testy-onboarding`
- Claude Code: `/mcp__<server>__testy-onboarding`
- VS Code: `<server>.testy-onboarding`
- OpenCode: `<server>:testy-onboarding`

No argument is required. Optionally describe your goal in `task`. To open «Админка Testy MCP», use
`testy-admin` instead of `testy-onboarding`. Never put a password or token in a prompt.

## Configure

The plugin lets you work with your Testy project from chat: find cases, see what is
in a test plan, or ask the assistant to review a case. Installing the plugin adds the
tools, but you still need to tell them which instance, project, and account to use.
After setup, ask: “Show me one test case from my Testy project.” `testy_config` only
checks whether settings are present; a successful read verifies access to the project.

Claude Code asks for values itself (`userConfig` in `.claude-plugin/plugin.json`,
secrets in its credential store). Gemini CLI fills declared `settings`. Both expose the
optional dev-URL pin alongside the URL, so a contour lock is available there too. Every
other host reads a plain settings file, and there are two ways to feed it.

**Edit the file (default).** The file is `~/.config/testy/plugin.env`, mode `0600`,
created with a commented template on the first start. Open it and fill four lines:

```bash
$EDITOR ~/.config/testy/plugin.env      # or: testy-mcp-server settings
```

```dotenv
TESTY_URL=https://testy.example
TESTY_PROJECT_ID=13
TESTY_USERNAME=qa
TESTY_PASSWORD=secret
```

`TESTY_URL` is the base address you open in your browser, without a project path.
`TESTY_PROJECT_ID` is the number after `/projects/` in the project link; it selects the
default project. Use the login and password for your Testy account, or set
`TESTY_API_TOKEN` instead. Enter the secret in the settings, not in chat. Other keys
(`TESTY_ENV_FILE`, `TESTY_MCP_PROFILE`, `TESTY_MCP_ACCESS`, `TESTY_LOG_LEVEL`, `TESTY_VERIFY_SSL`,
`TESTY_API_TIMEOUT`, `TESTY_PAGE_SIZE`, `TESTY_REVIEW_CALIBRATION`) are optional, and a
hand-kept key survives every later write. `TESTY_LOG_LEVEL` sets the stderr diagnostic
level (`WARNING` by default): the plugin writes operation, duration, status, and attempt
count there, never a URL, an argument, or a token.

**Work and debugging.** For real cases set `TESTY_URL` to your production Testy instance
and leave `TESTY_DEV_URL` unset. Check the instance and project in `testy_config`;
the environment of the application being tested does not select Testy. A DEV pin
blocks ordinary MCP requests before login rather than silently switching hosts.
If you previously set both addresses, verify the production account, move the DEV
pin and its credentials into a separate file outside the repository, remove the pin
from the working settings and inherited environment, then restart MCP.

For debugging only, start `testy-mcp-server --debug-dev` with `TESTY_ENV_FILE` pointing
at that separate file and `TESTY_DEV_URL` set there. The server requires the pin,
rejects other hosts and redirects, and never falls back to `TESTY_URL`. Local help
and `testy_config` remain available; `debug_dev` and `pinned_to_dev_url` must both be
false for ordinary work. The server cannot tell which deployment a URL names.

**Project `.env`.** A `.env` in the working directory (or any parent) configures that
repository without touching the home file — useful when projects point at different
stands.

Changing one field needs one field: `configure --url ...` reuses the stored login and
password (or the stored token) unless new credentials are passed explicitly.

```bash
P=$(ls -d ~/.omp/plugins/cache/plugins/mlg-qa___testy___* | sort -V | tail -1)
"$P/bin/testy-mcp-server" configure --url https://new-stand.example --project-id 17
"$P/bin/testy-mcp-server" doctor --live     # exit 0 and authenticated: true
```

The non-interactive path keeps secrets out of argv: the password is prompted without
echo, taken from `TESTY_PASSWORD`, or piped with `--password-stdin`/`--token-stdin`. The
file is refused inside a git repository. A running MCP session does not hot-swap a
complete configuration, so restart the session after changing the stand.

Settings resolution: `TESTY_ENV_FILE` (replaces everything) → the home file → the nearest
`.env` from the working directory upwards → `.env` next to the package. Process
environment overrides any file.

## Administration

Ask “Open Testy settings” or call `testy_admin`. Alternatively run `testy-mcp-server admin` (`--json` for automation, Ctrl+C to stop).
Set `settings.browser_opener` or `TESTY_BROWSER_OPENER` to a shell template containing `{url}`, `{port}` and `{token}`, for example `ssh -R {port}:127.0.0.1:{port} host "open {url}"`. The opener runs on the MCP host with shell-quoted values. Without it, automatic desktop opening is allowed only on Wayland, macOS, or with `TESTY_ADMIN_OPEN_DESKTOP=1`; Linux Xvfb/server displays stay disabled. If no opener runs, open the returned link manually.

Open the private one-use link on the MCP host. For remote use, forward the port from the link with
`ssh -L <port>:127.0.0.1:<port> <host>`. Admin sessions have no time limit (`testy_admin` returns `expires_in: null`). The session ends when the MCP server stops or you request a new link.

- Stands: set a shared URL. Changing a stand redirects every linked account. Remove its references before deleting it.
- Accounts: choose a stand or an inline URL, project, credentials and default account. The editor masks saved passwords and tokens. Click the eye to show the saved value and click again to hide it. Changing the URL or username clears the retrieved value. Enter it again. If the login and URL are unchanged, leave the field blank to keep the saved secret. Account and stand forms close after a successful save. The CLI accepts `--stand prod` instead of `--url`.
- Settings: change access and networking, or import `plugin.env` into prod/main. Process variables override registry settings, then file defaults. Session `--access` takes priority; an account may restrict access further. Restart MCP to apply settings. Change profile, environment file and debug mode in the launcher only.
- Diagnostics: check effective connection details and test login. No Testy data is changed.

For DEV, create a separate stand (for example, `dev`) with its own URL and an account with `"stand": "dev"`.
`TESTY_DEV_URL` in `plugin.env` is only an MCP debugging pin, not a stand or account property.

The local `accounts.json` file (0600) still accepts inline accounts. Example with a shared stand:

```json
{
  "active": "main",
  "stands": {"prod": {"url": "https://testy.example"}},
  "settings": {"access": "write", "verify_ssl": true, "api_timeout": 30, "page_size": 100, "auth_scheme": "Bearer"},
  "accounts": [{"alias": "main", "stand": "prod", "project_id": 13, "username": "qa", "password": "replace-me"}]
}
```

## Accounts

Ask “Add a Testy account.” The `testy-admin` skill calls `testy_account_add` without arguments.
Any MCP client can make the same call. Open the one-use link within ten minutes on the MCP host.
For a remote host, run `ssh -L <port>:127.0.0.1:<port> <host>` using the port in the link, then open it locally.

The dark browser form collects the account name, Testy URL, project ID, sign-in method (username and password
or API token), read/write access and default selection. Check the destination before saving.
In the one-use form, the eye button shows or hides only the password or token you just entered.
Never send credentials in chat or MCP forms. The first account becomes the default. Failed sign-in leaves the
entry saved; request a fresh link to correct it. Ask to list accounts or switch the current session after saving.

Terminal alternative: run `testy-mcp-server account add` or the returned `terminal_command` on the MCP host.
The wizard asks for all fields and hides secret input. Existing script flags still work. Use `--no-input` to
forbid prompts. Editing JSONC is optional.


On first startup or `testy-mcp-server account list`, the plugin creates `~/.config/testy/accounts.json`
(mode `0600`, directory `0700`) with a commented JSONC template containing first, second, and token-account examples. It leaves existing files alone. Uncomment and fill one block, then set its alias in `active`. With no active alias, Testy keeps using `plugin.env`. Edit the file locally, then restart MCP:

```jsonc
{
  "active": "qa",
  "accounts": [
    {"alias": "qa", "url": "https://testy.example", "project_id": 13, "username": "qa", "password": "replace-me"}
  ]
}
```

Replace the example password or use `token` instead of `username` and `password`.
`account add`, `account use`, and `account rm` rewrite the file as plain JSON, so comments disappear. `TESTY_ACCOUNT` overrides `active`. Explicit paths (`--accounts-file`, `TESTY_ACCOUNTS_FILE`)
and sessions with `TESTY_ENV_FILE` skip automatic creation.

```bash
testy-mcp-server account add qa --url https://testy.example --project-id 13 --username qa --live
testy-mcp-server account list
testy-mcp-server account use qa
testy-mcp-server account rm qa --confirm qa
```

`account add` reads `TESTY_PASSWORD` with `--username` or `TESTY_API_TOKEN` without it.
Use `--password-stdin`, `--token-stdin` or the hidden terminal prompt instead of passing secrets on the command line.
`--live` checks the saved login and reports the username. A failed check exits with code 1 and keeps the entry.

Secrets stay in the local file and never go into MCP arguments. In chat, switch only with `testy_account_use`.

## Skills

| Skill | Purpose |
|---|---|
| `testy-onboarding` | Explain setup, list each consumer skill and show example requests. Read-only |
| `testy-admin` | Open local administration for stands, accounts, settings and diagnostics. List, add or switch accounts on request |
| `testy-autotest-metadata` | Bind one case to its autotest: `auto_name` plus project-scoped lifecycle labels resolved against the full label dictionary, and on explicit request `manual_unreviewed` → `reviewed`. One verified write via `testy_autotest_metadata_sync` |
| `testy-manual-review` | Review a manual case, compare duplicates and analogues, and see blockers before optional wording fixes. Compare full field values with only changes in bold, copy the clean proposal, then select individual edits with checkboxes. Only selected changes appear in the verified diff. External rules are optional. Labels and status stay unchanged |
| `testy-case-search` | Find cases by mode (`manual`/`auto`) or by a project label; optional code-binding cross-check through `scripts/case_bindings.py` when the marker name is confirmed |
| `testy-capabilities` | Answer what the plugin and its MCP server can do: one read of the fixed integration overview through `testy_overview`, grouped by area, with the write-safety guarantees, the boundaries, the active profile, and the consumer skills. Read-only |
| `testy-case-contract` | The canonical Testy case contract: payload fields and their meaning, lifecycle labels, canonical links, the offline `testy_case_snapshot` envelope. Normative text in `references/case_contract.md` |
| `testy-review-finish` | Close a review: `manual_unreviewed` → `reviewed` through `testy_case_review_finish`, the plan-test status, and an optional plan-test comment. Asks the user on unrelated labels or several plans |
| `testy-create-skill` | Plugin-maintainer tooling: turn one request into one shipped capability, reusing the catalog or extending the single `api` server. Hidden from automatic invocation |
| `testy-plugin-analysis` | Plugin-maintainer tooling: analyse one agent session locally — inventory, normalization, measurements, evidence-backed report. Reads and writes nothing on its own |

Consumer skills need only the plugin. Maintainer skills operate on this checkout and
stay inside it. General engineering guides and consumer-specific procedures are not
distributed here.

Skills are also invoked directly by name: `$testy-onboarding`, `$testy-admin`, `$testy-capabilities`, `$testy-autotest-metadata`,
`$testy-manual-review`, `$testy-case-search`, `$testy-case-contract`,
`$testy-review-finish`, `$testy-create-skill`, `$testy-plugin-analysis`.

## MCP server

`prompts/list` advertises `testy-onboarding`, `testy-admin` and `testy-manual-review` even before setup. `prompts/get` returns instructions in Russian.
For review, pass an optional `task` such as `Проверь кейс 3685`. In OMP the agent calls `functions.ask` after showing the report. Cancelling or submitting nothing leaves Testy untouched. Clients without native multi-select ask for edit numbers. Read-only reviews and reviews without applicable edits skip the menu.
These prompts are separate from the tool catalog.

`testy-mcp-server` is a stdio server exposing 142 tools over the Testy REST API: cases,
plans and their membership, results, comments, statuses, suites, labels, parameters,
users, attachments, review bundles, and autotest metadata. Lists support server-side and
local paging; writes are read-modify-write with a fresh read and verification.
Destructive operations require an `expected_version` and a confirmation equal to the
resource id.

Statuses come from the project status dictionary: writes accept a name or a number, an
unknown name fails with the available list. Lifecycle labels are resolved semantically
from the full project dictionary — zero matches is `not_found`, several are `ambiguous`,
never a first match.

When setting a result status, choose the case only (`apply_to_steps=false`) or the case
and all steps (`true`). Without a choice, the server returns `needs_confirmation` before
writing and the agent asks once. Cancel or leave the answer blank to skip the write.
Explicit `steps_results` remain an alternative to `apply_to_steps`.

Every response is the `{ok, data, meta}` envelope; read `structuredContent` of the MCP
result. The Python client `testy_mcp.TestyMcpClient` returns `data` alone.

`TESTY_MCP_PROFILE=core` is the default and exposes the 67 tools the consumer skills
need; `TESTY_MCP_PROFILE=full` adds the remaining operations, and every tool outside the
active profile answers `unsupported` before reaching Testy. The CLI flag `--profile`
wins over the variable.

`TESTY_MCP_ACCESS=read` (or `--access read`) makes the session read-only: the catalog
declares only tools annotated `readOnlyHint`, and a write tool called by name answers
`read_only` before any request leaves the process. The default is `write`. A value that
is neither `read` nor `write` is treated as `read`, so a typo never opens writes; the
CLI flag rejects it at startup. Nothing in read mode can be overridden by an argument,
so it is the switch to use when the assistant must not change Testy.

## Layout

| Path | What it is |
|---|---|
| `plugin.json`, `mcp.json` | portable Agent Plugins 1.0.0 package |
| `.claude-plugin/plugin.json`, `.mcp.json` | Claude Code plugin and MCP manifest |
| `.claude-plugin/marketplace.json` | the `mlg-qa` marketplace catalog |
| `gemini-extension.json` | Gemini CLI extension |
| `bin/testy-mcp-server` | launcher that resolves the package from its own directory |
| `skills/` | shipped skills |
| `testy-mcp/` | the `testy-mcp` Python package: server, service, transport, client |
| `scripts/` | release gate and catalog smoke |
| `.github/workflows/ci.yml`, `.github/dependabot.yml` | CI on `main` and pull requests; weekly dependency updates |
| `ruff.toml`, `CONTRIBUTING.md`, `SECURITY.md` | lint rules, local development loop, vulnerability reporting |

The repository root **is** the plugin directory, and `testy-mcp/` stays at the root:
both the host cache and a direct package install pin that path.

## Verify

```bash
/mcp                                     # shows testy:api
testy_capabilities                       # answers without credentials
testy_config                             # settings_file, setup_command, auth, missing
```

```bash
uv run --project testy-mcp --extra dev pytest testy-mcp/tests -q
uv run --project testy-mcp --extra dev python -m pytest skills/testy-create-skill/tests -q
uv run --project testy-mcp python scripts/release_check.py
uv run --project testy-mcp python scripts/catalog_smoke.py
```

CI (`.github/workflows/ci.yml`) runs those checks on Python 3.12 and 3.13, plus `ruff.toml`
linting, `mypy` over the transport and the server, and the package suite with
`--cov-fail-under=80` — on push to `main` and on pull requests. See `CONTRIBUTING.md` for the
local loop and `SECURITY.md` for the reporting path.

Live surface check (starts `--debug-dev`, requires a reachable `TESTY_DEV_URL`):

```bash
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root .
```

## Develop

A new shipped skill is created only through the repository gate:

```bash
omp -p --auto-approve --cwd . '/skill:testy-create-skill <capability description>'
```

The gate is `skills/testy-create-skill/scripts/skill_gate.py` (phases `draft` and
`release`); the normative rules are in
`skills/testy-create-skill/references/skill_authoring_standard.md`.

Current release: plugin version — `0.2.126`, package version — `0.2.79`.

Release: raise the plugin patch (and the package patch plus `uv.lock` for any change
under `testy-mcp/` outside tests), add the `CHANGELOG.md` entry, pass
`scripts/release_check.py`, commit, tag `v<plugin version>`. A published tag is never
moved or reused.

```bash
omp plugin marketplace update mlg-qa && omp plugin upgrade testy@mlg-qa
```

## License

[MIT](LICENSE) © Gregory Shayahmetov.
