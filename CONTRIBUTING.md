# Contributing to the testy plugin

The repository root is the plugin: skills, the `testy-mcp` package, and every host manifest
live here, so a contributor edits the shipped product rather than a copy of it. Read
`AGENTS.md` first — it carries the layout rules and the release procedure, and this file only
covers the day-to-day loop.

## Requirements

- `uv` on PATH. Every command below runs through it, and `--locked` keeps the resolved
  dependency set from drifting.
- Python 3.12 or 3.13. CI runs both.
- No Testy instance is needed for tests, lint, type checks, or the metadata gates: they all
  use stub sessions and a settings file that does not exist.

## The loop

```bash
# package suite (server, transport, service, public client)
uv run --project testy-mcp --locked --extra dev pytest testy-mcp/tests -q

# authoring gates for skills
uv run --project testy-mcp --locked --extra dev python -m pytest skills/testy-create-skill/tests -q

# lint and types, exactly as CI runs them (rule set: ruff.toml at the repository root)
uv run --project testy-mcp --locked --extra dev ruff check \
  testy-mcp/testy_mcp testy-mcp/tests scripts skills/testy-create-skill/scripts
(cd testy-mcp && uv run --locked --extra dev mypy)

# release metadata and the checkout catalog
uv run --project testy-mcp --locked python scripts/release_check.py
uv run --project testy-mcp --locked python scripts/catalog_smoke.py
```

Coverage is enforced at the measured baseline of 80 percent over `testy_mcp`:

```bash
uv run --project testy-mcp --locked --extra dev pytest testy-mcp/tests -q \
  --cov=testy_mcp --cov-report=term --cov-fail-under=80
```

A live check against a real stand is separate and needs credentials:

```bash
uv run --project testy-mcp --locked python \
  skills/testy-create-skill/scripts/mcp_smoke.py --repo-root .
```

Its settings file must live outside the repository; the runner refuses one that resolves
inside it.

## What goes where

- `testy-mcp/testy_mcp/server.py` — the MCP surface: catalog, schemas, dispatch, CLI.
- `testy-mcp/testy_mcp/_service.py` — Testy operations and their verification rules.
- `testy-mcp/testy_mcp/_transport.py` — HTTP, settings discovery, access mode, retries.
- `testy-mcp/testy_mcp/client.py` — the `TestyMcpClient` public client.
- `skills/<name>/SKILL.md` — shipping procedures. A new shipped skill goes through
  `/skill:testy-create-skill`, which extends the existing server surface instead of adding a
  second one.
- `scripts/` — the release-metadata and catalog gates that CI runs.

## Rules that the gates enforce

- Every tool is declared by `tool_definitions()`, dispatched by exactly one `TestyService`
  method, and wrapped by exactly one `TestyMcpClient` method.
- A write tool carries the annotations the catalog expects; `readOnlyHint` is the read-mode
  boundary, so a mutating tool without it would silently stay callable in `read`.
- A new or changed surface fails the authoring gate if its AST is unchanged against the base
  ref — a tool change must actually change the declaration.
- Versions move together: plugin version in `.claude-plugin/plugin.json`, `package.json`,
  `plugin.json`, `gemini-extension.json`, and the marketplace entry; package version in
  `testy-mcp/pyproject.toml` and `testy-mcp/uv.lock`. `scripts/release_check.py` is the
  gate, and every release adds its `CHANGELOG.md` entry in the same commit.
