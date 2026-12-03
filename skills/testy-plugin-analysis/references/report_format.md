# Report Format

The analysis is only as good as the gap it admits. This file fixes the finding classes, the confidence rules, the redaction rules, and the exact report and package shapes.

## Finding classes

| Class | Use when the evidence shows |
| --- | --- |
| `plugin_defect` | the MCP server, transport, or service returned a wrong result, contradicted its schema, or failed its own safety contract |
| `skill_gap` | a shipped skill's instructions omit a case the session needed, or send the agent into a wasteful or unsafe path |
| `doc_gap` | a tool description or schema omits a fact the agent had to discover by trial and error |
| `host_limitation` | the host, not the plugin, removed a capability the task needed |
| `testy_limitation` | Testy returned a permission, validation, or data condition the plugin cannot fix |
| `unverified_change` | the session used a plugin or skill version that differs from the checkout under analysis |
| `insufficient_data` | the source inventory cannot support any stronger class |

Do not invent a class for an observation. If no class fits, use `insufficient_data` and name the evidence it would take.

## Confidence

| Level | Rule |
| --- | --- |
| `high` | the event stream shows the cause and the checkout code or skill text confirms it |
| `medium` | the event stream shows the pattern, but one source (result, transcript, or version) is missing |
| `low` | a single event or a heuristic count supports a hypothesis and no source contradicts it |

A high-confidence finding names at least one event id and one concrete file, symbol, or skill section. A count alone is never high confidence.

## Evidence rules

- Cite `events.jsonl` line ids or `call_id` values, not "the session".
- Quote only the minimum text needed; quote after redaction.
- Distinguish the observation, the hypothesis, and the confirmed cause in the finding body.
- A negative finding ("the plugin never did X") requires a complete window and a complete source; otherwise say "not observed in this source" and keep the gap.
- A repeat or a retry is not a defect until the surrounding events explain why it happened.

## Redaction

Redact before writing or quoting:

- keys matching `token`, `secret`, `password`, `passwd`, `authorization`, `api_key`, `apikey`, `cookie`, `credential`, `private_key`, `session_key`, case-insensitively;
- URL userinfo between `//` and `@`;
- any value the caller marks sensitive.

Redaction is best effort. The package carries `redactions` counts and the developer reviews it before sharing. Never include a raw transcript, a credential, a raw Home path, or a full tool payload in `report.md`.

## Package shape

The caller-named output directory contains exactly these files:

| File | Content |
| --- | --- |
| `manifest.json` | format version, generated_at, session, focus, window, one source row per adapter, checkout and installed versions, redaction counts, script versions |
| `events.jsonl` | one normalized event per line, redacted |
| `summary.json` | counts, error rates, repeats, retries, unsupported calls, `mcp_tools` (Testy MCP calls, including those issued as host shell commands), coverage |
| `report.md` | the rendered report described below |

`manifest.json`:

```json
{
  "format_version": 1,
  "generated_at": "ISO-8601",
  "session": {"id": "...", "host": "...", "host_version": "..."},
  "focus": "mcp|skills|both",
  "window": {"turns": null, "since": null, "until": null},
  "sources": [
    {"kind": "host_session", "locator": "...", "status": "available|partial|unavailable|not_requested", "guarantees": "...", "limits": "..."}
  ],
  "versions": {"checkout": "...", "plugin": "...", "package": "...", "installed_plugin": "..."},
  "redactions": {"events": 0, "fields": 0},
  "scripts": {"normalize_events": "...", "summarize_events": "..."}
}
```

`events.jsonl` record:

```json
{"event": 1, "source": "...", "session": "...", "turn": null, "time": null, "kind": "message|tool_call|tool_result|error", "tool": null, "call_id": null, "outcome": "success|error|unknown", "duration_ms": null, "args": {}, "result_chars": null, "evidence": "file:line"}
```

`report.md`:

```
# Testy Plugin Analysis

Status: complete | partial | blocked
Session: ...
Focus: ...
Window: ...

## Sources

| Source | Status | Guarantees | Limits |

## Facts

- ...

## Findings

### F1 — <class> — <confidence>

Observation: ...
Hypothesis: ...
Confirmed cause: ...
Evidence: event 12, event 14, path/to/file.py:120
Proposed change: ...

## Gaps

- ...

## Next

- ...
```

A `blocked` run writes no package and returns the blocked object from `## Output`.
