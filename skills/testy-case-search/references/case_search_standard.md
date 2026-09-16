# Case Search Standard

Normative facts and report requirements for the `testy-case-search` skill. The procedure lives in `SKILL.md`; this file defines what the implementation relies on and what a valid report must contain.

## Verified Testy behavior

These facts define the implementation; do not re-derive them from inference:

- `testy_case_list` accepts `labels` as comma-separated names or IDs; names resolve to project label IDs and unknown names fail with `not_found`;
- several labels are combined as a **union (OR)**, so the filter cannot express "has this label and not that label"; select by one label and filter the returned `labels` of each case;
- `next_page` is a full URL, not a page number: increment the `page` argument and stop when `next_page` is empty;
- `page_size` is capped at `200`;
- a case payload has no author field; the creator comes from `testy_case_history`, where the entry with `action == "Created"` carries `user.username`;
- the current user is `TESTY_USERNAME`, which matches `user.username` in Testy history.

## Report standard

Report in Russian:

- the mode criterion actually applied, the project and suite scope queried, and the number of cases read with the probe label;
- matches as `TC-<id> | <suite id and name> | <case title>`, ordered by suite then ID, with the creator in `manual`;
- cases dropped because the current user created them, or an explicit statement that none were dropped;
- when the result is empty, the distribution of status labels among non-automated cases, so an empty answer is not confused with "nothing left".

Do not rank by guessed effort or business value. Present an automation order only as a suggestion and name its basis; when the project defines automation parity rules, consult its own guidance before proposing an order.

## Verification gates

- The output must show how many cases were read with the probe label and how many matched; a zero result is valid only with those counts.
- If Testy is unreachable or a label name is unknown, report the exact `TestyMcpError` code and message instead of an empty list.
- Without `TESTY_USERNAME` and without `--author`, the `manual` mode must fail with an explicit instruction to pass `--author` or `--include-mine`; never skip the author filter silently.
- Any exit code `2` from the script is a parameter contract violation: report the message and the resolved mode as-is, and re-run only after the user or the request supplies the missing parameter.
- Do not call a case unautomated from the label alone when the codebase cross-check found its binding ID (the decorator marker, `apply_decorator(...)` by default); report both facts.
- When the cross-check is skipped (no `tests/` tree under `--codebase`), state that in the report: skipped means candidates were not filtered by automation bindings, not that automation is absent.
