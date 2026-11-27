"""Выполняет безопасные HTTP-запросы к Testy и скрывает данные авторизации"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass
from os import environ, getenv
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from dotenv import dotenv_values, load_dotenv
from requests import Session

from testy_mcp._endpoints import TestyApiEndpoints as EPs


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
HOME_CONFIG_PATH = Path(getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "testy" / "plugin.env"
LOADED_ENV_FILE: Path | None = None
SETTINGS_TEMPLATE = """\
# Настройки плагина testy. Заполните значения и держите файл закрытым: chmod 600.
# Пустой файл допустим: плагин поднимется, но обращения к Тейсти будут падать с configuration_error.
TESTY_URL=
TESTY_PROJECT_ID=
TESTY_USERNAME=
TESTY_PASSWORD=
# TESTY_API_TOKEN=
# TESTY_ENV_FILE=
"""
EMPTY_BODY_OPERATIONS = {"case_archive", "case_restore"}
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
NON_MUTATING_POST_OPERATIONS = frozenset({"login", "test_run_remove_preview", "plan_test_bulk_update_preview"})
SENSITIVE_KEY_MARKERS = ("password", "token", "authorization", "cookie", "csrf", "secret")
ERROR_DETAIL_LIMIT = 2_000
MutationState = dict[str, bool]
_MUTATION_STATE: ContextVar[MutationState | None] = ContextVar("testy_mcp_mutation_state", default=None)
ENV_SETTING_NAMES = (
    "TESTY_URL",
    "TESTY_PROJECT_ID",
    "TESTY_USERNAME",
    "TESTY_PASSWORD",
    "TESTY_API_TOKEN",
    "TESTY_AUTH_SCHEME",
    "TESTY_VERIFY_SSL",
    "TESTY_API_TIMEOUT",
    "TESTY_PAGE_SIZE",
)


def configuration_hint() -> str:
    """Перечисляет места поиска настроек и подсказывает, куда их вписать"""

    return (
        f"Searched: TESTY_ENV_FILE, nearest .env from {Path.cwd()}, {HOME_CONFIG_PATH}, {PACKAGE_ROOT / '.env'}. "
        f"Fill {HOME_CONFIG_PATH} or set TESTY_ENV_FILE."
    )


def _clear_empty_testy_env() -> None:
    """Удаляет пустые значения настроек, чтобы они не блокировали файлы цепочки"""

    for name in (*ENV_SETTING_NAMES, "TESTY_ENV_FILE"):
        if getenv(name) == "":
            environ.pop(name, None)


def _nearest_project_env(start: Path) -> Path | None:
    """Возвращает ближайший .env, поднимаясь от каталога вверх"""

    for directory in (start, *start.parents):
        candidate = directory / ".env"
        if candidate.is_file():
            return candidate
    return None


def _apply_env_file(candidate: Path) -> bool:
    """Загружает файл и сообщает, задаёт ли он хотя бы одну настройку"""

    provided = dotenv_values(candidate)
    load_dotenv(candidate)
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


def load_project_env() -> bool:
    """Загружает настройки по цепочке: явный файл, ближайший .env, домашний конфиг, .env пакета"""

    global LOADED_ENV_FILE

    _clear_empty_testy_env()
    env_file = getenv("TESTY_ENV_FILE")
    if env_file:
        explicit = Path(env_file)
        LOADED_ENV_FILE = explicit if _apply_env_file(explicit) else None
        return LOADED_ENV_FILE is not None
    _ensure_home_config()
    LOADED_ENV_FILE = None
    nearest = _nearest_project_env(Path.cwd())
    for candidate in (nearest, HOME_CONFIG_PATH, PACKAGE_ROOT / ".env"):
        if candidate is not None and candidate.is_file() and _apply_env_file(candidate):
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

    @classmethod
    def from_env(cls) -> TestyConfig:
        """Собирает настройки из переменных окружения с безопасными ограничениями"""

        load_project_env()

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

        project = getenv("TESTY_PROJECT_ID")
        try:
            timeout = float(getenv("TESTY_API_TIMEOUT", "30"))
        except ValueError:
            timeout = 30.0
        return cls(
            base_url=getenv("TESTY_URL"),
            project_id=int(project) if project and project.isdigit() else None,
            token=getenv("TESTY_API_TOKEN"),
            auth_scheme=getenv("TESTY_AUTH_SCHEME", "Bearer"),
            username=getenv("TESTY_USERNAME"),
            password=getenv("TESTY_PASSWORD"),
            verify_ssl=as_bool(getenv("TESTY_VERIFY_SSL"), True),
            timeout=max(timeout, 0.1),
            page_size=as_int(getenv("TESTY_PAGE_SIZE"), 100, maximum=200),
        )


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


class TestyClient:
    """Управляет HTTP-сессией, авторизацией и обработкой ответов Testy"""

    def __init__(self, config: TestyConfig | None = None, session: Session | None = None) -> None:
        """Создаёт HTTP-клиент с конфигурацией из окружения и собственной сессией"""

        self.config = config or TestyConfig.from_env()
        self.session = session or requests.Session()
        self._authenticated = False

    @property
    def base_url(self) -> str:
        """Возвращает нормализованный базовый адрес Testy"""

        if not self.config.base_url:
            raise TestyError(
                "configuration_error",
                f"Testy is not configured: TESTY_URL is missing. {configuration_hint()}",
            )
        return self.config.base_url.rstrip("/")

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

        headers = self.headers if include_auth else {}
        mutating = _is_mutation(method, operation)
        try:
            response = self.session.request(
                method,
                self._url(path_or_url),
                params=params,
                json=json,
                data=data,
                files=files,
                headers=headers or None,
                timeout=self.config.timeout,
                verify=self.config.verify_ssl,
            )
        except requests.Timeout as exc:
            raise TestyError(
                "upstream_error",
                "Testy request timed out",
                operation=operation,
                retryable=not mutating,
                data=unknown_write_outcome(method) if mutating else None,
            ) from exc
        except requests.RequestException as exc:
            raise TestyError(
                "upstream_error",
                "Testy request failed",
                operation=operation,
                retryable=not mutating,
                data=unknown_write_outcome(method) if mutating else None,
            ) from exc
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
