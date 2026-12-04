"""Пишет диагностику плагина в stderr, не задевая stdout протокола MCP"""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from os import getenv


LOGGER_NAME = "testy_mcp"
LOG_LEVEL_ENV_NAME = "TESTY_LOG_LEVEL"
DEFAULT_LEVEL = "WARNING"
_configured = False


def logger() -> logging.Logger:
    """Возвращает логгер плагина, настроенный на stderr

    stdout занят JSON-RPC: любая строка лога там ломает поток протокола. Уровень
    задаётся `TESTY_LOG_LEVEL`; неизвестное значение читается как уровень по
    умолчанию, чтобы опечатка не включала подробный вывод молча.
    """

    global _configured
    log = logging.getLogger(LOGGER_NAME)
    if _configured:
        return log
    log.setLevel(_level(getenv(LOG_LEVEL_ENV_NAME)))
    if not log.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s testy-mcp %(message)s"))
        log.addHandler(handler)
    log.propagate = False
    _configured = True
    return log


def _level(value: str | None) -> int:
    """Преобразует имя уровня из настройки в уровень logging"""

    levels = logging.getLevelNamesMapping()
    return levels.get((value or "").strip().upper(), logging.WARNING)


def describe(fields: Mapping[str, object]) -> str:
    """Собирает строку из пар ключ-значение без адресов, аргументов и секретов

    Пишутся только имя операции, длительность, код и число попыток: URL, тела
    запросов и cookies не попадают в лог даже при отладке, поэтому журнал можно
    показывать и прикладывать к issue.
    """

    return " ".join(f"{key}={value}" for key, value in fields.items() if value is not None)
