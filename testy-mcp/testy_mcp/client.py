"""Предоставляет синхронный Python-клиент единственного интерфейса Testy MCP"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Mapping
from contextlib import suppress
from threading import Event, Thread, current_thread
from typing import Any

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


TESTY_ENV_NAMES = (
    "TESTY_ENV_FILE",
    "TESTY_ACCOUNT",
    "TESTY_ACCOUNTS_FILE",
    "TESTY_DEV_URL",
    "TESTY_URL",
    "TESTY_PROJECT_ID",
    "TESTY_API_TOKEN",
    "TESTY_AUTH_SCHEME",
    "TESTY_USERNAME",
    "TESTY_PASSWORD",
    "TESTY_VERIFY_SSL",
    "TESTY_API_TIMEOUT",
    "TESTY_PAGE_SIZE",
    "TESTY_MCP_PROFILE",
    "TESTY_MCP_ACCESS",
)


class TestyMcpError(RuntimeError):
    """Представляет структурированную ошибку инструмента Testy MCP"""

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
        """Создаёт ошибку с машиночитаемым кодом, статусом и данными ответа"""

        super().__init__(message)
        self.code = code
        self.operation = operation
        self.resource = resource
        self.retryable = retryable
        self.status_code = status_code
        self.data = data

    @classmethod
    def from_body(cls, body: dict[str, Any]) -> TestyMcpError:
        """Создаёт ошибку из структурированного ответа MCP"""

        code = str(body.get("code", "upstream_error"))
        operation = body.get("operation")
        message = str(body.get("message", "Testy MCP operation failed"))
        data = body.get("data")
        head = f"[{code}/{operation}]" if operation is not None else f"[{code}]"
        if not message.startswith(head):
            detail = data.get("upstream_detail") if isinstance(data, dict) else None
            text = f"{head} {message}"
            if isinstance(detail, str) and detail and detail not in message:
                text = f"{text}: {detail[:300]}"
        else:
            text = message
        return cls(
            code,
            text,
            operation=operation,
            resource=body.get("resource"),
            retryable=bool(body.get("retryable", False)),
            status_code=body.get("status_code"),
            data=data,
        )


class TestyMcpClient:
    """Выполняет синхронные вызовы Testy через один локальный MCP-процесс"""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        """Создаёт клиент, наследуя окружение Testy и дополняя его явными переменными"""

        inherited = {name: os.environ[name] for name in TESTY_ENV_NAMES if name in os.environ}
        self._env = inherited | dict(env or {})
        self._ready = Event()
        self._thread: Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._lock: asyncio.Lock | None = None
        self._session: ClientSession | None = None
        self._startup_error: BaseException | None = None
        self._closed = False

    def __enter__(self) -> TestyMcpClient:
        """Запускает MCP-процесс и возвращает готовый клиент"""

        try:
            self._ensure_started()
        except BaseException:
            with suppress(RuntimeError):
                self.close()
            raise
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        """Завершает MCP-сессию при выходе из контекста"""

        self.close()

    def _ensure_started(self) -> None:
        """Запускает MCP-процесс и дожидается инициализации протокола"""

        if self._closed:
            raise RuntimeError("Testy MCP client is closed")
        if self._thread is None:
            self._thread = Thread(target=self._thread_main, name="testy-mcp-client", daemon=True)
            self._thread.start()
        if not self._ready.wait(timeout=30):
            self._abandon_startup()
            raise RuntimeError("Testy MCP server initialization timed out")
        if self._startup_error is not None:
            error = self._startup_error
            self._abandon_startup()
            raise RuntimeError("Testy MCP server initialization failed") from error

    def _abandon_startup(self) -> None:
        """Освобождает поток и дочерний процесс после неудачной инициализации"""

        thread = self._thread
        self._thread = None
        self._ready.clear()
        self._startup_error = None
        if thread is None:
            return
        if self._loop is not None and self._stop is not None:
            with suppress(BaseException):
                asyncio.run_coroutine_threadsafe(self._request_stop(), self._loop).result(timeout=5)
        self._loop = None
        self._stop = None
        self._lock = None
        self._session = None
        thread.join(timeout=5)

    def _thread_main(self) -> None:
        """Удерживает асинхронную MCP-сессию в отдельном потоке"""

        try:
            asyncio.run(self._serve())
        except BaseException as exc:
            if current_thread() is self._thread:
                self._startup_error = exc
                self._ready.set()

    async def _serve(self) -> None:
        """Открывает STDIO-сессию и обслуживает вызовы до закрытия клиента"""

        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "testy_mcp.server"],
            env=self._env,
        )
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            if current_thread() is self._thread:
                self._session = session
                self._ready.set()
            await self._stop.wait()
        if current_thread() is self._thread:
            self._session = None

    async def _call_tool_async(self, name: str, arguments: dict[str, Any]) -> Any:
        """Вызывает один MCP-инструмент в активной сессии"""

        if self._session is None or self._lock is None:
            raise RuntimeError("Testy MCP session is not available")
        async with self._lock:
            result = await self._session.call_tool(name, arguments)
        body = result.structured_content
        if not isinstance(body, dict):
            raise TestyMcpError("upstream_error", "Testy MCP returned an invalid response", operation=name)
        if result.is_error or body.get("ok") is False:
            raise TestyMcpError.from_body(body)
        if body.get("ok") is not True or "data" not in body:
            raise TestyMcpError("upstream_error", "Testy MCP returned an invalid response", operation=name)
        return body["data"]

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Выполняет MCP-инструмент и возвращает его предметные данные"""

        self._ensure_started()
        assert self._loop is not None
        future = asyncio.run_coroutine_threadsafe(self._call_tool_async(name, arguments or {}), self._loop)
        return future.result()

    def capabilities(self) -> dict[str, Any]:
        """Возвращает каталог подтверждённых операций Testy MCP"""

        return self.call_tool("testy_capabilities", {})

    def overview(self) -> dict[str, Any]:
        """Возвращает заранее написанный обзор возможностей интеграции"""

        return self.call_tool("testy_overview", {})

    def config(self) -> dict[str, Any]:
        """Возвращает настройки без секретов и без проверки доступа к Тейсти"""

        return self.call_tool("testy_config", {})

    def instance_info(self) -> dict[str, Any]:
        """Возвращает аттестацию живого инстанса против pinned route-fingerprint"""

        return self.call_tool("testy_instance_info", {})

    async def _request_stop(self) -> None:
        """Ожидает завершения текущего вызова и останавливает MCP-сессию"""

        if self._stop is None or self._lock is None:
            return
        async with self._lock:
            self._stop.set()

    def close(self) -> None:
        """Завершает MCP-сессию и дочерний процесс"""

        if self._closed:
            return
        self._closed = True
        if self._thread is None:
            return
        shutdown_error: BaseException | None = None
        if self._loop is not None and self._stop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._request_stop(), self._loop).result(timeout=10)
            except BaseException as exc:
                shutdown_error = exc
                self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            raise RuntimeError("Testy MCP server did not stop") from shutdown_error
        if shutdown_error is not None:
            raise RuntimeError("Testy MCP server shutdown failed") from shutdown_error

    def plan_breadcrumbs(self, plan_id: int) -> Any:
        """Возвращает хлебные крошки тест-плана"""

        return self.call_tool("testy_plan_breadcrumbs", {"plan_id": plan_id})

    def plan_ancestors(self, plan_id: int) -> Any:
        """Возвращает предков тест-плана"""

        return self.call_tool("testy_plan_ancestors", {"plan_id": plan_id})

    def plan_subtree(self, plan_id: int) -> Any:
        """Возвращает поддерево тест-плана"""

        return self.call_tool("testy_plan_subtree", {"plan_id": plan_id})

    def suite_breadcrumbs(self, suite_id: int) -> Any:
        """Возвращает хлебные крошки тест-набора"""

        return self.call_tool("testy_suite_breadcrumbs", {"suite_id": suite_id})

    def suite_ancestors(self, suite_id: int) -> Any:
        """Возвращает предков тест-набора"""

        return self.call_tool("testy_suite_ancestors", {"suite_id": suite_id})

    def suite_subtree(self, suite_id: int) -> Any:
        """Возвращает поддерево тест-набора"""

        return self.call_tool("testy_suite_subtree", {"suite_id": suite_id})

    def suite_plans(self, suite_id: int) -> Any:
        """Возвращает планы, ссылающиеся на набор"""

        return self.call_tool("testy_suite_plans", {"suite_id": suite_id})

    def project_get(self, project_id: int) -> Any:
        """Возвращает проект"""

        return self.call_tool("testy_project_get", {"project_id": project_id})

    def project_progress(self, project_id: int) -> Any:
        """Возвращает прогресс планов проекта"""

        return self.call_tool("testy_project_progress", {"project_id": project_id})

    def user_get(self, user_id: int) -> Any:
        """Возвращает пользователя"""

        return self.call_tool("testy_user_get", {"user_id": user_id})

    def label_get(self, label_id: int) -> Any:
        """Возвращает метку проекта"""

        return self.call_tool("testy_label_get", {"label_id": label_id})

    def role_get(self, role_id: int) -> Any:
        """Возвращает роль с её правами"""

        return self.call_tool("testy_role_get", {"role_id": role_id})

    def group_get(self, group_id: int) -> Any:
        """Возвращает группу пользователей"""

        return self.call_tool("testy_group_get", {"group_id": group_id})

    def plan_activity(self, plan_id: int, *, statuses_only: bool = False) -> Any:
        """Возвращает ленту активности плана или только использованные статусы"""

        arguments: dict[str, Any] = {"plan_id": plan_id}
        if statuses_only:
            arguments["statuses_only"] = True
        return self.call_tool("testy_plan_activity", arguments)

    def plan_histogram(self, plan_id: int, *, start_date: str, end_date: str) -> Any:
        """Возвращает гистограмму результатов плана за интервал дат"""

        return self.call_tool(
            "testy_plan_histogram",
            {"plan_id": plan_id, "start_date": start_date, "end_date": end_date},
        )

    def plan_statistics_project(self, project_id: int) -> Any:
        """Возвращает статистику планов проекта одним уровнем"""

        return self.call_tool("testy_plan_statistics_project", {"project_id": project_id})

    def plan_assignee_progress(self, *, project_id: int, parent: int, assignee: int) -> Any:
        """Возвращает прогресс исполнителя внутри проекта и плана"""

        return self.call_tool(
            "testy_plan_assignee_progress",
            {"project_id": project_id, "parent": parent, "assignee": assignee},
        )

    def suite_union(self, *, project_id: int | None = None, count_only: bool = False) -> Any:
        """Возвращает объединение наборов проекта или только их число"""

        arguments: dict[str, Any] = {}
        if project_id is not None:
            arguments["project_id"] = project_id
        if count_only:
            arguments["count_only"] = True
        return self.call_tool("testy_suite_union", arguments)

    def project_members(
        self, project_id: int, *, page: int = 1, page_size: int = 100
    ) -> dict[str, Any]:
        """Возвращает участников проекта"""

        return self.call_tool(
            "testy_project_members",
            {"project_id": project_id, "page": page, "page_size": page_size},
        )

    def role_list(self, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает роли Testy"""

        return self.call_tool("testy_role_list", {"page": page, "page_size": page_size})

    def role_permissions(self) -> list[Any]:
        """Возвращает словарь прав, которые можно выдать роли"""

        return self.call_tool("testy_role_permissions", {})

    def group_list(self, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает группы пользователей"""

        return self.call_tool("testy_group_list", {"page": page, "page_size": page_size})

    def case_search(self, search: str, *, project_id: int | None = None) -> list[Any]:
        """Возвращает серверное дерево поиска кейсов"""

        arguments: dict[str, Any] = {"search": search}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_case_search", arguments)

    def case_get(self, case_id: int, *, version: int | str | None = None) -> dict[str, Any]:
        """Возвращает актуальную или выбранную отображаемую версию кейса Testy"""

        arguments: dict[str, Any] = {"case_id": case_id}
        if version is not None:
            arguments["version"] = version
        return self.call_tool("testy_case_get", arguments)

    def case_snapshot(self, case_id: int) -> dict[str, Any]:
        """Возвращает кейс в конверте офлайн-снапшота с временем снятия"""

        return self.call_tool("testy_case_snapshot", {"case_id": case_id})

    def case_history(self, case_id: int, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает одну страницу неизменяемой истории кейса"""

        return self.call_tool("testy_case_history", {"case_id": case_id, "page": page, "page_size": page_size})

    def case_list(
        self,
        *,
        project_id: int | None = None,
        suite_id: int | None = None,
        search: str | None = None,
        search_case_insensitive: bool = False,
        search_backend: str = "local",
        labels: str | None = None,
        is_archive: bool = False,
        archived_only: bool = False,
        fields: list[str] | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        """Возвращает одну страницу кейсов Testy с явными фильтрами сьюта, поиска, меток и архива"""

        arguments: dict[str, Any] = {"page": page, "page_size": page_size, "is_archive": is_archive}
        if search_backend != "local":
            arguments["search_backend"] = search_backend
        if project_id is not None:
            arguments["project_id"] = project_id
        if suite_id is not None:
            arguments["suite_id"] = suite_id
        if search is not None:
            arguments["search"] = search
        if search_case_insensitive:
            arguments["search_case_insensitive"] = True
        if archived_only:
            arguments["archived_only"] = True

        if labels is not None:
            arguments["labels"] = labels
        if fields is not None:
            arguments["fields"] = fields
        return self.call_tool("testy_case_list", arguments)

    def case_stats(
        self,
        *,
        project_id: int | None = None,
        group_by: str = "label",
        suite_id: int | None = None,
    ) -> dict[str, Any]:
        """Возвращает счёт кейсов проекта в разрезе одной оси"""

        arguments: dict[str, Any] = {"group_by": group_by}
        if project_id is not None:
            arguments["project_id"] = project_id
        if suite_id is not None:
            arguments["suite_id"] = suite_id
        return self.call_tool("testy_case_stats", arguments)

    def automation_coverage(
        self, functional_coverage: float, *, project_id: int | None = None
    ) -> dict[str, float | int]:
        """Рассчитывает покрытие автоматизацией для выбранного проекта"""

        arguments: dict[str, Any] = {"functional_coverage": functional_coverage}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_automation_coverage", arguments)

    def case_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт кейс из полного payload"""

        return self.call_tool("testy_case_create", {"payload": payload})

    def case_update(
        self,
        case_id: int,
        patch: dict[str, Any],
        *,
        expected_version: Any,
        dry_run: bool = False,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Обновляет кейс с обязательной версией или возвращает предварительный diff"""

        arguments: dict[str, Any] = {
            "case_id": case_id,
            "patch": patch,
            "expected_version": expected_version,
            "dry_run": dry_run,
        }
        if confirmation is not None:
            arguments["confirmation"] = confirmation
        return self.call_tool("testy_case_update", arguments)

    def case_update_batch(self, updates: list[dict[str, Any]], *, dry_run: bool = False) -> dict[str, Any]:
        """Последовательно обновляет кейсы через Testy MCP"""

        return self.call_tool("testy_case_update_batch", {"updates": updates, "dry_run": dry_run})

    def case_delete(self, case_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Удаляет кейс после проверки версии и явного подтверждения"""

        return self.call_tool(
            "testy_case_delete",
            {"case_id": case_id, "expected_version": expected_version, "confirmation": confirmation},
        )

    def case_archive(self, case_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Архивирует кейс после проверки версии и явного подтверждения"""

        return self.call_tool(
            "testy_case_archive",
            {"case_id": case_id, "expected_version": expected_version, "confirmation": confirmation},
        )

    def case_restore(self, case_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Восстанавливает кейс из архива после проверки версии и подтверждения"""

        return self.call_tool(
            "testy_case_restore",
            {"case_id": case_id, "expected_version": expected_version, "confirmation": confirmation},
        )

    def case_labels_add(self, case_id: int, labels: list[str], *, expected_version: Any = None) -> dict[str, Any]:
        """Добавляет метки к кейсу без удаления существующих"""

        arguments = {"case_id": case_id, "labels": labels}
        if expected_version is not None:
            arguments["expected_version"] = expected_version
        return self.call_tool("testy_case_labels_add", arguments)

    def case_labels_remove(
        self, case_id: int, labels: list[str], *, expected_version: Any, confirmation: str
    ) -> dict[str, Any]:
        """Удаляет метки кейса после проверки версии и явного подтверждения"""

        return self.call_tool(
            "testy_case_labels_remove",
            {
                "case_id": case_id,
                "labels": labels,
                "expected_version": expected_version,
                "confirmation": confirmation,
            },
        )

    def autotest_metadata_sync(self, case_id: int, auto_name: str, *, replace_status_new: bool) -> dict[str, Any]:
        """Синхронизирует метаданные автотеста кейса: auto_name и метки статуса"""

        return self.call_tool(
            "testy_autotest_metadata_sync",
            {"case_id": case_id, "auto_name": auto_name, "replace_status_new": replace_status_new},
        )

    def case_review_finish(self, case_id: int, *, expected_version: Any, dry_run: bool = False) -> dict[str, Any]:
        """Завершает ревью кейса: переводит project-scoped manual_unreviewed в reviewed"""

        arguments: dict[str, Any] = {"case_id": case_id, "expected_version": expected_version}
        if dry_run:
            arguments["dry_run"] = True
        return self.call_tool("testy_case_review_finish", arguments)

    def plan_list(
        self,
        *,
        project_id: int | None = None,
        search: str | None = None,
        parameter: int | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        """Возвращает одну страницу тест-планов проекта с фильтрами поиска и параметра"""

        arguments: dict[str, Any] = {"page": page, "page_size": page_size}
        if project_id is not None:
            arguments["project_id"] = project_id
        if search is not None:
            arguments["search"] = search
        if parameter is not None:
            arguments["parameter"] = parameter
        return self.call_tool("testy_plan_list", arguments)

    def plan_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт тест-план"""

        return self.call_tool("testy_plan_create", {"payload": payload})

    def plan_get(self, plan_id: int) -> dict[str, Any]:
        """Возвращает тест-план"""

        return self.call_tool("testy_plan_get", {"plan_id": plan_id})

    def plan_tree(self, plan_id: int) -> dict[str, Any]:
        """Возвращает иерархию тест-плана"""

        return self.call_tool("testy_plan_tree", {"plan_id": plan_id})

    def plan_tests_list(
        self,
        plan_id: int | None = None,
        *,
        project_id: int | None = None,
        status: str | None = None,
        assignee: int | None = None,
        search: str | None = None,
        ordering: str | None = None,
        page: int = 1,
        page_size: int = 100,
        direct: bool = False,
        fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """Возвращает одну страницу записей плана или всего проекта с фильтрами статуса, исполнителя, поиска и порядка"""

        arguments: dict[str, Any] = {"page": page, "page_size": page_size}
        if plan_id is not None:
            arguments["plan_id"] = plan_id
        if project_id is not None:
            arguments["project_id"] = project_id
        if status is not None:
            arguments["status"] = status
        if assignee is not None:
            arguments["assignee"] = assignee
        if search is not None:
            arguments["search"] = search
        if ordering is not None:
            arguments["ordering"] = ordering
        if direct:
            arguments["direct"] = True
        if fields is not None:
            arguments["fields"] = fields
        return self.call_tool("testy_plan_tests_list", arguments)

    def plan_case_ids(self, plan_id: int) -> list[int]:
        """Возвращает прямой состав кейсов тест-плана без дубликатов"""

        project_id = int(self.plan_get(plan_id)["project"])
        case_ids: list[int] = []
        page = 1
        while True:
            payload = self.plan_tests_list(plan_id, project_id=project_id, page=page, page_size=200, direct=True)
            case_ids.extend(int(record["case"]) for record in payload["results"] if record.get("case") is not None)
            if not payload["next_page"]:
                return list(dict.fromkeys(case_ids))
            page += 1

    def plan_cases_add(
        self,
        plan_id: int,
        case_ids: list[int],
        *,
        expected_case_ids: list[int],
        confirmation: str,
    ) -> dict[str, Any]:
        """Добавляет кейсы при совпадении ранее прочитанного состава плана"""

        return self.call_tool(
            "testy_plan_cases_add",
            {
                "plan_id": plan_id,
                "case_ids": case_ids,
                "expected_case_ids": expected_case_ids,
                "confirmation": confirmation,
            },
        )

    def plan_delete(self, plan_id: int, *, expected_case_ids: list[int], confirmation: str) -> dict[str, Any]:
        """Удаляет тест-план после проверки состава и явного подтверждения"""

        return self.call_tool(
            "testy_plan_delete",
            {
                "plan_id": plan_id,
                "expected_case_ids": expected_case_ids,
                "confirmation": confirmation,
            },
        )

    def plan_cases_remove(
        self,
        plan_id: int,
        case_ids: list[int],
        *,
        expected_case_ids: list[int],
        confirmation: str,
    ) -> dict[str, Any]:
        """Убирает ровно перечисленные кейсы из плана после проверки состава"""

        return self.call_tool(
            "testy_plan_cases_remove",
            {
                "plan_id": plan_id,
                "case_ids": case_ids,
                "expected_case_ids": expected_case_ids,
                "confirmation": confirmation,
            },
        )

    def plan_cases_replace(
        self,
        plan_id: int,
        case_ids: list[int],
        *,
        expected_case_ids: list[int],
        confirmation: str,
    ) -> dict[str, Any]:
        """Заменяет весь состав кейсов плана после проверки прежнего состава"""

        return self.call_tool(
            "testy_plan_cases_replace",
            {
                "plan_id": plan_id,
                "case_ids": case_ids,
                "expected_case_ids": expected_case_ids,
                "confirmation": confirmation,
            },
        )

    def plan_test_get(self, plan_test_id: int) -> dict[str, Any]:
        """Возвращает запись тест-плана"""

        return self.call_tool("testy_plan_test_get", {"plan_test_id": plan_test_id})

    def resolve_case_to_plan_test(self, case_id: int, plan_id: int) -> int:
        """Возвращает идентификатор записи кейса внутри плана"""

        data = self.call_tool("testy_plan_test_resolve_case", {"case_id": case_id, "plan_id": plan_id})
        return int(data["plan_test_id"])

    def plan_test_status_set(
        self,
        plan_test_id: int,
        status: str | int,
        *,
        comment: str | None = None,
        dry_run: bool = False,
        apply_to_steps: bool | None = None,
    ) -> dict[str, Any]:
        """Приводит текущий статус записи плана к заданному статусу проекта"""

        arguments: dict[str, Any] = {"plan_test_id": plan_test_id, "status": status}
        if comment is not None:
            arguments["comment"] = comment
        if dry_run:
            arguments["dry_run"] = True
        if apply_to_steps is not None:
            arguments["apply_to_steps"] = apply_to_steps
        return self.call_tool("testy_plan_test_status_set", arguments)

    def result_create(
        self,
        plan_test_id: int,
        status: str | int,
        *,
        comment: str | None = None,
        steps_results: list[dict[str, Any]] | None = None,
        apply_to_steps: bool | None = None,
    ) -> dict[str, Any]:
        """Публикует результат выполнения записи тест-плана"""

        arguments = {"plan_test_id": plan_test_id, "status": status}
        if comment is not None:
            arguments["comment"] = comment
        if apply_to_steps is not None:
            arguments["apply_to_steps"] = apply_to_steps
        if steps_results is not None:
            arguments["steps_results"] = steps_results
        return self.call_tool("testy_result_create", arguments)

    def result_get(self, result_id: int) -> dict[str, Any]:
        """Возвращает результат выполнения"""

        return self.call_tool("testy_result_get", {"result_id": result_id})

    def result_update(
        self, result_id: int, patch: dict[str, Any], *, expected_version: Any = None, apply_to_steps: bool | None = None
    ) -> dict[str, Any]:
        """Обновляет комментарий или шаговые статусы результата"""

        arguments = {"result_id": result_id, "patch": patch}
        if expected_version is not None:
            arguments["expected_version"] = expected_version
        if apply_to_steps is not None:
            arguments["apply_to_steps"] = apply_to_steps
        return self.call_tool("testy_result_update", arguments)

    def result_delete(self, result_id: int, *, expected_version: Any, confirmation: str) -> dict[str, Any]:
        """Удаляет результат после проверки версии и подтверждения"""

        return self.call_tool(
            "testy_result_delete",
            {"result_id": result_id, "expected_version": expected_version, "confirmation": confirmation},
        )

    def test_run_list(
        self,
        *,
        project_id: int | None = None,
        plan_id: int | None = None,
        test_id: int | None = None,
        add_tests_count: bool = False,
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        """Возвращает одну страницу прогонов проекта"""

        arguments: dict[str, Any] = {"page": page, "page_size": page_size}
        if project_id is not None:
            arguments["project_id"] = project_id
        if plan_id is not None:
            arguments["plan_id"] = plan_id
        if test_id is not None:
            arguments["test_id"] = test_id
        if add_tests_count:
            arguments["add_tests_count"] = True
        return self.call_tool("testy_test_run_list", arguments)

    def test_run_get(self, run_id: int) -> dict[str, Any]:
        """Возвращает один прогон"""

        return self.call_tool("testy_test_run_get", {"run_id": run_id})

    def test_run_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт прогон и подтверждает запись чтением"""

        return self.call_tool("testy_test_run_create", {"payload": payload})

    def test_run_rename(
        self,
        run_id: int,
        name: str,
        *,
        expected_name: str,
        merge_on_conflict: bool = False,
        plan_id: int | None = None,
        include_descendants: bool = False,
    ) -> dict[str, Any]:
        """Переименовывает прогон, сверяя текущее имя"""

        arguments: dict[str, Any] = {"run_id": run_id, "name": name, "expected_name": expected_name}
        if merge_on_conflict:
            arguments["merge_on_conflict"] = True
        if plan_id is not None:
            arguments["plan_id"] = plan_id
        if include_descendants:
            arguments["include_descendants"] = True
        return self.call_tool("testy_test_run_rename", arguments)

    def test_run_add_tests(
        self,
        run_id: int,
        payload: dict[str, Any],
        *,
        expected_tests_count: int,
        confirmation: str,
    ) -> dict[str, Any]:
        """Добавляет тесты в прогон после сверки счётчика"""

        return self.call_tool(
            "testy_test_run_add_tests",
            {
                "run_id": run_id,
                "payload": payload,
                "expected_tests_count": expected_tests_count,
                "confirmation": confirmation,
            },
        )

    def test_run_remove_tests(
        self,
        run_id: int,
        payload: dict[str, Any],
        *,
        expected_tests_count: int,
        dry_run: bool,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Снимает тесты с прогона после превью и подтверждения"""

        arguments: dict[str, Any] = {
            "run_id": run_id,
            "payload": payload,
            "expected_tests_count": expected_tests_count,
            "dry_run": dry_run,
        }
        if confirmation is not None:
            arguments["confirmation"] = confirmation
        return self.call_tool("testy_test_run_remove_tests", arguments)

    def test_run_delete(self, run_id: int, *, dry_run: bool, confirmation: str | None = None) -> dict[str, Any]:
        """Удаляет прогон после превью и подтверждения"""

        arguments: dict[str, Any] = {"run_id": run_id, "dry_run": dry_run}
        if confirmation is not None:
            arguments["confirmation"] = confirmation
        return self.call_tool("testy_test_run_delete", arguments)

    def case_add_to_plans(
        self,
        plan_id: int,
        payload: dict[str, Any],
        *,
        expected_case_ids: list[int],
        confirmation: str,
        include_suite_tree: bool = False,
    ) -> dict[str, Any]:
        """Добавляет кейсы в план, не заменяя его состав"""

        arguments: dict[str, Any] = {
            "plan_id": plan_id,
            "payload": payload,
            "expected_case_ids": expected_case_ids,
            "confirmation": confirmation,
        }
        if include_suite_tree:
            arguments["include_suite_tree"] = True
        return self.call_tool("testy_case_add_to_plans", arguments)

    def case_bulk_copy(self, payload: dict[str, Any], *, include_suite_tree: bool = False) -> dict[str, Any]:
        """Копирует выбранные кейсы пакетно"""

        arguments: dict[str, Any] = {"payload": payload}
        if include_suite_tree:
            arguments["include_suite_tree"] = True
        return self.call_tool("testy_case_bulk_copy", arguments)

    def suite_copy(
        self,
        suite_id: int,
        *,
        confirmation: str,
        dst_parent_id: int | None = None,
        dst_project_id: int | None = None,
        new_name: str | None = None,
    ) -> dict[str, Any]:
        """Копирует набор в выбранное место"""

        arguments: dict[str, Any] = {"suite_id": suite_id, "confirmation": confirmation}
        if dst_parent_id is not None:
            arguments["dst_parent_id"] = dst_parent_id
        if dst_project_id is not None:
            arguments["dst_project_id"] = dst_project_id
        if new_name is not None:
            arguments["new_name"] = new_name
        return self.call_tool("testy_suite_copy", arguments)

    def plan_test_bulk_update(
        self,
        payload: dict[str, Any],
        *,
        dry_run: bool,
        confirmation: str | None = None,
        include_suite_tree: bool = False,
    ) -> dict[str, Any]:
        """Считает превью массового изменения записей плана или применяет его"""

        arguments: dict[str, Any] = {"payload": payload, "dry_run": dry_run}
        if confirmation is not None:
            arguments["confirmation"] = confirmation
        if include_suite_tree:
            arguments["include_suite_tree"] = True
        return self.call_tool("testy_plan_test_bulk_update", arguments)

    def attribute_list(self, *, project_id: int | None = None) -> list[Any]:
        """Возвращает словарь пользовательских атрибутов проекта"""

        arguments: dict[str, Any] = {}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_attribute_list", arguments)

    def attribute_content_types(self) -> list[Any]:
        """Возвращает типы содержимого для привязки атрибута"""

        return self.call_tool("testy_attribute_content_types", {})

    def attribute_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт пользовательский атрибут и подтверждает запись чтением"""

        return self.call_tool("testy_attribute_create", {"payload": payload})

    def attribute_update(
        self, attribute_id: int, patch: dict[str, Any], *, expected_name: str
    ) -> dict[str, Any]:
        """Изменяет атрибут, сверяя прочитанное имя"""

        return self.call_tool(
            "testy_attribute_update",
            {"attribute_id": attribute_id, "patch": patch, "expected_name": expected_name},
        )

    def attribute_delete(self, attribute_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет атрибут после подтверждения"""

        return self.call_tool("testy_attribute_delete", {"attribute_id": attribute_id, "confirmation": confirmation})

    def result_attributes_clear(
        self,
        plan_id: int,
        *,
        attribute_name: str,
        attribute_value: str,
        dry_run: bool,
        confirmation: str | None = None,
        max_tests: int = 50,
    ) -> dict[str, Any]:
        """Считает превью удаления результатов по атрибуту или применяет его"""

        arguments: dict[str, Any] = {
            "plan_id": plan_id,
            "attribute_name": attribute_name,
            "attribute_value": attribute_value,
            "dry_run": dry_run,
        }
        if confirmation is not None:
            arguments["confirmation"] = confirmation
        if max_tests != 50:
            arguments["max_tests"] = max_tests
        return self.call_tool("testy_result_attributes_clear", arguments)

    def notification_list(self, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает страницу уведомлений аккаунта"""

        return self.call_tool("testy_notification_list", {"page": page, "page_size": page_size})

    def notification_settings(self) -> list[Any]:
        """Возвращает словарь настроек уведомлений"""

        return self.call_tool("testy_notification_settings", {})

    def notification_mark_as(self, *, unread: bool, notification_ids: list[int] | None = None) -> Any:
        """Помечает уведомления прочитанными или непрочитанными"""

        arguments: dict[str, Any] = {"unread": unread}
        if notification_ids is not None:
            arguments["notification_ids"] = notification_ids
        return self.call_tool("testy_notification_mark_as", arguments)

    def notification_enable(self, settings: list[str]) -> Any:
        """Включает выбранные коды уведомлений"""

        return self.call_tool("testy_notification_enable", {"settings": settings})

    def notification_disable(self, settings: list[str]) -> Any:
        """Выключает выбранные коды уведомлений"""

        return self.call_tool("testy_notification_disable", {"settings": settings})

    def me_get(self) -> dict[str, Any]:
        """Возвращает профиль аккаунта"""

        return self.call_tool("testy_me_get", {})

    def me_update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Изменяет имя и фамилию профиля"""

        return self.call_tool("testy_me_update", {"patch": patch})

    def me_config_get(self) -> Any:
        """Возвращает конфигурацию интерфейса аккаунта"""

        return self.call_tool("testy_me_config_get", {})

    def me_config_update(self, patch: dict[str, Any]) -> Any:
        """Изменяет конфигурацию интерфейса аккаунта"""

        return self.call_tool("testy_me_config_update", {"patch": patch})

    def role_create(self, name: str, permissions: list[int]) -> dict[str, Any]:
        """Создаёт роль с правами и подтверждает запись чтением"""

        return self.call_tool("testy_role_create", {"name": name, "permissions": permissions})

    def role_update(self, role_id: int, patch: dict[str, Any], *, expected_name: str) -> dict[str, Any]:
        """Изменяет роль, сверяя прочитанное имя"""

        return self.call_tool(
            "testy_role_update", {"role_id": role_id, "patch": patch, "expected_name": expected_name}
        )

    def role_delete(self, role_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет роль после подтверждения"""

        return self.call_tool("testy_role_delete", {"role_id": role_id, "confirmation": confirmation})

    def role_assign(
        self,
        project_id: int,
        user_id: int,
        roles: list[int],
        *,
        expected_member_snapshot: list[int],
        confirmation: str,
        mode: str = "add",
    ) -> dict[str, Any]:
        """Выдаёт роли участнику проекта после сверки состава"""

        arguments: dict[str, Any] = {
            "project_id": project_id,
            "user_id": user_id,
            "roles": roles,
            "expected_member_snapshot": expected_member_snapshot,
            "confirmation": confirmation,
        }
        if mode != "add":
            arguments["mode"] = mode
        return self.call_tool("testy_role_assign", arguments)

    def role_unassign(
        self, project_id: int, user_id: int, *, dry_run: bool, confirmation: str | None = None
    ) -> dict[str, Any]:
        """Снимает роли участника после превью и подтверждения"""

        arguments: dict[str, Any] = {"project_id": project_id, "user_id": user_id, "dry_run": dry_run}
        if confirmation is not None:
            arguments["confirmation"] = confirmation
        return self.call_tool("testy_role_unassign", arguments)

    def group_create(self, name: str, permissions: list[int]) -> dict[str, Any]:
        """Создаёт группу пользователей и подтверждает запись чтением"""

        return self.call_tool("testy_group_create", {"name": name, "permissions": permissions})

    def group_update(self, group_id: int, patch: dict[str, Any], *, expected_name: str) -> dict[str, Any]:
        """Изменяет группу, сверяя прочитанное имя"""

        return self.call_tool(
            "testy_group_update", {"group_id": group_id, "patch": patch, "expected_name": expected_name}
        )

    def group_delete(self, group_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет группу после подтверждения"""

        return self.call_tool("testy_group_delete", {"group_id": group_id, "confirmation": confirmation})

    def project_access_request(self, project_id: int, *, reason: str | None = None) -> dict[str, Any]:
        """Отправляет запрос доступа к проекту"""

        arguments: dict[str, Any] = {"project_id": project_id}
        if reason is not None:
            arguments["reason"] = reason
        return self.call_tool("testy_project_access_request", arguments)

    def project_create(self, name: str, **fields: Any) -> dict[str, Any]:
        """Создаёт проект и подтверждает запись чтением"""

        arguments: dict[str, Any] = {"name": name, **fields}
        return self.call_tool("testy_project_create", arguments)

    def project_update(self, project_id: int, patch: dict[str, Any], *, expected_name: str) -> dict[str, Any]:
        """Изменяет проект, сверяя прочитанное имя"""

        return self.call_tool(
            "testy_project_update", {"project_id": project_id, "patch": patch, "expected_name": expected_name}
        )

    def project_delete(self, project_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет проект после снимка состава и подтверждения"""

        return self.call_tool("testy_project_delete", {"project_id": project_id, "confirmation": confirmation})

    def comment_list(self, model: str, object_id: int, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает комментарии выбранного объекта"""

        return self.call_tool(
            "testy_comment_list",
            {"model": model, "object_id": object_id, "page": page, "page_size": page_size},
        )

    def comment_get(self, comment_id: int) -> dict[str, Any]:
        """Возвращает один комментарий по id"""

        return self.call_tool("testy_comment_get", {"comment_id": comment_id})

    def comment_create(self, model: str, object_id: int, content: str) -> dict[str, Any]:
        """Добавляет комментарий к объекту Testy"""

        return self.call_tool("testy_comment_create", {"model": model, "object_id": object_id, "content": content})

    def comment_update(self, comment_id: int, content: str) -> dict[str, Any]:
        """Редактирует текст комментария"""

        return self.call_tool("testy_comment_update", {"comment_id": comment_id, "content": content})

    def comment_delete(self, comment_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет комментарий после подтверждения"""

        return self.call_tool("testy_comment_delete", {"comment_id": comment_id, "confirmation": confirmation})

    def status_list(self, *, project_id: int | None = None, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает статусы результатов проекта"""

        arguments = {"page": page, "page_size": page_size}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_status_list", arguments)

    def status_get(self, status_id: int) -> dict[str, Any]:
        """Возвращает статус результата"""

        return self.call_tool("testy_status_get", {"status_id": status_id})

    def status_create(self, name: str, color: str, *, project_id: int | None = None) -> dict[str, Any]:
        """Создаёт собственный статус результата проекта"""

        arguments = {"name": name, "color": color}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_status_create", arguments)

    def status_update(self, status_id: int, patch: dict[str, Any], *, expected_version: Any = None) -> dict[str, Any]:
        """Обновляет имя или цвет статуса"""

        arguments = {"status_id": status_id, "patch": patch}
        if expected_version is not None:
            arguments["expected_version"] = expected_version
        return self.call_tool("testy_status_update", arguments)

    def status_delete(self, status_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет статус после подтверждения"""

        return self.call_tool("testy_status_delete", {"status_id": status_id, "confirmation": confirmation})

    def plan_statuses(self, plan_id: int) -> list[dict[str, Any]]:
        """Возвращает статусы, проставленные в тест-плане"""

        return self.call_tool("testy_plan_statuses", {"plan_id": plan_id})

    def test_update(self, test_id: int, assignee: int | None) -> dict[str, Any]:
        """Назначает или снимает исполнителя записи тест-плана"""

        return self.call_tool("testy_test_update", {"test_id": test_id, "assignee": assignee})

    def suite_get(self, suite_id: int) -> dict[str, Any]:
        """Возвращает сьют"""

        return self.call_tool("testy_suite_get", {"suite_id": suite_id})

    def suite_list(self, *, project_id: int | None = None, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает сьюты проекта"""

        arguments = {"page": page, "page_size": page_size}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_suite_list", arguments)

    def suite_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт сьют"""

        return self.call_tool("testy_suite_create", {"payload": payload})

    def suite_update(self, suite_id: int, patch: dict[str, Any], *, expected_version: Any = None) -> dict[str, Any]:
        """Обновляет разрешённые поля сьюта"""

        arguments = {"suite_id": suite_id, "patch": patch}
        if expected_version is not None:
            arguments["expected_version"] = expected_version
        return self.call_tool("testy_suite_update", arguments)

    def suite_delete(self, suite_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет сьют после подтверждения"""

        return self.call_tool("testy_suite_delete", {"suite_id": suite_id, "confirmation": confirmation})

    def label_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int = 100
    ) -> dict[str, Any]:
        """Возвращает одну страницу меток проекта"""

        arguments = {"page": page, "page_size": page_size}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_label_list", arguments)

    def label_create(self, name: str, color: str, *, project_id: int | None = None) -> dict[str, Any]:
        """Создаёт метку проекта"""

        arguments = {"name": name, "color": color}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_label_create", arguments)

    def label_update(self, label_id: int, patch: dict[str, Any], *, expected_version: Any = None) -> dict[str, Any]:
        """Обновляет имя или цвет метки"""

        arguments = {"label_id": label_id, "patch": patch}
        if expected_version is not None:
            arguments["expected_version"] = expected_version
        return self.call_tool("testy_label_update", arguments)

    def label_delete(self, label_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет метку после подтверждения"""

        return self.call_tool("testy_label_delete", {"label_id": label_id, "confirmation": confirmation})

    def parameter_list(
        self, *, project_id: int | None = None, page: int = 1, page_size: int = 100
    ) -> dict[str, Any]:
        """Возвращает параметры тест-планов проекта"""

        arguments = {"page": page, "page_size": page_size}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_parameter_list", arguments)


    def parameter_get(self, parameter_id: int) -> dict[str, Any]:
        """Возвращает параметр тест-планов"""

        return self.call_tool("testy_parameter_get", {"parameter_id": parameter_id})

    def parameter_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Создаёт параметр тест-планов"""

        return self.call_tool("testy_parameter_create", {"payload": payload})

    def parameter_update(
        self, parameter_id: int, patch: dict[str, Any], *, expected_version: Any = None
    ) -> dict[str, Any]:
        """Обновляет данные или группу параметра"""

        arguments = {"parameter_id": parameter_id, "patch": patch}
        if expected_version is not None:
            arguments["expected_version"] = expected_version
        return self.call_tool("testy_parameter_update", arguments)

    def parameter_delete(self, parameter_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет параметр после подтверждения"""

        return self.call_tool("testy_parameter_delete", {"parameter_id": parameter_id, "confirmation": confirmation})

    def attachment_get(self, attachment_id: int) -> dict[str, Any]:
        """Возвращает вложение"""

        return self.call_tool("testy_attachment_get", {"attachment_id": attachment_id})

    def attachment_upload(
        self, project_id: int, filename: str, content_base64: str, content_type: str
    ) -> dict[str, Any]:
        """Загружает файл (base64) в проект"""

        return self.call_tool(
            "testy_attachment_upload",
            {
                "project_id": project_id,
                "filename": filename,
                "content": content_base64,
                "content_type": content_type,
            },
        )

    def attachment_list(self, *, project_id: int | None = None, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает вложения проекта"""

        arguments = {"page": page, "page_size": page_size}
        if project_id is not None:
            arguments["project_id"] = project_id
        return self.call_tool("testy_attachment_list", arguments)

    def attachment_delete(self, attachment_id: int, *, confirmation: str) -> dict[str, Any]:
        """Удаляет вложение после подтверждения"""

        return self.call_tool("testy_attachment_delete", {"attachment_id": attachment_id, "confirmation": confirmation})

    def case_copy(self, case_ids: list[int], *, dst_suite_id: int | None = None) -> dict[str, Any]:
        """Копирует кейсы в тот же или указанный сьют"""

        arguments: dict[str, Any] = {"case_ids": case_ids}
        if dst_suite_id is not None:
            arguments["dst_suite_id"] = dst_suite_id
        return self.call_tool("testy_case_copy", arguments)

    def case_restore_version(
        self,
        case_id: int,
        version: int,
        *,
        expected_version: Any,
        confirmation: str,
    ) -> dict[str, Any]:
        """Восстанавливает кейс из выбранной версии после подтверждения"""

        return self.call_tool(
            "testy_case_version_restore",
            {
                "case_id": case_id,
                "version": version,
                "expected_version": expected_version,
                "confirmation": confirmation,
            },
        )

    def case_tests(self, case_id: int, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает записи тест-планов с кейсом"""

        return self.call_tool("testy_case_tests", {"case_id": case_id, "page": page, "page_size": page_size})

    def result_list(
        self, test_id: int, *, test_run_id: int | None = None, page: int = 1, page_size: int = 100
    ) -> dict[str, Any]:
        """Возвращает результаты записи тест-плана, при необходимости только одного прогона"""

        arguments: dict[str, Any] = {"test_id": test_id, "page": page, "page_size": page_size}
        if test_run_id is not None:
            arguments["test_run_id"] = test_run_id
        return self.call_tool("testy_result_list", arguments)

    def test_results_union(self, test_id: int) -> dict[str, Any]:
        """Возвращает результаты и комментарии записи тест-плана"""

        return self.call_tool("testy_test_results_union", {"test_id": test_id})

    def plan_progress(self, plan_id: int) -> dict[str, Any]:
        """Возвращает прогресс выполнения тест-плана"""

        return self.call_tool("testy_plan_progress", {"plan_id": plan_id})

    def plan_statistics(self, plan_id: int) -> dict[str, Any]:
        """Возвращает статистику тест-плана"""

        return self.call_tool("testy_plan_statistics", {"plan_id": plan_id})

    def plan_copy(
        self, plan_ids: list[int], *, dst_plan_id: int | None = None, keep_assignee: bool = False
    ) -> dict[str, Any]:
        """Копирует тест-планы"""

        arguments: dict[str, Any] = {"plan_ids": plan_ids, "keep_assignee": keep_assignee}
        if dst_plan_id is not None:
            arguments["dst_plan_id"] = dst_plan_id
        return self.call_tool("testy_plan_copy", arguments)

    def user_list(self, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает пользователей, доступных для назначения исполнителем"""

        return self.call_tool("testy_user_list", {"page": page, "page_size": page_size})

    def project_list(self, *, page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Возвращает доступные проекты"""

        return self.call_tool("testy_project_list", {"page": page, "page_size": page_size})

    def review_bundle(
        self,
        *,
        plan_test_id: int | None = None,
        case_id: int | None = None,
        unbounded: bool = False,
    ) -> dict[str, Any]:
        """Собирает данные для проверки ручных кейсов"""

        arguments: dict[str, Any] = {}
        if plan_test_id is not None:
            arguments["plan_test_id"] = plan_test_id
        if case_id is not None:
            arguments["case_id"] = case_id
        if unbounded:
            arguments.update(
                {
                    "max_cases": None,
                    "max_history_per_case": None,
                    "max_comments_per_test": None,
                }
            )
        return self.call_tool("testy_review_bundle", arguments)

    def account_add(self, alias: str | None = None, *, stand: str | None = None,
                    url: str | None = None, project_id: str | None = None,
                    username: str | None = None, auth: str | None = None,
                    access: str | None = None, make_active: bool = False) -> dict[str, Any]:
        fields = {"alias": alias, "stand": stand, "url": url, "project_id": project_id, "username": username,
                  "auth": auth, "access": access}
        arguments: dict[str, Any] = {k: v for k, v in fields.items() if v is not None}
        arguments["make_active"] = make_active
        return self.call_tool("testy_account_add", arguments)

    def admin(self) -> dict[str, Any]:
        return self.call_tool("testy_admin", {})

    def account_list(self) -> dict[str, Any]:
        return self.call_tool("testy_account_list", {})

    def account_use(self, alias: str, *, persist: bool = False) -> dict[str, Any]:
        return self.call_tool("testy_account_use", {"alias": alias, "persist": persist})
