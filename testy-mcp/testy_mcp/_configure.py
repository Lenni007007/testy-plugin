"""Записывает и проверяет пользовательский файл настроек Testy без раскрытия кредов"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from dotenv import dotenv_values

from testy_mcp import _transport as transport
from testy_mcp._endpoints import TestyApiEndpoints as EPs
from testy_mcp._transport import TestyClient, TestyConfig, TestyError


PROBE_OPERATION = "doctor"
REPO_MARKER = Path(".git")
SETTING_FIELDS = (
    "TESTY_DEV_URL",
    "TESTY_URL",
    "TESTY_PROJECT_ID",
    "TESTY_USERNAME",
    "TESTY_PASSWORD",
    "TESTY_API_TOKEN",
)
# Not a connection value: `configure` must never reset it, or changing the stand would
# silently widen a read-only session. It is written only when asked for explicitly.
ACCESS_FIELD = transport.ACCESS_ENV_NAME
SECRET_FIELDS = ("TESTY_PASSWORD", "TESTY_API_TOKEN")


def _target_path(explicit: str | None) -> Path:
    """Выбирает файл настроек: явный TESTY_ENV_FILE-совместимый путь или домашний"""

    path = Path(explicit).expanduser() if explicit else transport.HOME_CONFIG_PATH
    return path.resolve(strict=False)


def _inside_repository(path: Path) -> Path | None:
    """Возвращает путь внутри git-репозитория или None, если файл лежит снаружи"""

    for directory in (path.parent, *path.parent.parents):
        if (directory / REPO_MARKER).exists():
            return directory
    return None


def _validated(values: dict[str, str], path: Path) -> None:
    """Проверяет набор значений до любой записи на диск"""

    inside = _inside_repository(path)
    if inside is not None:
        raise TestyError(
            "configuration_error",
            f"Refusing a settings file inside the repository ({inside}); pass a path outside it",
            operation="configure",
        )
    url = values.get("TESTY_URL", "")
    if not url.startswith(("http://", "https://")):
        raise TestyError("configuration_error", "TESTY_URL must be an absolute http(s) URL", operation="configure")
    access = values.get(ACCESS_FIELD, "")
    if access and access not in transport.ACCESS_MODES:
        raise TestyError(
            "configuration_error",
            f"{ACCESS_FIELD} must be one of: {', '.join(transport.ACCESS_MODES)}",
            operation="configure",
        )
    dev_url = values.get("TESTY_DEV_URL", "")
    if dev_url and not dev_url.startswith(("http://", "https://")):
        raise TestyError(
            "configuration_error", "TESTY_DEV_URL must be an absolute http(s) URL", operation="configure"
        )
    project = values.get("TESTY_PROJECT_ID", "")
    if not project.isdigit() or int(project) < 1:
        raise TestyError("configuration_error", "TESTY_PROJECT_ID must be a positive integer", operation="configure")
    token = values.get("TESTY_API_TOKEN", "")
    username = values.get("TESTY_USERNAME", "")
    password = values.get("TESTY_PASSWORD", "")
    if token and (username or password):
        raise TestyError(
            "configuration_error",
            "Set either TESTY_API_TOKEN or TESTY_USERNAME with TESTY_PASSWORD, not both",
            operation="configure",
        )
    if not token and not (username and password):
        raise TestyError(
            "configuration_error",
            "Provide TESTY_API_TOKEN, or TESTY_USERNAME together with TESTY_PASSWORD",
            operation="configure",
        )


def _render(values: dict[str, str], path: Path) -> str:
    """Собирает файл настроек, сохраняя пояснения и посторонние ключи прежнего файла"""

    preserved = {}
    previous = {}
    if path.is_file() and not path.is_symlink():
        previous = {name: value for name, value in dotenv_values(path).items() if value is not None}
        preserved = {
            name: value
            for name, value in previous.items()
            if name not in transport.SETTINGS_ORDER
        }
    lines = [*transport.SETTINGS_HEADER, ""]
    for name in transport.SETTINGS_ORDER:
        lines.append(transport.SETTINGS_HELP[name])
        value = values.get(name, "")
        # Access and profile are preferences, not connection values: configure rewrites
        # credentials but must keep a read-only session read-only.
        if not value and name in transport.SETTINGS_PRESERVED_ON_WRITE:
            value = previous.get(name, "")
        if value or name not in transport.SETTINGS_OPTIONAL:
            lines.append(f"{name}={value}")
        else:
            lines.append(f"# {name}={transport.SETTINGS_DEFAULTS.get(name, '')}")
    if preserved:
        lines.append("")
        lines.extend(f"{name}={value}" for name, value in preserved.items())
    return "\n".join(lines) + "\n"


def _replace_atomically(path: Path, content: str) -> None:
    """Пишет файл с правами 0600 через временный файл и подмену"""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as settings_file:
                settings_file.write(content)
        finally:
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    path.chmod(0o600)


def existing_values(path: Path) -> dict[str, str]:
    """Читает уже записанные настройки, чтобы смена одного поля не требовала остальных

    Смена стенда — это обычно одна строка `TESTY_URL`. Прежний `configure` требовал
    заново вводить логин и пароль, потому что собирал значения только из argv и
    окружения, и человек уходил править файл руками. Здесь файл становится
    источником значений по умолчанию: переданное явно перекрывает его.
    """

    if not path.is_file() or path.is_symlink():
        return {}
    return {
        name: value
        for name, value in dotenv_values(path).items()
        if name in SETTING_FIELDS and value
    }


def merge_existing(values: dict[str, str], path: Path) -> dict[str, str]:
    """Дополняет недостающие значения из существующего файла, не перетирая переданные"""

    merged = dict(values)
    previous = existing_values(path)
    for name in SETTING_FIELDS:
        if not merged.get(name) and previous.get(name):
            merged[name] = previous[name]
    return merged


def setting_values(content: str) -> dict[str, str]:
    """Читает непустые TESTY_*-настройки из текста файла, не трогая окружение"""

    values: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if name in SETTING_FIELDS and value.strip():
            values[name] = value.strip()
    return values


def redact_content(content: str) -> str:
    """Скрывает значения секретов в содержимом файла перед печатью

    `settings --print` показывает файл, чтобы человек понял, что заполнить, но
    пароль и токен уже лежат в нём: печать их в чат или лог равна утечке.
    """

    lines: list[str] = []
    for raw_line in content.splitlines():
        name, separator, _ = raw_line.partition("=")
        if separator and name.strip() in SECRET_FIELDS:
            lines.append(f"{name}=<set>" if raw_line.partition("=")[2].strip() else f"{name}=")
        else:
            lines.append(raw_line)
    return "\n".join(lines) + ("\n" if content.endswith("\n") else "")


def is_configured(values: dict[str, str]) -> bool:
    """Сообщает, заполнены ли минимальные настройки: адрес, проект и способ входа"""

    has_auth = bool(values.get("TESTY_API_TOKEN")) or bool(
        values.get("TESTY_USERNAME") and values.get("TESTY_PASSWORD")
    )
    return bool(values.get("TESTY_URL")) and bool(values.get("TESTY_PROJECT_ID")) and has_auth


def template_path(path: Path) -> str:
    """Возвращает готовую команду, которая открывает файл настроек в редакторе"""

    return f"${{EDITOR:-vi}} {path}"


def write_settings(values: dict[str, str], *, target: str | None = None) -> Path:
    """Проверяет значения и записывает их в файл настроек Testy"""

    path = _target_path(target)
    _validated(values, path)
    _replace_atomically(path, _render(values, path))
    return path


def ensure_settings_file(target: str | None = None) -> tuple[Path, bool]:
    """Создаёт файл настроек из шаблона, если его нет, и сообщает, был ли он создан"""

    path = _target_path(target)
    inside = _inside_repository(path)
    if inside is not None:
        raise TestyError(
            "configuration_error",
            f"Refusing a settings file inside the repository ({inside}); pass a path outside it",
            operation="settings",
        )
    if path.exists():
        if path.is_symlink() or not path.is_file():
            raise TestyError(
                "configuration_error",
                "Settings path must be a regular file",
                operation="settings",
            )
        return path, False
    _replace_atomically(path, transport.SETTINGS_TEMPLATE)
    return path, True


def _probe(config: TestyConfig) -> dict[str, object]:
    """Проверяет живую авторизацию одним безопасным чтением"""

    client = TestyClient(config, debug_dev=bool(config.dev_url))
    try:
        client.authenticate()
        payload = client.request("GET", EPs.users_me, operation=PROBE_OPERATION)
    finally:
        client.close()
    account = payload if isinstance(payload, dict) else {}
    if config.account and (not account.get("username") or (config.username and config.username != account["username"])):
        raise TestyError("verification_failed", f"{config.account}: users/me username mismatch")
    return {
        "authenticated": True,
        "username": account.get("username"),
        "base_url": config.base_url,
        "project_id": config.project_id,
        "auth": config.auth_mode,
    }


SETTING_ENVIRONMENT = (*transport.ENV_SETTING_NAMES, "TESTY_ENV_FILE")
def load_file(path: Path) -> TestyConfig:
    """Читает ровно указанный файл, не смешивая его с окружением процесса"""

    values = {name: value for name, value in dotenv_values(path).items() if value}
    return TestyConfig.from_mapping(lambda name, default: values.get(name, default))


def missing_fields(config: TestyConfig) -> list[str]:
    """Перечисляет не заданные человеком настройки без раскрытия значений"""

    return [
        name
        for name, present in (
            ("TESTY_URL", bool(config.base_url)),
            ("TESTY_PROJECT_ID", bool(config.project_id)),
            ("TESTY_USERNAME/TESTY_PASSWORD or TESTY_API_TOKEN", config.auth_mode != "none"),
        )
        if not present
    ]


def describe(config: TestyConfig, *, path: Path | None = None) -> dict[str, object]:
    """Описывает разрешённую конфигурацию без секретов

    С явным путём источником значений считается именно он, а не файл, который
    когда-то загрузил процесс: так отчёт не смешивает прогоны и окружения.
    """

    loaded = Path(path) if path is not None else transport.LOADED_ENV_FILE
    mode = stat.S_IMODE(loaded.stat().st_mode) if loaded and loaded.is_file() else None
    target = loaded or transport.HOME_CONFIG_PATH
    return {
        "settings_file": str(loaded) if loaded else None,
        "settings_path": str(loaded) if loaded else None,
        "file_exists": loaded.is_file() if loaded else None,
        "edit_command": template_path(target),
        "setup_command": transport.setup_command(),
        "file_mode": f"{mode:04o}" if mode is not None else None,
        "file_permissions_ok": mode is None or mode & 0o077 == 0,
        "base_url": config.base_url,
        "pinned_to_dev_url": bool(config.dev_url),
        "project_id": config.project_id,
        "auth": config.auth_mode,
        "access": config.access,
        "configured": config.configured,
        "missing": missing_fields(config),
    }


def live_check(config: TestyConfig | None = None, *, path: Path | None = None) -> dict[str, object]:
    """Проверяет живую авторизацию одним безопасным чтением или объясняет отказ"""

    settings = config or TestyConfig.from_values()
    if not settings.configured:
        return {
            "ok": False,
            "code": "configuration_error",
            "message": "Сначала заполните недостающие настройки",
            "missing": missing_fields(settings),
            "help": transport.setup_help(path),
        }
    try:
        return {"ok": True, **_probe(settings)}
    except TestyError as error:
        message = f"{settings.account}: authentication failed" if settings.account else str(error)
        return {"ok": False, "code": error.code, "message": message}


def doctor(*, target: str | None = None, live: bool = False) -> dict[str, object]:
    """Сообщает разрешённую конфигурацию и, по запросу, результат живой проверки"""

    path = None

    if target:
        path = _target_path(target)
        config = load_file(path)
        result = describe(config, path=path)
    else:
        # No explicit path: report the file the process actually resolved, so a
        # TESTY_ENV_FILE or a project .env is not misreported as the home settings.
        config = TestyConfig.from_env()
        result = describe(config)
        result["account"] = config.account
    if live:
        result["live"] = live_check(config, path=path)
    return result
