# Case Search Standard

Normative facts and report requirements for the `testy-case-search` skill. The procedure lives in `SKILL.md`; this file defines what the implementation relies on and what a valid report must contain.

## Verified Testy behavior

These facts define the implementation; do not re-derive them from inference:

- `testy_case_list` accepts `labels` as comma-separated names or IDs; names resolve to project label IDs and unknown names fail with `not_found`;
- label names belong to the project and are read from `testy_label_list`: no `status:` prefix is part of the contract, and the same role can carry a different name in another project. Resolve every name against the project dictionary before filtering;
- a label request that matches no name is an error, not an empty result: report the exact `not_found` code and its message instead of a zero count;
- several labels are combined as a **union (OR)**, so the filter cannot express "has this label and not that label"; select by one label and filter the returned `labels` of each case;
- `next_page` is a full URL, not a page number: increment the `page` argument and stop when `next_page` is empty;
- `page_size` is capped at `200`;
- a case payload has no author field; the creator comes from `testy_case_history`, where the entry with `action == "Created"` carries `user.username`;
- no tool returns the authenticated login, and a skill never reads `.env`, the home settings file, or environment variables: the current user's login is a request input.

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
- Do not call a case unautomated from the label alone when the codebase cross-check found its binding ID (the decorator marker, `apply_decorator(...)` by default); report both facts.
- `testy_automation_coverage` counts the share of cases carrying `auto_name`, while the binding scanner reads the codebase: report them as two separate facts and never merge them into one number.
- When the cross-check is skipped (`"tests_dir": false` from the bundled scanner), state that in the report: skipped means candidates were not filtered by automation bindings, not that automation is absent.
