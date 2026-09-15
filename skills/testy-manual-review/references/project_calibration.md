# Project Calibration: a client project Manual Cases

Project-specific calibration for `review_standard.md`. These are the conventions, vocabulary, and baseline facts of the Testy project the MLG QA team reviews (`a client project`, Testy project `13`). They extend the standard and never replace it.

Reviewer link format for a plan-test record:
`https://<internal host>/projects/<project_id>/plans/<plan_id>?test=<plan_test_id>`.
The `/cases/<case_id>/` route is not a user-facing link; `/api/v2/cases/<case_id>/` is API-only.

## Metadata conventions

Apply these to every case where the fields are populated:

- an automated case carries the `auto_name` attribute with the autotest function name; absence of `auto_name` is acceptable only for `status:new` or `status:planning` cases (baseline at review time: 203 of 213 cases carried it — recheck against current data instead of trusting the number);
- a regression case linked to a defect carries the `azure_workitem_id` attribute with the defect number;
- the `smoke` and `negative` labels are applied deliberately, matching the case intent;
- attribute keys are capitalized nouns and use official abbreviations where they exist (for example «Кол-во блогов», not «Количество блогов»); the same key names the same data across the whole project (for example «Параметр» must not coexist with «наименование параметра» or «наименование колонки» for the same purpose).

## Project vocabulary

Rule 45 is applied against this list:

- «невалидный» — not «не валидный»;
- key names «Backspace» and «Enter» — not «backspace», «enter», «Backspase»;
- «правой кнопкой мыши» — not «правой кнопки мыши»;
- «длина» — not «длинна»;
- only the short hyphen «-» is used in case text (separators, list markers, ranges) — never the long dash «—»;
- «подсказка» / «всплывающее окно» — not «tooltip»; «индикатор загрузки» — not «Spinner»; «наведение курсора» — not «hover»;
- «ё» is used consistently within a case and a series («счётчик», «населённый», «вовлечённость»): all with «ё» or all without, never mixed for the same word;
- official abbreviations are preferred («кол-во» for «количество»), one variant per term across the project;
- UI strings are quoted in «ёлочки» («…»); quote styles are not mixed for the same kind of text;
- no literal `\n` sequences, no stray markdown artifacts («.![» instead of `![](…)`), no double spaces.

## Automation cross-check

Rule 48 is applied against the team's automation codebase `sm-blogratings-uiautotests`:

- the binding between a case and its autotest is `@apply_decorator(<case title>, <case id>)` in the `tests/` tree;
- for every case carrying `auto_name`, verify that the named autotest function exists there (check only when that codebase is available in the current working context);
- the actionable direction is one-sided: report and fix only «autotest exists, `status:auto` label missing», with user authorization per rule 38; a label without a matching autotest is an owner question, not a fix;
- converting an approved case into an autotest follows that repository's own test-layer documentation.

## Analog search in the automation codebase

Besides the project-wide case-name search (rule 28), search the automation codebase for already automated analogs of the same behavior pattern: pattern names, `apply_decorator` titles, and shared generators (for example `no_matches`, `generate_invalid_no_match_query`). Use the result only for series-uniformity findings (rule 33), never as duplication evidence.

## Known baseline findings

These are dated observations from earlier reviews; treat them as a starting checklist and confirm each one against the current case body before reporting it.

- data-dependent cases without setup: series «География» (0 of 17 cases) and «Метрики» (0 of 12); the reference model is «Страница сравнения блогов» (setup declared in 23 of 24 cases).
- empty expected results on verification steps: 2496, 2499, 2500; on repetition steps: 2366, 2369.
- action and expected fields swapped: 2471.
- generic outcome for a layered action: 4082, 4083.
- hardcoded production URL: 2586.
- single-step cases that should be scenario-based (rule 46): 2504, 2512, 2523, 2748, 3054, 3602, 3619 (24 cases project-wide at review time); correct scenario-based examples: 3018, 3059, 3061.
- verbatim step-block copies: 4083 steps 1–5 duplicate 3997 including attachments 10649–10653; sorting cases 2459, 2536, 2538, 2543 share identical steps and attachments.
- unadapted copy from another series (rule 31): 3057 mentions «список блогов» in a mediapersons case.
- enumerated attribute values written as plain newlines or comma-separated: 4083 («Клавиша Enter\nКнопка поиска»), 2470 («До 50k подписчиков, »).
- step-structure drift inside one series: the reset series — 3986 has a separate selection step, 4068 and 4020 do not.

## Project documents named by the standard

- Testy access and object mapping in the team repository: its Testy MCP reference document.
- Automation conversion rules in the team repository: the `tests/top` test-layer documentation.