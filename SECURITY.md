# Security policy

The plugin holds Testy credentials and can change a live instance, so the boundaries below are
part of the product, not advice.

## Reporting a vulnerability

Open a private security advisory on the repository
(`Security` → `Advisories` → `Report a vulnerability`) instead of a public issue. Include the
affected version, the tool or skill involved, and a reproduction that uses your own instance.
Do not paste a real password, API token, cookie, or customer payload: replace them with
obviously fake values.

Expect an acknowledgement within a few working days. Published advisories name the fixed
plugin version, because the plugin is installed per version: a fix reaches users only through
a new release, never by republishing the same version.

## What the plugin promises

- Credentials are read from `~/.config/testy/plugin.env`, `TESTY_ENV_FILE`, a `.env` file next
  to the working directory, or the inherited environment. They are never accepted as command
  line arguments, never logged, and never returned by a tool: `testy_config` reports only
  presence, and error details are redacted by key name.
- The settings file is created with `0600` permissions, and `configure` prints the redacted
  content rather than the values.
- `TESTY_MCP_ACCESS=read` is enforced in the transport, not in prompt text: the catalog
  declares only `readOnlyHint` tools, a write tool called by name answers `read_only`, and a
  mutating request is refused before it leaves the process.
- Ordinary MCP traffic uses `TESTY_URL` and stops if `TESTY_DEV_URL` is set. Debug MCP
  requires both `--debug-dev` and `TESTY_DEV_URL`. The pin blocks other origins and
  redirects. Explicit CLI diagnostics (`doctor --live`, `configure --live`) probe the
  configured instance, respecting its pin. Operators must verify the actual host.
- Attachment binaries are described, never downloaded.
- Diagnostics go to stderr and contain the operation name, duration, status code, and attempt
  count — no URL, no request body, no cookie, no token.

## What it does not promise

- The plugin cannot protect a machine where the settings file is world-readable or where the
  same shell environment is shared with an untrusted process.
- `expected_version`, `expected_name`, and the membership snapshots in write tools detect drift
  between the read and the write. Testy offers no conditional request, so they are not a
  distributed lock: two writers on the same resource can both pass the check.
- A write whose response was lost is reported as an unknown outcome, not as a failed write. The
  plugin retries reads only; a write is never repeated automatically.
