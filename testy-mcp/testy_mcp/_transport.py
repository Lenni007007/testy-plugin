"""Выполняет безопасные HTTP-запросы к Testy и скрывает данные авторизации"""

from __future__ import annotations

import json
import os
import random
import shlex
import sys
import time
from collections.abc import Callable, Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from os import environ, getenv
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from dotenv import dotenv_values
from requests import Session

from testy_mcp._endpoints import TestyApiEndpoints as EPs
from testy_mcp._log import describe, logger


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
HOME_CONFIG_PATH = Path(getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "testy" / "plugin.env"
LOADED_ENV_FILE: Path | None = None
SETTINGS_ORDER = (
    "TESTY_URL",
    "TESTY_DEV_URL",
    "TESTY_PROJECT_ID",
    "TESTY_USERNAME",
    "TESTY_PASSWORD",
    "TESTY_API_TOKEN",
    "TESTY_MCP_ACCESS",
    "TESTY_MCP_PROFILE",
    "TESTY_ENV_FILE",
)
SETTINGS_OPTIONAL = frozenset({"TESTY_API_TOKEN", "TESTY_MCP_ACCESS", "TESTY_MCP_PROFILE", "TESTY_ENV_FILE"})
# Preferences a stand change must not silently reset.
SETTINGS_PRESERVED_ON_WRITE = frozenset({"TESTY_MCP_ACCESS", "TESTY_MCP_PROFILE"})
# The template shows the effective default instead of a bare empty line, so an untouched
# file already states the mode it runs in.
SETTINGS_DEFAULTS = {"TESTY_MCP_ACCESS": "write", "TESTY_MCP_PROFILE": "core"}
SETTINGS_HEADER = (
    "# Настройки плагина testy. Заполните значения и держите файл закрытым: chmod 600.",
    "# Пустой файл допустим: плагин поднимется, но обращения к Тейсти будут падать с configuration_error.",
)
# One source for the scaffold and for every later rewrite: `configure` must not drop the
# description of a key, or the file stops explaining itself after the first stand change.
SETTINGS_HELP = {
    "TESTY_URL": "# Адрес Тейсти, который вы открываете в браузере, без пути к проекту.",
    "TESTY_DEV_URL": (
        "# Только для отладки MCP с --debug-dev. Закрепляет один контур и заменяет TESTY_URL.\n"
        "# Для обычной работы оставьте пустым: иначе запросы MCP заблокированы."
    ),
    "TESTY_PROJECT_ID": "# Проект по умолчанию: число после /projects/ в ссылке на нужный проект.",
    "TESTY_USERNAME": "# Логин и пароль от Тейсти. Нужны оба. Вместо пары можно задать TESTY_API_TOKEN.",
    "TESTY_PASSWORD": "# Пароль к логину выше. Вносите его в файл, не в чат.",
    "TESTY_API_TOKEN": "# Необязательно. Токен вместо логина и пароля, для инстанса с API-токеном.",
    "TESTY_MCP_ACCESS": (
        "# Необязательно. Режим доступа к Тейсти.\n"
        "#   read  — только чтение: записывающие инструменты не объявляются, а вызванные\n"
        "#           по имени отвечают read_only до обращения к серверу Тейсти;\n"
        "#   write — полный доступ, значение по умолчанию.\n"
        "# Неизвестное значение читается как read: опечатка не открывает записи."
    ),
    "TESTY_MCP_PROFILE": (
        "# Необязательно. Профиль каталога инструментов.\n"
        "#   core — набор для повседневной работы QA, по умолчанию;\n"
        "#   full — все инструменты."
    ),
    "TESTY_ENV_FILE": "# Необязательно. Другой файл настроек: заменяет всю цепочку поиска.",
}
def render_settings_template() -> str:
    """Собирает файл-шаблон: каждый ключ с пояснением, необязательные — закомментированы"""

    lines = [*SETTINGS_HEADER, ""]
    for name in SETTINGS_ORDER:
        lines.append(SETTINGS_HELP[name])
        if name in SETTINGS_OPTIONAL:
            lines.append(f"# {name}={SETTINGS_DEFAULTS.get(name, '')}")
        else:
            lines.append(f"{name}=")
    return "\n".join(lines) + "\n"


SETTINGS_TEMPLATE = render_settings_template()
EMPTY_BODY_OPERATIONS = {"case_archive", "case_restore"}
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Only a request that cannot have changed Testy is repeated on its own: a read is
# idempotent, while a write whose answer was lost may already have landed upstream.
RETRY_METHODS = frozenset({"GET", "HEAD"})
RETRY_STATUSES = frozenset({429, 502, 503, 504})
RETRY_ATTEMPTS = 3
RETRY_DELAYS = (0.2, 0.4)
RETRY_AFTER_LIMIT = 2.0
RETRY_JITTER = 0.1
NON_MUTATING_POST_OPERATIONS = frozenset({"login", "test_run_remove_preview", "plan_test_bulk_update_preview"})
ACCESS_ENV_NAME = "TESTY_MCP_ACCESS"
ACCESS_READ = "read"
ACCESS_WRITE = "write"
ACCESS_MODES = (ACCESS_READ, ACCESS_WRITE)
ACCESS_WRITE_VALUES = frozenset({"", "write", "read-write", "readwrite", "rw"})
SENSITIVE_KEY_MARKERS = ("password", "token", "authorization", "cookie", "csrf", "secret")
ERROR_DETAIL_LIMIT = 2_000
MutationState = dict[str, bool]
_MUTATION_STATE: ContextVar[MutationState | None] = ContextVar("testy_mcp_mutation_state", default=None)
ENV_SETTING_NAMES = (
    "TESTY_DEV_URL",
    "TESTY_URL",
    "TESTY_PROJECT_ID",
    "TESTY_USERNAME",
    "TESTY_PASSWORD",
    "TESTY_API_TOKEN",
        "TESTY_AUTH_SCHEME",
        "TESTY_BROWSER_OPENER",
    "TESTY_VERIFY_SSL",
    "TESTY_API_TIMEOUT",
    "TESTY_PAGE_SIZE",
    ACCESS_ENV_NAME,
)


SETTING_KEYS = {"access": ACCESS_ENV_NAME, "verify_ssl": "TESTY_VERIFY_SSL", "api_timeout": "TESTY_API_TIMEOUT",
                "page_size": "TESTY_PAGE_SIZE", "auth_scheme": "TESTY_AUTH_SCHEME",
                "browser_opener": "TESTY_BROWSER_OPENER"}


def setting_layers(settings: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    values: dict[str, str] = {}
    sources: dict[str, str] = {}
    for key, name in SETTING_KEYS.items():
        value = getenv(name)
        if value and "${" not in value:
            values[name], sources[key] = value, "env"
        elif key in settings:
            values[name], sources[key] = str(settings[key]), "registry"
    for path in _settings_paths():
        if len(values) == len(SETTING_KEYS):
            break
        if path and path.is_file():
            provided = dotenv_values(path)
            for key, name in SETTING_KEYS.items():
                value = provided.get(name)
                if name not in values and value and "${" not in value:
                    values[name], sources[key] = value, str(path)
    return values, sources


def auxiliary_settings(settings: Mapping[str, Any] | None = None) -> dict[str, str]:
    if settings is None:
        from testy_mcp import _accounts
        settings = _accounts.load_registry().get("settings", {})
    return setting_layers(settings)[0]


def configuration_hint() -> str:
    """Перечисляет места поиска настроек и подсказывает, куда их вписать"""

    return (
        f"Искали: TESTY_ENV_FILE, {HOME_CONFIG_PATH}, ближайший .env от {Path.cwd()}, {PACKAGE_ROOT / '.env'}. "
        f"Откройте {HOME_CONFIG_PATH} в любом редакторе (файл создаётся с шаблоном при первом старте) "
        "или задайте TESTY_ENV_FILE, указав свой файл."
    )


def launcher_command() -> str:
    """Возвращает исполняемую команду запуска `testy-mcp-server`, а не только имя

    Установленная копия плагина лежит в site-packages, и `uvx --from` по такому
    каталогу падает: он не проект. Пока рядом с пакетом есть `pyproject.toml`
    (кэш плагина, `pip install .` из клона), работает форма с `uvx`. Иначе
    запускается тот же консольный скрипт, что уже обслуживает MCP-сессию.
    """

    if (PACKAGE_ROOT / "pyproject.toml").is_file():
        return shlex.join(["uvx", "--from", str(PACKAGE_ROOT), "testy-mcp-server"])
    return shlex.quote(str(Path(sys.executable).parent / "testy-mcp-server"))


def setup_command() -> str:
    """Возвращает готовую команду записи файла настроек"""

    return f"{launcher_command()} configure"


def setup_help(path: Path | None = None) -> str:
    """Даёт одну инструкцию для онбординга и ошибок настройки"""

    if path is None:
        explicit = getenv("TESTY_ENV_FILE")
        path = Path(explicit).absolute() if explicit else HOME_CONFIG_PATH
    return (
        "Проще всего: скажите агенту «добавь аккаунт Testy» (откроется локальная форма) "
        "или «открой админку Testy». Вручную:\n"
        f"1. Откройте файл настроек `{path}` в редакторе. Если файла нет, создайте его вне репозитория.\n"
        "2. Проверьте три вещи:\n"
        "   - `TESTY_URL`: адрес Тейсти, который вы открываете в браузере, без пути к проекту. "
        "Для работы оставьте `TESTY_DEV_URL` пустым. Для отладки укажите его и запустите MCP с `--debug-dev`.\n"
        "   - `TESTY_PROJECT_ID`: число после `/projects/` в ссылке на нужный проект. "
        "Плагин будет использовать этот проект по умолчанию.\n"
        "   - `TESTY_USERNAME` и `TESTY_PASSWORD`: логин и пароль от Тейсти. "
        "Если входите по токену, вместо этой пары укажите `TESTY_API_TOKEN`. "
        "Пароль или токен внесите в файл, не отправляйте их в чат.\n"
        "3. Сохраните файл, перезапустите сессию и спросите: «Покажи один тест-кейс из моего проекта в Тейсти». "
        "Если кейс откроется, плагин смог прочитать данные проекта."
    )


def _clear_empty_testy_env() -> None:
    """Удаляет пустые и нераскрытые значения, чтобы они не блокировали файлы цепочки

    Хост, не раскрывающий `${...}`, передаёт плейсхолдер буквально; такое значение
    не должно выглядеть как заданный URL, токен или путь к файлу настроек.
    """

    for name in (*ENV_SETTING_NAMES, "TESTY_ENV_FILE"):
        value = getenv(name)
        if value is not None and (value == "" or "${" in value):
            environ.pop(name, None)


def _nearest_project_env(start: Path) -> Path | None:
    """Возвращает ближайший .env, поднимаясь от каталога вверх"""

    for directory in (start, *start.parents):
        candidate = directory / ".env"
        if candidate.is_file():
            return candidate
    return None


def _apply_env_file(candidate: Path, *, export_auxiliary: bool) -> bool:
    """Загружает файл и сообщает, задаёт ли он хотя бы одну настройку"""

    provided = dotenv_values(candidate)
    # Registry selectors belong to the process, never to a checkout's .env.
    for key, value in provided.items():
        if key not in ("TESTY_ACCOUNT", "TESTY_ACCOUNTS_FILE") and value is not None:
            # The MCP runtime resolves these separately, preserving the process/file distinction.
            if not export_auxiliary and key in SETTING_KEYS.values():
                continue
            environ.setdefault(key, value)
    _clear_empty_testy_env()
    return any(provided.get(name) for name in ENV_SETTING_NAMES)


def _secure_home_directory() -> None:
    """Создаёт каталог настроек и проверяет его закрытые права"""

    if HOME_CONFIG_PATH.parent.is_symlink():
        raise TestyError("configuration_error", "Refusing a symlink for the settings directory", operation="settings")
    try:
        HOME_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        HOME_CONFIG_PATH.parent.chmod(0o700)
        if HOME_CONFIG_PATH.parent.stat().st_mode & 0o777 != 0o700:
            raise OSError("settings directory mode was not applied")
    except OSError as error:
        raise TestyError("configuration_error", "Unable to secure the settings directory", operation="settings") from error


def _secure_home_file() -> None:
    """Проверяет, что существующий файл настроек является обычным закрытым файлом"""

    if HOME_CONFIG_PATH.is_symlink() or not HOME_CONFIG_PATH.is_file():
        raise TestyError("configuration_error", "Settings path must be a regular file", operation="settings")
    try:
        HOME_CONFIG_PATH.chmod(0o600)
        if HOME_CONFIG_PATH.stat().st_mode & 0o777 != 0o600:
            raise OSError("settings file mode was not applied")
    except OSError as error:
        raise TestyError("configuration_error", "Unable to secure the settings file", operation="settings") from error


def _ensure_home_config() -> None:
    """Создаёт закрытый пользовательский файл настроек из шаблона"""

    config_exists = HOME_CONFIG_PATH.exists() or HOME_CONFIG_PATH.is_symlink()
    if config_exists:
        _secure_home_directory()
        _secure_home_file()
        return

    try:
        _secure_home_directory()
    except (OSError, TestyError):
        return

    try:
        descriptor = os.open(HOME_CONFIG_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        _secure_home_directory()
        _secure_home_file()
        return
    except OSError:
        return

    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as settings_file:
            settings_file.write(SETTINGS_TEMPLATE)
    except OSError:
        try:
            HOME_CONFIG_PATH.unlink()
        except OSError:
            pass
        return
    _secure_home_file()


def _settings_paths() -> tuple[Path | None, ...]:
    explicit = getenv("TESTY_ENV_FILE")
    if explicit and "${" not in explicit:
        return (Path(explicit),)
    return HOME_CONFIG_PATH, _nearest_project_env(Path.cwd()), PACKAGE_ROOT / ".env"


def load_project_env(*, export_auxiliary: bool = True) -> bool:
    """Загружает настройки: явный файл, затем домашний конфиг, затем файлы рабочего каталога

    Пользовательский файл идёт раньше `.env` из рабочего каталога: склонированный
    репозиторий не должен подменять креды, которые человек задал у себя. Процессное
    окружение по-прежнему перекрывает любой файл, а явный `TESTY_ENV_FILE` заменяет
    всю цепочку.
    """

    global LOADED_ENV_FILE

    _clear_empty_testy_env()
    if not getenv("TESTY_ENV_FILE"):
        _ensure_home_config()
    LOADED_ENV_FILE = None
    for candidate in _settings_paths():
        if candidate is not None and candidate.is_file() and _apply_env_file(candidate, export_auxiliary=export_auxiliary):
            if LOADED_ENV_FILE is None:
                LOADED_ENV_FILE = candidate
    return LOADED_ENV_FILE is not None


class TestyError(RuntimeError):
    """Представляет стабильную ошибку без учётных данных, cookie и заголовков"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        operation: str | None = None,
        resource: str | None = None,
        retryable: bool = False,
        status_code: int | None = None,
        data: Any = None,
    ) -> None:
        """Создаёт ошибку с машиночитаемым кодом и безопасными атрибутами"""

        super().__init__(message)
        self._message = message
        self.code = code
        self.operation = operation
        self.resource = resource
        self.retryable = retryable
        self.status_code = status_code
        self.data = data

    def __str__(self) -> str:
        """Возвращает прозрачное сообщение с кодом, операцией и деталью апстрэма"""

        head = f"[{self.code}/{self.operation}]" if self.operation is not None else f"[{self.code}]"
        text = f"{head} {self._message}"
        if isinstance(self.data, dict):
            detail = self.data.get("upstream_detail")
            if isinstance(detail, str) and detail:
                text = f"{text}: {detail[:300]}"
        return text

    def as_dict(self) -> dict[str, Any]:
        """Возвращает безопасное машинно-читаемое представление ошибки"""

        body: dict[str, Any] = {
            "code": self.code,
            "operation": self.operation,
            "resource": self.resource,
            "message": str(self),
            "retryable": self.retryable,
        }
        if self.status_code is not None:
            body["status_code"] = self.status_code
        if self.data is not None:
            body["data"] = self.data
        return body


@dataclass(frozen=True)
class TestyConfig:
    """Хранит настройки подключения к Testy"""

    base_url: str | None
    project_id: int | None
    token: str | None
    auth_scheme: str
    username: str | None
    password: str | None
    verify_ssl: bool
    timeout: float
    page_size: int
    _dev_url: str | None = None
    _access: str = ""
    account: str | None = None

    @classmethod
    def from_env(cls, *, access: str | None = None) -> TestyConfig:
        """Собирает настройки из переменных окружения с безопасными ограничениями"""

        from testy_mcp import _accounts

        registry = _accounts.load_registry()
        alias = _accounts.selected(registry)
        if alias is not None:
            return _accounts.account_config(_accounts.lookup(registry, alias), access, registry=registry)
        load_project_env(export_auxiliary=False)
        values = auxiliary_settings(registry.get("settings", {}))
        if access:
            values[ACCESS_ENV_NAME] = access
        return cls.from_mapping(lambda key, default: values.get(key, getenv(key, default)))

    @classmethod
    def from_values(cls) -> TestyConfig:
        """Собирает настройки из уже загруженных переменных без повторного чтения файлов"""

        return cls.from_mapping(getenv)

    @classmethod
    def from_mapping(cls, read: Callable[[str, str | None], str | None], *, account: str | None = None) -> TestyConfig:
        """Собирает настройки из произвольного источника без затрагивания окружения процесса"""

        def as_bool(value: str | None, default: bool) -> bool:
            """Преобразует строку окружения в булево значение с безопасным дефолтом"""

            if value is None:
                return default
            return value.strip().lower() not in {"0", "false", "no", "off"}

        def as_int(value: str | None, default: int, *, maximum: int) -> int:
            """Преобразует строку окружения в целое число в допустимом диапазоне"""

            try:
                parsed = int(value) if value else default
            except ValueError:
                parsed = default
            return max(1, min(parsed, maximum))

        project = read("TESTY_PROJECT_ID", None)
        try:
            timeout = float(read("TESTY_API_TIMEOUT", None) or "30")
        except ValueError:
            timeout = 30.0
        # TESTY_DEV_URL wins over TESTY_URL. The override is deliberate: a checkout
        # carries the stand it may be tested against, and a stale TESTY_URL in the
        # home file must never route plugin testing onto another contour. See
        # `pinned_base_url` for the guard that keeps the process on that host.
        return cls(
            base_url=read("TESTY_DEV_URL", None) or read("TESTY_URL", None),
            account=account,
            project_id=int(project) if project and project.isdigit() else None,
            token=read("TESTY_API_TOKEN", None),
            auth_scheme=read("TESTY_AUTH_SCHEME", None) or "Bearer",
            username=read("TESTY_USERNAME", None),
            password=read("TESTY_PASSWORD", None),
            verify_ssl=as_bool(read("TESTY_VERIFY_SSL", None), True),
            timeout=max(timeout, 0.1),
            page_size=as_int(read("TESTY_PAGE_SIZE", None), 100, maximum=200),
            _dev_url=read("TESTY_DEV_URL", None),
            _access=read(ACCESS_ENV_NAME, None) or "",
        )

    @property
    def dev_url(self) -> str | None:
        """Сообщает закреплённый контур, если TESTY_DEV_URL его задал"""

        return self._dev_url

    @property
    def access(self) -> str:
        """Возвращает режим доступа: read запрещает любые изменения в Тейсти

        Неизвестное значение считается read: опечатка в переключателе не должна
        открывать записи. `--access` и файл настроек принимают только два
        значения, поэтому неоднозначность ловится ещё при разборе.
        """

        return ACCESS_READ if self._access.strip().lower() not in ACCESS_WRITE_VALUES else ACCESS_WRITE

    @property
    def writes_allowed(self) -> bool:
        """Сообщает, разрешены ли изменяющие запросы"""

        return self.access == ACCESS_WRITE

    @property
    def auth_mode(self) -> str:
        """Сообщает выбранный непустой способ авторизации или none"""

        if self.token:
            return "token"
        if self.username and self.password:
            return "password"
        return "none"

    @property
    def configured(self) -> bool:
        """Сообщает, достаточно ли настроек для обращения к Testy"""

        return bool(self.base_url and self.project_id and self.auth_mode != "none")


def _counted(total: Any, include_total: bool) -> dict[str, Any]:
    """Добавляет общее число записей в страницу только по явному запросу"""

    if not include_total:
        return {}
    return {"total": total if isinstance(total, int) else None}


def _is_mutation(method: str, operation: str | None) -> bool:
    """Сообщает, может ли запрос изменить состояние Testy"""

    upper = method.upper()
    if upper in READ_METHODS:
        return False
    return not (upper == "POST" and operation in NON_MUTATING_POST_OPERATIONS)


def begin_mutation_tracking() -> Token[MutationState | None]:
    """Открывает область вызова, в которой фиксируется состоявшаяся запись"""

    return _MUTATION_STATE.set({"written": False})


def end_mutation_tracking(token: Token[MutationState | None]) -> None:
    """Закрывает область вызова и возвращает предыдущее состояние контекста"""

    _MUTATION_STATE.reset(token)


def mutation_recorded() -> bool:
    """Сообщает, вернул ли Testy успешный ответ на изменяющий запрос текущего вызова"""

    state = _MUTATION_STATE.get()
    return bool(state and state.get("written"))


def _record_mutation() -> None:
    """Отмечает успешный HTTP-ответ изменяющего запроса в текущей области вызова"""

    state = _MUTATION_STATE.get()
    if state is not None:
        state["written"] = True


def unknown_write_outcome(method: str) -> dict[str, Any]:
    """Описывает неопределённый исход изменяющего запроса без вымышленных гарантий"""

    return {"outcome": "unknown", "partial_mutation": "possible", "method": method.upper()}


def _retry_after_seconds(value: Any) -> float | None:
    """Читает Retry-After в секундах или как HTTP-date и обрезает ожидание

    Прокси и балансировщики отдают и число, и дату. Без обрезки сервер мог бы
    остановить вызов на минуты, поэтому совет принимается только в разумных пределах,
    а не выполняется буквально.
    """

    text = str(value or "").strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if moment is None:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        seconds = (moment - datetime.now(UTC)).total_seconds()
    return min(max(seconds, 0.0), RETRY_AFTER_LIMIT)


def _report_retry(operation: str | None, attempt: int, reason: str) -> None:
    """Сообщает в stderr о повторе чтения, не называя адрес и аргументы"""

    logger().warning("retrying read %s", describe({"operation": operation, "attempt": attempt + 1, "reason": reason}))


def retry_delay(attempt: int, response: Any = None) -> float:
    """Возвращает паузу перед следующей попыткой: совету сервера доверяем больше своего"""

    headers = getattr(response, "headers", None) or {}
    advised = _retry_after_seconds(headers.get("Retry-After"))
    if advised is not None:
        return advised
    base = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
    return base + random.uniform(0, RETRY_JITTER)


class TestyClient:
    """Управляет HTTP-сессией, авторизацией и обработкой ответов Testy"""

    def __init__(
        self, config: TestyConfig | None = None, session: Session | None = None, *, debug_dev: bool = False
    ) -> None:
        """Создаёт HTTP-клиент с конфигурацией из окружения и собственной сессией"""

        self.config = config or TestyConfig.from_env()
        self.debug_dev = debug_dev
        # An explicit config belongs to the caller and stays fixed. One taken from the
        # files is refreshed while it is incomplete, so a user who runs `configure`
        # in another terminal does not have to restart the MCP session.
        self._reloads_settings = config is None
        self.session = session or requests.Session()
        self._authenticated = False

    def refresh_settings(self) -> None:
        """Перечитывает файлы настроек, пока конфигурация неполная, и сбрасывает сессию"""

        if not self._reloads_settings or self.config.configured:
            return
        refreshed = TestyConfig.from_env()
        if refreshed == self.config:
            return
        self.config = refreshed
        self.session.cookies.clear()
        self._authenticated = False

    @property
    def base_url(self) -> str:
        """Возвращает нормализованный базовый адрес Testy"""

        if not self.config.base_url:
            raise TestyError(
                "configuration_error",
                f"Testy is not configured: TESTY_URL is missing. {configuration_hint()}",
                data={"help": setup_help()},
            )
        return self.config.base_url.rstrip("/")

    def _assert_allowed_host(self, url: str) -> None:
        """Запрещает запрос на любой хост, кроме закреплённого TESTY_DEV_URL

        Пин призван гарантировать, что тестирование плагина не уйдёт на прод.
        Проверка стоит здесь, а не только при сборке конфигурации, потому что
        адрес может приехать в `path_or_url` уже абсолютным; такой запрос
        миновал бы `base_url` и обошёл пин. Ошибка не повторяется автоматически
        и не содержит адреса.
        """

        pinned = self.config.dev_url
        if not pinned:
            return
        try:
            expected = urlsplit(pinned)
            actual = urlsplit(url)
        except ValueError:
            raise TestyError(
                "configuration_error",
                "TESTY_DEV_URL is set but a request URL cannot be parsed",
                operation="settings",
            ) from None
        if (actual.scheme, actual.hostname, actual.port) != (expected.scheme, expected.hostname, expected.port):
            raise TestyError(
                "configuration_error",
                "Refusing a request outside TESTY_DEV_URL: the plugin is pinned to that stand",
                operation="settings",
            )

    @property
    def headers(self) -> dict[str, str]:
        """Возвращает заголовки для выбранного способа авторизации"""

        if self.config.token:
            return {"Authorization": f"{self.config.auth_scheme} {self.config.token}"}
        csrf = self.session.cookies.get("csrftoken")
        return {"X-CSRFToken": csrf} if csrf else {}

    def close(self) -> None:
        """Закрывает HTTP-сессию"""

        self.session.close()

    def authenticate(self) -> None:
        """Заранее выполняет выбранный способ авторизации"""

        self._authenticate()

    def _authenticate(self) -> None:
        """Авторизует сессию один раз перед первым запросом"""

        if self._authenticated:
            return
        if self.config.token:
            self._authenticated = True
            return
        if not self.config.username or not self.config.password:
            raise TestyError(
                "configuration_error",
                "Configure TESTY_USERNAME and TESTY_PASSWORD "
                "(or TESTY_API_TOKEN for a token-based instance)",
                data={"help": setup_help()},
            )
        self._raw_request(
            "POST",
            EPs.auth_login,
            json={"username": self.config.username, "password": self.config.password, "remember_me": False},
            include_auth=False,
            operation="login",
        )
        self._authenticated = True

    def _url(self, path_or_url: str) -> str:
        """Преобразует относительный путь в полный адрес Testy"""

        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        return urljoin(f"{self.base_url}/", path_or_url.lstrip("/"))

    def _raw_request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        include_auth: bool = True,
        operation: str | None = None,
    ) -> Any:
        """Выполняет HTTP-запрос и нормализует транспортные ошибки"""

        if self.config.dev_url and not self.debug_dev:
            raise TestyError(
                "configuration_error",
                "TESTY_DEV_URL закрепляет DEV. Для рабочих запросов проверьте TESTY_URL, "
                "снимите закрепление DEV и перезапустите MCP.",
                operation=operation,
            )
        if self.debug_dev and not self.config.dev_url:
            raise TestyError(
                "configuration_error", "Для --debug-dev нужен TESTY_DEV_URL. Запрос к TESTY_URL запрещён.",
                operation=operation,
            )
        headers = self.headers if include_auth else {}
        mutating = _is_mutation(method, operation)
        if mutating and not self.config.writes_allowed:
            raise TestyError(
                "read_only",
                f"Writes are disabled ({ACCESS_ENV_NAME}=read); remove it or set {ACCESS_ENV_NAME}=write "
                "in the settings file to allow changes",
                operation=operation,
            )
        target = self._url(path_or_url)
        self._assert_allowed_host(target)
        retries = method.upper() in RETRY_METHODS
        response = None
        for attempt in range(RETRY_ATTEMPTS):
            more = retries and attempt + 1 < RETRY_ATTEMPTS
            try:
                response = self.session.request(
                    method,
                    target,
                    params=params,
                    json=json,
                    data=data,
                    files=files,
                    headers=headers or None,
                    timeout=self.config.timeout,
                    verify=self.config.verify_ssl,
                    allow_redirects=not self.debug_dev,
                )
            except requests.Timeout as exc:
                if not more:
                    raise TestyError(
                        "upstream_error",
                        "Testy request timed out",
                        operation=operation,
                        retryable=not mutating,
                        data=unknown_write_outcome(method) if mutating else None,
                    ) from exc
                _report_retry(operation, attempt, "timeout")
                time.sleep(retry_delay(attempt))
                continue
            except requests.RequestException as exc:
                if not more:
                    raise TestyError(
                        "upstream_error",
                        "Testy request failed",
                        operation=operation,
                        retryable=not mutating,
                        data=unknown_write_outcome(method) if mutating else None,
                    ) from exc
                _report_retry(operation, attempt, "connection")
                time.sleep(retry_delay(attempt))
                continue
            if more and response.status_code in RETRY_STATUSES:
                _report_retry(operation, attempt, str(response.status_code))
                close = getattr(response, "close", None)
                if callable(close):
                    close()
                time.sleep(retry_delay(attempt, response))
                response = None
                continue
            break
        assert response is not None
        if self.debug_dev and 300 <= response.status_code < 400:
            raise TestyError("configuration_error", "Перенаправление при отладке DEV запрещено.", operation=operation)
        if not response.ok:
            status = response.status_code
            if status in {400, 422}:
                code, message, retryable = "validation_error", "Testy rejected the request", False
            elif status == 401:
                code, message, retryable = "authentication_error", "Testy authentication failed", False
            elif status == 403:
                code, message, retryable = "permission_denied", "Testy denied permission", False
            elif status == 404:
                code, message, retryable = "not_found", "Testy resource was not found", False
            elif status == 405:
                code, message, retryable = "method_not_allowed", "Testy method is not allowed", False
            elif status == 409:
                code, message, retryable = "conflict", "Testy rejected a concurrent change", False
            elif status == 429:
                code, message, retryable = "rate_limited", "Testy rate limit reached", True
            else:
                code, message, retryable = "upstream_error", "Testy returned an unexpected error", status >= 500
            data_detail = self._error_detail(response)
            if mutating and status >= 500:
                retryable = False
                data_detail = {**(data_detail or {}), **unknown_write_outcome(method)}
            raise TestyError(
                code,
                message,
                operation=operation,
                retryable=retryable,
                status_code=status,
                data=data_detail,
            )
        if mutating:
            _record_mutation()
        if response.status_code == 204:
            return None
        try:
            return response.json()
        except ValueError as exc:
            if operation in EMPTY_BODY_OPERATIONS and not getattr(response, "content", b""):
                return None
            raise TestyError(
                "upstream_error",
                "Testy returned a successful non-JSON response",
                operation=operation,
                retryable=not mutating,
                status_code=response.status_code,
                data=unknown_write_outcome(method) if mutating else None,
            ) from exc

    @staticmethod
    def _redact_sensitive(value: Any) -> Any:
        """Рекурсивно скрывает значения ключей с признаками секретности"""

        if isinstance(value, dict):
            return {
                key: (
                    "[redacted]"
                    if any(marker in str(key).lower() for marker in SENSITIVE_KEY_MARKERS)
                    else TestyClient._redact_sensitive(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [TestyClient._redact_sensitive(item) for item in value]
        return value

    @classmethod
    def _error_detail(cls, response: Any) -> dict[str, Any] | None:
        """Возвращает ограниченный и очищенный текст JSON-ошибки Testy или None"""

        try:
            payload = response.json()
        except (AttributeError, ValueError):
            return None
        detail = json.dumps(cls._redact_sensitive(payload), ensure_ascii=False)
        return {
            "upstream_detail": detail[:ERROR_DETAIL_LIMIT],
            "upstream_detail_truncated": len(detail) > ERROR_DETAIL_LIMIT,
        }

    def _authenticated_request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        operation: str | None = None,
    ) -> Any:
        """Выполняет один авторизованный запрос с одним восстановлением сессии после 401"""

        self.refresh_settings()
        self._authenticate()
        try:
            return self._raw_request(
                method, path_or_url, params=params, json=json, data=data, files=files, operation=operation
            )
        except TestyError as exc:
            if exc.code != "authentication_error" or self.config.token:
                raise
            self.session.cookies.clear()
            self._authenticated = False
            self._authenticate()
            return self._raw_request(
                method, path_or_url, params=params, json=json, data=data, files=files, operation=operation
            )

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        operation: str | None = None,
    ) -> Any:
        """Выполняет один авторизованный запрос и возвращает разобранный ответ"""

        return self._authenticated_request(method, path_or_url, params=params, json=json, operation=operation)

    def request_files(
        self,
        method: str,
        path_or_url: str,
        *,
        data: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        operation: str | None = None,
    ) -> Any:
        """Выполняет один авторизованный multipart-запрос (например, загрузку файла)"""

        return self._authenticated_request(method, path_or_url, data=data, files=files, operation=operation)

    def paginate(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        page: int = 1,
        page_size: int | None = None,
        operation: str | None = None,
        include_total: bool = False,
    ) -> dict[str, Any]:
        """Загружает одну ограниченную страницу списка в формате DRF"""

        query = dict(params or {})
        query.update({"page": max(1, page), "page_size": min(page_size or self.config.page_size, 200)})
        payload = self.request("GET", path, params=query, operation=operation)
        if isinstance(payload, list):
            return {"results": payload, "next_page": None, **_counted(None, include_total)}
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise TestyError("upstream_error", "Testy returned an invalid list response", operation=operation)
        links = payload.get("links")
        next_link = links.get("next") if isinstance(links, dict) else None
        next_link = next_link or payload.get("next")
        return {"results": payload["results"], "next_page": next_link, **_counted(payload.get("count"), include_total)}
