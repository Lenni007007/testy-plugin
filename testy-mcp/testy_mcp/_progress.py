"""Сообщает хосту о прогрессе длинного чтения страниц"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token


# Отчёт о странице идёт из рабочего потока в цикл событий, поэтому вызов отдаётся
# колбэку транспорта, а не выполняется на месте.
ProgressCallback = Callable[[int, int | None], None]
_PROGRESS: ContextVar[ProgressCallback | None] = ContextVar("testy_mcp_progress", default=None)


def begin_progress(callback: ProgressCallback | None) -> Token[ProgressCallback | None]:
    """Включает отчёт о страницах в текущей области вызова"""

    return _PROGRESS.set(callback)


def end_progress(token: Token[ProgressCallback | None]) -> None:
    """Возвращает предыдущую область отчёта"""

    _PROGRESS.reset(token)


def report_page(page: int, total: int | None = None) -> None:
    """Сообщает о завершённой странице, если хост её запросил

    Колбэк может отсутствовать: тогда отчёт не стоит ничего. Ошибка доставки
    прогресса не должна ломать само чтение, поэтому она гасится здесь.
    """

    callback = _PROGRESS.get()
    if callback is None:
        return
    try:
        callback(page, total)
    except Exception:
        return
