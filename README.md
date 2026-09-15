# Плагин `testy` (маркетплейс `mlg-qa`)

Набор QA-скиллов и Testy MCP-сервер для работы с системой управления тестами
[Тейсти](https://<internal host>). Плагин самодостаточен: клон репозитория
`sm-blogratings-uiautotests` не нужен.

## Состав

### Скиллы

| Скилл | Назначение |
|---|---|
| `testy-manual-review` | Ревью ручных кейсов в тест-плане Тейсти: полнота, дизайн-техники, дубли, аналоги; интерактивный список правок. Стандарт ревью — в `references/review_standard.md`, калибровка проекта — в `references/project_calibration.md` |
| `testy-create-bug` | Создание/правка баг-тасок в TFS/Azure DevOps с каноническими русскими заголовками и area-роутингом |
| `playwright-best-practices` | Гайд по написанию, отладке и сопровождению Playwright-тестов на TypeScript |
| `pytest-patterns` | Паттерны pytest: фикстуры, параметризация, моки, организация тестов |
| `verification-gates` | Дисциплина «сначала доказательство, потом заявление о готовности» |

### Testy MCP-сервер

`testy-mcp-server` — stdio-сервер с 66 инструментами над REST API Тейсти
(кейсы, планы, результаты, комментарии, статусы, сьюты, метки, параметры,
вложения; защищённые операции требуют подтверждения).

## Установка (OMP)

1. Добавить маркетплейс: `/marketplace add /путь/к/клону/repo/plugins`
   (репозиторий недоступен публично, поэтому путь к папке `plugins`
   локального клона; манифест лежит в `plugins/.claude-plugin/` —
   дублирующих скрытых папок в корне репо нет. Если хостинг появится —
   `/marketplace add <owner>/<repo>`).
   Имя `.claude-plugin` — конвенция экосистемы, зашитая в харнесы (OMP
   ищет манифест только в `.claude-plugin/` или `.omp-plugin/`; переименовать
   нельзя). Этот каталог универсален: его читают и OMP, и Claude Code.
2. Установить плагин: `/marketplace install testy@mlg-qa`.
3. MCP-сервер устанавливается автоматически: при старте сессии OMP
   запускает его через `uvx --from <кеш плагина>/testy-mcp
   testy-mcp-server` — при первом запуске uvx сам соберёт пакет и его
   зависимости в изолированное окружение (нужен [uv](https://<internal host>/uv/);
   при последующих запусках старт ~1 сек). Ручной `pip install` не нужен.
   Альтернатива для машин без uv: `pip install <путь к кешу
   плагина>/testy-mcp` (или `pip install ./plugins/testy/testy-mcp` из
   клона репозитория) — тогда OMP найдёт бинарь `testy-mcp-server` в PATH
   только если вернуть в `.mcp.json` простую команду; по умолчанию
   используется uvx-вариант.
4. Задать креды Тейсти — в переменных окружения или `.env`:
   `TESTY_URL`, `TESTY_PROJECT_ID`, `TESTY_API_TOKEN` (или
   `TESTY_USERNAME`/`TESTY_PASSWORD`); опционально `TESTY_ENV_FILE` —
   путь к своему `.env`, иначе берётся `.env` из рабочего каталога процесса,
   а затем `.env` рядом с пакетом.

## Проверка

- `/mcp` показывает сервер `testy:api` (плагин `testy`, ключ сервера `api` в
  `.mcp.json`).
- Инструменты монтируются как `mcp__testy_api_testy_<имя>`, например
  `mcp__testy_api_testy_case_get`: префикс `mcp__<плагин>_<ключ сервера>_`, затем
  имя инструмента.
- MCP-сервер в `/mcp` имеет статус ошибки, пока не заданы креды Тейсти —
  это норма; после шага 4 сервер поднимается автоматически.
- В автодополнении доступны `$testy-manual-review`, `$testy-create-bug`,
  `$playwright-best-practices`, `$pytest-patterns`, `$verification-gates`.
- Вызов инструмента `testy_capabilities` отвечает без ошибок.

## Ограничения

Репо-зависимые скиллы живут в `.codex/skills` репозитория
`sm-blogratings-uiautotests` и плагином не дистрибутируются: они ссылаются
на его page objects, мок-профили, conftest и документацию. Это
автоматизация (`create-test`, `test-edit`, `create-mock`,
`create-soft-assert`, `run-test-headed`) и работа с кейсами внутри репо
(`mock-info`, `search-testy-cases`).

## Обновление

1. Бамп `version` в `plugins/testy/plugin.json` и
   `plugins/testy/testy-mcp/pyproject.toml`.
2. Бамп обязателен и технически: `uvx` кэширует окружение по пути плагина, а
   путь содержит версию (`<кеш>/mlg-qa___testy___<version>/testy-mcp`). Без
   бампа после правки кода пакета сервер может подняться из старой сборки —
   в handshake будет видна прежняя версия.
3. Проверить новую версию тем же стендом: установить плагин, вызвать
   `testy_capabilities` и убедиться, что `tools/list` и версия в handshake
   соответствуют ожидаемым.
