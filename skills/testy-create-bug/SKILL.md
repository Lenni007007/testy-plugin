---
name: testy-create-bug
description: Create or update Bug work items in TFS/Azure DevOps with repository-standard Russian titles, structured descriptions, reproducible evidence, and correct backend or frontend area routing.
---

# Create Bug

## Purpose

Create or update a Bug work item in TFS/Azure DevOps through MCP tools with a repository-standard Russian title and a structured HTML description. The description follows one canonical template so every bug reads the same way for developers and testers.

## Placement Defaults (verified 2026-09-04 against TFS examples)

Product: **a client project**. In TFS the collection is `mlg`, the project is **`rnd`** — bugs for a client project live on the same board as:

- backend example: https://<internal host>/mlg/rnd/_workitems/edit/22090 (`System.AreaPath = rnd\sm\blogratings\api`)
- frontend example: https://<internal host>/mlg/rnd/_workitems/edit/25971 (`System.AreaPath = rnd\sm\blogratings\front`)

Defaults for creating a new bug:

| Field | Value |
|---|---|
| `projectId` | `rnd` |
| `workItemType` | `Bug` |
| `areaPath` (backend defect) | `rnd\sm\blogratings\api` |
| `areaPath` (frontend defect) | `rnd\sm\blogratings\front` |
| `assignedTo` | **never set** — leave unassigned (do not include the field) |
| `priority` / `severity` | keep per severity: `2`–`3` / `3 - Medium` (both examples) |

**Iteration (current by today's date):** month-split sprints, pattern `rnd\top\2026\top.<MM> (<Месяц> <YY>) - <N> <Месяца>`. Resolve at runtime:

1. Search the newest Bug in the same area (`search_work_items`, filter by area path, order by CreatedDate desc) and copy its `System.IterationPath`.
2. If that iteration is stale (previous month or an older split), pick the iteration whose name matches the current month and the split that contains today (e.g. for `2026-09-04`: `rnd\top\2026\top.09 (Сентябрь 26) - 15 Сентября`).
3. In the report state which iteration was used and how it was resolved.

## Non-Negotiable Rules

1. **Work item type is `Bug`.** Always create new defect tasks with `workItemType: "Bug"` (`System.WorkItemType=Bug`). Never leave a defect in a Product Backlog Item.
2. **Do not silently overwrite existing work items.** Before editing an item the user links, fetch it with `get_work_item` and compare its actual type/title with what the user describes. If the item is NOT a bug (for example, a PBI with estimates and links), tell the user and ask before overwriting — reworking a non-bug item destroys its data.
3. **Title** — compact, starts with the affected surface in square brackets, names the behavior, not the implementation:
   - Example (canonical): `[Страница блога] Аналитика аудитории: некорректные названия стран в подсказках карты блока «Страна проживания»`
   - Pattern: `[<поверхность/раздел>] <что именно не работает>`
   - The title must remain readable without opening the description.
4. **Description** — canonical template below (plain Russian, no anglicisms beyond product terms, no `h1`/`h2`/`h3` headings — TFS renders them too large).

## Canonical Description Template

Structure (sections in bold, regular text size):

- **Суть проблемы** — one or two sentences: what is broken and why it is wrong.
- **Затронутые <объекты> (проверено на <контуры>, <пример-ссылка>)** — optional table of evidence: expected vs actual. Use this section when several entities/values are affected.
- Note paragraph if the root area is known (for example: correct data exists, the error is in rendering).
- **Шаги воспроизведения** — numbered list, each step a single concrete action, starting from a stable entry point (URL of a concrete object).
- **Фактический результат** — what the user actually sees (concrete values, quoted).
- **Ожидаемый результат** — what should happen, observable and falsifiable.
- **Окружение** — contours and the affected surface (bulleted list).

**Punctuation rules (team style, mandatory):**
- No period (`.`) at the end of sentences, list items, or section titles — sentences end with a comma/semicolon and the next clause, or just without a dot.
- No em/en dashes (`—`, `–`) — use commas, colons, or restructure instead. Regular hyphens are fine in technical identifiers (`sm-wtkub_logs-*`, `10-49`, UUIDs).
- Arrows `→` are allowed (e.g. «Площадки → Telegram»).

### Ideal Example (approved by the team)

> В блоке «Страна проживания» раздела «Анализ аудитории блога» всплывающие подсказки (тултипы) регионов на карте мира показывают некорректные названия стран, название в подсказке не соответствует ни названию в легенде блока, ни справочному названию страны
>
> Словарь названий стран во фронтенде содержит корректные значения (например, «Франция» для кода FR), ошибка возникает при формировании содержимого тултипа карты
>
> **Шаги воспроизведения**
> 1. Открыть карточку блога, у которого в разделе «Анализ аудитории блога» заполнен блок «Страна проживания» (например, блог «Аришнев»: https://<internal host>/150307806)
> 2. Прокрутить страницу до раздела «Анализ аудитории блога»
> 3. Навести курсор на регион Франции на карте мира
> 4. Зафиксировать текст всплывающей подсказки
> 5. Повторить для регионов Норвегии, Саудовской Аравии, Таиланда, Сомалиленда
> 6. Сравнить названия из подсказок с названиями в легенде блока
>
> **Фактический результат**
> В подсказках отображаются «Пт», «нет», «Сб», «Чт», «-99» вместо «Франция», «Норвегия», «Саудовская Аравия», «Таиланд», «Сомалиленд»
>
> **Ожидаемый результат**
> При наведении курсора на регион страны всплывающая подсказка содержит корректное название страны, совпадающее с названием в легенде блока
>
> **Окружение**
> - Контуры: W2 (https://<internal host>), PROD (https://<internal host>), дефект воспроизводится на обоих
> - Раздел: страница блога → «Анализ аудитории блога» → блок «Страна проживания»

The affected-countries table (in the ideal example) may be omitted when only one entity is affected; keep it when several values are wrong.

## Standard bug description format

Для любого бага, независимо от области `api`, `front` или другой команды, использовать одну общую структуру, ориентируясь на последний принятый командой баг. Если в конкретной области существует более строгий локальный шаблон, сохранить его обязательные поля, но не терять следующие элементы:

1. В начале `Description` дать один короткий абзац с наблюдаемым дефектом без отдельного технического заголовка
2. Добавить секцию `<b>Ожидаемый результат:</b>` с проверяемым поведением
3. Добавить секцию `<b>Окружение:</b>` отдельным блоком, строго по одной строке на каждый факт и в следующем порядке:
   ```text
   Окружение:
   Контур: <название> (<URL>)
   Сервис: <сервис или приложение>
   Контейнер: <deployment или контейнер>
   Образ: <полный тег образа с версией>
   ```
   Для frontend, CLI или инфраструктурного бага вместо неприменимых строк указывать соответствующий фактический параметр, например `Браузер`, `Клиент`, `ОС`, `Сборка` или `Компонент`. Не объединять несколько фактов в одну строку и не заменять эти строки маркированным списком. После обязательных строк можно отдельными строками добавить `Раздел`, `Контрольные контуры` и другие подтверждённые сведения.
4. Добавить секцию `<b>Детали:</b>` со стабильными идентификаторами объектов, хэшами, параметрами, ролями, feature flags и другой фактической информацией, которая помогает воспроизвести дефект
5. Добавить секцию `<b>Фактический результат</b>` с наблюдаемым результатом и относящимся к нему evidence
6. Для API или интеграционного бага внутри «Фактического результата» разместить запрос, ответ API и backend-лог/stack trace. Для UI-бага разместить селекторы, тексты, скриншоты или другие технические детали только если они помогают воспроизведению
7. В `Microsoft.VSTS.TCM.ReproSteps` оставить только короткие последовательные шаги воспроизведения. Не дублировать туда большие JSON, stack trace, логи и ссылки на evidence, если они уже находятся в `Description`
8. Не включать в баги сведения, относящиеся только к автотестам: названия pytest-тестов и фикстур, номера Testy-кейсов, ошибки `pytest`, внутренние вызовы `.items()`, детали подготовки тестовых данных, mock-сценарии и файлы репозитория. Эти сведения не являются пользовательским или продуктовым проявлением дефекта

Значения контура, deployment, контейнера, браузера, версии и сборки указывать только по собранному evidence. Версию образа или сборки записывать полностью, когда она доступна. Если контрольный контур проверен, указывать фактический результат, а не предположение о его состоянии.

Техническая детализация должна соответствовать типу бага: API-запросы и логи для backend/integration, DOM/скриншоты и UI-состояние для frontend, команды и вывод для инфраструктурного или CLI-дефекта. Не добавлять технические поля ради шаблона, если они неприменимы.

Для одного затронутого объекта таблица ожидаемого и фактического результата не обязательна; при нескольких объектах или значениях таблица допустима, если она делает сравнение понятнее.
TFS rich text renders heading tags too large. Use only:

- Section names: `<div><b>Название секции</b></div>` — bold text, normal size.
- Paragraphs: `<div>текст</div>`; blank line: `<div><br></div>`.
- Numbered steps: `<ol><li>шаг</li>...</ol>`.
- Bullets: `<ul><li>пункт</li>...</ul>`.
- Evidence table: `<table><tbody><tr><th>Ожидаемое</th><th>Фактическое</th></tr><tr><td>...</td><td>...</td></tr></tbody></table>`.
- Never use `h1`/`h2`/`h3`, `<font size>`, or CDATA.

## Formatting Logs, Requests/Responses (instruments verified 2026-09-04)

- **Code blocks (VERIFIED 2026-09-04):** `<pre style="font-family: Consolas, monospace;">` with real newlines inside SURVIVES the TFS work-item sanitizer (checked live on ticket 26152) and renders as a monospace code block — use it for request/response JSON and log stacks. `<code>` also survives, but `<pre>` is the block form.

## Kibana log links

Если в баг добавляются backend-логи из Kibana, ссылка должна вести прямо в Discover с выбранным index pattern и фильтрами, а не в сохранённый поиск:

```text
https://<internal host>/app/discover#/?_g=(time:(from:<from>,to:<to>))&_a=(columns:!(<columns>),index:'<index-pattern-id>',query:(language:kuery,query:'<URL-encoded KQL>'),sort:!(!('@timestamp',desc)))
```

Обязательные правила:

1. Использовать `https://<internal host>/app/discover#/?`
2. Передавать `index:'<index-pattern-id>'` внутри `_a`, а не URL сохранённого поиска
3. Никогда не использовать `#/view/<id>`: этот путь предназначен для saved search и при передаче id index pattern приводит к ошибке «Saved object is missing»
4. Для `sm-wtkub_logs-*` использовать index pattern id `26bcfc40-66d9-11ee-ab62-05d005cda91b`; для `dfkubernetes-logs-*` использовать `8a20c940-c070-11f0-84d5-b728bbc21c96`
5. Фильтры и KQL внутри hash-фрагмента URL-encode-ить, включая пробелы, кавычки, скобки, двоеточия и Unicode. Не вставлять необработанный KQL с кавычками в HTML-ссылку
6. Для `sm-wtkub` фильтровать точный контейнер через `kubernetes.container_name.keyword`, чтобы `sm-blogratings-api` не совпадал с `sm-blogratings-api-02`
7. Временной диапазон задавать в пределах хранения логов, не шире пяти дней; для воспроизводимого бага лучше использовать абсолютные `from`/`to` либо актуальное окно `now-3h` при создании

Перед публикацией ссылки проверить, что она содержит правильный index pattern, точный контейнер и тот же KQL-фильтр, по которому собраны приведённые логи. Если ссылка не проверена, не добавлять её как рабочую ссылку на логи.
- **Line breaks (fallback):** put each log/stack line inside one `<div>` and separate lines with `<br>` (verified: `<br>` survives the TFS sanitizer — work item 18535 stores `<br style="...">`) when a single code block is not used.
- **Pretty-print JSON:** never paste a request/response body as one long line. Preferred: a `<pre style="font-family: Consolas, monospace;">` block with real newlines and 2-space indentation inside (indentation survives as-is inside `pre`). Fallback (plain HTML): one field per `<br>` line with `&nbsp;&nbsp;` (two per level), e.g. `{<br>&nbsp;&nbsp;"hostIds": [209710],<br>&nbsp;&nbsp;"pageOptions": {<br>&nbsp;&nbsp;&nbsp;&nbsp;"size": 50<br>&nbsp;&nbsp;}<br>}`; structure the request as `POST /path HTTP/1.1<br>Host: ...<br>Content-Type: ...<br><br>Body:<br><json>` and the response as `HTTP/1.1 <code><br>Content-Length: 0<br>...`.
- **Backend bug placement:** for backend bugs following the local backend template, keep the numbered steps short in `Microsoft.VSTS.TCM.ReproSteps`, and put the detailed request, response, stack trace, log fragment, exact image tag, deployment/container, and links in `Description` under `Фактический результат`, `Окружение`, and `Детали`. Do not duplicate the large technical blocks in `Microsoft.VSTS.TCM.ReproSteps`.
- **Other bug formats:** if the local team template for a different area explicitly puts technical evidence in `Microsoft.VSTS.TCM.ReproSteps`, follow that template instead of copying the backend layout.
- **Attachments:** big log files and screenshots go to ticket attachments (UI: «...» → Attach). The azure-devops MCP toolset has NO attachment endpoint — attaching files is manual/UI-only; team precedent: work item 18535 embeds attached screenshots via `_apis/wit/attachments/<id>`.
- **Discussion/comments:** the work item discussion UI supports Markdown (code fences with highlighting), but the azure-devops MCP toolset has no work-item-comment tool (only PR comments) — logging into discussion is not automatable from here.

## MCP Process (TFS/Azure DevOps)

Tools (write JSON to the xd:// paths):

1. **Resolve the defect facts** before creating anything: reproduce the bug, collect exact actual values, affected contours, a concrete example URL, and the expected behavior. Evidence must come from real runs (autotest failure output, live UI probes, screenshots), never invented.
2. **Fetch** the item when the user references an existing task:
   - `xd://mcp__azure_devops_get_work_item` with `{"workItemId": <id>, "expand": "all"}`
   - Verify `System.WorkItemType` and `System.Title`. On mismatch with the user's description, ask before editing (rule 2).
3. **Create** a new bug:
   - `xd://mcp__azure_devops_create_work_item` with:
     ```json
     {
       "projectId": "rnd",
       "workItemType": "Bug",
       "title": "[<поверхность>] <что не работает>",
       "description": "<HTML по каноническому шаблону>",
       "areaPath": "rnd\\sm\\blogratings\\api",
       "iterationPath": "<текущая итерация, resolve per Placement Defaults>",
       "priority": 2,
       "additionalFields": {
         "System.State": "To Do",
         "Microsoft.VSTS.TCM.ReproSteps": "<HTML шагов воспроизведения, если команда использует это поле>"
       }
     }
     ```
   - `areaPath`: `rnd\sm\blogratings\api` for backend defects, `rnd\sm\blogratings\front` for frontend defects (see Placement Defaults).
   - **State is always `To Do`** (`System.State: "To Do"` via `additionalFields`) — never rely on the default `New`.
   - **Do not set `assignedTo`** — the task stays unassigned; never invent a user.
   - Multi-line text fields are HTML; plain text is fine for short single-line fields.
4. **Verify** the created item:
   - `xd://mcp__azure_devops_get_work_item` with the returned id.
   - Confirm type `Bug`, title, description content, and that links/area/iteration are as intended.
   - Confirm `System.State = To Do` and `System.AssignedTo` is absent (unassigned) before reporting success.
5. **Update** an existing item (description/title/formatting fixes):
   - `xd://mcp__azure_devops_update_work_item` with `workItemId`, `title` (optional), `description` (HTML; full replacement), or `additionalFields`.
   - After the update, fetch the item again and report the new revision.

## Output Contract

Report: the work item id and URL, work item type (`Bug`), title, verification that the description follows the canonical template, and — when editing an existing item — the old type/title and the new revision. If the item could not be created/updated, report the exact failure and what was tried.

## Related

- Skill `testy-api` for Testy objects (bugs about Testy are out of scope here).
- The ideal-example bug: work item 25081 in TFS (rnd project).
