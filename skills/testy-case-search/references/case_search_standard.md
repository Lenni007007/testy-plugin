# Case Search Standard

Normative facts and report requirements for the `testy-case-search` skill. The procedure lives in `SKILL.md`; this file defines what the implementation relies on and what a valid report must contain.

## Verified Testy behavior

These facts define the implementation; do not re-derive them from inference:

- `testy_label_list` returns the complete project-scoped `id`/`name` dictionary; resolve lifecycle roles with only these controlled candidate spellings: `manual_unreviewed` = `new` or `status:new`, `reviewed` = `rev` or `status:rev`, `automation` = `auto` or `status:auto`. Normalize only `str(name).strip().casefold()`.
- Every requested role must match exactly one dictionary entry. Zero matches fail with `not_found`; multiple matches fail with `ambiguous`; neither case is an empty result and the resolver never chooses a first or last match.
- Pass the actual uniquely resolved project label name to `testy_case_list`, and report the resolved `{id,name}` entries as `labels_resolved`. A name or numeric `id` from another project is unknown in the selected project and fails with `not_found` before any case lookup, so an absent id is never a silently empty page.
- several labels are combined as a **union (OR)**, so the filter cannot express "has this label and not that label"; select by one label and filter the returned `labels` of each case;
- pagination depends on the mode: the plain case list is upstream, so `next_page` is a full URL and the scan stops when it is empty; a list sliced locally for `search_case_insensitive` or `archived_only` returns `next_page` as the next page number, so repeat the same filters with that number and stop on `null`;
- `page_size` is capped at `200`, but a full case payload is large: one page of 200 cases with long text
  reached about 565 KB. When the host mounts the tools as shell commands and folds a large stdout, the
  truncation notice lands inside the JSON and parsing fails. Read cases in small pages (about 20) with the
  `fields` projection, or through the native MCP call rather than a shell command; a parse error caused by
  a folded payload is a reading defect, not an empty or failed result;
- a case payload has no author field; the creator comes from `testy_case_history`, where the entry with `action == "Created"` carries `user.username`;
- no tool returns the authenticated login, and a skill never reads `.env`, the home settings file, or environment variables: the current user's login is a request input.
- `search` по умолчанию сопоставляет имя регистрозависимо; `search_case_insensitive=true` включает Unicode-регистронезависимое сопоставление и нормализацию `ё`/`е` с сохранением пагинации;
- `is_archive=true` включает активные и архивные кейсы в выборку, а `archived_only=true` оставляет только архивные и возвращает корректный `total` этой области;
- `testy_case_list` сортирует выдачу по `id`; для раздельных active/archive результатов нужно выполнить два запроса, потому что `is_archive` не является фильтром только архивных кейсов;
- Для пустого результата по имени достаточно независимого запроса в другой архивной области и, при необходимости контекста размера проекта, одного `testy_case_stats`; перебор регистра, синонимов и контрольных подстрок не является проверкой запроса и не выполняется.
- `meta.filters` возвращает эхо применённых `search`, `search_case_insensitive`, нормализованной строки и флагов архивной области; по этому эху не нужны диагностические контрольные запросы;

## Report standard

Report in Russian:

- the mode criterion actually applied — in the project-label mode the requested name and the label ID it resolved to — the project and suite scope queried, and the number of cases read with the probe label;
- matches as `TC-<id> | <suite id and name> | <case title>`, ordered by suite then ID, with the creator in `manual`;
- cases dropped because the current user created them, or an explicit statement that none were dropped;
- when the result is empty, the distribution of the project's labels among the cases read, so an empty answer is not confused with "nothing left".

Do not rank by guessed effort or business value. Present an automation order only as a suggestion and name its basis; when the project defines automation parity rules, consult its own guidance before proposing an order.

## Verification gates

- The output must show how many cases were read with the probe label and how many matched; a zero result is valid only with those counts and, in the project-label mode, the label ID the requested name resolved to.
- If Testy is unreachable or a label name is unknown, report the exact `TestyMcpError` code and message instead of an empty list.
- In `manual` without `--include-mine`, a missing current-user login stops the run with an explicit request for it; never skip the author filter silently.
- An ambiguous request — no mode, both suite forms, an author or `--include-mine` in `auto` — is refused with the exact missing input named; never substitute a default and never guess.
- Do not call a case unautomated from its label alone when a confirmed codebase cross-check found its binding ID; exclude that candidate and report the binding/label mismatch. Never assume a default binding marker.
- `testy_automation_coverage` counts the share of cases carrying `auto_name`, while the binding scanner reads numeric case IDs from the codebase: report them as separate facts and never merge them into one number. The scanner does not verify exact `auto_name` parity.
- If the optional cross-check is skipped because the codebase, supported `<codebase>/tests/**/*.py` layout, source completeness, numeric ID form, or marker could not be confirmed, state the reason and checked scope. Do not treat `tests_dir: false`, an unsupported or unconfirmed marker, incomplete source, or an empty `case_ids` result as evidence that no autotest exists.
