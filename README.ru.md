# testy

QA-скиллы и MCP-сервер для self-hosted инстанса системы управления тестами
[Тейсти](https://testy.example). Распространяется как плагин маркетплейса `mlg-qa`.

**English version: [README.md](README.md).**

## Установка через агента

Вставьте в OMP, Claude Code или любой хост с маркетплейсом:

```text
Установи плагин `testy` из маркетплейса `Lenni007007/testy-plugin` (имя маркетплейса `mlg-qa`),
затем запусти `testy-mcp-server configure` (лаунчер из каталога установленного плагина) и проверь
`testy-mcp-server doctor --live`. Если инструмент отвечает `configuration_error`, передай мне его поле `help`.
```

<details>
<summary>То же вручную</summary>

```bash
# OMP
omp plugin marketplace add Lenni007007/testy-plugin
omp plugin marketplace update mlg-qa
omp plugin install testy@mlg-qa

# Claude Code
/plugin marketplace add Lenni007007/testy-plugin
/plugin install testy@mlg-qa

# Codex
codex plugin marketplace add Lenni007007/testy-plugin

# Gemini CLI
gemini extensions install https://github.com/Lenni007007/testy-plugin
```

</details>

## Настройка

Сервер поднимается без кредов: handshake проходит, `testy_config` отвечает, а любой
вызов, которому нужен HTTP, возвращает `configuration_error` с готовой командой в
поле `help`. Больше ничего не ломается.

Claude Code спрашивает значения сам (`userConfig` в `.claude-plugin/plugin.json`,
секреты — в его хранилище кредов). Gemini CLI заполняет объявленные `settings`.
Остальным хостам нужен пользовательский файл:

```bash
P=$(ls -d ~/.omp/plugins/cache/plugins/mlg-qa___testy___* | sort -V | tail -1)
"$P/bin/testy-mcp-server" configure --url https://testy.example --project-id 13 --username <логин>
"$P/bin/testy-mcp-server" doctor --live     # код 0 и authenticated: true
```

Пароль запрашивается без эха, берётся из `TESTY_PASSWORD` или подаётся пайпом из
менеджера секретов (`--password-stdin`/`--token-stdin`). Файл —
`~/.config/testy/plugin.env`, права `0600`, путь внутри git-репозитория отклоняется.
Секреты никогда не попадают в argv.

Порядок настроек: `TESTY_ENV_FILE` (заменяет всё) → домашний файл → ближайший `.env`
от рабочего каталога вверх → `.env` рядом с пакетом. Окружение процесса перекрывает
любой файл.

## Скиллы

| Скилл | Назначение |
|---|---|
| `testy-autotest-metadata` | Привязка кейса к автотесту: `auto_name` и project-scoped lifecycle-метки, разрешённые по полному словарю; по явному запросу `manual_unreviewed` → `reviewed`. Одна проверенная запись через `testy_autotest_metadata_sync` |
| `testy-manual-review` | Ревью ручных записей плана и кейсов: полнота, дизайн-техники, дубли, аналоги, интерактивный список правок. Проектную калибровку даёт внешний каталог правил, без релиза. Метки кейса выводятся как есть, кодовая база не затрагивается |
| `testy-case-search` | Поиск кейсов по режиму (`manual`/`auto`) или по метке проекта; необязательная сверка привязок кода через `scripts/case_bindings.py` при подтверждённом имени маркера |
| `testy-capabilities` | Ответ на вопрос «что умеет плагин и его MCP-сервер»: одно чтение фиксированного обзора через `testy_overview`, по группам, с гарантиями записи, границами, активным профилем и списком потребительских скиллов. Только чтение |
| `testy-case-contract` | Канонический контракт кейса: поля payload и их смысл, lifecycle-метки, канонические ссылки, офлайн-конверт `testy_case_snapshot`. Нормативный текст — в `references/case_contract.md` |
| `testy-review-finish` | Завершение ревью: `manual_unreviewed` → `reviewed` через `testy_case_review_finish`, статус записи плана и необязательный комментарий. При посторонних метках или нескольких планах спрашивает пользователя |
| `testy-create-skill` | Инструмент разработчика плагина: собрать одну поставляемую возможность из запроса, переиспользуя каталог или расширяя единственный сервер `api`. Скрыт от автовызова |
| `testy-plugin-analysis` | Инструмент разработчика плагина: локальный разбор одной сессии агента — инвентаризация, нормализация, подсчёты, отчёт с доказательствами. Сам ничего не читает и не пишет |

Потребительские скиллы требуют только плагин. Скиллы разработчика работают с этим
чекаутом и не выходят за него. Общие инженерные гайды и процедуры конкретного
проекта здесь не поставляются.

Скиллы также вызываются по имени: `$testy-capabilities`, `$testy-autotest-metadata`,
`$testy-manual-review`, `$testy-case-search`, `$testy-case-contract`,
`$testy-review-finish`, `$testy-create-skill`, `$testy-plugin-analysis`.

## MCP-сервер

`testy-mcp-server` — stdio-сервер с 138 инструментами над REST API Тейсти: кейсы,
планы и их состав, результаты, комментарии, статусы, сьюты, метки, параметры,
пользователи, вложения, обзоры ревью и метаданные автотестов. Списки поддерживают
серверную и локальную пагинацию; записи идут по схеме read-modify-write со свежим
чтением и проверкой. Разрушительные операции требуют `expected_version` и
подтверждение, равное id ресурса.

Статусы берутся из словаря проекта: запись принимает имя или номер, неизвестное имя
даёт список доступных. Lifecycle-метки разрешаются семантически по полному словарю —
ноль совпадений даёт `not_found`, несколько — `ambiguous`, first match не выбирается.

Ответ любого инструмента — конверт `{ok, data, meta}`: читайте `structuredContent`
результата MCP. Python-клиент `testy_mcp.TestyMcpClient` возвращает только `data`.

`TESTY_MCP_PROFILE=core` сужает каталог до 62 инструментов, нужных потребительским
скиллам; остальные отвечают `unsupported` до обращения к Тейсти. Флаг CLI `--profile`
перекрывает переменную.

Скиллы вызываются и по имени: `$testy-autotest-metadata`, `$testy-manual-review`,
`$testy-case-search`, `$testy-case-contract`, `$testy-review-finish`,
`$testy-create-skill`, `$testy-plugin-analysis`.

## Раскладка

| Путь | Что это |
|---|---|
| `plugin.json`, `mcp.json` | переносимый пакет Agent Plugins 1.0.0 |
| `.claude-plugin/plugin.json`, `.mcp.json` | плагин и MCP-манифест Claude Code |
| `.claude-plugin/marketplace.json` | каталог маркетплейса `mlg-qa` |
| `gemini-extension.json` | расширение Gemini CLI |
| `bin/testy-mcp-server` | лаунчер, находящий пакет по своему каталогу |
| `skills/` | поставляемые скиллы |
| `testy-mcp/` | пакет `testy-mcp`: сервер, сервис, транспорт, клиент |
| `scripts/` | релизный гейт и catalog smoke |
| `.github/workflows/ci.yml` | CI на `main` и в pull request |

Корень репозитория — это и есть каталог плагина, а `testy-mcp/` остаётся в корне:
и кэш хоста, и прямая установка пакета пиннят этот путь.

## Проверка

```bash
/mcp                                     # показывает testy:api
testy_capabilities                       # отвечает и без кредов
testy_config                             # settings_file, setup_command, auth, missing
```

```bash
uv run --project testy-mcp --extra dev pytest testy-mcp/tests -q
uv run --project testy-mcp --extra dev python -m pytest skills/testy-create-skill/tests -q
uv run --project testy-mcp python scripts/release_check.py
uv run --project testy-mcp python scripts/catalog_smoke.py
```

CI (`.github/workflows/ci.yml`) гоняет те же четыре проверки на push в `main` и в
pull request.

Проверка живой поверхности (нужен доступный Тейсти):

```bash
uv run --project testy-mcp python skills/testy-create-skill/scripts/mcp_smoke.py --repo-root .
```

## Разработка

Новый поставляемый скилл создаётся только через репозиторный гейт:

```bash
omp -p --auto-approve --cwd . '/skill:testy-create-skill <описание возможности>'
```

Гейт — `skills/testy-create-skill/scripts/skill_gate.py` (фазы `draft` и `release`);
нормативные правила — в
`skills/testy-create-skill/references/skill_authoring_standard.md`.

Текущий релиз: plugin version — `0.2.82`, package version — `0.2.49`.

Выпуск: поднять патч плагина (и патч пакета с `uv.lock` для любых изменений в
`testy-mcp/` вне тестов), добавить запись в `CHANGELOG.md`, пройти
`scripts/release_check.py`, закоммитить, поставить тег `v<версия плагина>`.
Опубликованный тег не переставляется.

```bash
omp plugin marketplace update mlg-qa && omp plugin upgrade testy@mlg-qa
```

## Лицензия

[MIT](LICENSE) © Gregory Shayahmetov.
