# testy

QA-скиллы и MCP-сервер для self-hosted инстанса системы управления тестами
[Тейсти](https://testy.example). Распространяется как плагин маркетплейса `mlg-qa`.

**English version: [README.md](README.md).**

Машиночитаемая сводка для агентов: [llms.txt](llms.txt).

## Требования

| Нужно | Зачем |
|---|---|
| `git` | маркетплейс — это git-репозиторий |
| `uv` в `PATH` | `bin/testy-mcp-server` выполняет `uvx --from <плагин>/testy-mcp testy-mcp-server`; без `uv` плагин установится, но сервер не поднимется |
| Python 3.12+ | этого требует пакет `testy-mcp`; `uv` сам подтянет интерпретатор, если его нет |
| сеть до GitHub | `marketplace add`, `update` и `upgrade` |
| креды Тейсти | плагин стартует и без них, но обращается к API только после заполнения файла настроек |

Репозиторий публичный, доступ никому выдавать не нужно: `marketplace add` анонимно клонирует
его в кэш плагинов. Копировать чекаут руками не требуется.

## Установка через агента

Вставьте это любому агенту. Он сам определяет хост, поэтому один текст годится для любого харнесса:

```text
Установи мне плагин `testy` из https://github.com/Lenni007007/testy-plugin

Сначала получи пакет. Его устанавливают только OMP и Claude Code; на всех остальных хостах
склонируй: `git clone --depth 1 https://github.com/Lenni007007/testy-plugin "$P"` в каталог,
подходящий этому хосту (например `~/.codex/plugins/testy`), где `$P` — этот каталог.

Выбери путь для хоста, в котором ты работаешь, и не угадывай:
- OMP или Claude Code: `omp plugin marketplace add Lenni007007/testy-plugin`, затем
  `omp plugin install testy@mlg-qa` (Claude: `/plugin marketplace add`, `/plugin install testy@mlg-qa`).
  Квалификатор `@mlg-qa` обязателен: голое имя `testy` — посторонний npm-пакет.
- Codex: подкоманды `plugin` там нет. Зарегистрируй `codex mcp add testy --env
  TESTY_ENV_FILE=~/.config/testy/plugin.env -- "$P/bin/testy-mcp-server"` и скопируй
  `"$P"/skills/testy-*` в `~/.codex/skills/`.
- Hermes: установщика плагинов нет. Используй `hermes mcp add`, а `$P/skills` впиши в
  `skills.external_dirs` в `~/.hermes/config.yaml` вместо копирования.
- OpenClaw: `openclaw plugins install --link "$P" --force --accept-capabilities`.
- Cursor или VS Code / Copilot: оба ставят бандл из маркетплейса или из каталога-источника.
- Ни один не подходит: создай одну запись `mcpServers` с абсолютным
  `uvx --from "$P/testy-mcp" testy-mcp-server` и скопируй `"$P"/skills/testy-*` туда, где
  хост ищет скиллы.

`$P` — этот установленный или склонированный каталог плагина; для OMP, например,
`~/.omp/plugins/cache/plugins/mlg-qa___testy___*/`. Требования: `uv` в PATH, Python 3.12+.
Никогда не клади креды в репозиторий или в argv.

Затем запусти `testy-mcp-server doctor --live` и покажи результат. Скажи, какой путь выбрал.
В конце вызови `testy-onboarding`, покажи состояние подключения и предложи первый шаг.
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

# Codex (проверено на codex-cli 0.111.0: подкоманды `plugin` нет, поэтому сервер
# регистрируется командой mcp, а скиллы копируются в обнаруженный каталог)
P=$(ls -d ~/.omp/plugins/cache/plugins/mlg-qa___testy___* | sort -V | tail -1)
codex mcp add testy --env TESTY_ENV_FILE=~/.config/testy/plugin.env -- "$P/bin/testy-mcp-server"
cp -r "$P"/skills/testy-* ~/.codex/skills/
# Лаунчер собирает Python-пакет при первом старте, и это может превысить дефолтные
# 10 секунд MCP в Codex: добавьте `startup_timeout_sec = 90.0` в `[mcp_servers.testy]`.

# Gemini CLI
gemini extensions install https://github.com/Lenni007007/testy-plugin

# OpenClaw (распознаёт бандл: скиллы и MCP-сервер `api`)
openclaw plugins install --link "$P" --force --accept-capabilities
openclaw plugins inspect testy          # Format: bundle / Bundle capabilities: skills, mcpServers

# Hermes (установщика плагинов нет: запись MCP плюс общий каталог скиллов)
hermes mcp add testy --command "$P/bin/testy-mcp-server" \
  --env TESTY_ENV_FILE=~/.config/testy/plugin.env --args
# Он спросит «Enable all tools? [Y/n/select]», назвав размер активного каталога в вопросе
# (67 в профиле по умолчанию). Ответьте Y. Неинтерактивного флага нет.
# Вместо копирования скиллов укажите тот же каталог в ~/.hermes/config.yaml:
#   skills: {external_dirs: ["$P/skills"]}

# Cursor и VS Code / Copilot: ставьте сам бандл, а не отдельные записи сервера.
# Cursor  — Customize > Plugins > установка из источника либо маркетплейс команды/импорта
# VS Code — Chat: Install Plugin from Source либо chat.plugins.marketplaces в настройках
# Оба читают переносимые plugin.json + skills/ + mcp.json, поэтому закреплённый контур
# и 10 скиллов приезжают вместе. Рукописный mcp.json — запасной путь, если их нет:
```

</details>

`testy@mlg-qa` — единственная правильная цель. Установка по голому имени плагина ставит
посторонний npm-пакет `testy@0.0.8`, после чего `omp plugin doctor` сообщает `No omp
manifest (not an omp plugin)`: скиллы и MCP-сервер не подключаются. Квалификатор
маркетплейса нужен всегда; проверяйте установленную версию через `omp plugin list` —
там должно быть `testy@mlg-qa (0.2.107)`.

### Рукописная настройка, без плагина

Если хост умеет принимать только запись MCP, сервер — это один объект `mcp.json`.
Эти файлы: `~/.cursor/mcp.json` для Cursor и `~/.copilot/mcp-config.json` для VS Code
Copilot; оба читают ключ `mcpServers` верхнего уровня. В VS Code вместо этого можно
делиться `.mcp.json` в корне рабочего каталога.

```json
{
  "mcpServers": {
    "testy": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "<путь к плагину>/testy-mcp", "testy-mcp-server"],
      "env": { "TESTY_ENV_FILE": "~/.config/testy/plugin.env" }
    }
  }
}
```

Относительный `./bin/testy-mcp-server` — переносимая форма, которую использует сам бандл:
он разрешается от корня плагина, а не от рабочего каталога редактора, поэтому в рукописном
файле оставляйте абсолютный `uvx`. Ни один из редакторов не раскрывает `${PLUGIN_ROOT}`
в пользовательской конфигурации.

## Онбординг после установки

Плагин сам не пишет в чат. В инструкции по установке выше агенту уже поручено запустить знакомство.
В любой момент можно спросить: «Что умеет плагин Testy и с чего начать?» Если клиент не поддерживает
промпты MCP, как Codex, задайте этот вопрос или вызовите скилл `testy-onboarding`.

После настройки агент объяснит назначение каждого из восьми пользовательских скиллов и предложит
3–5 запросов, например «Проверь, нет ли в плане 123 дублей кейса 3685» или «Отредактируй ожидаемый
результат шага 3 в кейсе 3685». В OMP команда `/skill:testy-admin` без аргументов открывает локальную админку.
В тёмном интерфейсе нажмите на карандаш, чтобы изменить запись, на корзину, чтобы удалить её, или на звезду, чтобы сделать аккаунт основным.

Чтобы открыть «Знакомство с Testy», подставьте вместо `<server>` имя сервера из вашего клиента:

- OMP: `/<server>:testy-onboarding`
- Claude Code: `/mcp__<server>__testy-onboarding`
- VS Code: `<server>.testy-onboarding`
- OpenCode: `<server>:testy-onboarding`

Аргументы не обязательны. В `task` можно описать свою задачу. Чтобы открыть «Админка Testy MCP»,
замените `testy-onboarding` на `testy-admin`. Не указывайте в промпте пароль или токен.

## Настройка

Плагин позволяет работать с Тейсти из чата: искать кейсы, смотреть состав тест-плана
или просить ассистента разобрать кейс. Установка добавляет эти инструменты, а настройки
указывают, к какому адресу и проекту обращаться и под какой учётной записью.
После настройки спросите: «Покажи один тест-кейс из моего проекта в Тейсти».
`testy_config` проверяет только наличие настроек. Доступ к проекту подтверждает успешное чтение.

Claude Code спрашивает значения сам (`userConfig` в `.claude-plugin/plugin.json`,
секреты — в его хранилище кредов). Gemini CLI заполняет объявленные `settings`.
Оба предлагают и необязательное закрепление dev-URL рядом с URL, так что пин контура
доступен и там. Остальные хосты читают простой файл настроек, и заполнить его можно
двумя способами.

**Правка файла (по умолчанию).** Файл `~/.config/testy/plugin.env`, права `0600`,
создаётся с шаблоном при первом старте. Откройте и заполните четыре строки:

```bash
$EDITOR ~/.config/testy/plugin.env      # или: testy-mcp-server settings
```

```dotenv
TESTY_URL=https://testy.example
TESTY_PROJECT_ID=13
TESTY_USERNAME=qa
TESTY_PASSWORD=secret
```

`TESTY_URL` — адрес Тейсти, который вы открываете в браузере, без пути к проекту.
`TESTY_PROJECT_ID` — число после `/projects/` в ссылке на проект. Плагин использует
этот проект по умолчанию. Укажите логин и пароль от Тейсти или `TESTY_API_TOKEN`
вместо пары. Пароль или токен внесите в настройки, не отправляйте их в чат. Остальные ключи
(`TESTY_ENV_FILE`, `TESTY_MCP_PROFILE`, `TESTY_MCP_ACCESS`, `TESTY_LOG_LEVEL`,
`TESTY_VERIFY_SSL`, `TESTY_API_TIMEOUT`, `TESTY_PAGE_SIZE`, `TESTY_REVIEW_CALIBRATION`)
необязательны, и ключ, добавленный руками, сохраняется при каждой следующей записи.
`TESTY_LOG_LEVEL` задаёт уровень диагностики в stderr (`WARNING` по умолчанию): плагин
пишет туда операцию, длительность, код и число попыток, но не адрес, не аргументы и не
токен.

**Работа и отладка.** Для рабочих кейсов укажите адрес Testy PROD в `TESTY_URL`,
а `TESTY_DEV_URL` оставьте пустым. Проверьте адрес и проект через `testy_config`.
Контур тестируемого приложения не определяет контур Testy. Если задан `TESTY_DEV_URL`,
обычный MCP блокирует запросы до авторизации, а не переключается на другой сервер.
Если раньше были заданы оба адреса, проверьте учётную запись PROD, вынесите адрес
и учётные данные DEV в отдельный файл вне репозитория, уберите `TESTY_DEV_URL` из
рабочих настроек и окружения процесса, затем перезапустите MCP.

Только для отладки запустите `testy-mcp-server --debug-dev`, указав в `TESTY_ENV_FILE`
путь к отдельному файлу с `TESTY_DEV_URL`. Без этого адреса запросы запрещены.
Другие хосты и перенаправления запрещены, перехода на `TESTY_URL` нет. Локальная
справка и `testy_config` доступны. Для обычной работы `debug_dev` и `pinned_to_dev_url`
должны быть `false`. Сам сервер не определяет назначение контура по адресу.

**Проектный `.env`.** `.env` в рабочем каталоге (или в любом родительском) настраивает
этот репозиторий, не трогая домашний файл — удобно, когда у проектов разные стенды.

Смена одного поля требует одного поля: `configure --url ...` переиспользует сохранённые
логин и пароль (или сохранённый токен), если новые креды не переданы явно.

```bash
P=$(ls -d ~/.omp/plugins/cache/plugins/mlg-qa___testy___* | sort -V | tail -1)
"$P/bin/testy-mcp-server" configure --url https://new-stand.example --project-id 17
"$P/bin/testy-mcp-server" doctor --live     # код 0 и authenticated: true
```

Неинтерактивный путь держит секреты вне argv: пароль запрашивается без эха, берётся из
`TESTY_PASSWORD` или подаётся пайпом (`--password-stdin`/`--token-stdin`). Путь внутри
git-репозитория отклоняется. Запущенная MCP-сессия не подменяет полную конфигурацию
на ходу, поэтому после смены стенда сессию нужно перезапустить.

Порядок настроек: `TESTY_ENV_FILE` (заменяет всё) → домашний файл → ближайший `.env`
от рабочего каталога вверх → `.env` рядом с пакетом. Окружение процесса перекрывает
любой файл.

## Админка

Скажите «Открой настройки Testy» или вызовите `testy_admin`. Из терминала запустите `testy-mcp-server admin` (`--json` для скриптов, Ctrl+C для выхода).
Задайте `settings.browser_opener` или `TESTY_BROWSER_OPENER` как шаблон команды с `{url}`, `{port}` и `{token}`, например `ssh -R {port}:127.0.0.1:{port} хост "open {url}"`. Значения экранируются перед запуском. Без шаблона автоматическое открытие разрешено только в Wayland, macOS или при явном `TESTY_ADMIN_OPEN_DESKTOP=1`; на сервере Linux с Xvfb оно отключено. Если вкладка не открылась, используйте возвращённую ссылку вручную.

Откройте одноразовую ссылку на машине MCP. Для удалённого сервера используйте порт из ссылки:
`ssh -L <порт>:127.0.0.1:<порт> <хост>`. Не пересылайте ссылку. Сессия админки не ограничена по времени (`testy_admin` возвращает `expires_in: null`). Она завершается, когда MCP-сервер останавливается или вы запрашиваете новую ссылку.

- Стенды: задайте общий адрес. Изменение адреса затрагивает все связанные аккаунты. Перед удалением отвяжите их.
- Аккаунты: выберите стенд или свой URL, проект, способ входа и основной аккаунт. В форме редактирования пароль и токен показываются маской. Клик по иконке глаза раскрывает сохранённое значение, повторный клик скрывает. Смена адреса или логина сбрасывает подставленный секрет. Введите его заново. Если адрес и логин прежние, оставьте поле пустым, чтобы сохранить секрет. После успешного сохранения форма аккаунта или стенда закрывается. В CLI вместо `--url` можно передать `--stand prod`.
- Настройки: задайте доступ и параметры сети или импортируйте `plugin.env` в prod/main. Окружение важнее реестра, реестр важнее файла. Приоритет у `--access`, но аккаунт может дополнительно ограничить доступ. Перезапустите MCP для применения изменений. Профиль, путь к файлу окружения и отладка меняются только при запуске.
- Диагностика: проверьте параметры подключения и вход. Данные в Testy не меняются.

Для DEV создайте отдельный стенд (например, `dev`) со своим адресом и аккаунт с `"stand": "dev"`.
`TESTY_DEV_URL` в `plugin.env` закрепляет адрес только для отладки MCP и не относится к стенду или аккаунту.

Локальный `accounts.json` (0600) по-прежнему принимает аккаунты со своим URL. Пример с общим стендом:

```json
{
  "active": "main",
  "stands": {"prod": {"url": "https://testy.example"}},
  "settings": {"access": "write", "verify_ssl": true, "api_timeout": 30, "page_size": 100, "auth_scheme": "Bearer"},
  "accounts": [{"alias": "main", "stand": "prod", "project_id": 13, "username": "qa", "password": "replace-me"}]
}
```

## Аккаунты

Скажите в чате «Добавь аккаунт Тейсти». Скилл `testy-admin` вызывает `testy_account_add` без аргументов.
То же можно сделать из любого MCP-клиента. Откройте одноразовую ссылку на машине MCP в течение 10 минут.
Для удалённого MCP выполните `ssh -L <порт>:127.0.0.1:<порт> <хост>` с портом из ссылки и откройте её локально.

В тёмной форме укажите имя аккаунта, адрес Testy, номер проекта, способ входа (логин и пароль или API-токен),
права доступа и основной аккаунт. Проверьте адрес перед сохранением. В одноразовой форме кнопка с глазом показывает
или скрывает только тот пароль или токен, который вы только что ввели. Не отправляйте
секреты в чат или форму MCP. Первый аккаунт станет основным. Если войти не удалось, запись останется:
запросите новую ссылку для исправления. После сохранения попросите показать аккаунты или переключить сеанс.

Терминальная альтернатива: запустите `testy-mcp-server account add` или полученную `terminal_command` на машине MCP.
Мастер спросит все поля, пароль или токен вводится без эха. Флаги для скриптов работают как раньше.
Чтобы отключить вопросы, добавьте `--no-input`. Редактировать JSONC вручную необязательно.


При первом запуске или вызове `testy-mcp-server account list` плагин создаёт `~/.config/testy/accounts.json`
(права `0600`, каталог `0700`) с JSONC-шаблоном и примерами первого, второго и токен-аккаунта. Существующий файл он не меняет. Раскомментируйте и заполните блок, затем укажите его alias в `active`. Пока аккаунт не выбран, Тейсти использует `plugin.env`. Заполните файл локально и перезапустите MCP:

```jsonc
{
  "active": "qa",
  "accounts": [
    {"alias": "qa", "url": "https://testy.example", "project_id": 13, "username": "qa", "password": "replace-me"}
  ]
}
```

Замените пароль из примера или укажите `token` вместо `username` и `password`.
`account add`, `account use` и `account rm` сохраняют обычный JSON, поэтому комментарии пропадут. `TESTY_ACCOUNT` имеет приоритет над `active`. При явном пути (`--accounts-file`, `TESTY_ACCOUNTS_FILE`)
или заданном `TESTY_ENV_FILE` плагин не создаёт шаблон автоматически.

```bash
testy-mcp-server account add qa --url https://testy.example --project-id 13 --username qa --live
testy-mcp-server account list
testy-mcp-server account use qa
testy-mcp-server account rm qa --confirm qa
```

С `--username` команда читает `TESTY_PASSWORD`, без него — `TESTY_API_TOKEN`.
Вместо аргументов с секретами используйте `--password-stdin`, `--token-stdin` или ввод без эха в терминале.
`--live` проверяет вход после сохранения и показывает логин. При ошибке команда возвращает код 1 и сохраняет запись.

Команды: `testy-mcp-server account add`, `account list`, `account use`, `account rm --confirm <alias>`. Секреты остаются локально и не передаются аргументам MCP. В чате переключайте аккаунт только инструментом `testy_account_use`.

## Скиллы

| Скилл | Назначение |
|---|---|
| `testy-onboarding` | Объясняет настройку, перечисляет все пользовательские скиллы с их назначением и показывает примеры запросов. Только чтение |
| `testy-admin` | Открывает локальную админку: стенды, аккаунты, настройки и диагностика. По запросу показывает список аккаунтов, добавляет или переключает аккаунт |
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

`prompts/list` показывает `testy-onboarding` и `testy-admin` ещё до настройки подключения.
`prompts/get` возвращает инструкции на русском. Промпты не входят в число инструментов.

`testy-mcp-server` — stdio-сервер с 142 инструментами над REST API Тейсти: кейсы,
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

`TESTY_MCP_PROFILE=core` действует по умолчанию и отдаёт 67 инструментов, нужных
потребительским скиллам; `TESTY_MCP_PROFILE=full` добавляет остальные операции, а
инструмент вне активного профиля отвечает `unsupported` до обращения к Тейсти. Флаг CLI
`--profile` перекрывает переменную.

`TESTY_MCP_ACCESS=read` (или `--access read`) делает сессию только для чтения: каталог
объявляет лишь инструменты с `readOnlyHint`, а записывающий инструмент, вызванный по
имени, получает `read_only` до выхода запроса из процесса. По умолчанию действует
`write`. Значение, отличное от `read` и `write`, считается `read`: опечатка не открывает
записи, а флаг CLI такое значение отклоняет при старте. В режиме чтения это нельзя
обойти аргументом вызова, поэтому он и служит переключателем, когда ассистент не должен
менять Тейсти.

Скиллы вызываются и по имени: `$testy-onboarding`, `$testy-admin`, `$testy-autotest-metadata`, `$testy-manual-review`,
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
| `.github/workflows/ci.yml`, `.github/dependabot.yml` | CI на `main` и в pull request, еженедельные обновления зависимостей |
| `ruff.toml`, `CONTRIBUTING.md`, `SECURITY.md` | правила линта, локальный цикл разработки, порядок сообщения об уязвимости |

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

CI (`.github/workflows/ci.yml`) гоняет эти проверки на Python 3.12 и 3.13, плюс `ruff.toml`,
`mypy` по транспорту и серверу и пакетные тесты с `--cov-fail-under=80` — на push в `main`
и в pull request. Локальный цикл описан в `CONTRIBUTING.md`, порядок сообщения об
уязвимости — в `SECURITY.md`.

Проверка интеграции с Testy (запускает `--debug-dev`, нужен доступный `TESTY_DEV_URL`):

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

Текущий релиз: plugin version — `0.2.117`, package version — `0.2.76`.

Выпуск: поднять патч плагина (и патч пакета с `uv.lock` для любых изменений в
`testy-mcp/` вне тестов), добавить запись в `CHANGELOG.md`, пройти
`scripts/release_check.py`, закоммитить, поставить тег `v<версия плагина>`.
Опубликованный тег не переставляется.

```bash
omp plugin marketplace update mlg-qa && omp plugin upgrade testy@mlg-qa
```

## Лицензия

[MIT](LICENSE) © Gregory Shayahmetov.
