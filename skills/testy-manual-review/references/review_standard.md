# Manual Case Review Standard

Review standard for manual Testy cases before their automation or execution planning. It applies established test-design techniques and is not a certification checklist: apply a technique only when the feature and its risk make it relevant.

The reviewer decides whether a case states one reproducible user-visible behavior, supplies sufficient execution context, and produces an observable result. Review the current case body together with its history and plan-test comments.

This standard is general. Apply local conventions only when they are confirmed by instructions available for the project being reviewed. A project calibration supplied with the skill or by the caller is such confirmation; it never overrides the current case body, the severity scale, or the output format.

## Rules

### Source precedence

1. Treat the current case title, setup, steps, expected results, attributes, and attachments as the formal test specification.
2. Use history and plan-test comments as context for intent, accepted exceptions, or pending changes.
3. When a comment or history entry conflicts with the current case body, report the conflict as a question for the owner. Do not silently replace the current specification with an inferred interpretation.

### Test intent and scope

4. Require a title that names the user-visible behavior and meaningful condition under test, not an implementation task or a generic action.
5. Require one coherent behavior per case. Report independently verifiable flows, unrelated variants, or mutually exclusive goals combined in one case.
6. Report the case's actual labels as read-only context. List the labels exactly as they are stored; do not assess whether they fit the case, do not compare them with the codebase, and do not propose changes to labels, attributes, `auto_name`, or any other metadata. The label list is informational and does not affect the review verdict.
7. Report duplicate coverage only when another case in the reviewed plan proves the same preconditions, action, and expected result. Similar feature area or wording alone is not duplication evidence.

### Preconditions and data

8. Require setup to identify every actor, permission, environment state, and data condition that changes the scenario result.
   - Setup states the scenario result conditions, not the executor's tooling: browser DevTools, the network inspector, console, or any other debugging tool the tester opens on demand are technical details and MUST NOT appear in setup. When an expected result needs a wire observation, phrase it as the observable fact to verify (for example «в запросе фильтрации передан …»), leaving tool choice to the executor. A data or state condition the case cannot verify without (for example a value selected via API) still belongs in setup.
9. Require test data to be stable or to specify a repeatable selection rule. Do not accept references such as "any suitable entity" when suitability affects the result and is not defined.
   - When the expected result depends on data — existence of entities, a non-empty intersection of filters, specific values — the case MUST declare a setup that either guarantees the data or defines a selection rule, and MUST state the expected behavior when the data is absent (for example an empty intersection).
   - A data-dependent case without a setup is a `P1` finding: without data the case can pass trivially and is not repeatable on another environment.
10. Require prerequisites created or changed by the scenario to have an explicit cleanup condition when their persistence can affect a later run.
11. Treat optional data, illustrative values, and external dependencies as a finding only when they make a result non-reproducible or ambiguous.

### Steps and expected results

12. Require each step to express one user or system action in an executable order. Split only genuinely independent actions; do not require artificial micro-steps.
    - Actions are written as infinitive verbs answering «что сделать?»: «Убедиться, что…», «Проверить…», «Нажать…», «Ввести…», «Выбрать…». The infinitive is used («убедиться», «нажать») — not the imperative («убедись», «нажми») and not noun-phrase or descriptive forms («Проверка…», «Отображение…», «Просмотр…», «Переход…»).
    - The step name is a short phrase without duplicating the action text verbatim; when authoring a new case from scratch, omit a trailing period in the step name, while an existing case with a period is left as written (rule 50).
    - A scenario with several actions is a numbered list: one action per line with the «1. », «2. », … markers, in executable order. A single-action scenario stays one plain line.
    - A repetition step («Повторить шаги 1–2 для каждого параметра из атрибута») is a step like any other: it must still carry its own expected result.
13. Require expected results to be observable and falsifiable. Reject outcomes such as "works correctly", "everything is displayed", or "successful" without a visible condition, state change, message, or data rule.
    - Every step MUST have a non-empty expected result; an empty expected is a `P1` defect regardless of how obvious the outcome seems.
    - Check that action and expected fields are not swapped: an expected outcome written into the action field while the expected field is empty is a `P1` defect.
    - Reject a generic outcome for a specific action: require the concrete visible condition — which rows remain, how the counter changed.
14. Require the expected result to state scope when plural entities, values, rows, cards, or options are involved. Do not infer that checking one item proves a group-wide outcome.
15. Require the wording of expected results to match the preceding action and declared preconditions. Report missing, contradictory, or unreachable results.
16. For negative and boundary cases, require the invalid condition or boundary and the intended system response. Do not accept a negative case that only repeats the happy-path result.
17. Keep UI navigation as setup when it is not itself the behavior under test. Retain it as a test step when the transition, redirect, access control, or state preservation is the stated subject.

### Test-design coverage

18. Select test-design techniques from the feature's behavior and risk. Do not require every technique for every case or inflate the suite with mechanically similar cases.
19. For input domains with distinct valid or invalid categories, apply equivalence partitioning. Require coverage of every behaviorally different valid and invalid partition, with a representative value or a reproducible selection rule.
    - Partitions must not overlap and must be non-empty.
    - 100% coverage means every identified partition — including invalid ones — is exercised by at least one test case.
    - With several input sets, each partition of each set is covered at least once (each-choice coverage); combinations of partitions are not required.
20. For ordered limits such as numeric ranges, dates, length limits, page boundaries, quotas, and thresholds, apply boundary value analysis. Require coverage at the boundary and on the behaviorally different side of it; do not accept only a typical in-range value.
    - The technique applies to ordered partitions; the boundary values are the minimum and maximum of a partition.
    - The minimum requirement is 2-value analysis: the boundary value and its closest neighbor in the adjacent partition.
    - For critical boundaries (money, permissions, data loss) use 3-value analysis: the boundary value and both its neighbors.
21. For outcomes controlled by two or more business conditions, permissions, flags, or rules, apply decision-table thinking. Require coverage of meaningful allowed and prohibited combinations; do not demand the full Cartesian product when combinations cannot change the result.
    - The coverage items are the columns with feasible condition combinations; 100% coverage means every such column is exercised.
    - Infeasible combinations may be removed and columns merged when a condition does not affect the outcome, but the simplification must be recorded.
    - When the number of rules grows exponentially, a minimized table or a risk-based subset is acceptable.
22. For lifecycle, workflow, or status-driven behavior, apply state-transition testing. Require an initial state, the trigger, the resulting state, and relevant invalid or repeated transitions.
    - Three coverage criteria, in increasing strength: all states; all valid transitions (the primary criterion); all transitions — valid ones plus an attempt at each invalid one.
    - One invalid transition is attempted per test case, so that one defect does not mask another.
    - The all-transitions criterion is the minimum for critical behavior.
23. For a feature with several independent parameters whose interactions can change behavior, require combinatorial coverage such as pairwise selection or a documented risk-based subset. Do not label a case deficient merely because it does not enumerate every combination.
24. For a critical user journey, apply use-case coverage: identify the actor, goal, starting condition, successful outcome, and relevant alternative or failure path.
25. Use error guessing as a supplement to specification-based coverage. Consider common user mistakes, empty and duplicate data, permission denial, interrupted actions, and previously observed defects; record an assumption as a question when the requirement does not define the expected behavior.
    - Error guessing covers the typical failure categories: input (correct input rejected, missing or wrong parameters), output (wrong format or result), logic (missing cases, wrong operator), computation (wrong operand or calculation), interfaces (parameter mismatch, incompatible types), and data (incorrect initialization, wrong type).
26. Prioritize review findings by risk: user impact, data loss or corruption, authorization, money or legal impact, likelihood, and affected audience. Require explicit coverage for a high-risk condition or explain why it belongs outside the reviewed plan.
27. Require non-functional conditions only when the requirement, product risk, or plan scope names them. When present, require a measurable criterion such as response threshold, supported load, permission boundary, or accessibility behavior rather than a generic quality claim.

### Scope comparison and duplicate analysis

28. State the comparison scope before assessing a case for duplication. Default to every current case in the same Testy plan; use a suite or an explicitly supplied case set only when the user defines that scope. Also compare the target with analogous cases outside the plan using project-wide Testy case-name search (testy_case_list with the reviewed plan's project_id from testy_review_bundle and search="<behavior phrase>"). Derive analogs and additional comparison axes only from the current case, retrieved cases, explicitly supplied scope, or accessible project instructions. Do not assume project-specific axes or require an automation-codebase search.
29. Compare the target with every other case in scope using preconditions and data, user actions, and expected results. Do not infer duplication from matching titles, one shared control, or similar wording.
30. Report duplicate coverage only when another case proves the same behavior under materially equivalent conditions and expects the same outcome. Different entities, pages, project-specific variants, data partitions, state transitions, or post-selection operations are distinct coverage even when they share a UI path.
31. Classify repeated navigation, search, or item-selection setup followed by a different action or outcome as shared preparation, not a duplicate. Report it as `P2` only when the repetition creates a concrete maintenance risk and a reusable precondition or step is available in Testy.
    - When one case copies whole step blocks from another case verbatim — the same step texts and the same attachments — report `P2` with a proposal to shorten the copy to the unique part.
    - If the copy was not adapted to the target entity or page — for example an expected result mentions an entity of another series — report `P1`, not `P2`: the case text misleads the executor.
32. For every reviewed case, report `Duplicate assessment: scope | compared case IDs | conclusion | evidence`. If the current Testy bundle cannot be loaded, report the exact error and stop the review. A snapshot is not current data.
33. Compare the target with analogous cases outside the plan for coverage uniformity, not duplication. Analogous cases are derived only from the current case, retrieved cases, the explicitly supplied scope, or accessible project instructions; compare only cases actually found and only on confirmed behavior. Report series-wide inconsistencies as `P2` findings with a proposal to fix the whole series uniformly, and render the result in the dedicated «Сравнение с аналогами» section. Do not claim project-wide coverage when the retrieved data is incomplete.
    A series is consistent only when all of the following hold; every deviation is series drift and must be reported:
    - the same title template: identical wording pattern, punctuation, and entity slot;
    - the same step structure: the same number of steps, the same step names, the same order;
    - the same representative values for the same data class;
    - the same wording of identical expectations;
    - the same spelling of shared terms;
    - no unadapted copy-paste from another series (an entity or page name from a different series is drift and is `P1` when it misleads the executor).

### Review result and interactive delivery

34. Report every finding with its severity, evidence from the case or comment, impact, and a concrete correction or owner question, following the layout defined in "Review Output Format" below.
35. Name the applicable design technique in every coverage finding, for example `boundary value analysis: no case covers the maximum allowed value`. Keep the technique reference short and internal; the user-facing text stays plain Russian.
36. Use `P0` when the case cannot be executed or its expected behavior cannot be determined; use `P1` for material ambiguity, contradiction, non-repeatability, or a material coverage gap in an applicable technique; use `P2` for clarity, naming, or maintainability improvements that do not prevent execution.
37. Use `Вопрос` rather than a defect when the current case body and its comments or history provide conflicting authoritative intent.
38. Do not change Testy cases, comments, labels, or attachments while reviewing unless the user explicitly authorizes the change.
39. Deliver review findings as an interactive fix list: every finding becomes a fix item numbered `F1`, `F2`, … carrying its severity, location (`Где`), concrete correction (`Что исправить`), type (`Тип`: правка кейса, правка серии, вопрос владельцу), and, when the finding changes case or step text, the proposed text block defined in rule 42b. Follow the fix list with an interactive multi-select prompt (up to 5 options per prompt; split larger lists into several prompts or instruct a text reply in the `F1, F3` format). Selecting an item in the prompt is the user's explicit authorization to apply that fix to Testy objects (rule 38).
40. Accept user comments to fix items as text messages in the `Fn: <комментарий>` format; a comment overrides the item's default correction, an item without a comment is fixed exactly as written.
41. A selected «Вопрос» item is filed as an owner question on the plan-test record (comment), never as a silent rewrite of expectations. A series fix touching cases outside the reviewed plan requires an explicit user decision on scope before any write.
42. Before writing to Testy, present the exact before/after text of every affected field. Apply via `testy_case_update` (send the changed fields as `patch` with the current `expected_version` read just before the call), preserving step ids and attachments; verify each case with a GET and report the resulting case versions.
42a. When the owner declines a finding, leaves a fix unselected, or explicitly waives a review requirement, treat it as an informed owner decision. Record it once as an accepted risk or waiver in the review result, and do not repeat the same finding, re-open it, or block review closure solely because it remains open. Re-raise it only when new evidence changes the finding or the owner asks for it.
42b. A finding that changes case or step text carries a proposed text block, preceded by the label line `Предлагаемый текст:`. Each affected step is rendered in case order as a bold standalone heading line `**Шаг <N> — <название шага>**` (`N` is the step's 1-based position in the case), followed by one inline-code label line per field — `` `Сценарий:` `` and `` `Ожидаемый результат:` `` — and under each label a fenced `text` code block with the full proposed field value; include both step fields even when only one changed. A finding that changes case-level fields shows each affected case as a bold standalone heading `**Кейс TC-<id>**`, then the inline-code labels `` `Название кейса:` ``, `` `Подготовка:` ``, `` `Описание:` `` for the changed fields, each followed by a fenced `text` block with its full value. Immediately above every fenced block whose field text changes, put a `Почему:` line on one line with its label — `` `Почему:` <объяснение> `` — explaining in plain Russian why the change is needed. Explain through practical product behavior: what a tester or user would see or do wrong with the old text (a placeholder that will not substitute, an action impossible for one filter block, two checks hidden in one paragraph). Keep it one or two sentences, do not restate the new wording, do not repeat the finding's `Проблема` verbatim, and do not use abstract quality jargon alone («для читаемости», «соответствие стандарту»). A field shown unchanged has no `Почему:` line. Do not put attributes, labels, or ids other than the heading inside the block. A finding without text changes (`Вопрос`, coverage only) and a finding touching only attributes have no block. The fenced blocks are the only place in the finding where proposed wording is reproduced; `Что исправить` explains the change without repeating it.
42c. After applying selected fixes, report every changed step and case field in the same structure: a bold standalone heading (`**Шаг <N> — <название шага>**` or `**Кейс TC-<id>**`), then for each field of that object an inline-code label line (`Сценарий:`, `Ожидаемый результат:`, `Название кейса:`, `Подготовка:`, `Описание:`). A changed field gets a fenced `diff` code block (language `diff`) with the original full line prefixed `- ` and the new full line prefixed `+ `, so the chat renderer visually highlights removed and added lines; an unchanged field of a shown step gets a fenced `text` block with its current value, so the complete step stays visible. Immediately above every `diff` block put the same `Почему:` line as in rule 42b — plain Russian, through practical product behavior, why the change was made; unchanged fields have no `Почему:` line. Each changed step gets its own heading; case-level fields of one case share one heading. Keep field text exactly as it appears in Testy inside the code blocks: do not add marker symbols, brackets, or other markup — the `-`/`+` prefixes and renderer colouring are the highlight. Before the first block add one line stating that `-` lines are the original text and `+` lines are the result. Report the verified case version next to each case.

### Case integrity and unified vocabulary

43. A reviewable case must be executable: it must contain either steps or a case-level `Scenario` with an `Expected` result. A case is empty only when both the steps and the case-level `Scenario`/`Expected` fields are absent; an empty case cannot be executed and must be reported as `P0` with a requirement to write the scenario before automation. Do not treat a case without steps as empty without checking the case-level `Scenario`/`Expected` fields.
44. Steps must not depend on environment-specific hardcoded values — absolute URLs, identifiers, or accounts — unless the fixed value is itself the subject of the case (a regression case reproducing a specific defect). When a case targets a specific environment, state it in the setup. A hardcoded URL that makes the case non-repeatable on another environment is a `P1` finding.
45. Use consistent terminology and quotation marks within the reviewed case and the compared series. Apply project vocabulary only when it is confirmed by project instructions. General requirements:
    - UI strings are quoted consistently within the reviewed case and the compared series;
    - no literal `\n` sequences, no stray markdown artifacts, no double spaces.
46. A case consisting of a single action is formatted as a scenario: the action is written into the case-level `Scenario` field and the outcome into `Expected` (the case is not steps-based). A steps-based case with exactly one step is drift: report `P2` with a proposal to convert it to scenario format.
47. Enumerated variants are written as a bulleted list: one item per line with a single marker («- »). This covers enumerated expected results. Attribute values are not reformatted or changed during review. The same marker is used everywhere — not «•» bullets, numbered items, comma-separated values, or plain newlines. For existing cases this finding is optional: report it as `P2` with the explicit «опционально» note — the case stays executable without the change. For cases written from scratch the rule is mandatory.
48. The review reports the case's actual labels as an informational list. It does not cross-check labels or `auto_name` against the repository, does not propose or perform label or metadata changes, and does not treat missing or unexpected labels as findings. The list is context only and does not change the verdict.
49. Format any multi-point text field (expected result or setup/preconditions) with several independent points as a bulleted list: one dash-prefixed line per point (`- ...`). Keep a single-point field value as one plain line without a bullet. Do not merge independent points into one paragraph and do not number them; numbered lists remain acceptable in step scenarios, not in expected results. Attachment lines stay on their own lines without a bullet.
50. Never report a terminal period as a finding: an existing case may end a sentence with a period in any field (step name, scenario, expected result, setup/preconditions, bullet point, or any other case field value) and is left as written. When authoring a new case from scratch, omit the terminal period at the end of a single-sentence field value; punctuation between sentences inside one field stays normal.

### Coverage quality

51. Every test-design technique applied to a case has a measurable coverage criterion: coverage items (partition, boundary, table column, transition) and the required level — 100% of the applicable items or a recorded justified deviation. Coverage is expressed as exercised items over total items. Mentioning a technique is not coverage. A material gap in an applicable technique is a `P1` finding.
52. The set of cases covers all characteristics of the tested behavior and does not go beyond it; no two cases describe the same characteristic. Positive cases come first, then negative cases, then non-functional checks.
53. Every case is traceable to the characteristic it checks (a requirement or a behavior); the chain «characteristic → case → result» exposes coverage gaps. A case without a clear link and a characteristic without a case are findings.
54. A case is executable by a tester of varying experience: it states its purpose, preconditions, test data, steps, and concrete expected results.
55. Boundary checks require data at the boundary: to exercise a limit, data must exist at and beyond it (a limit of 300 requires more than 300 records in the system). Missing data makes the case non-executable and is a question to the owner, not a silent reduction of the check.

## Review Output Format

The review is written in plain Russian, avoids anglicisms, and follows this layout. The outer fence below marks the document boundaries only: the agent copies the content between the fences into the user response, never the fences themselves.

````markdown
# Ревью кейса TC-<id> — «<название кейса>»

## Что проверяет кейс
<одна-две фразы>

## Пометки кейса
- <пометка>

## Сравнение с другими кейсами
<читаемый вердикт>

**Сводка сравнения**

**Область:** <одна запись/явно выбранный набор кейсов>
**Сравнены:** TC-<id>, ...
**Вывод:** <дубль / частичное пересечение / дублей нет>
**Основание:** <краткие различия или совпадения условий, действий и результата>

## Сравнение с аналогами
<читаемый результат поиска аналогов>

## Что хорошо
- <сильная сторона>

## Правки качества

**[F1] P1 — <краткая суть проблемы>**

**Где:** <кейс, шаг, поле>
**Проблема:** <почему текущее состояние неоднозначно или что не проверяется>
**Что исправить:** <конкретные изменения одним предложением; альтернативы через «; или»>
**Тип:** <правка кейса | правка серии | вопрос владельцу>

**Предлагаемый текст:**

**Шаг <N> — <название шага>**

`Сценарий:`
`Почему:` <простыми словами, что в продукте пойдёт не так со старым текстом>
```text
<полный текст сценария>
```

`Ожидаемый результат:`
`Почему:` <простыми словами, что в продукте пойдёт не так со старым текстом>
```text
<полный текст ожидаемого результата>
```

---

**[F2] P2 — <краткая суть проблемы>**

**Где:** <кейс, шаг, поле>
**Проблема:** <влияние на читаемость или сопровождение>
**Что исправить:** <конкретное изменение>
**Тип:** <правка кейса | правка серии | вопрос владельцу>

## Итог
<готов / готов после правок / не готов и необходимые решения>

## Выбор правок
<одна короткая строка: отметить пункты для применения; комментарий — текстом в формате `Fn: текст`>
````

Render rules, no alternatives:

- Start the response directly with `# Ревью кейса...`, without a service preamble or a horizontal rule.
- Use only `#` and `##` headings; never `###` or deeper levels.
- Render every finding as a paragraph block, never as a markdown list item: a bold standalone header line `**[F<n>] P<n> — <суть>**`, then inline field lines — the label and the value on the same line: `**Где:** <кейс, шаг, поле>`, `**Проблема:** <...>`, `**Что исправить:** <...>`, `**Тип:** <...>`; no bullet markers, no line break after the label.
- In the delivered response, render each field label as inline code so the terminal colors it with its code color: `` `Где:` <значение> `` — label and value on the same line. Do not use `**` markers for labels: narrow-terminal renderers do not consume inline bold and print the asterisks literally. Finding headers, step headings (`**Шаг <N> — <название шага>**`), and case headings (`**Кейс TC-<id>**`) stay whole-line bold. Render `Предлагаемый текст:`, `Почему:`, `Сценарий:`, `Ожидаемый результат:`, `Название кейса:`, `Подготовка:`, `Описание:` as inline-code label lines above their code blocks; keep `Почему:` and its explanation on the same line.
- Every finding that changes case or step text includes the proposed text blocks from rule 42b: the bold step heading, one inline-code label per field, a `Почему:` line above each changed field, and the fenced `text` block with the full field value, never a prose paragraph. Do not put the proposed wording inline in `Что исправить` instead of the blocks.
- After applying selected fixes, report each changed object with the structure from rule 42c: bold step or case heading, inline-code field labels, a `Почему:` line above every `diff` block, fenced `diff` blocks for changed fields (`-` lines original, `+` lines result), and fenced `text` blocks for unchanged fields of a shown step. No marker symbols or brackets inside the lines. Name the verified case version.
- Put exactly one blank line between findings and between a finding and the next heading.
- Separate consecutive findings with a horizontal rule `---` on its own line, one blank line before and after it (the blank lines prevent setext-heading interpretation). This is the only allowed use of `---` in the document.
- Show severity as plain text inside the bold header (`[F1] P1`, `[F2] P2`, `[F3] Вопрос`). No LaTeX color macros, HTML, ANSI, or other color constructs; the inline-code color for field labels above is the only allowed color construct.
- Do not use dash bullets anywhere in findings. The only allowed bullet lists are `## Что хорошо` and `## Пометки кейса`. Keep `Что исправить` as one flowing sentence; join alternatives with «; или».
- `## Пометки кейса` lists the actual labels exactly as stored, one per line; with no labels write `Пометок нет` instead of a bullet. Do not assess these labels or propose changes to them.
- Do not use tables and do not wrap the whole response in a code fence: both render poorly in a narrow terminal. Fenced `text` blocks for proposed text and fenced `diff` blocks for applied changes (rules 42b–42c) are required and are not an exception to that rule.
- Number `F<n>` continuously across categories; omit a category that has no findings.
- Distribute findings by subject, not by severity: a `Вопрос` about behavior or coverage goes into `## Правки качества`, a text question into `## Правки текста и оформления`; do not create per-severity subheadings.
- With no findings, output `## Правки не требуются`, then `## Итог`, and do not output `## Выбор правок`.
- With findings, end the document with `## Выбор правок` holding one short line about the selection semantics; then follow the document with the interactive multi-select prompt via the `ask` tool (`multi: true`), one option per finding, at most 5 options per prompt (split larger lists into several prompts or instruct a text reply in the `F1, F3` format). The prompt is mandatory: never deliver findings as a plain-text list only.

Format rules:

- Every finding header is bold and starts with its identifier and severity (`[F<n>] P0`, `[F<n>] P1`, `[F<n>] P2`, or `[F<n>] Вопрос`) followed by a dash and a short essence.
- Each finding carries severity, location (`Где`), impact (`Проблема`), a concrete correction (`Что исправить`), and type (`Тип`).
- Selecting an item in the interactive prompt is the user's explicit authorization to apply that fix (rule 38); comments arrive as text in the `Fn: <комментарий>` format and override the item's default correction; unmarked items are left untouched.
- Quoted step text is split into readable lines: enumerated expected results and multi-sentence outcomes are rendered item by item, not as one long paragraph.
- Avoid anglicisms in findings: «общая подготовка» instead of `shared preparation`, «пометка» instead of label, «раздел» instead of suite, «вложение» instead of attachment.
- The duplicate verdict appears in «Сравнение с другими кейсами» in readable form; the structured block required by rule 32 is kept in addition.
- The analogous-cases comparison appears in «Сравнение с аналогами» in readable form, including the search key used to find the analogs and any series-wide inconsistencies raised as `P2` findings.
- The conclusion states readiness for automation and lists the decisions required before automation.

## Boundaries

For project-specific automation-conversion procedures, follow the current project's instructions when available; no consumer checkout is required for manual review, and the review does not inspect the automation codebase. Testy field meanings, lifecycle, and canonical links belong to `testy-case-contract`.

## Examples

Preferred: the expected result states a concrete observable outcome, e.g. «Появилась запись с введённым названием».

Preferred: a single-action case stores the action in the case-level `Scenario` field and the outcome in `Expected`.

Preferred: enumerated expected results use one bullet item per line — «- Первый вариант\n- Второй вариант».

Preferred: a fix that changes a step shows a bold heading `**Шаг <N> — <название шага>**`, then inline-code labels `Сценарий:` and `Ожидаемый результат:`, each with a `Почему:` line above a fenced `text` block carrying the full field value; an unchanged field is shown without `Почему:`.

Preferred: after applying fixes, the same step uses the bold heading and field labels, with a `Почему:` line above every fenced `diff` block (`-` original, `+` result) for changed fields and fenced `text` blocks for unchanged fields, clean Testy text without extra marker symbols.

Anti-example: the expected result states «Работает корректно».

Anti-example: the expected result is empty under a verification step.

Anti-example: a steps-based case with exactly one step — must be converted to scenario format per rule 46.

Anti-example: enumerated expected results with plain newlines or comma-separated values — must be a bulleted list per rule 47.