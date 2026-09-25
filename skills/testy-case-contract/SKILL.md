---
name: testy-case-contract
description: Shipped by the testy plugin and needs its MCP server. The canonical Testy case contract for Testy-linked autotests: case JSON fields and their authoring meaning, the status label lifecycle, the canonical Testy links, and the offline-snapshot envelope returned by testy_case_snapshot. Use when interpreting a Testy case, authoring or reviewing a Testy-linked autotest, or making an offline case copy.
compatibility: Requires the testy plugin: its MCP server provides the case read and snapshot tools this skill uses.
---

# Testy Case Contract

The single source of truth for reading a Testy case and for copying one offline. This skill owns the case field meanings, the status label lifecycle, the canonical links, and the snapshot envelope: never restate them in a consuming repository or in another skill, and never invent a parallel shape.

## Input

| Input | Value |
| --- | --- |
| case payload | a Testy case read with `testy_case_get`, or one another stage already loaded |
| `case_id` | the Testy testcase being interpreted, or copied offline |

## Required Context

Read `references/case_contract.md` before interpreting any case payload. It is normative: the field list, the author-signal mapping, the `is_steps` rule, the label lifecycle, the canonical links, and the snapshot envelope all live there.

## Testy access

Read the connection context with `testy_config` before the first call. If `configured` is `false`, name the returned `settings_template` and tell the user to fill `TESTY_URL` and `TESTY_PROJECT_ID` there, then stop. Agent-side Testy access is this plugin only: never call Testy HTTP endpoints, never read `.env`, the home settings file, or environment variables, and never use a Testy client, script, or cache owned by the consuming repository.

- `testy_case_get` — read the live case this skill interprets;
- `testy_case_snapshot` — the only producer of the offline-snapshot envelope.

There is no fallback transport and no fallback producer. When `testy_config` reports `configured: false`, or a tool call fails, is unavailable, or returns an error, report that exact failure immediately and stop: never substitute another transport, another client, a stale snapshot, or a hand-built payload for the read.

### Контракт записи

Порядок изменения существующего кейса: `create` → свежий `read` → `update` → `archive` / `restore` → `delete`. Перед каждой записью существующего кейса заново прочитай его, возьми актуальный `version` или `current_version` и передай его как `expected_version`; не используй токен из старого снапшота. Для операций с подтверждением поле `confirmation` равно идентификатору объекта.

`attributes` в `testy_case_update` заменяется целиком, а не сливается с прежним словарём: сначала прочитай текущие атрибуты и передай полный новый словарь. Удаление шага через `step_patches` с `remove: true` требует `confirmation`, равного `case_id`, и актуального `expected_version`.

## Workflow

1. Read `references/case_contract.md`.
2. Read the case with `testy_case_get`, or accept a case payload another stage already loaded.
3. Interpret its fields against the contract: `name` is the case meaning and the autotest function name; `setup` and `description` are preconditions; `steps[].scenario` are actions; `steps[].expected` are expected results; `attributes` are parameters and test data.
4. For an offline copy, call `testy_case_snapshot` and save its JSON verbatim.

## Output

The interpretation of the case against `references/case_contract.md`: the field meanings actually used, the normalized steps, and — for an offline copy — the snapshot envelope saved verbatim. Never a second shape, never a recomputed envelope, and never a link other than the canonical ones.

## Rules

- Never restate case fields, the label lifecycle, or the snapshot envelope outside `references/case_contract.md`; point to this skill instead.
- A snapshot is offline evidence only: it proves nothing about current parity, coverage, or metadata, so never present it as current state.
- Metadata writes belong to `testy-autotest-metadata`; this skill only reads and describes the lifecycle.
- Never hand-build the snapshot envelope and never recompute `fetched_at`; the tool records the real fetch time.
- A consuming repository has no second producer of the envelope and no second read path: when `testy_case_snapshot` or `testy_case_get` is unavailable, report the failure and stop instead of generating the file some other way.
- Never present `/cases/<case_id>/` as a user-facing link; use the canonical links from the contract.

## Related Sources

- `references/case_contract.md`
- the plugin's own `README.md` (plugin installation, settings chain, and Testy credentials)
- `testy-autotest-metadata` — the sole owner of the `auto_name` and status-label write
- `testy-case-search` — finds cases by mode and reports their IDs
- `testy-manual-review` — reviews manual case quality against the same case payload
