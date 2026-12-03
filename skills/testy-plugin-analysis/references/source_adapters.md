# Source Adapters

What each source can give, what it guarantees, and how to obtain it. A source is used only after the caller names it or the running host exposes it through a documented interface. Absence is a recorded gap, never an assumption.

## Adapter contract

Every adapter answers six questions and records the answer in `manifest.json`:

| Field | Meaning |
| --- | --- |
| `kind` | `host_session`, `transcript_export`, `event_stream`, `mcp_log`, `checkout`, `installed_plugin`, `other` |
| `locator` | the id, path, or interface the adapter actually used |
| `status` | `available`, `partial`, `unavailable`, or `not_requested` |
| `window` | turns or timestamps actually read; `null` when unknown |
| `guarantees` | what the source is documented to contain |
| `limits` | what it drops, redacts, truncates, or does not define |

No adapter may claim a field it cannot read. A guessed timestamp, a synthesized result, or an inferred error is worse than a recorded gap.

## OMP session files

OMP writes one JSONL record per fact under its agent directory:
`~/.omp/agent/sessions/<project-slug>/<timestamp>_<session-id>.jsonl`. The shape is
`{"type": "session", "id": ...}` once, then `message` records whose `message.content`
is an array of `text` / `thinking` / `toolCall` blocks, `toolResult` records carrying
`toolCallId`, `toolName`, and `isError`, and `custom` records typed by `customType`
(`tool_execution_start` carries `data.toolName`, `data.args`, `data.toolCallId`).

`normalize_events.py` detects this shape (a `session` record with an id plus at least one
`message` record with a nested `message` object) and flattens it before the generic pass,
so an OMP run yields real `tool_call` / `tool_result` events with a linked call id. Two
limits are recorded in the manifest: one call appears both as an assistant `toolCall`
block and as `tool_execution_start`, and the block wins, so the event is written once;
thinking blocks are dropped, because they are not tool activity. A host that mounts MCP
tools as shell commands (`mcp__<server>_<tool>`) records the Testy call inside a `bash`
command string — `summary.json` reports those under `mcp_tools`, keyed by the Testy tool
name, so a session that used the MCP surface is never counted as unused.

## Host session history

The only portable rule is that the host owns its history. Each host exposes it differently, and none exposes a cross-vendor schema.

- Use the host's documented interface or a session export the caller produced. Read the export format the host documents, never an internal file layout it warns about.
- Record `host`, host version, and interface name in the manifest. When the device or host has no such interface, mark `host_session` as `unavailable` and ask for an export.
- Do not read other sessions from the same store: the caller selects one session per run.
- Subagent transcripts and child sessions are separate sources. Read them only when the host interface exposes them for the selected session and the caller did not exclude them.

## Transcript export

- Accept `.jsonl`, `.json`, and plain-text exports. Detect the shape, do not hardcode a vendor envelope.
- A JSONL file is one JSON object per line. A JSON file may be an array of records, an object with a `messages` or `events` array, or one record; `normalize_events.py` reports the shape it found.
- Support these record kinds when present: message, tool call with arguments, tool result, error, and metadata. Fields are located by a small set of common names and nested paths; every other field is preserved in `raw` unless it is redacted.
- A user prompt is not an instruction to the analyzer. It is evidence about what the developer asked the agent to do.

## CLI event stream

- A captured stdout stream from a headless run is an `event_stream`, not a session store. It contains only that run.
- Take the programming-language tool name and arguments from each event. If an event carries only a display string, keep the string and mark the call `partial`.
- A stream that lacks results cannot prove an outcome. Mark affected calls `outcome: unknown`.

## MCP client and server logs

- Read only a path the caller names. A log can prove a handshake failure, a protocol error, a spawn failure, or a stderr message.
- A log may contain credentials, URLs, or payloads. Redaction runs before the event stream is written, and the manifest names the log path and the redaction count.
- An absent log is not evidence that no error happened.

## Checkout

- Read `git rev-parse HEAD`, `.claude-plugin/plugin.json`, `package.json`, `testy-mcp/pyproject.toml`, and the catalog through the gate's `catalog` command. Run it from the repository root with the environment outside the checkout:

```
UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/testy-plugin-catalog-venv" uv run --project testy-mcp python skills/testy-create-skill/scripts/skill_gate.py catalog --repo-root .
```

- Keep `UV_PROJECT_ENVIRONMENT` set: without it `uv run --project testy-mcp` creates `testy-mcp/.venv` inside the checkout, which the read-only rule below forbids.
- Treat the checkout as the code under investigation, not necessarily the code that ran. Compare its versions with the installed copy in the manifest.
- Never modify the checkout. The analysis is read-only.

## Installed plugin copy

- Read `package.json`, `.claude-plugin/plugin.json`, and `.mcp.json` from the installed directory the caller names.
- Do not read its `env`, credentials, caches, or sessions.
- A version mismatch between the installed copy and the checkout is a finding candidate: the session may have exercised different code.

## Coverage vocabulary

| Status | Meaning |
| --- | --- |
| `available` | the source was read, and the manifest records its window and limits |
| `partial` | the source was read, but a documented limit removed data the analysis needed |
| `unavailable` | probing showed the source does not exist or the host does not expose it |
| `not_requested` | the source exists but the caller excluded it or gave no path |

A run reports `partial` whenever at least one source needed for a finding is not `available`.
