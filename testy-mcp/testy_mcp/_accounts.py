"""Локальный реестр Testy. Только явная проекция записи может попасть в ответ MCP."""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlsplit

from testy_mcp import _configure, _transport as transport
from testy_mcp._transport import TestyConfig, TestyError

Registry = dict[str, Any]
FIELDS = {"alias", "url", "dev_url", "project_id", "username", "password", "token", "access"}

TEMPLATE = '''{
  // Заполните данные, раскомментируйте аккаунт и укажите его alias в active.
  // До выбора active продолжает работать старый plugin.env.
  "active": null,
  "accounts": [
    // Первый аккаунт:
    // {
    //   "alias": "main",
    //   "url": "https://testy.example",
    //   "project_id": 13,
    //   "username": "your-login",
    //   "password": "your-password",
    //   // Вместо username+password можно указать токен:
    //   // "token": "your-api-token"
    //   // Необязательно:
    //   // "dev_url": "https://testy-dev.example",
    //   // "access": "read"
    // },
    // Второй аккаунт:
    // {
    //   "alias": "second",
    //   "url": "https://testy.example",
    //   "project_id": 13,
    //   "username": "your-login",
    //   "password": "your-password"
    // },
    // Третий аккаунт (по токену):
    // {
    //   "alias": "third",
    //   "url": "https://testy.example",
    //   "project_id": 13,
    //   "token": "your-api-token"
    // }
  ]
}
'''


def _strip_jsonc(text: str) -> str:
    """Remove JSONC comments and trailing commas while respecting quoted strings."""
    output: list[str] = []
    i = 0
    in_string = False
    escaped = False
    while i < len(text):
        char = text[i]
        if in_string:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            i += 1
            continue
        if char == '"':
            in_string = True
            output.append(char)
            i += 1
        elif char == "/" and i + 1 < len(text) and text[i + 1] == "/":
            newline = text.find("\n", i + 2)
            if newline < 0:
                break
            output.append("\n")
            i = newline + 1
        elif char == "/" and i + 1 < len(text) and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            output.extend("\n" if c == "\n" else " " for c in text[i:end + 2])
            i = end + 2
        else:
            output.append(char)
            i += 1
    cleaned = "".join(output)
    result: list[str] = []
    in_string = False
    escaped = False
    i = 0
    while i < len(cleaned):
        char = cleaned[i]
        result.append(char)
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            i += 1
            continue
        if char == '"':
            in_string = True
        elif char == ",":
            j = i + 1
            while j < len(cleaned) and cleaned[j].isspace():
                j += 1
            if j < len(cleaned) and cleaned[j] in "}]":
                result.pop()
        i += 1
    return "".join(result)


def registry_path(path: str | Path | None = None) -> Path:
    explicit = path or os.getenv("TESTY_ACCOUNTS_FILE")
    return Path(explicit).expanduser() if explicit else transport.HOME_CONFIG_PATH.parent / "accounts.json"


def _invalid(message: str) -> TestyError:
    return TestyError("configuration_error", f"accounts.json: {message}")


def _url(value: Any) -> bool:
    if not isinstance(value, str) or re.search(r"[\s\\?#]", value):
        return False
    try:
        parts = urlsplit(value)
        return bool(parts.scheme in ("http", "https") and parts.hostname and parts.username is None and parts.port != 0)
    except ValueError:
        return False


def lookup(registry: Registry, alias: str) -> dict[str, Any]:
    for item in registry["accounts"]:
        if item["alias"] == alias:
            return item
    available = ", ".join(item["alias"] for item in registry["accounts"]) or "(none)"
    raise _invalid(f"unknown active alias or TESTY_ACCOUNT; available: {available}")


def _valid_alias(alias: Any) -> bool:
    return isinstance(alias, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", alias)) and ".." not in alias


def connection_defaults(config: TestyConfig) -> dict[str, str]:
    fields = {}
    url = config.base_url
    if url and not config.dev_url and _url(url) and not any(marker in url for marker in ("$", "*", "<", ">")):
        fields["url"] = url
    if config.project_id:
        fields["project_id"] = str(config.project_id)
    return fields


def valid_project(value: str) -> bool:
    return bool(re.fullmatch(r"0*[1-9][0-9]{0,18}", value))


def terminal_setup(values: dict[str, str], *, make_active: bool) -> dict[str, Any]:
    """Only use unattended flags when all non-secret fields are known."""
    fields = {key: value.strip() for key, value in values.items() if value.strip()}
    alias = fields.get("alias")
    if alias and not _valid_alias(alias):
        raise TestyError("validation_error", "Имя аккаунта должно начинаться с латинской буквы или цифры")
    for key in ("url", "dev_url"):
        if key in fields and not _url(fields[key]):
            raise TestyError("validation_error", f"{key}: нужен HTTP(S) адрес без учётных данных и параметров")
    if "project_id" in fields:
        if not valid_project(fields["project_id"]):
            raise TestyError("validation_error", "project_id: укажите положительное целое число")
        fields["project_id"] = fields["project_id"].lstrip("0")
    if any(not value.isprintable() for value in fields.values()):
        raise TestyError("validation_error", "Уберите управляющие символы")
    auth = fields.get("auth", "password" if "username" in fields else None)
    required = ["alias", "url", "project_id"]
    if not auth:
        required.append("auth")
    if auth != "token":
        required.append("username")
    missing = [key for key in required if key not in fields]
    args = ["account", "add"]
    if alias:
        args.append(alias)
    if not missing:
        args.extend(["--url", fields["url"], "--project-id", fields["project_id"]])
        if auth == "password":
            args.append("--username=" + fields["username"])
        if "dev_url" in fields:
            args.extend(["--dev-url", fields["dev_url"]])
        if "access" in fields:
            args.extend(["--access", fields["access"]])
        args.extend(["--make-active" if make_active else "--activate-if-empty", "--prompt-secret", "--live"])
    return {
        "status": "needs_terminal_secret", "alias": alias,
        "terminal_command": transport.launcher_command() + " " + shlex.join(args),
        "fields_needed_in_chat": missing, "fields": fields,
        "message": "Веб-страница недоступна. Запустите команду в терминале на машине MCP. "
                   "Мастер запросит недостающие поля. Пароль или токен вводите только там, не в чате.",
    }


def _validate(registry: Any) -> Registry:
    if not isinstance(registry, dict) or not isinstance(registry.get("accounts"), list):
        raise _invalid("expected an object with an accounts array")
    if extra := registry.keys() - {"accounts", "active"}:
        raise _invalid(f"unknown field: {min(extra)}")
    seen = set()
    for index, item in enumerate(registry["accounts"]):
        if not isinstance(item, dict):
            raise _invalid(f"accounts[{index}] must be an object")
        alias = item.get("alias")
        if not _valid_alias(alias):
            raise _invalid(f"accounts[{index}].alias must be a slug without '..'")
        if alias in seen:
            raise _invalid(f"duplicate alias: {alias}")
        seen.add(alias)
        if extra := item.keys() - FIELDS:
            raise _invalid(f"{alias}: unknown field: {min(extra)}")
        for field in ("url", "dev_url"):
            if (field == "url" or field in item) and not _url(item.get(field)):
                raise _invalid(f"{alias}.{field}: expected an absolute HTTP(S) URL without credentials or query")
        project = item.get("project_id")
        if type(project) is not int or project <= 0:
            raise _invalid(f"{alias}.project_id must be a positive integer")
        if "access" in item and item["access"] not in transport.ACCESS_MODES:
            raise _invalid(f"{alias}.access must be read or write")
        for field in ("username", "password", "token"):
            if field in item and (not isinstance(item[field], str) or not item[field].strip()):
                raise _invalid(f"{alias}.{field} must be a non-empty string")
        if ("password" in item) == ("token" in item) or ("password" in item and "username" not in item):
            raise _invalid(f"{alias}: provide username and password or token")
    if registry.get("active") is not None:
        lookup(registry, registry["active"])
    return registry


def load_registry(path: str | Path | None = None) -> Registry:
    target = registry_path(path)
    try:
        if target.is_symlink():
            raise _invalid("refusing to read a symlink")
        data = json.loads(_strip_jsonc(target.read_text(encoding="utf-8")))
    except FileNotFoundError:
        empty: Registry = {"active": None, "accounts": []}
        # Explicit paths and isolated TESTY_ENV_FILE sessions must not populate the user's home.
        if path is None and not os.getenv("TESTY_ACCOUNTS_FILE") and not os.getenv("TESTY_ENV_FILE"):
            try:
                _write_registry(empty, target, create_only=True, content=TEMPLATE)
            except FileExistsError:
                # Another process published its registry first. Read that file without retrying creation.
                return load_registry(target)
            except OSError:
                pass  # A read-only home must not prevent legacy startup.
        return empty
    except (NotADirectoryError, PermissionError):
        if path is None and not os.getenv("TESTY_ACCOUNTS_FILE") and not os.access(target.parent, os.X_OK):
            return {"active": None, "accounts": []}
        raise _invalid("cannot read registry") from None
    except (ValueError, RecursionError):
        raise _invalid("invalid JSON") from None
    except OSError:
        raise _invalid("cannot read registry") from None
    return _validate(data)


def save_registry(registry: Registry, path: str | Path | None = None) -> None:
    try:
        _write_registry(registry, registry_path(path), create_only=False)
    except (OSError, UnicodeError):
        raise _invalid("cannot save registry") from None


def _write_registry(registry: Registry, target: Path, *, create_only: bool, content: str | None = None) -> None:
    content = content if content is not None else json.dumps(_validate(registry), indent=2, ensure_ascii=False) + "\n"
    if target.is_symlink() or target.parent.is_symlink() or _configure._inside_repository(target.resolve()):
        raise _invalid("refusing to write a symlink or a file inside a git repository")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if create_only:
        # Only the default Testy directory belongs to us, never an explicit parent such as /tmp.
        target.parent.chmod(0o700)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete_on_close=False) as tmp:
        tmp.write(content)
        tmp.close()
        os.chmod(tmp.name, 0o600)
        if create_only:
            os.link(tmp.name, target)  # Atomic publication without replacing a concurrent edit.
            os.unlink(tmp.name)
        else:
            os.replace(tmp.name, target)


def selected(registry: Registry) -> str | None:
    alias = os.getenv("TESTY_ACCOUNT") or registry.get("active")
    if alias is not None:
        lookup(registry, alias)
    return alias


def account_config(item: dict[str, Any], access: str | None = None) -> TestyConfig:
    values = transport.auxiliary_settings()
    values.update({"TESTY_URL": item["url"], "TESTY_PROJECT_ID": str(item["project_id"])})
    for field, key in (("username", "USERNAME"), ("password", "PASSWORD"), ("token", "API_TOKEN"), ("dev_url", "DEV_URL")):
        if field in item:
            values[f"TESTY_{key}"] = item[field]
    if access is not None:
        values[transport.ACCESS_ENV_NAME] = access
    if item.get("access") == "read":
        values[transport.ACCESS_ENV_NAME] = "read"
    return TestyConfig.from_mapping(values.get, account=item["alias"])


def list_accounts(path: str | Path | None = None, *, session: TestyConfig | None = None) -> dict[str, Any]:
    registry = load_registry(path)
    active = session.account if session else selected(registry)
    return {
        "accounts_file": str(registry_path(path)), "active": active, "legacy": active is None,
        "accounts": [
            {"alias": item["alias"], "username": item.get("username"), "base_url": item.get("dev_url", item["url"]),
             "project_id": item["project_id"], "access": item.get("access", "write"),
             "auth": "token" if "token" in item else "password", "active": item["alias"] == active, "configured": True}
            for item in registry["accounts"]
        ],
    }


def add_or_update_account(item: dict[str, Any], path: str | Path | None = None, *,
                          make_active: bool = False, activate_if_empty: bool = False) -> None:
    registry = load_registry(path)
    entries = registry["accounts"]
    for index, old in enumerate(entries):
        if old["alias"] == item.get("alias"):
            # A credential must never follow an edited URL implicitly.
            entries[index] = item
            if "access" not in item and "access" in old:
                entries[index] = {**item, "access": old["access"]}
            break
    else:
        entries.append(item)
    if make_active or (activate_if_empty and not registry.get("active")):
        registry["active"] = item["alias"]
    save_registry(registry, path)


def remove_account(alias: str, confirm: str, path: str | Path | None = None) -> None:
    if confirm != alias:
        raise TestyError("validation_error", "--confirm must match alias")
    registry = load_registry(path)
    registry["accounts"].remove(lookup(registry, alias))
    if registry.get("active") == alias:
        del registry["active"]
    save_registry(registry, path)


def set_active(alias: str, path: str | Path | None = None) -> None:
    registry = load_registry(path)
    registry["active"] = alias
    save_registry(registry, path)
