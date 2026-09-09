---
name: testy-mock-info
description: Explain the active mock flow for one existing UI test, resolved by Testy case ID or test name. Use when a user asks what a mock replaces or which entities or metric values appear in the UI. Append `--rev` when the user also asks whether the mock follows the mock-service architecture.
---

# Mock Info

Use this skill to report the current mock data for exactly one existing UI test. Append `--rev` to also statically audit its implementation. Do not change tests, payloads, routes, or runtime while reporting.

This skill is repository-dependent by design: it inspects `framework_mocks/` profiles, `@mock_case(...)` builders, and UI tests. Run it inside the `sm-blogratings-uiautotests` checkout; outside the repository it cannot produce a report — say so instead of inventing mock data.

## Input

Accept one of:

- a numeric Testy case ID;
- an exact pytest test name;
- an exact pytest node.
- optional `--rev` after one of the inputs above.

Remove `--rev` before resolving the test. If the remaining input resolves to multiple test functions, ask the user to choose. Do not merge different test scenarios into one report.

## Required Context

Read:

- `AGENTS.md`
- `framework_mocks/AGENTS.md`
- `framework_mocks/docs/README.md`
- `framework_mocks/docs/usage.md`
- the resolved UI test;
- every referenced `@mock_case(...)` bundle builder;
- the builder's prepared payload and shared request helpers.

Read `tests/top/AGENTS.md` and `tests/top/README.md` when resolving a UI test under `tests/top/`.

When `--rev` is present, additionally read `framework_mocks/docs/scheme.md`, the resolved Page Object action, and every matching reusable payload owner under `framework_mocks/test_data/profiles/shared_payloads/`.

## Workflow

1. Resolve the test.
   - For a Testy ID, find the test through `@apply_decorator(..., <id>)`.
   - For a name, find the exact `def test_<name>` or exact pytest node.
   - Record its path, class, function, and parameterization.

2. Read all `@mock_case(key=..., case_id=...)` decorators on that test.
   - Resolve each `case_id` to its `MockBundle` builder.
   - Include data-only bundles as well as browser-route bundles.
   - If no `@mock_case` exists, state that the test uses no `framework_mocks` scenario and stop.

3. Build the user-facing scenario timeline before describing technical routes.
   - Read fixture-owned navigation and test actions in execution order. Include a fixture as a timeline step only when it establishes the page or UI state used by the test.
   - Do not describe a browser-route replacement as preparation when the route is first requested by a later user action. In that action's step, state the visible owner, the exact entity, which visible scenario value is supplied there, and the assertion made immediately afterwards. Preparation may name only the entry page and state available before the test body acts.
   - Keep the visible assertion exact: do not say that a hint, metric, link, or other value is checked in a step unless the resolved test actually asserts it there. If the test first asserts only an icon in the search row, report only that icon; report its hint later only if the test reads that hint.
   - For a parameterized test whose parameter selects a repeated UI block, state the exact parameter name and value, then name the one block that is wholly prepared for that parameter. Use the explicit form: `При параметре <name>=<value> целиком подменяется блок «<name>» из <N> карточек.` Do not write only that a parameter "selects one of the blocks".
   - When different parameter values activate different blocks, describe them as separate conditional branches. Do not imply that all alternatives are prepared in one test invocation, and do not list an alternative block under the active parameter.
   - For every action, name the visible UI owner, the exact scenario card/entity used by that action, and the expected visible outcome or assertion.
   - When a full repeated block is a scenario target, explicitly call the block—not one of its cards—the scenario target. In the user action that first loads or displays this block, list every prepared card with visible name, ID, and the values relevant to this test. Do not bury this list only in the technical payload section or move it into preparation before that action occurs.
   - For every wholly prepared repeated block, name its shared payload owner. State whether the current profile reuses that common object unchanged or extends it. When it extends it, name the exact builder or payload helper and enumerate the cards or fields added to the common object; when no such change is present in the current code or diff, say that its historical modification status is not established rather than inferring one.
   - Do not report a scenario that starts from a common full block merely as “the whole block is replaced”. In the same branch, explicitly state the scenario delta: every card and field changed after the common object is copied, including metric counters. Say both facts together—complete container replacement and the changed fields of the named card.
   - When the test clicks or opens one card, state which prepared card is used and which blog, page, or link must open afterwards. Resolve a default card number from the actual prepared order or a current observed request; do not guess from an arbitrary payload declaration order.
   - List metrics, links, statuses, and counts beside the step that displays or asserts them. Omit prepared fields that neither affect the visible scenario nor are asserted by the test.
   - Do not present background HTTP requests or framework internals as user actions.

4. Trace every registered route and prepared fixture value.
   - Identify the endpoint or fixture contract.
   - Identify the strategy: `live-overlay`, `prepared-subset`, or `full-replacement`.
   - Separate target entities from real data that remains untouched.
   - For chained routes such as IDs followed by `blogs/get-by-ids`, follow the IDs into the returned prepared cards.

5. When `--rev` is present, audit the scenario target before describing route data.
   - Trace the assertion through its Page Object to the nearest UI container required for the behavior.
   - Record whether this container contains repeated cards, rows, accounts, or other child entities.
   - If the test enters or acts on an unspecified/default child of a repeated container, or the container itself may be absent, undersized, reordered, or filled with live neighbours, treat the whole container as the scenario target.
   - In the audit conclusion, state unambiguously whether the target is the whole repeated container or one explicitly identified child. When the whole container is targeted, say that every listed card belongs to that prepared block and is not an independently substituted arbitrary card.
   - A route that only inserts or overlays one arbitrary child is a finding when the full container is required to make the action deterministic. It is acceptable only when the test explicitly identifies one child and the rest of the container is not a behavioral dependency.
   - For a repeated target container, verify that the parent response and child-card response describe the same complete set of target IDs. Confirm that the child response preserves the request order and that incomplete, mixed, unknown, and empty requests use the documented fallback behavior.
   - Audit prepared-card provenance before accepting a repeated block. Search `shared_payloads/` for the reusable owner of the same UI block and compare its full card shape with the profile's current cards. A profile-local independent card list is a finding when the test verifies UI behavior rather than a named business correspondence between the parent and its children.
   - When a common payload exists, verify that the profile obtains an isolated copy from that owner and changes only scenario-specific fields. State the exact fields or cards changed by the profile. A mutation of the shared source object, omission of UI-required fields from a local replacement, or inclusion of the source parent among prepared children without a scenario need is a finding.
   - Confirm that every route required by the behavior has `min_hits` or an equivalent required-hit check. Confirm that the real frontend document and unrelated endpoints remain real.

### Shared Payload Quality Gate (`--rev`)

Run this gate for every wholly prepared repeated UI block before concluding that its mock implementation is correct. Record every item as `pass` or `fail` in the report. The gate passes only when every applicable item passes; a `fail` is an audit finding, even if the UI test passes.

1. **Owner reuse** — a matching reusable payload owner in `shared_payloads/` is identified and reused. A profile-local complete card list fails this gate unless the test explicitly verifies a different business correspondence between the parent and child cards.
2. **Isolated extension** — the profile receives a fresh copy from the shared owner and applies only its scenario delta. Mutating the shared source object, replacing its cards with a local copy, or changing unrelated fields fails this gate.
3. **UI-complete cards** — every card retains the fields required by the real UI, including avatar/image fields and every displayed metric representation. Comparing only IDs or assertion fields is insufficient.
4. **Visible collection integrity** — the prepared parent IDs, child response IDs, and visible child collection match in intent and order. A source parent that the frontend filters out, duplicate IDs, or hidden incomplete cards fail this gate unless the testcase explicitly requires that behavior.
5. **Route proof** — a focused contract test drives the parent IDs into the child route, proves order-preserving prepared-subset behavior, proves fallback for mixed or unknown IDs, and proves required route hits.
6. **Asserted-field delta** — when a scenario reads or verifies card values, its helper explicitly replaces every such value on an isolated copy of the shared payload. Passing only because base values happen to be suitable fails this gate.

For a block without a reusable shared owner, state `not-applicable` only after searching the matching `shared_payloads/` area and explaining why the block has an explicit owner-specific business contract. Do not use `not-applicable` merely because the profile already has a local payload.

6. Extract only factual values from the current payload.
   - Before listing mock data, summarize in one sentence the user-facing behavior the test verifies, derived from its intent, actions, and assertions. Do not mention mocks, prepared data, payloads, fixtures, or other test implementation details in this sentence.
   - List every mocked entity by visible name and ID.
   - For every prepared card, list its ID and visible name. If the card response also supplies fields inside the card, list only the mocked fields that affect its UI, with their exact prepared values (for example, URL, status, count, or metrics).
   - For metric blocks, list each UI metric as:
     `Название метрики: <отображаемое mock-значение> + tooltip <точное значение>`.
   - Obtain the displayed compact value from a current frontend observation or an established repository formatter. Do not guess rounding or suffixes.
   - Obtain the tooltip value from current UI evidence when available. If it has not been observed, label it as the exact prepared API value instead of claiming that it is rendered text.
   - Include related data needed by the scenario, such as account names, counts, links, statuses, and card order.

7. Preserve targeted-mock semantics in the report.
   - For `live-overlay`, name only changed fields and explicitly say that non-target fields remain live.
   - For `prepared-subset`, state that only requests containing the prepared IDs are intercepted and that unknown or mixed ID requests remain live.
   - For `full-replacement`, name the precise request and why its whole response is a scenario target.
   - Never describe the whole page as mocked unless the bundle actually replaces every page response.

8. Report in Russian in the following step-by-step structure:

```markdown
### TC-<id> — <Testy case title>

**Тест проверяет:** <brief description of behavior under test, without mentioning mocks>.

**Профиль подмен:** `<key>/<case_id>`

---

**Подготовка:** <fixture-owned page entry, which blogs are used, and the visible page state it establishes>.
- <list of what is NOT mocked: blog IDs, headers, metrics, etc.>
- <list of which blocks ARE mocked, if applicable>

**Итерация N — <block name> (blog ID, «blog name»)**

**Подготовка итерации:**
- <navigation back to the page if needed, or "страница уже открыта">

**Шаг N.M:** <test action description>
- **Подменяются данные:** <which UI block is fully or partially replaced>
  - `<endpoint>` — `<strategy>`; <what exactly is returned, how many cards>
  - Источник: `<payload path>:<line>`
- **Остаётся реальным:** <what remains live on this step>
- **Ожидаемый результат:** <what the user sees on screen, which mock values are displayed, and what is asserted>

**Шаг N.M+1:** <next action>
- **Подменяются данные:** <same or different mock details>
- **Остаётся реальным:** <what remains live>

**Что остаётся реальным на всём протяжении теста:**
- <list of non-target requests, fields, or entities>
```

When `--rev` is present, append after the timeline:

```markdown
**Shared Payload Quality Gate (<which block>):**

1. **Owner reuse** — <pass/fail + evidence>
2. **Isolated extension** — <pass/fail + exact scenario delta>
3. **UI-complete cards** — <pass/fail + avatar and metric-field evidence>
4. **Visible collection integrity** — <pass/fail + IDs/order evidence>
5. **Route proof** — <pass/fail + focused contract-test evidence>
6. **Asserted-field delta** — <pass/fail + every checked field set by the local delta>

**Итог:** <подмена соответствует контракту / найдено несоответствие>
```

### Report structure rules

- Start with the Testy case ID and title as a level-3 markdown heading (`### TC-<id> — <title>`).
- Always write blog IDs with the blog name in parentheses: `65166740 («Дима Масленников»)`. Never use a blog ID without the name.
- Separate preparation from timeline steps. Подготовка describes the fixture-entry state and what is globally mocked or not. It does not list every route.
- Each iteration (loop body, parametrized variant, or sequential block) starts with an `Итерация N` heading.
- If the iteration needs navigation back to the page (e.g. after a previous iteration left the page), state it in `Подготовка итерации`. If the page is already on the correct state, say `страница уже открыта фикстурой, дополнительная навигация не требуется`.
- Map each `allure.step(...)` in the test to one `Шаг N.M` in the report.
- After each шаг, state:
  - `Подменяются данные:` — which endpoint, strategy, and payload source. Describe the mocked block in user-visible terms first, then list the technical route.
  - `Остаётся реальным:` — what is not mocked at this step.
- If a шаг does not trigger any new mock request (e.g. clicking "Скрыть" after data is already loaded), write `Ничего не подменяется: работа с уже загруженными данными`.
- Every шаг must end with `Ожидаемый результат:` — describe what the user sees on screen, which mock values are displayed, and what the test asserts. When the step relies on mocked data, say which part of the expected display comes from the mock. When the step works with real data, say that the assertion is on real data.
- When a mock is active across multiple шагов (e.g. browser-context mocks persist after navigation), repeat the fact that the same mock is still active rather than leaving it implicit.
- End the timeline with `Что остаётся реальным на всём протяжении теста:` — a global summary of non-target entities.
- When `--rev` is present, append the Quality Gate section per affected block. Use the same format as the existing Shared Payload Quality Gate specification.
- Keep the timeline in Russian, technical terms in English only when there is no established Russian equivalent (endpoint paths, strategy names).

## Verification

- Re-read every payload function used in the report after resolving the test.
- When a pytest command yields a `session_id`, poll that same process until it returns an `exit_code`; do not infer a result from partial output.
- For a user request to verify the rendered compact or tooltip values, run the exact test with `--mocks --headless` first. Use `run-test-headed` only when the user asks to observe the browser.

When `--rev` is present:

- Confirm that card IDs from a parent route match the cards returned by the child route.
- Re-read the resolved Page Object action when determining whether a repeated container or only one explicit child is the scenario target.
- State an audit finding when an implementation violates the targeted-mock contract, even if the exact UI test currently passes.
