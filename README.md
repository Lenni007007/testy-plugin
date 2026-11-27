# Плагин `testy` (маркетплейс `mlg-qa`)

Набор QA-скиллов и Testy MCP-сервер для работы с системой управления тестами
[Тейсти](https://<internal host>).

Репозиторий `testy-plugin` — самостоятельный продукт: он же маркетплейс
`mlg-qa`, он же каталог плагина (`.claude-plugin/marketplace.json` в корне).
Плагин самодостаточен: для установки в OMP не нужен клон consumer-проекта.
Любой проект ставит плагин из этого маркетплейса; если нужен Python-клиент
напрямую, пакет `testy_mcp` ставится из каталога `testy-mcp` (см. «Разработка
и релиз»).

## Состав

### Скиллы

| Скилл | Назначение |
|---|---|
| `testy-autotest-metadata` | Единственная точка синхронизации метаданных автотеста: `auto_name` и project-scoped lifecycle roles, разрешённые по полному словарю меток; при явном запросе — переход `manual_unreviewed` → `reviewed`, сохранение остальных меток. Одна проверенная запись через `testy_autotest_metadata_sync` |
| `testy-manual-review` | Ревью ручных кейсов в тест-плане Тейсти: полнота, дизайн-техники, дубли, аналоги; интерактивный список правок по общему стандарту. Для `a client project` поставляется отдельная калибровка. Правила можно заменить внешним каталогом, переданным в запросе, — без релиза плагина. Метки кейса выводятся как есть; кодовая база и метаданные не проверяются и не меняются |
| `testy-case-search` | Поиск кейсов Тейсти по режиму (`manual`/`auto`) или по произвольной метке проекта (`--label <имя>`) — кандидаты в автоматизацию, на доработку или срез по метке; отчет с авторами и необязательной кодовой сверкой привязок. Имена меток резолвятся через `testy_label_list` и берутся из словаря проекта как есть. Сверка требует подтверждённого имени маркера и запускается через `scripts/case_bindings.py` |
| `testy-case-contract` | Канонический контракт кейса Тейсти: поля payload и их авторский смысл, жизненный цикл статусных меток, канонические ссылки, конверт офлайн-снапшота от `testy_case_snapshot`. Нормативный текст — в `references/case_contract.md` |
| `testy-review-finish` | Завершение ревью кейса: project-scoped переход `manual_unreviewed` → `reviewed` одной проверенной записью (`testy_case_review_finish`), статус записи плана (`testy_plan_test_status_set`) и опциональный комментарий записи плана; при посторонних метках и при нескольких планах скилл спрашивает пользователя |
| `testy-create-skill` | Инструмент разработчика плагина: authoring-воркфлоу — собрать новую поставляемую возможность из запроса, переиспользуя текущий MCP-каталог или расширяя существующий сервер `api`. Работает только в исходном чекауте `testy-plugin`, скрыт от автовызова (`disable-model-invocation: true`) и запускается явно: `/skill:testy-create-skill <описание возможности>` |
| `testy-case-replay` | Инструмент разработчика плагина: прогон корпуса юзеркейсов по MCP-поверхности свежими сессиями OMP со структурированным ревью использованной поверхности. Работает только в исходном чекауте `testy-plugin`, скрыт от автовызова (`disable-model-invocation: true`) и запускается явно: `/skill:testy-case-replay <запрос>` |

Потребительские скиллы плагина специфичны для Тейсти и не требуют файлов из
чужого репозитория. Два скилла-инструмента разработчика оперируют исходником
самого плагина: они поставляются вместе с ним и самодостаточны внутри него —
обращаются только к его же `testy-mcp/`, корневому `skills/` и своим
`references/`. Каждый скилл самодостаточен вместе со своими `references/`.
Общие инженерные гайды и процедуры, привязанные к инструментам конкретного
проекта, плагином не дистрибутируются (см. «Ограничения»).

### Внешние правила ревью

По умолчанию `testy-manual-review` читает встроенные `references/review_standard.md` и `references/a client project-calibration.md`. Чтобы править правила без релиза плагина, передайте в запросе каталог `rules_root`:

```text
Отревьюй кейс 123, правила: .testy/manual-review
```

В каталоге:

- `review_standard.md` — обязателен; полностью заменяет общий стандарт;
- `calibration.md` — опционален; полностью заменяет калибровку.

Файлы не смешиваются со встроенными. Плагин не хардкодит путь и не требует каталог: без `rules_root` работают встроенные файлы. Если `rules_root` передан, но каталог отсутствует, не читается или `review_standard.md` пуст, ревью останавливается с ошибкой.

### Testy MCP-сервер

`testy-mcp-server` — stdio-сервер с 137 инструментами над REST API Тейсти
(кейсы, планы, результаты, комментарии, статусы, сьюты, метки, параметры,
пользователи, вложения; списки параметров и пользователей, проекции записей
плана и локальная пагинация вложений; синхронизация метаданных автотеста —
`auto_name` и lifecycle roles, разрешённые через полный project-scoped словарь
меток; завершение ревью кейса — `testy_case_review_finish` разрешает роли
`manual_unreviewed` и `reviewed`, меняет метки по id и сохраняет остальные; постановка
текущего статуса записи плана — `testy_plan_test_status_set`;
защищённые операции требуют подтверждения).
Для lifecycle roles плагин принимает только controlled candidate spellings
`manual_unreviewed` = `new`/`status:new`, `reviewed` = `rev`/`status:rev` и
`automation` = `auto`/`status:auto`. Словарь читается целиком для выбранного
проекта, сопоставление использует только `strip`/`casefold`, ровно ноль совпадений
даёт `not_found`, больше одного — `ambiguous`; first/last match не выбирается.
Названия в verified/dry-run результатах — фактические имена project labels, а
unrelated labels сохраняются.
Статусы результатов берутся из словаря статусов проекта: инструменты записи
принимают имя или номер статуса, а неизвестное имя отвергается со списком
доступных.
Список кейсов (`testy_case_list`) фильтруется по сьюте, поиску, меткам проекта и
архиву: метки резолвятся из словаря проекта и по имени, и по числовому `id`
(неизвестное имя или id — ошибка `not_found` до обращения к кейсам), несколько
меток объединяются по «или», `search_case_insensitive: true` включает
Unicode-регистронезависимое сопоставление имени с нормализацией `ё`/`е`,
`is_archive: true` добавляет архивные кейсы к активным, а `archived_only: true`
оставляет только архивные кейсы с корректным `total`. Параметр `fields`
проецирует выдачу на выбранные поля, а в `meta` приходят `total` (число кейсов,
подходящих под фильтры), `filters` (применённые параметры поиска и архивной
области), `labels_resolved` (во что разрешились запрошенные метки) и `next_page`.
Пагинация зависит от режима: обычный обход идёт upstream, и тогда `next_page` —
полный URL следующей страницы Testy (пустой на последней); когда плагин режет
выборку локально (`search_case_insensitive` или `archived_only`), `next_page` —
это номер следующей страницы целым числом, а продолжение требует повторить те же
фильтры и передать этот номер. Ту же локальную нарезку с целочисленным
`next_page`, `meta.total` и пустой страницей за последней отдают
`testy_result_list`, `testy_plan_tests_list` и `testy_attachment_list`;
`testy_project_list` с `project_id` фильтрует всю доступную коллекцию, а не одну
страницу, возвращая проект с `total` 1 и пустым `next_page`, а неизвестный id —
честный пустой результат с `total` 0. Страница за последней отдаёт пустой
список с `total`, а не ошибку, и пустой результат поэтому отличим от неизвестной
метки. Выдача всегда упорядочена по `id` кейса, поэтому постраничный обход
возвращает каждый кейс ровно один раз.
Сводка по проекту — `testy_case_stats`: одним вызовом считает кейсы в разрезе
метки (`group_by: "label"`, включая метки, которых нет ни на одном кейсе), сьюта
или архивности, с опциональным ограничением по сьюту.

### Настройки
#### Внешние параметры

При первом запуске MCP-сервер создаёт пользовательский файл `~/.config/testy/plugin.env` из встроенного шаблона (или `$XDG_CONFIG_HOME/testy/plugin.env`). Пользователь только вписывает значения и держит файл закрытым (`chmod 600`).

Файлы настроек читаются в такой последовательности с указанным приоритетом: `TESTY_ENV_FILE` (если задан, он используется один) → ближайший `.env`, найденный подъёмом от рабочего каталога вверх → домашний файл → `.env` рядом с пакетом; переменные окружения процесса перекрывают файлы. Поиск вверх означает, что сессия, запущенная из вложенного каталога проекта, видит `.env` его корня. В домашнем файле обычно задаются `TESTY_URL` и `TESTY_USERNAME`/`TESTY_PASSWORD` или `TESTY_API_TOKEN`, а проект передаёт `TESTY_PROJECT_ID` через свою конфигурацию. Скиллы получают `settings_file` (файл, который реально дал значения; `null`, если значения пришли не из файла), `settings_template` (файл-шаблон, куда вписывать значения), `base_url`, `project_id` и признак `configured` только через инструмент `testy_config`. Когда настроек не хватает, ошибка перечисляет места поиска.

#### Профиль каталога инструментов

По умолчанию сервер объявляет модели все 137 инструментов (`TESTY_MCP_PROFILE=full`). Значение `core` сужает видимый каталог до 62 инструментов, которых достаточно потребительским скиллам: кейсы, планы и их состав, записи плана, результаты, комментарии, вложения, метки, статусы, обзор и ревью. Инструменты вне профиля не объявляются, а вызов отвечает `unsupported` до обращения к Testy. Профиль выбирается аргументом `testy-mcp-server --profile core` (он перекрывает переменную) или переменной окружения `TESTY_MCP_PROFILE`; `.mcp.json` передаёт серверу `${TESTY_MCP_PROFILE:-}`, поэтому достаточно задать её в окружении сессии, а пустое значение означает профиль по умолчанию. В профиле `core` ответ `testy_capabilities` — прежняя матрица интеграции плюс `active_profile`, `active_tools` и `profile_note`. Профиль не заменяет права Testy и не отменяет подтверждения записей: он только сокращает каталог.

## Установка (OMP)

1. Добавить маркетплейс — этим репозиторием. OMP принимает две формы источника:
   `owner/repo` (GitHub) и путь к локальному клону; каталог лежит в корне
   репозитория, поэтому добавлять нужно именно корень:
   `/marketplace add Lenni007007/testy-plugin` (или
   `/marketplace add /путь/к/клону/testy-plugin` для локального клона).
Имя `.claude-plugin` — конвенция каталога OMP (OMP ищет манифест только в
`.claude-plugin/` или `.omp-plugin/`; переименовывать нельзя). Производственный
runtime этого релиза — OMP; запуск MCP под Claude Code здесь не заявляется без
отдельной проверки совместимости.
2. Установить плагин: `/marketplace install testy@mlg-qa`.
3. MCP-сервер устанавливается автоматически: при старте сессии OMP
   запускает его через `uvx --from <кеш плагина>/testy-mcp
   testy-mcp-server` — при первом запуске uvx сам соберёт пакет и его
   зависимости в изолированное окружение (нужен [uv](https://<internal host>/uv/);
   при последующих запусках старт ~1 сек). Ручной `pip install` не нужен.
   Альтернатива для машин без uv: `pip install <путь к кешу
   плагина>/testy-mcp` (или `pip install ./testy-mcp` из клона этого
   репозитория) — тогда OMP найдёт бинарь `testy-mcp-server` в PATH
   только если вернуть в `.mcp.json` простую команду; по умолчанию
   используется uvx-вариант.
4. Заполнить настройки Testy — см. раздел «Настройки».

### Команды для установки и обновления

Эквивалентные команды CLI OMP:

```bash
omp plugin marketplace add Lenni007007/testy-plugin
omp plugin marketplace update mlg-qa
omp plugin install testy@mlg-qa
omp plugin install --force testy@mlg-qa
omp plugin upgrade testy@mlg-qa
omp plugin uninstall testy@mlg-qa
```

`marketplace update` перечитывает каталог из источника: без него установка берёт
закэшированную копию каталога и может выдать прошлую версию плагина.

Для разработки на своей машине вместо GitHub-источника можно добавить локальный клон:
`omp plugin marketplace add /путь/к/клону/testy-plugin`. Репозиторий приватный, поэтому
git должен уметь его склонировать: `gh auth setup-git` (или другой рабочий credential
helper для `https://github.com`).

Пакет требует Python `>=3.12`. Проверка package tests и release metadata:

```bash
cd testy-mcp
uv run --extra dev pytest tests -q
# Машинная проверка версий — команда из раздела «Разработка и релиз».
```

## Проверка

- `/mcp` показывает сервер `testy:api` (плагин `testy`, ключ сервера `api` в
  `.mcp.json`).
- Инструменты монтируются как `mcp__testy_api_testy_<имя>`, например
  `mcp__testy_api_testy_case_get`: префикс `mcp__<плагин>_<ключ сервера>_`, затем
  имя инструмента.
- Сервер поднимается и отдаёт инструменты даже без кредов Тейсти: handshake проходит,
  `testy_capabilities` и `testy_config` отвечают, а вызовы, которым нужен HTTP,
  возвращают `configuration_error`, пока `TESTY_URL` не задан в файле из шага 4.
- В автодополнении доступны `$testy-autotest-metadata`, `$testy-manual-review`, `$testy-case-search`, `$testy-case-contract`, `$testy-review-finish`, а также инструменты разработчика плагина `$testy-create-skill` и `$testy-case-replay`.
- Вызов инструмента `testy_capabilities` отвечает без ошибок, и в `data.case` есть `autotest_metadata_sync`.
- Инструмент синхронизации метаданных смонтирован как
  `mcp__testy_api_testy_autotest_metadata_sync` и требует все три входа:
  `case_id`, `auto_name`, `replace_status_new`.
- После первого запуска существует `~/.config/testy/plugin.env` (или файл в `$XDG_CONFIG_HOME`).
- Вызов `testy_config` возвращает `settings_file`, `settings_template`, `base_url`, `project_id` и `configured`.
- Ответ любого инструмента — конверт `{ok, data, meta}`: потребителю следует читать
  `structuredContent` результата MCP (в текстовой части лежит тот же JSON), потому что
  промежуточный мост может переупаковать текстовую часть и добавить свои поля.
- `meta` дублирует `total`, `labels_resolved` и `next_page`, которые уже лежат в `data`:
  читающий `data` ничего не теряет, а Python-клиент `testy_mcp.TestyMcpClient` возвращает
  именно `data`, без конверта и без `meta`.

## Самодиагностика и feedback

Плагин поставляет OMP-расширение `extensions/testy-feedback/index.ts`. По умолчанию
система выключена: без явного `/testy-feedback on` расширение не собирает вызовы
инструментов, не пишет файлы feedback и не открывает браузер. После включения оно
наблюдает только завершённые результаты инструментов и держит агрегат текущей сессии
в памяти.

Собираются имя Testy-инструмента, имена верхнеуровневых аргументов, закрытый код
результата, счётчики вызовов и фиксированный класс повторяющегося пути. Значения
аргументов, содержимое ответов и тексты команд не сохраняются: проверка fallback
сводится к одному boolean-сигналу.

После первого finding, который требует внимания, интерактивная main-сессия предлагает
команду `/testy-feedback report`. Если согласие ещё не предоставлено, команда показывает
точный JSON bundle и спрашивает согласие; после подтверждения расширение сохраняет его,
сохраняет последний отчёт и открывает предзаполненную GitHub issue form. Submit нажимает
пользователь: расширение не содержит токен и не отправляет issue само. Завершение хода
агента не ожидает ответа на диалог.

Локальные данные находятся в `$XDG_CONFIG_HOME/testy/feedback/` или
`~/.config/testy/feedback/`:

- `consent.json` — `off`, `pending` или `granted` (`schema_version` 2); отсутствие файла
  равнозначно `off`. Файл `schema_version` 1 читается так: `granted` остаётся
  включённым, `pending` и `declined` становятся `off`;
- `aggregates.json` — только счётчики finding, даты и fingerprint последнего отчёта;
- `last-report.json` — точный bundle и `issue_url`, чтобы скопировать их, если браузер не
  открылся.

`/testy-feedback report` позволяет просмотреть payload и явно запросить отчёт;
`/testy-feedback status` показывает согласие, состояние хранилища и счётчики.
Доступны команды `/testy-feedback <status|report|on|off|clear>`: `on` включает сбор
в режиме `pending` — отчёт по-прежнему требует подтверждения, `off` полностью
выключает систему и очищает буфер сессии, `clear` удаляет каталог feedback целиком.
Небезопасные права каталога или файлов блокируют постоянное хранение; при выключенной
системе такие файлы не читаются и не изменяются, а `/testy-feedback status` показывает
причину и команду исправления. Права и ACL плагин не меняет автоматически. Для
постоянного отключения расширения добавьте
`disabledExtensions: [extension-module:testy-feedback]` в `~/.omp/agent/config.yml`.
На уровне окружения `TESTY_FEEDBACK=off` или `DO_NOT_TRACK=1` перекрывают любой файл
и останавливают сбор, запись и открытие на каждом событии; `TESTY_FEEDBACK=auto`
включает сбор и автоматический отчёт на эту сессию без диалога и не сохраняется в
`consent.json`.

Никогда не отправляются значения аргументов, `prompt`, `expect`, тексты сообщений и
ошибок, идентификаторы и имена кейсов, планов, меток и сьюитов Testy, `base_url`,
`project_id`, `case_id`, `next_page`, credentials, raw `content`/`details`, пути
домашнего каталога и журналы сессий. Поля `expected`, `replay` и `regression_case`
предстоит заполнить maintainer'у в форме.

## Ограничения

Плагин дистрибутирует скиллы для работы с Тейсти и два скилла-инструмента
разработки самого плагина; ни один из них не зависит от конкретного
consumer-репозитория. Всё остальное живёт по своим местам:

- Процедуры, зависящие от инструментов consumer codebase, остаются в её собственном agent tooling. Необязательная сверка `testy-case-search` требует подтверждённой кодовой базы, доступного Python `tests/` и имени маркера: `--codebase <path>` задаёт корень, `--decorator <name>` нужен только при запуске сканера. Без подтверждённого соглашения или полного исходного дерева сверку пропускают.
- `testy-manual-review` применяет общий стандарт; для `a client project` поставляется отдельная калибровка (словарь, эталон, baseline, оси аналогов). Consumer checkout не требуется. Правила можно заменить внешним каталогом, переданным в запросе; он не входит в поставку и не обязателен. Метки кейса выводятся как есть; сверка `auto_name` с кодовой базой и изменения метаданных не выполняются. `--codebase` и `--decorator` не являются параметрами manual-review.
- Общие инженерные гайды также остаются в consumer-проекте и не дистрибутируются
  этим плагином.
- Создание баг-тасок в TFS/Azure DevOps выполняется средствами consumer-проекта
  или пользовательского окружения, плагином не дистрибутируется.

## Разработка и релиз

Правки плагина делаются в этом репозитории: он же источник скиллов, пакета
`testy-mcp` и манифестов. Проект-потребитель добавляет репозиторий как
маркетплейс и ставит плагин из него; корневую раскладку менять нельзя: корень —
это каталог плагина, а `testy-mcp/` лежит в корне, потому что и кэш плагина,
и прямая установка пакета пиннят этот путь.

Новый поставляемый скилл создаётся только через репозиторный authoring-скилл:

```bash
omp -p --auto-approve --cwd . '/skill:testy-create-skill <описание возможности>'
```

Authoring-скилл живёт в `skills/testy-create-skill/` и поставляется вместе с
плагином как инструмент разработчика плагина: он помечен
`disable-model-invocation: true`, поэтому модель не вызывает его по своей
инициативе, а запускается он только явной командой
`/skill:testy-create-skill <описание возможности>`. Поток
сначала переиспользует текущий MCP-каталог checkout, а когда нужной операции в
нём нет — расширяет только существующий сервер `api` полным cutover
(`TestyService`, `tool_definitions()`, dispatch, `TestyMcpClient`, package tests,
`capabilities()`, версии пакета и плагина) и прогоняет машинные гейты
`skills/testy-create-skill/scripts/skill_gate.py` в фазах `draft` и
`release`, unit-тесты гейта и package suite. Нормативные правила — в
`skills/testy-create-skill/references/skill_authoring_standard.md`.

Живую MCP-поверхность проверяет раннер
`skills/testy-create-skill/scripts/mcp_smoke.py`: он поднимает checkout как
STDIO MCP-сервер, сверяет `tools/list` с каталогом checkout и вызывает
поверхность по протоколу — чтение на безопасном входе и, по явному разрешению,
обратимую запись с возвратом исходного состояния. Креды Тейсти и идентификатор
обратимого кейса в репозиторий не попадают: раннер берёт их из файла настроек
вне репозитория, из `TESTY_ENV_FILE` или из переменных окружения и отвергает
файл настроек внутри репозитория (`credential_scope`); сами файлы `.env` и
`.env.*` уже в `.gitignore`. Без доступного Тейсти он отвечает `gate_failed` и
`mcp_smoke: blocked`, и релизный коммит не создаётся.

```bash
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root .
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root . \
  --case-id <обратимый кейс> --allow-write
```

Проверка запускается только локально: инстанс Тейсти резолвится в приватный
адрес, поэтому облачный раннер до него не доходит, и удалённого запуска у
плагина нет.

Поверхность плагина глазами потребителя измеряет replay-раннер
`skills/testy-case-replay/scripts/replay_runner.py`: он прогоняет корпус
юзеркейсов `skills/testy-case-replay/cases.jsonl` свежими сессиями OMP, где
каждая сессия получает один пользовательский запрос и заканчивается
структурированным ревью использованной поверхности. Раннер ничего не пишет в
репозиторий: binding и артефакты прогона живут вне него, а write-кейсы работают
только в песочном проекте, трогают лишь то, что создали сами, и возвращают
песочницу к состоянию до прогона — это проверяют два read-only снимка песочницы,
снятые до и после записи. Нормативные правила прогона — в
`skills/testy-case-replay/references/replay_standard.md`, карта поверхности —
в `skills/testy-case-replay/references/functionality_map.md`.
Для отдельного ordinary-user среза maintainer передаёт внешний manifest в
`skills/testy-case-replay/scripts/scenario_report.py` через
`--scope-manifest <path вне checkout>`. Join-отчёт проверяет фиксированные 24 read и
20 write case ids для low-level Test Plans & Results content, выбирает последнюю
complete summary и отдельно печатает functional coverage и formal evidence; excluded
test-run, permission/admin/dictionary flows и global corpus verdict не понижают functional status среза.

Корпус не должен отставать от каталога: гейт
`skills/testy-case-replay/scripts/corpus_gate.py` сверяет его с
`tool_definitions()` checkout и отвергает корпус, в котором появился неизвестный
инструмент или не покрыт инструмент каталога. Unit-тесты раннера и гейта лежат в
`skills/testy-case-replay/tests/` и запускаются без живого Тейсти:

```bash
uv run --project testy-mcp python skills/testy-case-replay/scripts/corpus_gate.py --repo-root .
uv run --project testy-mcp python -m unittest discover -s skills/testy-case-replay/tests -p 'test_*.py'
```

Важно про релизный гейт: `skill_gate.py` проверяет **предстоящий** релиз, поэтому
после релизного коммита и тега он ожидаемо красный — он видит, что патч версии не
поднят, и что тег уже существует. Так и у всех прошлых релизов: гейт прогоняется
до коммита, а не после.

Выпуск версии:

1. Версии плагина и Python-пакета независимы. Для этого релиза plugin
   distribution version — `0.2.72` в `.claude-plugin/plugin.json`, `package.json` и в
   entry `plugins[0].version` каталога; package version — `0.2.42` в
   `testy-mcp/pyproject.toml`.
2. Любое пользовательское изменение плагина — скиллы, документация, манифесты, раскладка — повышает версию плагина. Изменения только в `testy-mcp/tests/**` могут сопровождать skill-only релиз без повышения версии пакета.
   Изменения runtime или конфигурации `testy-mcp/` вне `tests/**`, а также изменения `.mcp.json`, требуют scope `mcp-extension` и повышения версий пакета и плагина.
3. Версия плагина задаёт identity установки и кэш OMP:
   `<кеш>/mlg-qa___testy___<plugin version>/`. Handshake MCP сообщает версию
   Python-пакета, поэтому для этого релиза он должен сообщать `0.2.42`, а
   identity установки и каталога — `0.2.72`.
4. Добавить запись о релизе в `CHANGELOG.md` (тем же коммитом, что и повышение
   версий).
5. Создать annotated tag `v<plugin version>` на коммите релиза. Опубликованный
   тег не переставляется, не пересоздаётся и не переиспользуется: новая правка —
   новый тег.
6. Перед публикацией выполнить машинную проверку метаданных, package identity и
   согласованности релиза:

   ```bash
   cd testy-mcp
   uv run --extra dev python - <<'PY'
   import importlib.metadata as metadata
   import json
   import os
   import re
   import tomllib
   from pathlib import Path

   root = Path("..")
   os.environ["TESTY_ENV_FILE"] = str(root / "testy-mcp/.release-check-missing.env")
   plugin = json.loads((root / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
   entry = json.loads((root / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))["plugins"][0]
   project = tomllib.loads((root / "testy-mcp/pyproject.toml").read_text(encoding="utf-8"))["project"]
   package = project["version"]
   package_manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))
   assert package_manifest["version"] == plugin["version"], (package_manifest["version"], plugin["version"])
   assert "./extensions/testy-feedback/index.ts" in package_manifest["omp"]["extensions"]
   assert entry["name"] == plugin["name"] == "testy"
   assert entry["version"] == plugin["version"], (entry["version"], plugin["version"])
   assert package == metadata.version("testy-mcp"), (package, metadata.version("testy-mcp"))

   lock = tomllib.loads((root / "testy-mcp/uv.lock").read_text(encoding="utf-8"))
   locked = next(item["version"] for item in lock["package"] if item["name"] == "testy-mcp")
   assert locked == package, (locked, package)

   from testy_mcp.server import tool_definitions

   catalog = len(tool_definitions())
   declared = int(re.search(r"(\d+) tools", project["description"]).group(1))
   assert declared == catalog, (declared, catalog)
   readme = (root / "README.md").read_text(encoding="utf-8")
   documented = int(re.search(r"(\d+) инструмент", readme).group(1))
   assert documented == catalog, (documented, catalog)

   changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
   latest = next(line for line in changelog.splitlines() if line.startswith("## "))
   assert latest.startswith(f"## {plugin['version']} — "), latest
   assert f"Плагин {plugin['version']}, пакет `testy-mcp` {package}." in changelog
   agents = " ".join((root / "AGENTS.md").read_text(encoding="utf-8").split())
   assert f"plugin `{plugin['version']}`" in agents and f"package `{package}`" in agents

   print(f"release metadata: ok; plugin identity {plugin['version']}, package {package}, catalog {catalog} tools")
   PY
   ```

7. Проверить релиз в чистой сессии OMP: `omp plugin marketplace update mlg-qa`,
   затем `/marketplace install --force testy@mlg-qa`, затем `testy_capabilities`,
   `tools/list` и handshake.

После публикации репозиторий добавляется как маркетплейс по URL, а не по
локальному пути; раскладка при этом не меняется.

## Обновление

```bash
omp plugin marketplace update mlg-qa
omp plugin upgrade testy@mlg-qa
```

Сначала обновляется каталог маркетплейса, потом плагин: установка берёт каталог из
кэша, поэтому без первого шага вторая команда может не увидеть новую версию.
Соблюдайте правила независимых версий из раздела «Разработка и релиз»:
plugin-only/docs/skill changes bump только plugin version; тестовые изменения только в `testy-mcp/tests/**` могут сопровождать skill-only релиз без повышения версии пакета.
Runtime/config изменения `testy-mcp/` и изменения `.mcp.json` требуют повышения версий пакета и плагина. Handshake должен равняться package version, а install/cache/catalog identity — plugin version.
