"""Проверяет схемы и безопасное поведение MCP-сервера Testy"""

from __future__ import annotations

import asyncio
import ast
import copy
import hashlib
import importlib
import json
import os
import re
import io
import logging
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import ClassVar

import pytest
import requests
from mcp import types
from mcp.client import Client
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


testy_mcp = importlib.import_module("testy_mcp")
McpClient = testy_mcp.TestyMcpClient
McpError = testy_mcp.TestyMcpError
transport_module = importlib.import_module("testy_mcp._transport")
client_module = importlib.import_module("testy_mcp.client")
server_module = importlib.import_module("testy_mcp.server")
service_module = importlib.import_module("testy_mcp._service")
endpoints_module = importlib.import_module("testy_mcp._endpoints")


class FakeService:
    def __init__(self) -> None:
        self.client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
        self.removed_labels = None

    def capabilities(self):
        return {"case": ["get"]}

    def overview(self):
        return {"kind": "testy-integration-overview"}

    def case_get(self, case_id, *, version=None):
        return {"id": case_id, "name": "case", "version": version or 3}

    def case_create(self, payload):
        return {"id": 1, **payload}
    def parameter_list(self, **arguments):
        return {
            "results": [{"id": 21, "group_name": "g"}],
            "next_page": arguments.get("page", 1) + 1,
            "total": 1,
            "project_id": arguments.get("project_id", 13),
        }

    def user_list(self, **arguments):
        return {"results": [{"id": 31, "username": "user"}], "next_page": arguments.get("page", 1) + 1, "total": 1}

    def case_update(self, case_id, patch, *, expected_version, dry_run=False, confirmation=None):
        return {"id": case_id, "verification_status": "dry_run" if dry_run else "verified"}

    def case_update_batch(self, updates, *, dry_run=False):
        return {"results": [], "verification_status": "dry_run" if dry_run else "verified"}

    def automation_coverage(self, functional_coverage, *, project_id=None):
        return {
            "total_cases": 4,
            "automated_cases": 3,
            "automation_pct": 75.0,
            "functional_automation_pct": functional_coverage * 0.75,
        }

    def case_labels_remove(self, case_id, labels, *, expected_version, confirmation):
        self.removed_labels = (case_id, labels, expected_version, confirmation)
        return {"id": case_id, "labels": []}

    def case_restore_version(self, **arguments):
        return {"id": arguments["case_id"], "verification_status": "verified"}

    def close(self):
        pass


class PagedClient:
    config = type("Config", (), {"project_id": 13})()

    def __init__(self, pages):
        self.pages = pages

    def paginate(self, _path, *, page, **_kwargs):
        return self.pages[page - 1]


class RecordingClient:
    config = type("Config", (), {"project_id": 13})()

    def __init__(self):
        self.calls = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if method == "POST":
            return {"id": 411}
        return {"id": 411, "name": "smoke", "project": 13}

    def close(self):
        pass


def test_plan_create_ignores_noncanonical_read_fields_after_creation():
    client = RecordingClient()
    service = service_module.TestyService(client)

    result = service.plan_create({"name": "smoke", "description": "write-only field"})

    assert result["id"] == 411
    assert result["verification_status"] == "verified"
    assert client.calls == [
        (
            "POST",
            "/api/v2/testplans/",
            {"name": "smoke", "description": "write-only field", "project": 13},
            "plan_create",
            None,
        ),
        ("GET", "/api/v2/testplans/411/", None, "plan_get", None),
    ]

def test_created_record_with_id_is_not_returned_as_retryable_mismatch():
    server = server_module.build_server(lambda: service_module.TestyService(RecordingClient()))

    result = invoke(
        server,
        "testy_plan_create",
        {
            "payload": {
                "name": "smoke",
                "project": 13,
                "started_at": "2026-01-01T00:00:00Z",
                "due_date": "2026-01-02T00:00:00Z",
                "description": "write-only field",
            }
        },
    )

    assert result.is_error is False
    body = result.structured_content
    assert body["data"]["verification_status"] == "verified"
    assert "retryable" not in body


class ArchiveRecordingClient:
    config = type("Config", (), {"project_id": 13})()

    def __init__(self):
        self.calls = []
        self.archived = False

    def request(self, method, path, *, json=None, operation):
        self.calls.append((method, path, json, operation))
        if method == "POST":
            self.archived = True
            return None
        return {"id": 5050, "current_version": 2, "is_archive": self.archived}


def test_case_archive_uses_archive_endpoint_and_verifies_state():
    client = ArchiveRecordingClient()
    service = service_module.TestyService(client)

    result = service.case_archive(5050, expected_version=2, confirmation="5050")

    assert result["verification_status"] == "verified"
    assert client.calls[1] == ("POST", "/api/v2/cases/5050/archive/", None, "case_archive")


def test_case_restore_version_verifies_archive_state():
    class RestoreVersionClient:
        config = type("Config", (), {"project_id": 13})()

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_get":
                if params:
                    return {"id": 5, "version": 2, "name": "case", "is_archive": True}
                return {"id": 5, "version": 3, "name": "case", "is_archive": False}
            return None

        def close(self):
            pass

    service = service_module.TestyService(RestoreVersionClient())

    result = service.case_restore_version(5, 2, expected_version=3, confirmation="5")

    assert result["verification_status"] == "mismatch"


class SnapshotClient:
    config = type("Config", (), {"project_id": 13})()

    def __init__(self):
        self.calls = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, operation, params))
        return {
            "id": 5189,
            "name": "Search by country",
            "suite": {"id": 7, "name": "filters"},
            "steps": [{"id": 1, "name": "open", "scenario": "s", "expected": "e"}],
            "attributes": {"auto_name": "test_search_by_country"},
        }

    def close(self):
        pass


def test_case_snapshot_wraps_case_get_in_the_canonical_envelope():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    tool = next(item for item in tools if item.name == "testy_case_snapshot")

    assert tool.annotations.read_only_hint is True
    assert tool.input_schema["additionalProperties"] is False
    assert tool.input_schema["required"] == ["case_id"]

    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()
    assert "snapshot" in capabilities["case"]

    client = SnapshotClient()
    service = service_module.TestyService(client)
    result = invoke(server_module.build_server(lambda: service), "testy_case_snapshot", {"case_id": 5189})

    assert result.is_error is False
    envelope = result.structured_content["data"]
    assert set(envelope) == {"fetched_at", "case"}
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", envelope["fetched_at"])
    assert envelope["case"] == service.case_get(5189)
    assert [call[2] for call in client.calls] == ["case_get", "case_get"]
def test_capabilities_list_every_exposed_operation():
    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()

    assert "update_batch" in capabilities["case"]
    assert capabilities["case"][capabilities["case"].index("labels_add") : capabilities["case"].index("labels_remove") + 1] == [
        "labels_add",
        "labels_remove",
    ]
    assert "get" in capabilities["status"]
    assert "get" in capabilities["result"]
    assert "list" in capabilities["suite"]
    assert "get" in capabilities["parameter"]
    assert "get" in capabilities["attachment"]
    assert capabilities["user"] == ["list", "get"]
    assert "search" in capabilities["case"]
    assert capabilities["project"] == ["list", "get", "members", "progress", "create", "update", "delete", "access"]
    assert capabilities["role"] == ["list", "get", "permissions", "create", "update", "delete", "assign", "unassign"]
    assert capabilities["group"] == ["list", "get", "create", "update", "delete"]
    assert {
        "breadcrumbs",
        "ancestors",
        "subtree",
        "activity",
        "histogram",
        "statistics_project",
        "assignee_progress",
    } <= set(capabilities["plan"])
    assert {"breadcrumbs", "ancestors", "subtree", "plans", "union"} <= set(capabilities["suite"])
    assert "info" in capabilities["instance"]


def settings_without_credentials():
    """Возвращает настройки без кредов: обзор не должен зависеть от подключения"""

    return transport_module.TestyConfig(None, None, None, "Bearer", None, None, True, 1.0, 100)


def test_overview_describes_the_integration_without_credentials():
    """Обзор — фиксированная проза по группам, без сети и без кредов"""

    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    assert service.client.config.configured is False

    payload = service.overview()

    assert payload["kind"] == "testy-integration-overview"
    areas = [group["area"] for group in payload["groups"]]
    assert len(areas) == len(set(areas)) >= 7
    assert all(group["can"] for group in payload["groups"])
    assert payload["write_safety"] and payload["boundaries"]
    assert payload["profiles"]["core"]
    # The overview names the shipped consumer skills, not the contributor tooling.
    skills = {entry["name"] for entry in payload["skills"]}
    assert "testy-case-search" in skills
    assert "testy-admin" in skills
    assert all(entry["purpose"] for entry in payload["skills"])
    assert 6 <= len(payload["examples"]) <= 8
    for example in payload["examples"]:
        assert re.search(r"[А-Яа-яЁё]", example)
        assert not re.search(r"https?://|TESTY_(PASSWORD|API_TOKEN)|Bearer ", example)
        assert set(re.findall(r"\btesty_\w+", example)) <= server_module.CORE_TOOL_NAMES
        assert set(re.findall(r"\btesty-[a-z-]+", example)) <= skills
    assert "testy-create-skill" not in skills and "testy-plugin-analysis" not in skills


def test_overview_lists_exactly_the_shipped_consumer_skills():
    """Новый потребительский скилл обязан попасть в обзор, contributor — нет"""

    skills_root = Path(__file__).resolve().parents[2] / "skills"
    consumer = {
        path.parent.name
        for path in skills_root.glob("*/SKILL.md")
        if "disable-model-invocation" not in path.read_text(encoding="utf-8").split("---")[1]
    }
    listed = {entry["name"] for entry in service_module.TestyService(FakeService).overview()["skills"]}

    assert listed == consumer


def test_overview_is_identical_between_calls_and_profiles():
    """Одинаковый ответ: модель не синтезирует группы заново"""

    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    full = server_module.build_server(lambda: service, profile="full")
    core = server_module.build_server(lambda: service)

    first = invoke(full, "testy_overview", {}).structured_content["data"]
    second = invoke(full, "testy_overview", {}).structured_content["data"]
    narrowed = invoke(core, "testy_overview", {}).structured_content["data"]

    assert first == second
    assert narrowed["groups"] == first["groups"]
    assert narrowed["skills"] == first["skills"]
    assert narrowed["examples"] == first["examples"]
    assert narrowed["active_profile"] == "core"
    assert "testy_overview" in narrowed["active_tools"]
    assert "active_profile" not in first


def test_overview_annotations_and_closed_schema():
    """Инструмент только читает, идемпотентен, без открытого мира и без аргументов"""

    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    tool = next(item for item in tools if item.name == "testy_overview")

    assert tool.annotations.read_only_hint is True
    assert tool.annotations.idempotent_hint is True
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.open_world_hint is False
    assert tool.input_schema["additionalProperties"] is False
    assert tool.input_schema.get("required", []) == []


def test_overview_capability_and_public_client_mapping(monkeypatch):
    """config:get-соседний домен overview и один публичный клиентский метод"""

    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()
    assert capabilities["overview"] == ["get"]

    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"kind": "testy-integration-overview"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.overview() == {"kind": "testy-integration-overview"}
    assert captured == {"name": "testy_overview", "arguments": {}}


def test_capabilities_meta_reports_the_configured_project_id():
    client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    service = service_module.TestyService(client)
    server = server_module.build_server(lambda: service, profile="full")

    result = invoke(server, "testy_capabilities", {})

    assert result.is_error is False
    body = result.structured_content
    assert body["meta"]["project_id"] == 13
    assert body["data"] == service.capabilities()



def invoke(server, name, arguments):
    handler = server.get_request_handler("tools/call")
    return asyncio.run(handler.handler(None, types.CallToolRequestParams(name=name, arguments=arguments)))


def test_transport_loads_env_from_cwd_then_package(monkeypatch, tmp_path):
    monkeypatch.setattr(transport_module, "HOME_CONFIG_PATH", tmp_path / "home" / "plugin.env")
    monkeypatch.setattr(transport_module, "PACKAGE_ROOT", tmp_path)
    monkeypatch.setenv("TESTY_ENV_FILE", "")

    (tmp_path / ".env").write_text("TESTY_PROJECT_ID=from_package\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TESTY_PROJECT_ID", raising=False)

    assert transport_module.load_project_env() is True
    assert os.environ["TESTY_PROJECT_ID"] == "from_package"
    assert transport_module.LOADED_ENV_FILE == tmp_path / ".env"

    (tmp_path / ".env").write_text("TESTY_PROJECT_ID=from_cwd\n")
    monkeypatch.delenv("TESTY_PROJECT_ID", raising=False)

    assert transport_module.load_project_env() is True
    assert os.environ["TESTY_PROJECT_ID"] == "from_cwd"

    nested = tmp_path / "tests" / "top"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    monkeypatch.delenv("TESTY_PROJECT_ID", raising=False)

    assert transport_module.load_project_env() is True
    assert os.environ["TESTY_PROJECT_ID"] == "from_cwd"
    assert transport_module.LOADED_ENV_FILE == tmp_path / ".env"

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TESTY_PROJECT_ID", raising=False)
    (tmp_path / ".env").unlink()
    (tmp_path / "home" / "plugin.env").unlink()
    monkeypatch.setenv("TESTY_ENV_FILE", str(tmp_path / "missing.env"))
    assert transport_module.load_project_env() is False
    assert transport_module.LOADED_ENV_FILE is None
    assert "TESTY_PROJECT_ID" not in os.environ


def test_unexpanded_placeholders_do_not_count_as_settings(monkeypatch, tmp_path):
    """Хост без подстановки передаёт `${...}` буквально: это не значение настройки"""

    monkeypatch.setattr(transport_module, "HOME_CONFIG_PATH", tmp_path / "home" / "plugin.env")
    monkeypatch.setattr(transport_module, "PACKAGE_ROOT", tmp_path / "package")
    monkeypatch.chdir(tmp_path)
    for name in ("TESTY_DEV_URL", "TESTY_URL", "TESTY_PROJECT_ID", "TESTY_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTY_ENV_FILE", "${user_config.testy_env_file}")
    monkeypatch.setenv("TESTY_URL", "${user_config.testy_url}")
    monkeypatch.setenv("TESTY_PROJECT_ID", "${user_config.testy_project_id}")
    monkeypatch.setenv("TESTY_PASSWORD", "${user_config.testy_password}")

    assert transport_module.load_project_env() is False
    settings = transport_module.TestyConfig.from_values()
    assert settings.base_url is None
    assert settings.project_id is None
    assert settings.auth_mode == "none"
    assert settings.configured is False


def test_client_picks_up_settings_written_after_the_session_started(monkeypatch, tmp_path):
    """Пользователь запускает configure в другом терминале: сессию не нужно перезапускать"""

    home = tmp_path / "home" / "plugin.env"
    monkeypatch.setattr(transport_module, "HOME_CONFIG_PATH", home)
    monkeypatch.setattr(transport_module, "PACKAGE_ROOT", tmp_path / "package")
    monkeypatch.setattr(transport_module, "LOADED_ENV_FILE", None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TESTY_ENV_FILE", "")
    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)

    client = transport_module.TestyClient()
    assert client.config.configured is False

    home.write_text(
        "TESTY_URL=https://testy.example\nTESTY_PROJECT_ID=13\nTESTY_USERNAME=qa\nTESTY_PASSWORD=pw\n",
        encoding="utf-8",
    )

    assert client.config.configured is False
    client.refresh_settings()
    assert client.config.configured is True
    assert client.config.base_url == "https://testy.example"

    monkeypatch.setenv("TESTY_URL", "https://other.example")
    client.refresh_settings()
    # A complete configuration is stable: a later export must not swap the instance
    # under an already authenticated session.
    assert client.config.base_url == "https://testy.example"


def test_client_keeps_an_explicit_config_fixed(monkeypatch, tmp_path):
    explicit = transport_module.TestyConfig.from_mapping(lambda name, default: default)
    client = transport_module.TestyClient(explicit)

    client.refresh_settings()

    assert client.config is explicit


def test_transport_creates_home_config_once_and_the_user_file_wins(monkeypatch, tmp_path):
    home = tmp_path / "home" / "plugin.env"
    monkeypatch.setattr(transport_module, "HOME_CONFIG_PATH", home)
    monkeypatch.setattr(transport_module, "PACKAGE_ROOT", tmp_path / "package")
    monkeypatch.setenv("TESTY_ENV_FILE", "")
    monkeypatch.delenv("TESTY_PROJECT_ID", raising=False)
    monkeypatch.chdir(tmp_path)

    assert transport_module.load_project_env() is False
    assert transport_module.LOADED_ENV_FILE is None
    assert home.parent.stat().st_mode & 0o777 == 0o700
    assert home.stat().st_mode & 0o777 == 0o600
    assert home.read_text(encoding="utf-8") == transport_module.SETTINGS_TEMPLATE
    assert os.environ.get("TESTY_PROJECT_ID") is None

    home.chmod(0o644)
    home.write_text("TESTY_PROJECT_ID=99\nTESTY_PAGE_SIZE=50\n", encoding="utf-8")
    (tmp_path / ".env").write_text("TESTY_PROJECT_ID=13\n", encoding="utf-8")

    assert transport_module.load_project_env() is True
    assert transport_module.LOADED_ENV_FILE == home
    assert home.parent.stat().st_mode & 0o777 == 0o700
    assert home.stat().st_mode & 0o777 == 0o600
    # A cloned repository must not redirect the credentials the user set for themselves.
    assert os.environ["TESTY_PROJECT_ID"] == "99"
    assert os.environ["TESTY_PAGE_SIZE"] == "50"
    assert home.read_text(encoding="utf-8") == "TESTY_PROJECT_ID=99\nTESTY_PAGE_SIZE=50\n"


def test_transport_lets_the_process_environment_override_every_file(monkeypatch, tmp_path):
    home = tmp_path / "home" / "plugin.env"
    monkeypatch.setattr(transport_module, "HOME_CONFIG_PATH", home)
    monkeypatch.setattr(transport_module, "PACKAGE_ROOT", tmp_path / "package")
    monkeypatch.setenv("TESTY_ENV_FILE", "")
    monkeypatch.chdir(tmp_path)
    home.parent.mkdir(parents=True)
    home.write_text("TESTY_PROJECT_ID=99\n", encoding="utf-8")
    (tmp_path / ".env").write_text("TESTY_PROJECT_ID=13\n", encoding="utf-8")
    monkeypatch.setenv("TESTY_PROJECT_ID", "7")

    assert transport_module.load_project_env() is True
    assert os.environ["TESTY_PROJECT_ID"] == "7"


def test_config_exposes_only_non_secret_values(monkeypatch, tmp_path):
    monkeypatch.setattr(transport_module, "HOME_CONFIG_PATH", tmp_path / "home" / "plugin.env")
    settings_file = tmp_path / ".env"
    settings_file.write_text("TESTY_URL=https://testy.example\nTESTY_PROJECT_ID=13\n", encoding="utf-8")
    monkeypatch.setenv("TESTY_ENV_FILE", str(settings_file))
    for name in ("TESTY_DEV_URL", "TESTY_URL", "TESTY_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTY_USERNAME", "qa")
    monkeypatch.setenv("TESTY_PASSWORD", "secret")

    settings = transport_module.TestyConfig.from_env()
    service = service_module.TestyService(transport_module.TestyClient(settings))

    payload = service.config()
    assert payload == {
            "settings_file": str(settings_file),
        "accounts_file": str(tmp_path / "home" / "accounts.json"),
        "browser_opener": False,
        "browser_opener_source": None,
        "account": None,
            "accounts": [],
            "settings_template": str(tmp_path / "home" / "plugin.env"),
        "setup_command": f"uvx --from {transport_module.PACKAGE_ROOT} testy-mcp-server configure",
        "edit_command": f"${{EDITOR:-vi}} {tmp_path / 'home' / 'plugin.env'}",
        "base_url": "https://testy.example",
        "pinned_to_dev_url": False,
        "debug_dev": False,
        "project_id": 13,
        "auth": "password",
        "access": "write",
        "configured": True,
        "missing": [],
        "first_message": payload["first_message"],
    }
    assert "https://testy.example, проект 13" in payload["first_message"]
    assert "Доступ к проекту ещё не проверен." in payload["first_message"]
    assert "Покажи один тест-кейс из моего проекта в Тейсти" in payload["first_message"]
    assert "secret" not in json.dumps(payload)


def test_dev_url_wins_over_the_url_of_another_contour(monkeypatch):
    """TESTY_DEV_URL закрепляет контур: адрес из TESTY_URL не должен его перебивать"""

    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTY_URL", "https://prod.example")
    monkeypatch.setenv("TESTY_DEV_URL", "https://dev.example")
    monkeypatch.setenv("TESTY_PROJECT_ID", "13")
    monkeypatch.setenv("TESTY_API_TOKEN", "token")

    settings = transport_module.TestyConfig.from_values()

    assert settings.base_url == "https://dev.example"
    assert settings.dev_url == "https://dev.example"
    assert settings.configured is True
    message = service_module.TestyService(transport_module.TestyClient(settings)).config()["first_message"]
    assert "https://dev.example" in message
    assert "https://prod.example" not in message
    assert "TESTY_DEV_URL" in message
    assert "Покажи один тест-кейс" not in message


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("pinned,debug", [(True, False), (False, True)])
def test_wrong_contour_stops_before_authentication(method, pinned, debug):
    values = {"TESTY_URL": "https://prod.example", "TESTY_USERNAME": "qa", "TESTY_PASSWORD": "private"}
    if pinned:
        values["TESTY_DEV_URL"] = "https://dev.example"
    session = ProbeSession()
    client = transport_module.TestyClient(transport_module.TestyConfig.from_mapping(values.get), session, debug_dev=debug)
    with pytest.raises(transport_module.TestyError) as failure:
        client.request(method, "/api/v2/cases/", operation="case_list" if method == "GET" else "case_create")
    assert failure.value.code == "configuration_error"
    assert "TESTY_DEV_URL" in str(failure.value)
    assert session.calls == []


@pytest.mark.parametrize("debug,host", [(False, "prod"), (True, "dev")])
def test_requests_use_only_the_selected_instance(debug, host):
    values = {"TESTY_URL": "https://prod.example", "TESTY_API_TOKEN": "private"}
    if debug:
        values["TESTY_DEV_URL"] = "https://dev.example"
    session = ProbeSession()
    client = transport_module.TestyClient(transport_module.TestyConfig.from_mapping(values.get), session, debug_dev=debug)
    client.request("GET", "/api/v2/cases/1/", operation="case_get")
    assert session.calls == [("GET", f"https://{host}.example/api/v2/cases/1/")]


def test_debug_session_does_not_follow_redirects_or_override_read_only():
    class RedirectSession(ProbeSession):
        def request(self, method, url, **kwargs):
            assert kwargs["allow_redirects"] is False
            return super().request(method, url, **kwargs)

    values = {"TESTY_DEV_URL": "https://dev.example", "TESTY_API_TOKEN": "private", "TESTY_MCP_ACCESS": "read"}
    session = RedirectSession([ProbeResponse(status_code=307)])
    client = transport_module.TestyClient(transport_module.TestyConfig.from_mapping(values.get), session, debug_dev=True)
    with pytest.raises(transport_module.TestyError) as failure:
        client.request("GET", "/api/v2/cases/1/", operation="case_get")
    assert failure.value.code == "configuration_error"
    with pytest.raises(transport_module.TestyError) as failure:
        client.request("POST", "/api/v2/cases/", operation="case_create")
    assert failure.value.code == "read_only"
    assert len(session.calls) == 1


def test_python_client_preserves_inherited_dev_pin(monkeypatch):
    monkeypatch.setenv("TESTY_DEV_URL", "https://dev.example")
    env = {"TESTY_ENV_FILE": "/nonexistent/testy-missing.env", "TESTY_URL": "https://prod.example",
           "TESTY_PROJECT_ID": "13", "TESTY_API_TOKEN": "private"}
    with McpClient(env=env) as client:
        config = client.config()
        assert config["pinned_to_dev_url"] and not config["debug_dev"]
        assert "только для отладки" in config["first_message"]
        assert "заблокированы" in config["first_message"]
        with pytest.raises(McpError) as failure:
            client.call_tool("testy_case_get", {"case_id": 1})
        assert failure.value.code == "configuration_error"


def test_debug_stdio_requires_pin_even_when_prod_is_configured():
    args = ["-m", "testy_mcp.server", "--debug-dev"]
    env = profile_env(TESTY_URL="https://prod.example", TESTY_PROJECT_ID="13", TESTY_API_TOKEN="private")
    _, result = stdio_probe(env, args, ("testy_case_get", {"case_id": 1}))
    assert result.structured_content["code"] == "configuration_error"
    assert "TESTY_DEV_URL" in result.structured_content["message"]
    env["TESTY_DEV_URL"] = "https://dev.example"
    _, result = stdio_probe(env, args, ("testy_config", {}))
    config = result.structured_content["data"]
    assert config["debug_dev"] and config["pinned_to_dev_url"]
    assert config["base_url"] == "https://dev.example"


def test_debug_flag_does_not_run_a_production_doctor():
    with pytest.raises(SystemExit, match="only valid for an MCP server session"):
        server_module.main_sync(["--debug-dev", "doctor", "--live"])


def test_a_pinned_dev_url_rejects_every_other_host(monkeypatch):
    """Пин не даёт тестированию уйти на прод, даже если адрес пришёл абсолютным"""

    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTY_URL", "https://prod.example")
    monkeypatch.setenv("TESTY_DEV_URL", "https://dev.example")
    monkeypatch.setenv("TESTY_PROJECT_ID", "13")
    monkeypatch.setenv("TESTY_API_TOKEN", "token")

    client = transport_module.TestyClient(transport_module.TestyConfig.from_values())
    allowed = [
        "https://dev.example/api/v2/cases/",
        "https://dev.example/",
    ]
    rejected = [
        "https://prod.example/api/v2/cases/",
        # a lookalike host must not pass a prefix check
        "https://dev.example.evil.test/api/v2/cases/",
        # nor may a scheme or port change reach another listener
        "http://dev.example/api/v2/cases/",
        "https://dev.example:8443/api/v2/cases/",
    ]
    for url in allowed:
        client._assert_allowed_host(url)
    for url in rejected:
        with pytest.raises(transport_module.TestyError) as failure:
            client._assert_allowed_host(url)
        assert failure.value.code == "configuration_error"
        assert "TESTY_DEV_URL" in str(failure.value)


def test_an_unpinned_configuration_still_allows_any_host(monkeypatch):
    """Без TESTY_DEV_URL поведение прежнее: пин — явный выбор человека"""

    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTY_URL", "https://prod.example")
    monkeypatch.setenv("TESTY_PROJECT_ID", "13")
    monkeypatch.setenv("TESTY_API_TOKEN", "token")

    client = transport_module.TestyClient(transport_module.TestyConfig.from_values())

    assert client.config.dev_url is None
    client._assert_allowed_host("https://prod.example/api/v2/cases/")


def test_config_publishes_the_edit_command_for_the_settings_file(monkeypatch, tmp_path):
    """Онбординг называет файл настроек, поэтому tool отдаёт готовую команду открытия"""

    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTY_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setattr(transport_module, "HOME_CONFIG_PATH", tmp_path / "home" / "plugin.env")

    payload = service_module.TestyService(
        transport_module.TestyClient(transport_module.TestyConfig.from_values())
    ).config()

    assert payload["edit_command"] == f"${{EDITOR:-vi}} {tmp_path / 'home' / 'plugin.env'}"


def test_config_reports_an_unauthenticated_instance_as_unconfigured(monkeypatch, tmp_path):
    settings_file = tmp_path / ".env"
    settings_file.write_text("TESTY_URL=https://testy.example\nTESTY_PROJECT_ID=13\n", encoding="utf-8")
    monkeypatch.setenv("TESTY_ENV_FILE", str(settings_file))
    # `load_dotenv` never overrides a variable that is already set, and an earlier
    # test leaves one behind, so drop every setting before reading the file.
    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)

    settings = transport_module.TestyConfig.from_env()
    client = transport_module.TestyClient(settings)
    payload = service_module.TestyService(client).config()

    assert payload["configured"] is False
    assert payload["auth"] == "none"
    assert payload["missing"] == ["TESTY_USERNAME/TESTY_PASSWORD or TESTY_API_TOKEN"]
    assert "TESTY_API_TOKEN" in payload["first_message"]
    assert "TESTY_URL" not in payload["first_message"]


def test_client_close_joins_thread_after_stop_failure(monkeypatch):
    class ThreadStub:
        joined = False

        def join(self, timeout):
            self.joined = True

        def is_alive(self):
            return False

    class StopStub:
        stopped = False

        def set(self):
            self.stopped = True

    class LoopStub:
        def call_soon_threadsafe(self, callback):
            callback()

    class FutureStub:
        def result(self, timeout):
            raise TimeoutError(f"stop timed out after {timeout}s")

    def fail_stop(coroutine, _loop):
        coroutine.close()
        return FutureStub()

    thread = ThreadStub()
    stop = StopStub()
    client = object.__new__(McpClient)
    client._closed = False
    client._thread = thread
    client._loop = LoopStub()
    client._stop = stop
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", fail_stop)

    with pytest.raises(RuntimeError, match="Testy MCP server shutdown failed"):
        client.close()

    assert thread.joined is True
    assert stop.stopped is True


def test_startup_timeout_abandons_thread_and_allows_retry():
    """Таймаут инициализации освобождает поток и позволяет повторить запуск"""

    class ReadyStub:
        def __init__(self):
            self.waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            return False

        def clear(self):
            pass

    class ThreadStub:
        joined = 0

        def start(self):
            pass

        def join(self, timeout):
            self.joined += 1

    thread = ThreadStub()
    client = object.__new__(McpClient)
    client._closed = False
    client._ready = ReadyStub()
    client._thread = thread
    client._loop = None
    client._stop = None
    client._lock = None
    client._session = None
    client._startup_error = None

    with pytest.raises(RuntimeError, match="initialization timed out"):
        client._ensure_started()

    assert client._thread is None
    assert thread.joined == 1
    client.close()
    assert client._closed is True


def test_review_bundle_rejects_ambiguous_target_and_plan_id():
    server = server_module.build_server(FakeService)
    ambiguous = invoke(server, "testy_review_bundle", {"plan_test_id": 7, "case_id": 8})
    invalid_plan = invoke(server, "testy_review_bundle", {"plan_test_id": 7, "plan_id": 9})

    assert ambiguous.is_error is True
    assert "Provide exactly one of plan_test_id or case_id" in ambiguous.structured_content["message"]
    assert invalid_plan.is_error is True
    assert invalid_plan.structured_content["code"] == "validation_error"
    assert "Tool arguments do not match the declared schema" in invalid_plan.structured_content["message"]


def test_review_bundle_stops_membership_loading_at_bound():
    """Ограничение max_cases прерывает загрузку состава поддерева"""

    class BundleClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.union_calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "plan_test_get":
                return {"id": 1001, "plan": 7, "project": 13, "case": 1}
            if operation == "plan_tree":
                return {"data": [{"id": 7, "tests": []}, {"id": 8, "tests": []}]}
            if operation == "plan_get":
                return {"id": 7, "project": 13}
            if operation == "case_get":
                return {"id": 1, "name": "c"}
            if operation == "case_history":
                return {"results": [], "next_page": None}
            if operation == "comment_list":
                return {"results": [], "next_page": None}
            return {"id": 1}

        def paginate(self, _path, *, page, **kwargs):
            if "parent" in (kwargs.get("params") or {}):
                self.union_calls.append(kwargs["params"]["parent"])
                if kwargs["params"]["parent"] == 8:
                    return {"results": [{"id": 8000, "plan": 8, "case": 999}], "next_page": None}
                records = [{"id": 1000 + i, "plan": 7, "case": i + 1} for i in range(300)]
                start = (page - 1) * 200
                return {
                    "results": records[start : start + 200],
                    "next_page": str(page + 1) if start + 200 < len(records) else None,
                }
            return {"results": [], "next_page": None}

        def close(self):
            pass

    client = BundleClient()
    service = service_module.TestyService(client)

    result = service.review_bundle(plan_test_id=1001, max_cases=1, max_history_per_case=1, max_comments_per_test=1)

    assert client.union_calls == [7]
    assert len(result["tests"]) == 1
    assert result["truncated"]["cases"] is True


def test_case_version_restore_is_destructive_and_requires_full_contract():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    restore = next(tool for tool in tools if tool.name == "testy_case_version_restore")

    assert restore.annotations.destructive_hint is True
    assert restore.input_schema["required"] == ["case_id", "version", "expected_version", "confirmation"]

    invalid = invoke(server, "testy_case_version_restore", {"case_id": 7, "version": 2})
    assert invalid.is_error is True
    assert invalid.structured_content["code"] == "validation_error"


def test_all_results_rejects_cycles_and_unbounded_pages(monkeypatch):
    with pytest.raises(service_module.TestyError, match="did not advance"):
        service_module.TestyService._all_results(lambda _page: {"results": [], "next_page": "same"})

    monkeypatch.setattr(service_module, "MAX_PAGINATION_PAGES", 2)
    with pytest.raises(service_module.TestyError, match="safety limit"):
        service_module.TestyService._all_results(lambda page: {"results": [], "next_page": str(page + 1)})


def test_result_update_preserves_patch_and_rejects_unknown_step():
    class ResultClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []
            self.updated = False

        def request(self, method, path, *, json=None, operation, **_kwargs):
            self.calls.append((method, path, json, operation))
            if method == "GET":
                status = 2 if self.updated else 1
                return {"id": 9, "version": 3, "steps_results": [{"id": 41, "step": 1, "status": status}]}
            self.updated = True
            return {"id": 9}

    client = ResultClient()
    service = service_module.TestyService(client)
    patch = {"steps_results": [{"step": 1, "status": 2}]}
    result = service.result_update(9, patch, expected_version=3)

    assert patch == {"steps_results": [{"step": 1, "status": 2}]}
    assert client.calls[1][2] == {"steps_results": [{"step": 1, "status": 2, "id": 41}]}
    assert result["verification_status"] == "verified"
    with pytest.raises(service_module.TestyError, match="not present"):
        service.result_update(9, {"steps_results": [{"step": 2, "status": 2}]}, expected_version=3)


def test_resolve_case_to_plan_test_reads_plan_project_once():
    class ResolveClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation, params))
            if operation == "plan_get":
                return {"id": 3, "project": 13}
            if operation == "plan_tree":
                return {"data": [{"id": 3, "tests": [{"id": 41, "case": 7}]}]}
            return {"results": [{"id": 41, "case": 7}], "next_page": None}

        def paginate(self, _path, *, page, **kwargs):
            self.calls.append(("PAGINATE", _path, kwargs, "plan_tests_list", page))
            return {"results": [{"id": 41, "case": 7}], "next_page": None}

    client = ResolveClient()
    service = service_module.TestyService(client)

    assert service.resolve_case_to_plan_test(7, plan_id=3) == 41
    assert [call[3] for call in client.calls] == ["plan_get", "plan_get", "plan_tree", "plan_tests_list"]


def test_plan_test_records_walk_whole_plan_subtree():
    """Записи поддерева собираются по каждому плану, записи дочерних планов отбрасываются"""

    class SubtreeClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation, params))
            if operation == "plan_get":
                return {"id": 5, "project": 13}
            if operation == "plan_tree":
                return {
                    "data": [
                        {"id": 5, "tests": [{"id": 51, "name": "direct"}]},
                        {
                            "id": 7,
                            "tests": [{"id": 71, "name": "child"}],
                            "children": [{"id": 8, "tests": [{"id": 81, "name": "grandchild"}]}],
                        },
                    ]
                }
            return {"results": [], "next_page": None}

        def paginate(self, _path, *, page, **kwargs):
            self.calls.append(("PAGINATE", kwargs["params"]["parent"], page))
            parent = kwargs["params"]["parent"]
            if parent == 5:
                return {
                    "results": [
                        {"id": 10, "plan": 5, "name": "Plan child"},
                        {"id": 51, "plan": 5, "case": 51},
                    ],
                    "next_page": None,
                }
            if parent == 7:
                return {"results": [{"id": 71, "plan": 7, "case": 71}], "next_page": None}
            return {"results": [{"id": 81, "plan": 8, "case": 81}], "next_page": None}

    client = SubtreeClient()
    service = service_module.TestyService(client)

    records = service._plan_test_records(5, 13)
    assert {record["id"] for record in records} == {51, 71, 81}
    assert [call[1] for call in client.calls if call[0] == "PAGINATE"] == [5, 7, 8]
    assert service.resolve_case_to_plan_test(71, plan_id=5) == 71

    page1 = service.plan_tests_list(5, page=1, page_size=2)
    assert [record["id"] for record in page1["results"]] == [51, 71]
    assert page1["next_page"] is not None
    page2 = service.plan_tests_list(5, page=2, page_size=2)
    assert [record["id"] for record in page2["results"]] == [81]
    assert page2["next_page"] is None


def test_plan_delete_on_parent_requires_full_subtree_membership():
    """Снапшот состава родительского плана включает кейсы дочерних планов"""

    class DeleteClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation, params))
            if operation == "plan_get":
                return {"id": 5, "project": 13}
            if operation == "plan_tree":
                return {"data": [{"id": 5, "tests": []}, {"id": 7, "tests": []}]}
            return {"id": 5}

        def paginate(self, _path, *, page, **kwargs):
            self.calls.append(("PAGINATE", kwargs["params"]["parent"], page))
            if kwargs["params"]["parent"] == 5:
                return {
                    "results": [
                        {"id": 10, "plan": 5, "name": "Plan child"},
                        {"id": 51, "plan": 5, "case": 51},
                    ],
                    "next_page": None,
                }
            return {"results": [{"id": 71, "plan": 7, "case": 71}], "next_page": None}

        def close(self):
            pass

    client = DeleteClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.plan_delete(5, expected_case_ids=[], confirmation="5")
    assert exc_info.value.code == "conflict"


def test_plan_cases_add_on_parent_uses_direct_membership_only():
    """Добавление кейса в родительский план пишет только прямую членскую запись"""

    class AddClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []
            self.added = False

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation, params))
            if operation == "case_add_to_plans":
                self.added = True
            if operation == "plan_get":
                return {"id": 5, "project": 13}
            if operation == "plan_tree":
                return {"data": [{"id": 5, "tests": []}, {"id": 7, "tests": []}]}
            if operation == "case_get":
                return {"id": 61, "suite": {"id": 300}}
            return {"id": 5}

        def paginate(self, _path, *, page, **kwargs):
            self.calls.append(("PAGINATE", kwargs["params"]["parent"], page))
            if kwargs["params"]["parent"] == 5:
                results = [{"id": 10, "plan": 5, "name": "Plan child"}, {"id": 51, "plan": 5, "case": 51}]
                if self.added:
                    results.append({"id": 61, "plan": 5, "case": 61})
                return {"results": results, "next_page": None}
            return {"results": [{"id": 71, "plan": 7, "case": 71}], "next_page": None}

        def close(self):
            pass

    client = AddClient()
    service = service_module.TestyService(client)
    with pytest.raises(TypeError):
        service.plan_cases_add(5, [61], confirmation="5")

    with pytest.raises(service_module.TestyError) as exc_info:
        service.plan_cases_add(5, [61], expected_case_ids=[], confirmation="5")
    assert exc_info.value.code == "conflict"
    assert not any(call[0] == "PATCH" for call in client.calls)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.plan_cases_add(5, [61], expected_case_ids=[51], confirmation="999")
    assert exc_info.value.code == "validation_error"

    result = service.plan_cases_add(5, [61], expected_case_ids=[51], confirmation="5")
    assert result["verification_status"] == "verified"
    assert result["before_case_ids"] == [51]
    assert result["after_case_ids"] == [51, 61]
    assert not any(call[0] == "PATCH" for call in client.calls)
    post = next(call for call in client.calls if call[0] == "POST")
    assert post[1:] == (
        "/api/v2/cases/add-to-testplans/",
        {"project": 13, "current_suite": 300, "included_cases": [61], "test_plans": [5]},
        "case_add_to_plans",
        None,
    )
    assert {int(record["case"]) for record in service._plan_test_records(5, 13)} == {51, 61, 71}


def test_subtree_plan_ids_includes_self_for_folder_hierarchy():
    """Папка-план включается в поддерево, даже когда иерархия отдаёт только детей"""

    class FolderClient:
        config = type("Config", (), {"project_id": 13})()

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "plan_tree":
                return {"data": [{"id": 7, "tests": []}, {"id": 8, "tests": []}]}
            return {"id": 5}

    service = service_module.TestyService(FolderClient())

    assert service._subtree_plan_ids(5) == [5, 7, 8]


def test_plan_test_records_dedupes_overlapping_union_records():
    """Пересекающиеся union-ответы не дублируют записи поддерева"""

    class OverlapClient:
        config = type("Config", (), {"project_id": 13})()

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "plan_tree":
                return {"data": [{"id": 7, "tests": []}]}
            return {"id": 5}

        def paginate(self, _path, *, page, **kwargs):
            parent = kwargs["params"]["parent"]
            if parent == 5:
                return {"results": [{"id": 71, "plan": 5, "case": 7}], "next_page": None}
            return {"results": [{"id": 71, "plan": 7, "case": 7}], "next_page": None}

    service = service_module.TestyService(OverlapClient())

    records = service._plan_test_records(5, 13)
    assert [record["id"] for record in records] == [71]


def test_plan_tests_list_direct_returns_only_own_records():
    """Прямой режим возвращает записи только самого плана без поддерева"""

    class DirectClient:
        config = type("Config", (), {"project_id": 13})()

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "plan_tree":
                return {"data": [{"id": 7, "tests": []}]}
            return {"id": 5, "project": 13}

        def paginate(self, _path, *, page, **kwargs):
            parent = kwargs["params"]["parent"]
            if parent == 5:
                return {
                    "results": [
                        {
                            "id": 51,
                            "plan": {"id": 5, "name": "Plan"},
                            "case": {"id": 51, "name": "Case"},
                            "name": "Record",
                            "status": "Passed",
                        }
                    ],
                    "next_page": None,
                }
            return {"results": [{"id": 71, "plan": 7, "case": 71}], "next_page": None}

    service = service_module.TestyService(DirectClient())

    page = service.plan_tests_list(5, direct=True, page_size=10)
    assert [record["id"] for record in page["results"]] == [51]
    assert page["next_page"] is None
    assert page["total"] == 1
    compact = service.plan_tests_list(5, direct=True, page_size=10, fields=["id", "case", "name", "plan"])
    assert compact["total"] == 1
    assert compact["results"] == [
        {
            "id": 51,
            "case": {"id": 51, "name": "Case"},
            "name": "Record",
            "plan": {"id": 5, "name": "Plan"},
        }
    ]


def test_plan_tests_list_compact_shorthand_and_case_name_fallback():
    """compact разворачивается в четыре поля и не смешивается с другими"""

    class PlainClient:
        config = type("Config", (), {"project_id": 13})()

        def request(self, method, path, *, json=None, operation, params=None):
            return {"id": 5, "project": 13}

        def paginate(self, _path, *, page, **kwargs):
            return {
                "results": [
                    {
                        "id": 61,
                        "plan": 5,
                        "case": 11313,
                        "case_name": None,
                        "name": "Проверка работы поисковой строки",
                    }
                ],
                "next_page": None,
            }

    service = service_module.TestyService(PlainClient())

    shorthand = service.plan_tests_list(5, page_size=10, fields=["compact"])
    assert shorthand["results"] == [
        {
            "id": 61,
            "case": {"id": 11313, "name": "Проверка работы поисковой строки"},
            "name": "Проверка работы поисковой строки",
            "plan": 5,
        }
    ]

    with pytest.raises(service_module.TestyError, match="compact cannot be combined") as error:
        service.plan_tests_list(5, page_size=10, fields=["compact", "id"])
    assert error.value.code == "validation_error"
    assert error.value.operation == "plan_tests_list"


def test_plan_tree_reports_a_missing_plan_as_not_found_without_reading_the_hierarchy():
    class MissingPlanClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, _method, _path, *, operation, **_kwargs):
            self.calls.append(operation)
            if operation == "plan_get":
                raise service_module.TestyError("not_found", "Testy resource was not found", operation="plan_get")
            return {"data": []}

        def close(self):
            pass

    client = MissingPlanClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.plan_tree(999999999)

    assert exc_info.value.code == "not_found"
    assert client.calls == ["plan_get"]


def test_attachment_list_slices_full_upstream_response_and_reports_total():
    class AttachmentClient:
        config = type("Config", (), {"project_id": 13, "page_size": 100})()

        def __init__(self):
            self.calls = []

        def paginate(self, path, *, params, page, page_size, operation):
            self.calls.append((path, params, page, page_size, operation))
            return {"results": [{"id": index} for index in range(1, 6)], "next_page": None}

    client = AttachmentClient()
    service = service_module.TestyService(client)

    first = service.attachment_list(project_id=13, page=1, page_size=2)
    last = service.attachment_list(project_id=13, page=3, page_size=2)

    assert [item["id"] for item in first["results"]] == [1, 2]
    assert first["total"] == 5
    assert first["next_page"] == 2
    assert [item["id"] for item in last["results"]] == [5]
    assert last["next_page"] is None
    assert all(call[2:4] == (1, 200) for call in client.calls)


def test_result_list_slices_full_upstream_response_and_reports_total():
    class ResultListClient:
        config = type("Config", (), {"project_id": 13, "page_size": 100})()

        def __init__(self, records):
            self.records = records
            self.pages = []

        def request(self, _method, _path, *, operation, **_kwargs):
            assert operation == "plan_test_get"
            return {"id": 9, "project": 13, "case": 5}

        def paginate(self, _path, *, params, page, page_size, operation, **_kwargs):
            assert operation == "result_list"
            assert params == {"project": 13, "test": 9}
            self.pages.append(page)
            return {"results": [dict(item) for item in self.records], "next_page": None}

        def close(self):
            pass

    records = [{"id": number, "status": 1, "version": number} for number in range(1, 6)]
    client = ResultListClient(records)
    service = service_module.TestyService(client)

    first = service.result_list(9, page=1, page_size=2)
    second = service.result_list(9, page=2, page_size=2)
    third = service.result_list(9, page=3, page_size=2)
    empty = service.result_list(9, page=4, page_size=2)

    assert [item["id"] for item in first["results"]] == [1, 2]
    assert first["total"] == 5
    assert first["next_page"] == 2
    assert [item["id"] for item in second["results"]] == [3, 4]
    assert second["next_page"] == 3
    assert [item["id"] for item in third["results"]] == [5]
    assert third["next_page"] is None
    assert empty == {"results": [], "total": 5, "next_page": None}
    assert [item["version"] for item in first["results"] + second["results"] + third["results"]] == [1, 2, 3, 4, 5]
    assert client.pages == [1, 1, 1, 1]

    server = server_module.build_server(lambda: service)
    result = invoke(server, "testy_result_list", {"test_id": 9, "page": 1, "page_size": 2})

    assert result.is_error is False
    assert result.structured_content["meta"]["total"] == 5
    assert result.structured_content["meta"]["next_page"] == 2
    assert [item["id"] for item in result.structured_content["data"]["results"]] == [1, 2]


def test_successful_empty_body_is_allowed_for_known_bodyless_mutations():
    class Response:
        ok = True
        status_code = 200
        content = b""

        def json(self):
            raise ValueError("empty")

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, *args, **kwargs):
            return Response()

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "token", "Bearer", None, None, True, 1, 100)
    client = transport_module.TestyClient(config, Session())

    assert client.request("POST", "/resource", operation="case_archive") is None


def test_successful_non_json_transport_response_is_an_error():
    class Response:
        ok = True
        status_code = 200

        def json(self):
            raise ValueError("not json")

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, *args, **kwargs):
            return Response()

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "token", "Bearer", None, None, True, 1, 100)
    client = transport_module.TestyClient(config, Session())
    with pytest.raises(transport_module.TestyError, match="non-JSON"):
        client.request("GET", "/resource", operation="resource_get")


def test_paginate_rejects_anomalous_payloads():
    class Response:
        ok = True
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class Session:
        cookies: ClassVar[dict] = {}

        def __init__(self, payload):
            self.payload = payload

        def request(self, *args, **kwargs):
            return Response(self.payload)

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "token", "Bearer", None, None, True, 1, 100)
    for payload in (None, 42, {"detail": "oops"}):
        client = transport_module.TestyClient(config, Session(payload))
        with pytest.raises(transport_module.TestyError, match="invalid list"):
            client.paginate("/api/v2/items", page=1, page_size=10, operation="probe")


def test_same_field_steps_compares_by_id_not_position():
    """Шаги с одинаковыми id сравниваются независимо от порядка (restore-сценарий)"""

    service = service_module.TestyService
    selected = [
        {"id": 2, "name": "step two", "scenario": "do two", "expected": "two done", "sort_order": 2},
        {"id": 1, "name": "step one", "scenario": "do one", "expected": "one done", "sort_order": 1},
    ]
    after = [
        {"id": 1, "name": "step one", "scenario": "do one", "expected": "one done", "sort_order": 1},
        {"id": 2, "name": "step two", "scenario": "do two", "expected": "two done", "sort_order": 2},
    ]
    assert service._same_field("steps", selected, after) is True
    assert service._same_field("steps", selected, [*after]) is True
    changed = [dict(step) for step in after]
    changed[0]["name"] = "renamed"
    assert service._same_field("steps", selected, changed) is False
    extra = [*after, {"id": 3, "name": "third", "scenario": "", "expected": "", "sort_order": 3}]
    assert service._same_field("steps", selected, extra) is False
    missing = after[:1]
    assert service._same_field("steps", selected, missing) is False
    no_ids = [{"name": "a", "scenario": "s", "expected": "e"}, {"name": "b", "scenario": "s", "expected": "e"}]
    assert service._same_field("steps", no_ids, list(reversed(no_ids))) is False


def test_result_update_preserves_explicit_none_steps_results():
    class ResultClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, **_kwargs):
            self.calls.append((method, path, json, operation))
            if method == "GET":
                return {"id": 9, "version": 3, "steps_results": [{"id": 41, "step": 1, "status": 1}]}
            return {"id": 9}

    client = ResultClient()
    service = service_module.TestyService(client)

    service.result_update(9, {"steps_results": None}, expected_version=3)

    assert client.calls[1][2] == {"steps_results": None}


def test_case_copy_verifies_destination_suite_and_uniqueness():
    class CopyClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self, copied):
            self.copied = copied

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_copy":
                return self.copied
            return {"id": 1, "name": "copied", "suite": {"id": 7}}

        def close(self):
            pass

    service = service_module.TestyService(CopyClient([{"id": 101}, {"id": 102}]))
    ok = service.case_copy([5, 6], dst_suite_id=7)
    assert ok["verification_status"] == "verified"

    service = service_module.TestyService(CopyClient([{"id": 101}, {"id": 102}]))
    wrong = service.case_copy([5, 6], dst_suite_id=8)
    assert wrong["verification_status"] == "mismatch"

    service = service_module.TestyService(CopyClient([{"id": 101}, {"id": 101}]))
    with pytest.raises(service_module.TestyError, match="invalid copy"):
        service.case_copy([5, 6])

    service = service_module.TestyService(CopyClient([{"id": 5}]))
    with pytest.raises(service_module.TestyError, match="invalid copy"):
        service.case_copy([5])


def test_plan_copy_verifies_destination_parent_and_uniqueness():
    class PlanCopyClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self, copied):
            self.copied = copied

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "plan_copy":
                return self.copied
            return {"id": 1, "name": "copied", "parent": {"id": 4}}

        def close(self):
            pass

    service = service_module.TestyService(PlanCopyClient([{"id": 201}]))
    ok = service.plan_copy([3], dst_plan_id=4)
    assert ok["verification_status"] == "verified"

    service = service_module.TestyService(PlanCopyClient([{"id": 201}]))
    wrong = service.plan_copy([3], dst_plan_id=9)
    assert wrong["verification_status"] == "mismatch"

    service = service_module.TestyService(PlanCopyClient([{"id": 3}]))
    with pytest.raises(service_module.TestyError, match="invalid plan copy"):
        service.plan_copy([3])


def test_tool_catalog_has_no_raw_request_and_has_safety_annotations():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    by_name = {tool.name: tool for tool in tools}
    assert "testy_raw_request" not in by_name
    assert by_name["testy_case_get"].annotations.read_only_hint is True
    assert by_name["testy_automation_coverage"].annotations.read_only_hint is True
    assert by_name["testy_config"].annotations.read_only_hint is True
    assert by_name["testy_config"].input_schema["additionalProperties"] is False
    assert by_name["testy_plan_cases_replace"].annotations.destructive_hint is True
    assert by_name["testy_plan_delete"].annotations.destructive_hint is True
    assert by_name["testy_case_delete"].annotations.destructive_hint is True
    assert by_name["testy_case_get"].input_schema["additionalProperties"] is False
    assert by_name["testy_automation_coverage"].input_schema["required"] == ["functional_coverage"]
    assert by_name["testy_plan_cases_add"].input_schema["required"] == [
        "plan_id",
        "case_ids",
        "expected_case_ids",
        "confirmation",
    ]


def test_public_client_admin(tmp_path):
    with McpClient(env={"TESTY_ACCOUNTS_FILE": str(tmp_path / "accounts.json"), "TESTY_MCP_ACCESS": "read"}) as client:
        assert "testy_admin" in client.capabilities()["active_tools"]
        data = client.admin()
        assert data["status"] == "admin_url" and data["expires_in"] is None
        with requests.Session() as browser:
            page = browser.get(data["browser_url"], timeout=3)
            assert page.url.endswith("/admin") and "Стенды" in page.text
            assert client.admin()["browser_url"] != data["browser_url"]
            assert browser.get(page.url, timeout=3).status_code == 403


def test_admin_dispatch(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TESTY_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))
    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    try:
        result = invoke(server_module.build_server(lambda: service, access="read"), "testy_admin", {})
        link = result.structured_content["data"]["browser_url"]
        assert link.startswith("http://127.0.0.1:") and "/admin/" in link
        assert link not in capsys.readouterr().err and link not in str(result.structured_content["meta"])
        assert service.capabilities()["admin"] == ["open"]
    finally:
        service.close()


def test_account_add_has_no_debug_pin():
    tool = next(t for t in server_module.tool_definitions() if t.name == 'testy_account_add')
    assert 'dev_url' not in str(tool.input_schema)
    assert 'DEV URL' not in tool.description and 'dev_url' not in tool.description


def test_public_client_account_add(monkeypatch):
    calls = []
    monkeypatch.setattr(McpClient, "call_tool", lambda _, name, args: calls.append((name, args)))
    client = object.__new__(McpClient)
    client.account_add("qa", auth="token", project_id="7", make_active=True)
    assert calls == [("testy_account_add", {"alias": "qa", "auth": "token", "project_id": "7", "make_active": True})]


@pytest.mark.parametrize("bad", [{"alias": "../bad"}, {"url": "file:///tmp"}, {"project_id": "0"},
                                 {"dev_url": "https://dev.example"},
                                 {"password": "private-value"}, {"token": "private-value"}, {"auth": "private-value"}])
def test_account_add_rejects_invalid_arguments(bad):
    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    try:
        result = invoke(server_module.build_server(lambda: service), "testy_account_add", bad)
        assert result.structured_content["code"] == "validation_error"
        assert "private-value" not in str(result)
    finally:
        service.close()


def test_account_add_handler(tmp_path, monkeypatch, caplog):
    path = tmp_path / "accounts.json"
    monkeypatch.setenv("TESTY_ACCOUNTS_FILE", str(path))
    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    assert "add" in service.capabilities()["accounts"]
    server = server_module.build_server(lambda: service, access="read")
    try:
        fields = {"alias": "qa", "username": "alice'; echo unsafe", "project_id": "17"}
        data = invoke(server, "testy_account_add", fields).structured_content["data"]
        page = requests.get(data["browser_url"], timeout=3).text
        assert 'value="qa" readonly' in page and 'value="17"' in page and 'alice&#x27;; echo unsafe' in page
        assert not path.exists()
        calls = []
        monkeypatch.setattr(server_module.configure, "live_check", lambda config: calls.append(config.account) or {"ok": False})
        post = {**fields, "url": "https://testy.example", "auth": "token", "token": "private-value"}
        done = requests.post(data["browser_url"], data=post, timeout=3)
        assert done.status_code == 200 and calls == ["qa"]
        assert json.loads(path.read_text())["active"] == "qa"
        for tool in ("testy_config", "testy_account_list"):
            assert "private-value" not in str(invoke(server, tool, {}))
        assert "private-value" not in done.text + str(data) + caplog.text
    finally:
        service.close()


def test_account_add_fallback_on_bind_error(monkeypatch):
    from testy_mcp import _account_page

    def unavailable():
        raise OSError

    monkeypatch.setattr(_account_page, "AccountPages", unavailable)
    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    try:
        data = invoke(server_module.build_server(lambda: service), "testy_account_add", {}).structured_content["data"]
        assert data["status"] == "needs_terminal_secret" and "browser_url" not in data
        assert "alias" in data["fields_needed_in_chat"]
        assert data["terminal_command"] == transport_module.launcher_command() + " account add"
    finally:
        service.close()


def test_account_add_stdio(tmp_path):
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Stand(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"username":"alice"}')

    path = tmp_path / "accounts.json"
    env = profile_env(TESTY_ACCOUNTS_FILE=str(path), TESTY_MCP_ACCESS="read", TESTY_PROJECT_ID="7")

    async def run(url):
        params = StdioServerParameters(command=sys.executable, args=["-m", "testy_mcp.server"], env=env)
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            tool = next(t for t in tools.tools if t.name == "testy_account_add")
            assert tool.annotations.read_only_hint and not {"token", "password"}.intersection(tool.input_schema["properties"])
            result = await session.call_tool("testy_account_add", {})
            data = result.structured_content["data"]
            assert data["status"] == "needs_secret" and data["expires_in"] == 600 and data["alias"] is None
            assert data["browser_url"].startswith("http://127.0.0.1:")
            page = requests.get(data["browser_url"], timeout=3)
            assert 'value="7"' in page.text and not path.exists()
            fields = {"alias": "qa", "url": url, "project_id": "7", "auth": "token", "token": "private-value"}
            saved = requests.post(data["browser_url"], data=fields, timeout=5)
            assert "вход выполнен как alice" in saved.text
            listed = await session.call_tool("testy_account_list", {})
            assert listed.structured_content["data"]["accounts"][0]["alias"] == "qa"
            assert "private-value" not in str(listed) + saved.text

    with HTTPServer(("127.0.0.1", 0), Stand) as stand:
        thread = threading.Thread(target=stand.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(run(f"http://127.0.0.1:{stand.server_port}"))
        finally:
            stand.shutdown()
            thread.join()


def test_public_client_maps_case_delete_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.case_delete(5050, expected_version=3, confirmation="5050") == {"verification_status": "verified"}
    assert captured == {
        "name": "testy_case_delete",
        "arguments": {"case_id": 5050, "expected_version": 3, "confirmation": "5050"},
    }


def test_public_client_maps_plan_delete_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.plan_delete(411, expected_case_ids=[], confirmation="411") == {"verification_status": "verified"}
    assert captured == {
        "name": "testy_plan_delete",
        "arguments": {"plan_id": 411, "expected_case_ids": [], "confirmation": "411"},
    }


def test_public_client_maps_plan_cases_add_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.plan_cases_add(411, [7], expected_case_ids=[5], confirmation="411") == {
        "verification_status": "verified"
    }
    assert captured == {
        "name": "testy_plan_cases_add",
        "arguments": {"plan_id": 411, "case_ids": [7], "expected_case_ids": [5], "confirmation": "411"},
    }


def test_public_client_plan_case_ids_uses_direct_pages(monkeypatch):
    calls = []

    def fake_call_tool(_self, name, arguments):
        calls.append((name, arguments))
        if name == "testy_plan_get":
            return {"project": 13}
        if arguments["page"] == 1:
            return {"results": [{"case": 7}, {"case": 9}, {"case": 7}], "next_page": "2"}
        return {"results": [{"case": 11}], "next_page": None}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.plan_case_ids(5) == [7, 9, 11]
    assert calls[1] == (
        "testy_plan_tests_list",
        {"plan_id": 5, "page": 1, "page_size": 200, "project_id": 13, "direct": True},
    )


def test_public_client_maps_comment_operations(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 7, "verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.comment_create("testcase", 42, "текст")
    client.comment_update(7, "новый текст")
    client.comment_delete(7, confirmation="7")
    assert captured == [
        ("testy_comment_create", {"model": "testcase", "object_id": 42, "content": "текст"}),
        ("testy_comment_update", {"comment_id": 7, "content": "новый текст"}),
        ("testy_comment_delete", {"comment_id": 7, "confirmation": "7"}),
    ]


def test_comment_list_marks_soft_deleted_comments_without_dropping_them():
    class CommentClient:
        config = type("Config", (), {"project_id": 13})()

        def paginate(self, _path, *, params, page, page_size, operation, include_total=False):
            assert operation == "comment_list"
            assert params == {"model": "test", "object_id": 42}
            return {
                "results": [
                    {"id": 1, "content": "живой", "deleted_at": None},
                    {"id": 2, "content": "Comment was deleted", "deleted_at": "2026-01-01T00:00:00Z"},
                ],
                "next_page": None,
                "total": 2,
            }

        def close(self):
            pass

    result = service_module.TestyService(CommentClient()).comment_list(42)

    assert [item["id"] for item in result["results"]] == [1, 2]
    assert result["total"] == 2
    assert "deleted" not in result["results"][0]
    assert result["results"][1]["deleted"] is True
    assert result["results"][1]["content"] == "Comment was deleted"


def test_public_client_maps_result_and_test_operations(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.result_create(9, "failed", comment="c", steps_results=[{"step": 1, "status": 2}])
    client.result_update(9, {"comment": "x"}, expected_version=3)
    client.result_delete(9, expected_version=3, confirmation="9")
    client.test_update(9, 5)
    client.test_update(9, None)
    assert captured == [
        (
            "testy_result_create",
            {
                "plan_test_id": 9,
                "status": "failed",
                "comment": "c",
                "steps_results": [{"step": 1, "status": 2}],
            },
        ),
        ("testy_result_update", {"result_id": 9, "patch": {"comment": "x"}, "expected_version": 3}),
        ("testy_result_delete", {"result_id": 9, "expected_version": 3, "confirmation": "9"}),
        ("testy_test_update", {"test_id": 9, "assignee": 5}),
        ("testy_test_update", {"test_id": 9, "assignee": None}),
    ]


def test_public_client_maps_status_suite_label_and_parameter_operations(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1, "verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.plan_get(3)
    client.status_create("QA_NEW", "#112233", project_id=13)
    client.status_delete(1, confirmation="1")
    client.suite_create({"name": "S"})
    client.suite_delete(1, confirmation="1")
    client.label_create("L", "#ff0000", project_id=13)
    client.label_delete(1, confirmation="1")
    client.parameter_create({"data": '{"a":1}', "group_name": "g"})
    client.parameter_delete(1, confirmation="1")
    assert captured == [
        ("testy_plan_get", {"plan_id": 3}),
        ("testy_status_create", {"name": "QA_NEW", "color": "#112233", "project_id": 13}),
        ("testy_status_delete", {"status_id": 1, "confirmation": "1"}),
        ("testy_suite_create", {"payload": {"name": "S"}}),
        ("testy_suite_delete", {"suite_id": 1, "confirmation": "1"}),
        ("testy_label_create", {"name": "L", "color": "#ff0000", "project_id": 13}),
        ("testy_label_delete", {"label_id": 1, "confirmation": "1"}),
        ("testy_parameter_create", {"payload": {"data": '{"a":1}', "group_name": "g"}}),
        ("testy_parameter_delete", {"parameter_id": 1, "confirmation": "1"}),
    ]
def test_public_client_maps_parameter_and_user_lists(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"results": [], "next_page": None}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.parameter_list(project_id=13, page=2, page_size=5)
    client.user_list(page=3, page_size=7)

    assert captured == [
        ("testy_parameter_list", {"project_id": 13, "page": 2, "page_size": 5}),
        ("testy_user_list", {"page": 3, "page_size": 7}),
    ]


def test_client_wrappers_cover_the_exposed_tool_catalog():
    """Каждый объявленный инструмент имеет типизированную обёртку в публичном клиенте"""

    tree = ast.parse(Path(client_module.__file__).read_text(encoding="utf-8"))
    client_class = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TestyMcpClient"
    )
    wrapped: set[str] = set()
    for member in client_class.body:
        if (
            not isinstance(member, ast.FunctionDef)
            or member.name == "call_tool"
            or member.name.startswith("_")
        ):
            continue
        for node in ast.walk(member):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "call_tool"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                wrapped.add(node.args[0].value)

    exposed = {tool.name for tool in server_module.tool_definitions()}

    assert sorted(exposed - wrapped) == []
    assert sorted(wrapped - exposed) == []


def test_public_client_maps_the_remaining_catalog_operations(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1, "verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.capabilities() == {"id": 1, "verification_status": "verified"}
    client.config()
    client.case_history(5189)
    client.case_history(5189, page=2, page_size=5)
    client.plan_list()
    client.plan_list(project_id=13, page=2, page_size=5)
    client.plan_tree(7)
    client.plan_test_get(41)
    client.label_list()
    client.label_list(project_id=13, page=2, page_size=5)
    client.case_create({"name": "new"})
    client.case_archive(5050, expected_version=2, confirmation="5050")
    client.case_restore(5050, expected_version=3, confirmation="5050")
    client.plan_cases_remove(3, [7], expected_case_ids=[7], confirmation="3")
    client.plan_cases_replace(3, [7], expected_case_ids=[7], confirmation="3")
    client.case_labels_remove(5, ["status:new"], expected_version=3, confirmation="5")

    assert captured == [
        ("testy_capabilities", {}),
        ("testy_config", {}),
        ("testy_case_history", {"case_id": 5189, "page": 1, "page_size": 100}),
        ("testy_case_history", {"case_id": 5189, "page": 2, "page_size": 5}),
        ("testy_plan_list", {"page": 1, "page_size": 100}),
        ("testy_plan_list", {"page": 2, "page_size": 5, "project_id": 13}),
        ("testy_plan_tree", {"plan_id": 7}),
        ("testy_plan_test_get", {"plan_test_id": 41}),
        ("testy_label_list", {"page": 1, "page_size": 100}),
        ("testy_label_list", {"page": 2, "page_size": 5, "project_id": 13}),
        ("testy_case_create", {"payload": {"name": "new"}}),
        ("testy_case_archive", {"case_id": 5050, "expected_version": 2, "confirmation": "5050"}),
        ("testy_case_restore", {"case_id": 5050, "expected_version": 3, "confirmation": "5050"}),
        (
            "testy_plan_cases_remove",
            {"plan_id": 3, "case_ids": [7], "expected_case_ids": [7], "confirmation": "3"},
        ),
        (
            "testy_plan_cases_replace",
            {"plan_id": 3, "case_ids": [7], "expected_case_ids": [7], "confirmation": "3"},
        ),
        (
            "testy_case_labels_remove",
            {"case_id": 5, "labels": ["status:new"], "expected_version": 3, "confirmation": "5"},
        ),
    ]



def test_public_client_maps_tester_flow_operations(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1, "verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.attachment_upload(13, "shot.png", "YmluYXJ5", "image/png")
    client.attachment_delete(1, confirmation="1")
    client.case_copy([5, 6])
    client.case_copy([5], dst_suite_id=7)
    client.case_restore_version(5, 2, expected_version=3, confirmation="5")
    client.result_list(9)
    client.test_results_union(9)
    client.plan_progress(3)
    client.plan_statistics(3)
    client.plan_copy([3])
    client.plan_copy([3], dst_plan_id=4, keep_assignee=True)
    client.project_list()
    assert captured == [
        (
            "testy_attachment_upload",
            {"project_id": 13, "filename": "shot.png", "content": "YmluYXJ5", "content_type": "image/png"},
        ),
        ("testy_attachment_delete", {"attachment_id": 1, "confirmation": "1"}),
        ("testy_case_copy", {"case_ids": [5, 6]}),
        ("testy_case_copy", {"case_ids": [5], "dst_suite_id": 7}),
        (
            "testy_case_version_restore",
            {"case_id": 5, "version": 2, "expected_version": 3, "confirmation": "5"},
        ),
        ("testy_result_list", {"test_id": 9, "page": 1, "page_size": 100}),
        ("testy_test_results_union", {"test_id": 9}),
        ("testy_plan_progress", {"plan_id": 3}),
        ("testy_plan_statistics", {"plan_id": 3}),
        ("testy_plan_copy", {"plan_ids": [3], "keep_assignee": False}),
        ("testy_plan_copy", {"plan_ids": [3], "dst_plan_id": 4, "keep_assignee": True}),
        ("testy_project_list", {"page": 1, "page_size": 100}),
    ]


def test_writes_and_reads_return_structured_data():
    server = server_module.build_server(FakeService)
    preview = invoke(
        server,
        "testy_case_update",
        {"case_id": 7, "patch": {}, "expected_version": 3, "dry_run": True},
    )
    assert preview.is_error is False
    assert preview.structured_content["data"]["verification_status"] == "dry_run"
    batch_preview = invoke(
        server,
        "testy_case_update_batch",
        {"updates": [{"case_id": 7, "patch": {}, "expected_version": 3}], "dry_run": True},
    )
    assert batch_preview.is_error is False
    assert batch_preview.structured_content["data"]["verification_status"] == "dry_run"

    write = invoke(server, "testy_case_create", {"payload": {"name": "new", "suite": 1}})
    assert write.is_error is False
    assert write.structured_content["data"]["id"] == 1

    restore = invoke(
        server,
        "testy_case_version_restore",
        {"case_id": 7, "version": 2, "expected_version": 3, "confirmation": "7"},
    )
    assert restore.is_error is False

    read = invoke(server, "testy_case_get", {"case_id": 7})
    assert read.is_error is False
    assert read.structured_content["ok"] is True
    assert read.structured_content["data"]["id"] == 7

def test_parameter_and_user_list_tools_return_page_data():
    server = server_module.build_server(FakeService, profile="full")

    parameters = invoke(server, "testy_parameter_list", {"project_id": 13, "page": 2, "page_size": 10})
    users = invoke(server, "testy_user_list", {"page": 2, "page_size": 10})

    assert parameters.is_error is False
    assert parameters.structured_content["data"] == {
        "results": [{"id": 21, "group_name": "g"}],
        "next_page": 3,
        "total": 1,
        "project_id": 13,
    }
    assert users.is_error is False
    assert users.structured_content["data"] == {
        "results": [{"id": 31, "username": "user"}],
        "next_page": 3,
        "total": 1,
    }


def test_unknown_arguments_return_validation_error():
    server = server_module.build_server(FakeService)
    result = invoke(server, "testy_case_get", {"case_id": 7, "unexpected": True})
    assert result.is_error is True
    assert result.structured_content["code"] == "validation_error"


def test_automation_coverage_is_read_only_and_validated():
    server = server_module.build_server(FakeService)
    result = invoke(server, "testy_automation_coverage", {"functional_coverage": 60})
    zero = invoke(server, "testy_automation_coverage", {"functional_coverage": 0})
    invalid = invoke(server, "testy_automation_coverage", {"functional_coverage": -1})

    assert result.is_error is False
    assert result.structured_content["data"]["functional_automation_pct"] == 45.0
    assert zero.is_error is False
    assert zero.structured_content["data"]["functional_automation_pct"] == 0.0
    assert invalid.is_error is True
    assert invalid.structured_content["code"] == "validation_error"


def test_automation_coverage_uses_every_page_and_rejects_empty_project():
    service = service_module.TestyService(
        PagedClient(
            [
                {"results": [{"auto_name": "first"}, {"attributes": {"auto_name": "second"}}], "next_page": "2"},
                {"results": [{"name": "manual"}], "next_page": None},
            ]
        )
    )
    empty_service = service_module.TestyService(PagedClient([{"results": [], "next_page": None}]))

    coverage = service.automation_coverage(60)

    assert coverage == {
        "total_cases": 3,
        "automated_cases": 2,
        "automation_pct": 66.7,
        "functional_automation_pct": 40.0,
    }
    with pytest.raises(RuntimeError, match="No test cases found"):
        empty_service.automation_coverage(60)


def test_public_client_maps_automation_coverage_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"total_cases": 4}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.automation_coverage(60, project_id=13) == {"total_cases": 4}
    assert captured == {
        "name": "testy_automation_coverage",
        "arguments": {"functional_coverage": 60, "project_id": 13},
    }


def test_public_client_returns_the_runnable_setup_command(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"configured": False, "missing": ["TESTY_URL"]}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.config() == {"configured": False, "missing": ["TESTY_URL"]}
    assert captured == {"name": "testy_config", "arguments": {}}


def test_official_in_memory_client_initializes_and_lists_tools():
    async def run_check():
        async with Client(server_module.build_server(FakeService)) as client:
            tools = await client.list_tools()
            result = await client.call_tool("testy_case_get", {"case_id": 7})
            return tools, result

    tools, result = asyncio.run(run_check())
    assert any(tool.name == "testy_case_get" for tool in tools.tools)
    assert result.structured_content["data"]["id"] == 7


def test_public_client_uses_stdio_mcp_process():
    with McpClient() as client:
        capabilities = client.call_tool("testy_capabilities")

    assert "case" in capabilities


def test_public_client_honors_the_settings_file_named_by_the_environment(tmp_path, monkeypatch):
    for name in (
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
    ):
        monkeypatch.delenv(name, raising=False)
    settings = tmp_path / "plugin.env"
    settings.write_text(
        "TESTY_URL=https://testy.example\nTESTY_PROJECT_ID=13\nTESTY_API_TOKEN=test-token\n", encoding="utf-8"
    )
    monkeypatch.setenv("TESTY_ENV_FILE", str(settings))

    with McpClient() as client:
        config = client.call_tool("testy_config")

    assert config["settings_file"] == str(settings)
    assert config["base_url"] == "https://testy.example"
    assert config["project_id"] == 13
    assert config["auth"] == "token"
    assert config["configured"] is True


def test_label_removal_maps_public_labels_argument_to_service_names():
    service = FakeService()
    server = server_module.build_server(lambda: service)
    result = invoke(
        server,
        "testy_case_labels_remove",
        {"case_id": 7, "labels": ["status:new"], "expected_version": 2, "confirmation": "7"},
    )
    assert result.is_error is False
    assert service.removed_labels == (7, ["status:new"], 2, "7")


def test_stdio_process_handshake_lists_tools():
    async def run_check():
        env = os.environ.copy()
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "testy_mcp.server"],
            env=env,
        )
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            return tools

    tools = asyncio.run(run_check())
    assert any(tool.name == "testy_case_get" for tool in tools.tools)
    assert any(tool.name == "testy_case_create" for tool in tools.tools)


def test_transport_error_422_carries_status_and_redacted_detail():
    class Response:
        ok = False
        status_code = 422

        def json(self):
            return {
                "password": "hunter2",
                "api_token": "sekrit",
                "detail": {"field_errors": {"name": ["required"]}},
            }

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, *args, **kwargs):
            return Response()

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "token", "Bearer", None, None, True, 1, 100)
    client = transport_module.TestyClient(config, Session())

    with pytest.raises(transport_module.TestyError) as exc_info:
        client.request("GET", "/api/v2/cases/", operation="case_list")
    error = exc_info.value
    assert error.code == "validation_error"
    assert error.status_code == 422
    assert error.retryable is False
    assert error.data["upstream_detail_truncated"] is False
    assert "field_errors" in error.data["upstream_detail"]
    assert "required" in error.data["upstream_detail"]
    assert "[redacted]" in error.data["upstream_detail"]
    assert "hunter2" not in error.data["upstream_detail"]
    assert "sekrit" not in error.data["upstream_detail"]


def test_transport_error_detail_is_bounded():
    class Response:
        ok = False
        status_code = 500

        def json(self):
            return {"detail": "x" * 5000}

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, *args, **kwargs):
            return Response()

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "token", "Bearer", None, None, True, 1, 100)
    client = transport_module.TestyClient(config, Session())

    with pytest.raises(transport_module.TestyError) as exc_info:
        client.request("GET", "/api/v2/cases/", operation="case_list")
    error = exc_info.value
    assert error.code == "upstream_error"
    assert error.status_code == 500
    assert error.retryable is True
    assert error.data["upstream_detail_truncated"] is True
    assert len(error.data["upstream_detail"]) <= 2000


def test_session_auth_retries_once_after_stale_401():
    calls = []

    class Response:
        def __init__(self, ok, status_code, payload):
            self.ok = ok
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class Session:
        cookies: ClassVar[dict] = {}

        def __init__(self):
            self.gets = 0

        def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs.get("json")))
            if method == "POST" and url.endswith("/auth/login/"):
                return Response(True, 200, {"ok": True})
            self.gets += 1
            if self.gets == 1:
                return Response(False, 401, {"detail": "expired session"})
            return Response(True, 200, {"results": [], "next_page": None})

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, None, "Bearer", "user", "pass", True, 1, 100)
    client = transport_module.TestyClient(config, Session())

    page = client.request("GET", "/api/v2/cases/", operation="case_list")

    assert page == {"results": [], "next_page": None}
    assert [call[0] for call in calls] == ["POST", "GET", "POST", "GET"]
    assert calls[0][1].endswith("/auth/login/")
    assert calls[2][1].endswith("/auth/login/")
    assert calls[1][1].endswith("/api/v2/cases/")
    assert calls[3][1].endswith("/api/v2/cases/")


def test_token_auth_does_not_retry_after_401():
    calls = []

    class Response:
        ok = False
        status_code = 401

        def json(self):
            return {"detail": "invalid token"}

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, method, url, **kwargs):
            calls.append((method, url))
            return Response()

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "tok", "Bearer", None, None, True, 1, 100)
    client = transport_module.TestyClient(config, Session())

    with pytest.raises(transport_module.TestyError) as exc_info:
        client.request("GET", "/api/v2/cases/", operation="case_list")
    error = exc_info.value
    assert error.code == "authentication_error"
    assert error.status_code == 401
    assert error.retryable is False
    assert len(calls) == 1


def test_empty_token_still_retries_session_auth_after_401():
    calls = []

    class Response:
        def __init__(self, ok, status_code, payload):
            self.ok = ok
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class Session:
        cookies: ClassVar[dict] = {}

        def __init__(self):
            self.gets = 0

        def request(self, method, url, **kwargs):
            calls.append((method, url))
            if method == "POST" and url.endswith("/auth/login/"):
                return Response(True, 200, {"ok": True})
            self.gets += 1
            if self.gets == 1:
                return Response(False, 401, {"detail": "expired session"})
            return Response(True, 200, {"results": [], "next_page": None})

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "", "Bearer", "user", "pass", True, 1, 100)
    client = transport_module.TestyClient(config, Session())

    page = client.request("GET", "/api/v2/cases/", operation="case_list")

    assert page == {"results": [], "next_page": None}
    assert [call[0] for call in calls] == ["POST", "GET", "POST", "GET"]


def test_session_auth_stops_after_second_401():
    calls = []

    class Response:
        def __init__(self, ok, status_code, payload):
            self.ok = ok
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, method, url, **kwargs):
            calls.append((method, url))
            if method == "POST" and url.endswith("/auth/login/"):
                return Response(True, 200, {"ok": True})
            return Response(False, 401, {"detail": "still expired"})

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, None, "Bearer", "user", "pass", True, 1, 100)
    client = transport_module.TestyClient(config, Session())

    with pytest.raises(transport_module.TestyError) as exc_info:
        client.request("GET", "/api/v2/cases/", operation="case_list")
    error = exc_info.value
    assert error.code == "authentication_error"
    assert error.status_code == 401
    assert error.retryable is False
    assert len(calls) == 4


def test_public_client_error_from_body_preserves_status_and_data():
    error = testy_mcp.TestyMcpError.from_body(
        {
            "code": "validation_error",
            "message": "rejected",
            "status_code": 422,
            "retryable": False,
            "data": {"upstream_detail": "field error", "upstream_detail_truncated": False},
        }
    )

    assert error.code == "validation_error"
    assert error.status_code == 422
    assert error.retryable is False
    assert error.data == {"upstream_detail": "field error", "upstream_detail_truncated": False}


def test_public_client_maps_case_list_filters(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"results": [], "next_page": None}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.case_list(
        project_id=13,
        suite_id=515,
        search="geo",
        search_case_insensitive=True,
        labels="status:new",
        is_archive=True,
        archived_only=True,
        fields=["id", "name"],
        page=2,
        page_size=50,
    )
    assert captured == {
        "name": "testy_case_list",
        "arguments": {
            "project_id": 13,
            "suite_id": 515,
            "search": "geo",
            "search_case_insensitive": True,
            "labels": "status:new",
            "is_archive": True,
            "archived_only": True,
            "fields": ["id", "name"],
            "page": 2,
            "page_size": 50,
        },
    }


def test_case_list_schema_accepts_suite_id_and_rejects_legacy_suite():
    class ListService:
        client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()

        def __init__(self):
            self.arguments = None

        def case_list(self, **arguments):
            self.arguments = arguments
            return {"results": [], "next_page": None}

        def close(self):
            pass

    service = ListService()
    server = server_module.build_server(lambda: service)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    case_list = next(tool for tool in tools if tool.name == "testy_case_list")
    properties = case_list.input_schema["properties"]
    assert "suite_id" in properties
    assert "suite" not in properties
    assert properties["fields"]["items"]["enum"] == ["id", "name", "suite", "labels", "is_archive"]
    assert properties["is_archive"]["type"] == "boolean"
    assert properties["search_case_insensitive"]["type"] == "boolean"
    assert properties["archived_only"]["type"] == "boolean"
    assert case_list.input_schema["additionalProperties"] is False
    assert case_list.annotations.read_only_hint is True
    assert case_list.annotations.open_world_hint is False

    accepted = invoke(server, "testy_case_list", {"suite_id": 515, "search": "geo", "labels": "status:new"})
    assert accepted.is_error is False
    assert service.arguments == {"suite_id": 515, "search": "geo", "labels": "status:new"}

    projected = invoke(server, "testy_case_list", {"fields": ["id", "name"], "is_archive": True})
    assert projected.is_error is False
    assert service.arguments == {"fields": ["id", "name"], "is_archive": True}

    insensitive = invoke(
        server,
        "testy_case_list",
        {"search": "geo", "search_case_insensitive": True, "archived_only": True},
    )
    assert insensitive.is_error is False
    assert service.arguments == {
        "search": "geo",
        "search_case_insensitive": True,
        "archived_only": True,
    }

    legacy = invoke(server, "testy_case_list", {"suite": 515})
    assert legacy.is_error is True
    assert legacy.structured_content["code"] == "validation_error"

    unknown_field = invoke(server, "testy_case_list", {"fields": ["scenario"]})
    assert unknown_field.is_error is True
    assert unknown_field.structured_content["code"] == "validation_error"


def test_case_list_meta_carries_total_and_resolved_labels():
    class MetaService:
        client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()

        def case_list(self, **_arguments):
            return {
                "results": [],
                "next_page": None,
                "total": 0,
                "labels_resolved": [{"id": 2, "name": "smoke"}],
                "filters": {"search": "geo", "search_case_insensitive": True},
            }

        def close(self):
            pass

    server = server_module.build_server(MetaService)
    result = invoke(server, "testy_case_list", {"labels": "smoke"})

    assert result.is_error is False
    assert result.structured_content["meta"]["total"] == 0
    assert result.structured_content["meta"]["labels_resolved"] == [{"id": 2, "name": "smoke"}]
    assert result.structured_content["meta"]["filters"] == {"search": "geo", "search_case_insensitive": True}


def test_case_stats_meta_carries_the_scanned_total():
    class StatsService:
        client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()

        def case_stats(self, **_arguments):
            return {"group_by": "label", "results": [{"key": 2, "name": "smoke", "cases_count": 0}], "total": 621}

        def close(self):
            pass

    server = server_module.build_server(StatsService)
    result = invoke(server, "testy_case_stats", {"group_by": "label"})

    assert result.is_error is False
    assert result.structured_content["meta"]["total"] == 621
    assert result.structured_content["data"]["results"] == [{"key": 2, "name": "smoke", "cases_count": 0}]


def test_case_stats_schema_annotations_and_dispatch():
    class StatsService:
        client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()

        def __init__(self):
            self.arguments = None

        def case_stats(self, **arguments):
            self.arguments = arguments
            return {"group_by": "label", "results": [], "total": 0}

        def close(self):
            pass

    service = StatsService()
    server = server_module.build_server(lambda: service)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    stats = next(tool for tool in tools if tool.name == "testy_case_stats")
    properties = stats.input_schema["properties"]

    assert properties["group_by"]["enum"] == ["label", "suite", "is_archive"]
    assert stats.input_schema["additionalProperties"] is False
    assert stats.annotations.read_only_hint is True
    assert stats.annotations.open_world_hint is False

    accepted = invoke(server, "testy_case_stats", {"group_by": "suite", "suite_id": 487})
    assert accepted.is_error is False
    assert service.arguments == {"group_by": "suite", "suite_id": 487}

    unknown = invoke(server, "testy_case_stats", {"group_by": "author"})
    assert unknown.is_error is True
    assert unknown.structured_content["code"] == "validation_error"


def test_case_stats_surface_carries_no_upstream_secret_detail():
    class Response:
        ok = False
        status_code = 500

        def json(self):
            return {"password": "hunter2", "api_token": "sekrit", "detail": "boom"}

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, *args, **kwargs):
            return Response()

        def close(self):
            pass

    config = transport_module.TestyConfig("https://testy", 13, "token", "Bearer", None, None, True, 1, 100)
    server = server_module.build_server(
        lambda: service_module.TestyService(transport_module.TestyClient(config, Session()))
    )

    result = invoke(server, "testy_case_stats", {"group_by": "label"})

    assert result.is_error is True
    body = result.structured_content
    assert body["code"] == "upstream_error"
    assert "hunter2" not in json.dumps(body, ensure_ascii=False)
    assert "sekrit" not in json.dumps(body, ensure_ascii=False)
    assert "hunter2" not in result.content[0].text


def test_public_client_maps_case_stats_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"group_by": "label", "results": [], "total": 0}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.case_stats(project_id=9, group_by="suite", suite_id=487)
    assert captured == {
        "name": "testy_case_stats",
        "arguments": {"group_by": "suite", "project_id": 9, "suite_id": 487},
    }

    captured.clear()
    client.case_stats()
    assert captured == {"name": "testy_case_stats", "arguments": {"group_by": "label"}}


def test_case_list_service_maps_suite_id_to_upstream_suite_query():
    class ListClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.params = None

        def paginate(self, _path, *, params, page, page_size, operation, include_total=False):
            del page, page_size, include_total
            if operation == "label_list":
                return {"results": [{"id": 83, "name": "smoke"}], "next_page": None}
            self.params = params
            return {"results": [], "next_page": None}

        def close(self):
            pass

    client = ListClient()
    service = service_module.TestyService(client)

    service.case_list(suite_id=515, search="geo", labels="83")
    assert client.params == {"project": 13, "ordering": "id", "suite": 515, "search": "geo", "labels": "83"}

    service.case_list()
    assert client.params == {"project": 13, "ordering": "id"}


def test_case_update_steps_array_requires_complete_id_set_and_rejects_duplicates():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, operation))
            if operation == "case_get":
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "steps": [
                        {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2},
                    ],
                }
            return {"id": 5}

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="unknown ids: 3"):
        service.case_update(5, {"steps": [{"id": 3, "name": "new"}]}, expected_version=3)
    with pytest.raises(service_module.TestyError, match="preserve every existing step id"):
        service.case_update(5, {"steps": [{"id": 1, "name": "one"}]}, expected_version=3)
    with pytest.raises(service_module.TestyError, match="Case steps must be a list"):
        service.case_update(5, {"steps": [{"id": 1}, {"id": 1}]}, expected_version=3)
    with pytest.raises(service_module.TestyError, match="Unsupported step fields"):
        service.case_update(
            5,
            {"steps": [{"id": 1}, {"id": 2}, {"id": None, "name": "n", "scenario": "s", "sort_order": 3, "bogus": 1}]},
            expected_version=3,
        )
    with pytest.raises(service_module.TestyError, match="non-empty name and scenario"):
        service.case_update(
            5,
            {"steps": [{"id": 1}, {"id": 2}, {"id": None, "name": "", "scenario": "s", "sort_order": 3}]},
            expected_version=3,
        )
    with pytest.raises(service_module.TestyError, match="integer sort_order"):
        service.case_update(
            5,
            {"steps": [{"id": 1}, {"id": 2}, {"id": None, "name": "n", "scenario": "s"}]},
            expected_version=3,
        )

    assert [call[2] for call in client.calls] == ["case_get"] * 6


def test_case_update_unknown_step_id_returns_validation_error_before_put():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append(operation)
            if operation == "case_get":
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "steps": [
                        {"id": 1, "name": "one", "scenario": "s1", "sort_order": 1},
                        {"id": 2, "name": "two", "scenario": "s2", "sort_order": 2},
                    ],
                }
            raise AssertionError("PUT must not be reached")

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)
    server = server_module.build_server(lambda: service)

    result = invoke(
        server,
        "testy_case_update",
        {
            "case_id": 5,
            "patch": {"steps": [{"id": 1}, {"id": 2}, {"id": 3}]},
            "expected_version": 3,
        },
    )

    assert result.is_error is True
    assert result.structured_content["code"] == "validation_error"
    assert "unknown ids: 3" in result.structured_content["message"]
    assert client.calls == ["case_get"]


def test_case_update_rejects_malformed_current_steps_with_upstream_error():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_get":
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "steps": [{"id": 1, "name": "one"}, "broken"],
                }
            return {"id": 5}

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="without ids"):
        service.case_update(5, {"steps": [{"id": 1, "name": "one"}]}, expected_version=3)


def test_case_update_step_partial_patch_preserves_other_fields():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.put_body = None
            self.gets = 0
            self.after = [
                {
                    "id": 1,
                    "name": "renamed one",
                    "scenario": "s1",
                    "expected": "e1",
                    "sort_order": 1,
                    "attachments": [],
                },
                {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2, "attachments": []},
            ]

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                self.put_body = json
                return {"id": 5}
            self.gets += 1
            if self.gets == 1:
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "steps": [
                        {
                            "id": 1,
                            "name": "one",
                            "scenario": "s1",
                            "expected": "e1",
                            "sort_order": 1,
                            "attachments": [],
                        },
                        {
                            "id": 2,
                            "name": "two",
                            "scenario": "s2",
                            "expected": "e2",
                            "sort_order": 2,
                            "attachments": [],
                        },
                    ],
                }
            return {"id": 5, "name": "case", "project": 13, "version": 3, "steps": self.after}

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    result = service.case_update(5, {"steps": [{"id": 1, "name": "renamed one"}, {"id": 2}]}, expected_version=3)

    assert result["verification_status"] == "verified"
    assert result["changed_fields"] == ["steps"]
    assert "response" not in result
    assert client.put_body["steps"] == [
        {"id": 1, "name": "renamed one", "scenario": "s1", "expected": "e1", "sort_order": 1, "attachments": []},
        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2, "attachments": []},
    ]


def test_case_update_steps_reorder_and_content_update_pass_put_and_verification():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.put_body = None
            self.gets = 0

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                self.put_body = json
                return {"id": 5}
            self.gets += 1
            if self.gets == 1:
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "steps": [
                        {
                            "id": 1,
                            "name": "one",
                            "scenario": "s1",
                            "expected": "e1",
                            "sort_order": 1,
                            "attachments": [],
                        },
                        {
                            "id": 2,
                            "name": "two",
                            "scenario": "s2",
                            "expected": "e2",
                            "sort_order": 2,
                            "attachments": [],
                        },
                    ],
                }
            return {
                "id": 5,
                "name": "case",
                "project": 13,
                "version": 3,
                "steps": [
                    {
                        "id": 2,
                        "name": "two renamed",
                        "scenario": "s2",
                        "expected": "e2",
                        "sort_order": 1,
                        "attachments": [],
                    },
                    {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 2, "attachments": []},
                ],
            }

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    result = service.case_update(
        5,
        {
            "steps": [
                {"id": 2, "name": "two renamed", "sort_order": 1},
                {"id": 1, "sort_order": 2},
            ]
        },
        expected_version=3,
    )

    assert result["verification_status"] == "verified"
    assert [step["id"] for step in client.put_body["steps"]] == [2, 1]
    assert client.put_body["steps"][0]["name"] == "two renamed"
    assert client.put_body["steps"][1]["name"] == "one"


def test_capabilities_declares_case_update_steps_constraint():
    client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    capabilities = service_module.TestyService(client).capabilities()

    assert capabilities["constraints"] == {
        "case_update": {
            "expected_version": "required",
            "dry_run": "read_only_preview",
            "step_patches": "addressed_existing_steps",
            "step_attachments": ["preserve", "clear", "replace"],
            "steps": "preserve_existing_id_set_allow_append_or_addressed_removal",
            "step_removal": "addressed_remove_flag_requires_confirmation",
            "batch": "sequential_no_rollback",
        }
    }


def test_case_update_single_and_batch_share_one_closed_patch_schema():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    by_name = {tool.name: tool for tool in tools}

    single_patch = by_name["testy_case_update"].input_schema["properties"]["patch"]
    batch_item = by_name["testy_case_update_batch"].input_schema["properties"]["updates"]["items"]
    batch_patch = batch_item["properties"]["patch"]

    assert single_patch["additionalProperties"] is False
    assert batch_patch["additionalProperties"] is False
    assert set(single_patch["properties"]) == set(batch_patch["properties"])
    assert service_module.CASE_MUTABLE_FIELDS <= set(single_patch["properties"])
    assert "step_patches" in single_patch["properties"]
    assert by_name["testy_case_update"].input_schema["required"] == ["case_id", "patch", "expected_version"]
    assert batch_item["required"] == ["case_id", "patch", "expected_version"]
    assert batch_item["additionalProperties"] is False

    supported = {
        "suite": 5,
        "is_steps": False,
        "is_archive": True,
        "attachments": [],
        "auto_name": "search_by_country",
    }
    accepted = invoke(
        server, "testy_case_update", {"case_id": 7, "patch": dict(supported), "expected_version": 3}
    )
    assert accepted.is_error is False

    accepted_batch = invoke(
        server,
        "testy_case_update_batch",
        {"updates": [{"case_id": 7, "patch": dict(supported), "expected_version": 3}]},
    )
    assert accepted_batch.is_error is False

    unknown = invoke(
        server, "testy_case_update", {"case_id": 7, "patch": {"mystery": 1}, "expected_version": 3}
    )
    assert unknown.is_error is True
    assert unknown.structured_content["code"] == "validation_error"

    unknown_batch = invoke(
        server,
        "testy_case_update_batch",
        {"updates": [{"case_id": 7, "patch": {"mystery": 1}, "expected_version": 3}]},
    )
    assert unknown_batch.is_error is True
    assert unknown_batch.structured_content["code"] == "validation_error"


def test_case_update_appends_step_without_id_and_verifies_by_content():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.put_body = None
            self.gets = 0

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                self.put_body = json
                return {"id": 5}
            self.gets += 1
            if self.gets == 1:
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "steps": [
                        {
                            "id": 1,
                            "name": "one",
                            "scenario": "s1",
                            "expected": "e1",
                            "sort_order": 1,
                            "attachments": [],
                        },
                        {
                            "id": 2,
                            "name": "two",
                            "scenario": "s2",
                            "expected": "e2",
                            "sort_order": 2,
                            "attachments": [],
                        },
                    ],
                }
            return {
                "id": 5,
                "name": "case",
                "project": 13,
                "version": 3,
                "steps": [
                    {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1, "attachments": []},
                    {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2, "attachments": []},
                    {
                        "id": 7,
                        "name": "three",
                        "scenario": "s3",
                        "expected": "e3",
                        "sort_order": 3,
                        "attachments": [11],
                    },
                ],
            }

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    result = service.case_update(
        5,
        {
            "steps": [
                {"id": 1},
                {"id": 2},
                {"id": None, "name": "three", "scenario": "s3", "expected": "e3", "sort_order": 3, "attachments": [11]},
            ]
        },
        expected_version=3,
    )

    assert result["verification_status"] == "verified"
    assert [step.get("id") for step in client.put_body["steps"]] == [1, 2, None]
    assert client.put_body["steps"][2] == {
        "name": "three",
        "scenario": "s3",
        "expected": "e3",
        "sort_order": 3,
        "attachments": [11],
    }


def test_case_update_verification_mixes_id_and_content_matching():
    steps_before = [
        {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1, "attachments": []},
        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2, "attachments": []},
    ]
    steps_after = [
        {"id": 1, "name": "one renamed", "scenario": "s1", "expected": "e1", "sort_order": 1, "attachments": []},
        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2, "attachments": []},
        {"id": 9, "name": "new three", "scenario": "s3", "expected": "e3", "sort_order": 2, "attachments": []},
    ]

    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.gets = 0

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                return {"id": 5}
            self.gets += 1
            if self.gets == 1:
                return {"id": 5, "name": "case", "project": 13, "version": 3, "steps": steps_before}
            return {"id": 5, "name": "case", "project": 13, "version": 3, "steps": steps_after}

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    result = service.case_update(
        5,
        {
            "steps": [
                {"id": 1, "name": "one renamed"},
                {"id": 2},
                {"id": None, "name": "new three", "scenario": "s3", "expected": "e3", "sort_order": 2},
            ]
        },
        expected_version=3,
    )

    assert result["verification_status"] == "verified"


def test_same_field_steps_mixed_matching_rejects_drift():
    """Сравнение шагов: обновлённые — по id, добавленные — по содержанию"""

    compare = service_module.TestyService._same_field

    updated = {"id": 1, "name": "one renamed", "scenario": "s1", "expected": "e1", "sort_order": 1}
    added = {"id": 9, "name": "three", "scenario": "s3", "expected": "e3", "sort_order": 2}
    expected = [
        {"id": 1, "name": "one renamed", "scenario": "s1", "expected": "e1", "sort_order": 1},
        {"id": None, "name": "three", "scenario": "s3", "expected": "e3", "sort_order": 2},
    ]
    assert compare("steps", expected, [updated, added]) is True
    # лишний шаг в ответе Testy — расхождение
    assert compare("steps", expected, [updated, added, dict(added, id=10)]) is False
    # добавленный шаг с другим содержанием — расхождение
    assert compare("steps", expected, [updated, dict(added, expected="другое")]) is False
    # обновлённый шаг пропал из ответа — расхождение
    assert compare("steps", expected, [added, added]) is False
    # пустой ожидаемый id у добавленного шага не сравнивается
    assert compare("steps", expected, [updated, dict(added, id=12345)]) is True


def test_same_field_steps_rejects_duplicate_assigned_ids_in_append_responses():
    compare = service_module.TestyService._same_field
    updated = {"id": 1, "name": "one", "scenario": "s1", "sort_order": 1}
    first = {"name": "first", "scenario": "s1", "expected": "e1", "sort_order": 2}
    second = {"name": "second", "scenario": "s2", "expected": "e2", "sort_order": 3}

    assert (
        compare(
            "steps",
            [updated, {"id": None, **first}, {"id": None, **second}],
            [updated, {"id": 9, **first}, {"id": 9, **second}],
        )
        is False
    )
    assert (
        compare(
            "steps",
            [{"id": None, **first}, {"id": None, **second}],
            [{"id": 9, **first}, {"id": 9, **second}],
        )
        is False
    )


def test_case_update_requires_version_and_dry_run_returns_compact_diff():
    class PreviewClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation, params))
            return {
                "id": 5,
                "project": 13,
                "version": 3,
                "name": "case",
                "steps": [
                    {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1, "attachments": [8]},
                    {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2, "attachments": [9]},
                ],
            }

        def close(self):
            pass

    service = service_module.TestyService(PreviewClient())
    with pytest.raises(service_module.TestyError, match="expected_version is required"):
        service.case_update(5, {"name": "renamed"}, expected_version=None)

    result = service.case_update(
        5,
        {
            "step_patches": [
                {"step_id": 1, "patch": {"name": "renamed"}, "attachments": "preserve"},
                {"step_id": 2, "patch": {}, "attachments": "clear"},
            ]
        },
        expected_version=3,
        dry_run=True,
    )
    assert result["verification_status"] == "dry_run"
    assert result["version"] == 3
    assert result["diff"]["steps"]["items"]["1"]["attachments_preserved"] is True
    assert result["diff"]["steps"]["items"]["2"]["attachments"]["after"] == []


def test_case_update_dry_run_shows_appended_step_content():
    class PreviewClient:
        config = type("Config", (), {"project_id": 13})()

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                raise AssertionError("dry_run must not issue PUT")
            return {
                "id": 5,
                "project": 13,
                "version": 3,
                "name": "case",
                "steps": [
                    {"id": 1, "name": "one", "scenario": "s1", "sort_order": 1, "attachments": [8]},
                    {"id": 2, "name": "two", "scenario": "s2", "sort_order": 2, "attachments": [9]},
                ],
            }

        def close(self):
            pass

    service = service_module.TestyService(PreviewClient())
    result = service.case_update(
        5,
        {
            "steps": [
                {"id": 1},
                {"id": 2},
                {"id": None, "name": "three", "scenario": "s3", "sort_order": 3},
            ]
        },
        expected_version=3,
        dry_run=True,
    )

    added = result["diff"]["steps"]["items"]["new-1"]
    assert added["name"]["after"] == "three"
    assert added["scenario"]["after"] == "s3"
    assert added["expected"]["after"] == ""
    assert added["sort_order"]["after"] == 3
    assert added["attachments"]["after"] == []


def test_case_update_batch_stops_after_first_failure_and_preserves_result_details():
    class BatchClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []
            self.names = {}

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation, params))
            case_id = int(path.rstrip("/").split("/")[-1])
            if operation == "case_get":
                return {
                    "id": case_id,
                    "project": 13,
                    "version": 4,
                    "name": self.names.get(case_id, f"case-{case_id}"),
                    "steps": [],
                }
            if operation == "case_update":
                self.names[case_id] = json["name"]
            return {"id": case_id}

        def close(self):
            pass

    service = service_module.TestyService(BatchClient())
    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_update_batch(
            [
                {"case_id": 5, "patch": {"name": "first"}, "expected_version": 4},
                {"case_id": 6, "patch": {"name": "second"}, "expected_version": 3},
            ]
        )
    error = exc_info.value
    assert error.operation == "case_update_batch"
    assert error.data["completed_case_ids"] == [5]
    assert error.data["failed_case_ids"] == [6]
    assert len(error.data["results"]) == 2
    assert error.data["results"][0]["verification_status"] == "verified"


def test_case_update_tool_requires_version_and_dispatches_batch():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    by_name = {tool.name: tool for tool in tools}
    assert by_name["testy_case_update"].input_schema["required"] == ["case_id", "patch", "expected_version"]
    description = by_name["testy_case_update"].description
    assert "steps entries without id append new steps" in description
    assert "existing ids must stay" in description
    assert "remove: true" in description
    assert "confirmation equal to case_id" in description
    assert "full list" in description
    assert by_name["testy_case_update"].input_schema["properties"]["confirmation"] == {"type": "string"}
    step_item = by_name["testy_case_update"].input_schema["properties"]["patch"]["properties"]["step_patches"]["items"]
    assert step_item["properties"]["remove"]["type"] == "boolean"
    assert step_item["properties"]["remove"]["default"] is False
    assert "confirmation equal to case_id" in step_item["properties"]["remove"]["description"]
    assert step_item["required"] == ["step_id"]
    assert by_name["testy_case_update_batch"].input_schema["required"] == ["updates"]
    invalid = invoke(server, "testy_case_update", {"case_id": 7, "patch": {"name": "x"}})
    assert invalid.is_error is True
    assert invalid.structured_content["code"] == "validation_error"
    preview = invoke(
        server,
        "testy_case_update",
        {"case_id": 7, "patch": {}, "expected_version": 3, "dry_run": True},
    )
    assert preview.structured_content["data"]["verification_status"] == "dry_run"


def test_public_client_maps_case_update_and_batch_arguments(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"verification_status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)
    client.case_update(5, {"name": "x"}, expected_version=3, dry_run=True)
    client.case_update_batch([{"case_id": 5, "patch": {"name": "x"}, "expected_version": 3}])
    client.case_update(
        5, {"step_patches": [{"step_id": 1, "remove": True}]}, expected_version=3, confirmation="5"
    )
    assert captured == [
        (
            "testy_case_update",
            {
                "case_id": 5,
                "patch": {"name": "x"},
                "expected_version": 3,
                "dry_run": True,
            },
        ),
        (
            "testy_case_update_batch",
            {"updates": [{"case_id": 5, "patch": {"name": "x"}, "expected_version": 3}], "dry_run": False},
        ),
        (
            "testy_case_update",
            {
                "case_id": 5,
                "patch": {"step_patches": [{"step_id": 1, "remove": True}]},
                "expected_version": 3,
                "dry_run": False,
                "confirmation": "5",
            },
        ),
    ]


def test_case_update_step_removal_deletes_step_and_renumbers_remaining():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.put_body = None
            self.gets = 0

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                self.put_body = json
                return {"id": 5}
            self.gets += 1
            if self.gets == 1:
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "is_steps": True,
                    "steps": [
                        {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2},
                        {"id": 3, "name": "three", "scenario": "s3", "expected": "e3", "sort_order": 3},
                    ],
                }
            return {
                "id": 5,
                "name": "case",
                "project": 13,
                "version": 4,
                "is_steps": True,
                "steps": [
                    {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                    {"id": 3, "name": "renamed", "scenario": "s3", "expected": "e3", "sort_order": 2},
                ],
            }

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    result = service.case_update(
        5,
        {"step_patches": [{"step_id": 2, "remove": True}, {"step_id": 3, "patch": {"name": "renamed"}}]},
        expected_version=3,
        confirmation="5",
    )

    assert result["verification_status"] == "verified"
    assert result["changed_fields"] == ["steps"]
    assert [step["id"] for step in client.put_body["steps"]] == [1, 3]
    assert [step["sort_order"] for step in client.put_body["steps"]] == [1, 2]
    assert client.put_body["steps"][1]["name"] == "renamed"


def test_case_update_step_removal_requires_confirmation_equal_to_case_id():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append(operation)
            raise AssertionError("the case must not be read or written without confirmation")

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)
    patch = {"step_patches": [{"step_id": 2, "remove": True}]}

    for confirmation in (None, "другой"):
        with pytest.raises(service_module.TestyError) as exc_info:
            service.case_update(5, patch, expected_version=3, confirmation=confirmation)
        assert exc_info.value.code == "validation_error"
        assert "Confirmation must exactly equal the resource ID" in str(exc_info.value)

    assert client.calls == []


def test_case_update_step_removal_dry_run_needs_no_confirmation_and_skips_put():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append(operation)
            if operation == "case_get":
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "is_steps": True,
                    "steps": [
                        {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2},
                    ],
                }
            raise AssertionError("PUT must not be reached")

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    result = service.case_update(
        5, {"step_patches": [{"step_id": 2, "remove": True}]}, expected_version=3, dry_run=True
    )

    assert result["verification_status"] == "dry_run"
    assert client.calls == ["case_get"]
    assert result["diff"]["steps"]["items"]["2"]["removed"] is True


def test_case_update_step_removal_rejects_patch_and_attachments_together():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append(operation)
            if operation == "case_get":
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "is_steps": True,
                    "steps": [
                        {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2},
                    ],
                }
            raise AssertionError("PUT must not be reached")

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="remove cannot be combined with patch or attachments"):
        service.case_update(
            5,
            {"step_patches": [{"step_id": 2, "remove": True, "patch": {"name": "x"}}]},
            expected_version=3,
            confirmation="5",
        )
    with pytest.raises(service_module.TestyError, match="remove cannot be combined with patch or attachments"):
        service.case_update(
            5,
            {"step_patches": [{"step_id": 2, "remove": True, "attachments": "clear"}]},
            expected_version=3,
            confirmation="5",
        )

    assert client.calls == ["case_get", "case_get"]


def test_case_update_step_removal_rejects_unknown_and_duplicate_step_ids():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append(operation)
            if operation == "case_get":
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "is_steps": True,
                    "steps": [
                        {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                        {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2},
                    ],
                }
            raise AssertionError("PUT must not be reached")

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="step_patches must reference each existing step once"):
        service.case_update(
            5, {"step_patches": [{"step_id": 9, "remove": True}]}, expected_version=3, confirmation="5"
        )
    with pytest.raises(service_module.TestyError, match="step_patches must reference each existing step once"):
        service.case_update(
            5,
            {"step_patches": [{"step_id": 1, "remove": True}, {"step_id": 1, "patch": {}}]},
            expected_version=3,
            confirmation="5",
        )

    assert client.calls == ["case_get", "case_get"]


def test_case_update_step_removal_rejects_emptying_a_steps_case():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append(operation)
            if operation == "case_get":
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "is_steps": True,
                    "steps": [{"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1}],
                }
            raise AssertionError("PUT must not be reached")

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    with pytest.raises(
        service_module.TestyError,
        match="Testy requires at least one step while is_steps is true: "
        "convert the case with is_steps=false to remove every step",
    ):
        service.case_update(
            5, {"step_patches": [{"step_id": 1, "remove": True}]}, expected_version=3, confirmation="5"
        )

    assert client.calls == ["case_get"]


def test_case_update_removal_with_is_steps_false_allows_empty_steps():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.put_body = None
            self.gets = 0

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                self.put_body = json
                return {"id": 5}
            self.gets += 1
            if self.gets == 1:
                return {
                    "id": 5,
                    "name": "case",
                    "project": 13,
                    "version": 3,
                    "is_steps": True,
                    "scenario": "old",
                    "steps": [{"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1}],
                }
            return {
                "id": 5,
                "name": "case",
                "project": 13,
                "version": 4,
                "is_steps": False,
                "scenario": "текст",
                "steps": [],
            }

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)

    result = service.case_update(
        5,
        {"step_patches": [{"step_id": 1, "remove": True}], "is_steps": False, "scenario": "текст"},
        expected_version=3,
        confirmation="5",
    )

    assert result["verification_status"] == "verified"
    assert client.put_body["steps"] == []
    assert client.put_body["is_steps"] is False
    assert client.put_body["scenario"] == "текст"


def test_case_update_batch_forwards_confirmation_for_step_removal():
    class StepClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.puts = 0
            self.steps = [
                {"id": 1, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                {"id": 2, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2},
            ]

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "case_update":
                self.puts += 1
                self.steps = json["steps"]
                return {"id": 5}
            return {
                "id": 5,
                "name": "case",
                "project": 13,
                "version": 3,
                "is_steps": True,
                "steps": self.steps,
            }

        def close(self):
            pass

    client = StepClient()
    service = service_module.TestyService(client)
    patch = {"step_patches": [{"step_id": 2, "remove": True}]}

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_update_batch([{"case_id": 5, "patch": patch, "expected_version": 3}])
    assert exc_info.value.code == "validation_error"
    assert "Confirmation must exactly equal the resource ID" in str(exc_info.value)
    assert client.puts == 0

    result = service.case_update_batch(
        [{"case_id": 5, "patch": patch, "expected_version": 3, "confirmation": "5"}]
    )

    assert client.puts == 1
    assert result["completed_case_ids"] == [5]
    assert result["results"][0]["verification_status"] == "verified"


def test_case_update_batch_stops_on_verification_mismatch():
    service = object.__new__(service_module.TestyService)
    calls = []

    def update(case_id, patch, *, expected_version, dry_run=False, confirmation=None):
        calls.append(case_id)
        return {"id": case_id, "changed_fields": [], "diff": {}, "verification_status": "mismatch"}

    service.case_update = update
    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_update_batch(
            [
                {"case_id": 5, "patch": {}, "expected_version": 3},
                {"case_id": 6, "patch": {}, "expected_version": 3},
            ]
        )
    assert calls == [5]
    assert exc_info.value.code == "verification_failed"
    assert exc_info.value.data["failed_case_ids"] == [5]


def test_testy_error_str_includes_code_operation_and_upstream_detail():
    error = transport_module.TestyError(
        "validation_error",
        "Case not found",
        operation="case_list",
        data={"upstream_detail": "Version conflict on upstream"},
    )
    assert str(error) == "[validation_error/case_list] Case not found: Version conflict on upstream"


def test_testy_error_str_without_operation_has_no_none_segment():
    error = transport_module.TestyError("not_found", "No such resource")
    assert str(error) == "[not_found] No such resource"


class _LabelListClient:
    config = type("Config", (), {"project_id": 13})()

    def __init__(self, labels, *, project_id=13):
        self.labels = labels
        self.project_id = project_id
        self.calls = []

    def paginate(self, _path, *, params, page, page_size, operation, include_total=False):
        del include_total
        self.calls.append({"params": dict(params), "operation": operation})
        if operation == "label_list":
            if str(params.get("project")) != str(self.project_id):
                return {"results": [], "next_page": None}
            return {"results": self.labels, "next_page": None}
        search = params.get("search", "")
        if "ё" in search or "Ё" in search:
            return {"results": [], "next_page": None}
        return {"results": [{"id": 5189, "name": "case"}], "next_page": None}


@pytest.mark.parametrize(
    ("label_name", "label_id", "labels"),
    [
        ("status:new", 83, [{"id": 83, "name": "status:new"}, {"id": 91, "name": "smoke"}]),
        ("new", 51, [{"id": 51, "name": "new"}, {"id": 52, "name": "smoke"}]),
    ],
)
def test_case_list_resolves_project_label_names_to_ids(label_name, label_id, labels):
    client = _LabelListClient(labels)
    service = service_module.TestyService(client)

    service.case_list(project_id=13, labels=label_name)
    case_call = next(call for call in client.calls if call["operation"] == "case_list")
    assert case_call["params"]["labels"] == str(label_id)

    client.calls.clear()
    service.case_list(project_id=13, labels=f"{label_id}, {label_name}")
    case_call = next(call for call in client.calls if call["operation"] == "case_list")
    assert case_call["params"]["labels"] == f"{label_id},{label_id}"


def test_case_list_rejects_unknown_label_name():
    client = _LabelListClient([{"id": 83, "name": "status:new"}])
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="Labels not found: nonexistent-label") as exc_info:
        service.case_list(project_id=13, labels="nonexistent-label")
    assert exc_info.value.code == "not_found"
    assert exc_info.value.operation == "case_list"


def test_case_list_rejects_a_label_name_from_another_project():
    client = _LabelListClient([{"id": 83, "name": "status:new"}], project_id=13)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="Labels not found: status:new") as exc_info:
        service.case_list(project_id=9, labels="status:new")
    assert exc_info.value.code == "not_found"
    assert exc_info.value.operation == "case_list"


def test_case_list_rejects_unknown_numeric_label_id_without_listing_cases():
    client = _LabelListClient([{"id": 83, "name": "status:new"}, {"id": 91, "name": "smoke"}])
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="Labels not found: 999") as exc_info:
        service.case_list(project_id=13, labels="999")

    assert exc_info.value.code == "not_found"
    assert exc_info.value.operation == "case_list"
    assert [call["operation"] for call in client.calls] == ["label_list"]


def test_case_list_rejects_a_numeric_label_id_from_another_project():
    client = _LabelListClient([{"id": 83, "name": "status:new"}], project_id=13)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="Labels not found: 83") as exc_info:
        service.case_list(project_id=9, labels="83")

    assert exc_info.value.code == "not_found"
    assert [call["operation"] for call in client.calls] == ["label_list"]


def test_case_list_blocks_a_mixed_label_list_with_an_unknown_numeric_id():
    client = _LabelListClient([{"id": 2, "name": "smoke"}])
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError, match="Labels not found: 999") as exc_info:
        service.case_list(project_id=13, labels="999,smoke")

    assert exc_info.value.code == "not_found"
    assert [call["operation"] for call in client.calls] == ["label_list"]


def test_case_list_reports_resolved_numeric_label_ids():
    client = _LabelListClient([{"id": 83, "name": "status:new"}, {"id": 91, "name": "smoke"}])
    service = service_module.TestyService(client)

    result = service.case_list(project_id=13, labels="83, smoke")

    assert result["labels_resolved"] == [
        {"id": 83, "name": "status:new"},
        {"id": 91, "name": "smoke"},
    ]
    case_call = next(call for call in client.calls if call["operation"] == "case_list")
    assert case_call["params"]["labels"] == "83,91"


def test_project_list_filters_the_full_collection_not_only_the_current_page():
    class ProjectClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self, records):
            self.records = records
            self.pages = []

        def paginate(self, _path, *, page, page_size, operation, **_kwargs):
            assert operation == "project_list"
            self.pages.append(page)
            size = page_size or len(self.records) or 1
            start = (page - 1) * size
            chunk = self.records[start : start + size]
            return {
                "results": [dict(item) for item in chunk],
                "next_page": page + 1 if start + size < len(self.records) else None,
                "total": len(self.records),
            }

    records = [{"id": number, "name": f"project-{number}"} for number in range(1, 13)] + [
        {"id": 13, "name": "target"}
    ]
    client = ProjectClient(records)
    service = service_module.TestyService(client)

    found = service.project_list(project_id=13, page_size=5)

    assert found["results"] == [{"id": 13, "name": "target"}]
    assert found["total"] == 1
    assert found["next_page"] is None
    assert client.pages == [1]

    wide = service.project_list(project_id=13, page_size=200)
    assert wide["results"] == [{"id": 13, "name": "target"}]

    missing = service.project_list(project_id=999999, page_size=200)
    assert missing == {"results": [], "total": 0, "next_page": None}


class _CaseListClient:
    """Имитирует постраничный список кейсов с общим числом и словарём меток проекта"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, cases, *, total=None, labels=None, last_page=1):
        self.cases = cases
        self.total = len(cases) if total is None else total
        self.labels = PROJECT_LABELS if labels is None else labels
        self.last_page = last_page
        self.params = None

    def paginate(self, _path, *, params, page, page_size, operation, include_total=False):
        del page_size, include_total
        if operation == "label_list":
            return {"results": [dict(item) for item in self.labels], "next_page": None}
        self.params = params
        if page > self.last_page:
            raise service_module.TestyError(
                "not_found", 'Testy resource was not found: {"detail": "Invalid page."}', operation="case_list"
            )
        return {"results": [dict(case) for case in self.cases], "next_page": None, "total": self.total}


def test_case_list_projects_the_requested_fields():
    cases = [{"id": 5189, "name": "Case", "suite": {"id": 5, "name": "Suite"}, "scenario": "long text"}]
    service = service_module.TestyService(_CaseListClient(cases))

    assert service.case_list(fields=["id", "name"])["results"] == [{"id": 5189, "name": "Case"}]
    assert service.case_list()["results"] == cases


def test_case_list_rejects_unknown_projection_field():
    service = service_module.TestyService(_CaseListClient([]))

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_list(fields=["id", "scenario"])

    assert exc_info.value.code == "validation_error"
    assert exc_info.value.operation == "case_list"
    assert "scenario" in str(exc_info.value)


def test_case_list_reports_total_and_resolved_labels():
    service = service_module.TestyService(_CaseListClient([], total=621))

    result = service.case_list(labels="smoke")

    assert result["total"] == 621
    assert result["labels_resolved"] == [{"id": 2, "name": "smoke"}]
    assert service.client.params["labels"] == "2"


def test_case_list_includes_archived_cases_only_on_request():
    cases = [{"id": 1, "is_archive": False}, {"id": 2, "is_archive": True}]
    service = service_module.TestyService(_CaseListClient(cases))

    all_cases = service.case_list(is_archive=True)
    assert [case["id"] for case in all_cases["results"]] == [1, 2]
    assert service.client.params["is_archive"] == "true"

    archived = service.case_list(archived_only=True)
    assert [case["id"] for case in archived["results"]] == [2]
    assert archived["total"] == 1
    assert service.client.params["is_archive"] == "true"

def test_case_list_supports_case_insensitive_search_and_archive_scope():
    cases = [
        {"id": 1, "name": "Логин", "is_archive": False},
        {"id": 2, "name": "лОГИН", "is_archive": False},
        {"id": 3, "name": "ЛОГИН", "is_archive": True},
        {"id": 4, "name": "other", "is_archive": False},
    ]
    client = _CaseListClient(cases)
    service = service_module.TestyService(client)

    first_page = service.case_list(
        search="логин",
        search_case_insensitive=True,
        is_archive=True,
        page=1,
        page_size=2,
    )
    second_page = service.case_list(
        search="логин",
        search_case_insensitive=True,
        is_archive=True,
        page=2,
        page_size=2,
    )
    archived = service.case_list(
        search="логин",
        search_case_insensitive=True,
        archived_only=True,
        page_size=10,
    )

    assert [case["id"] for case in first_page["results"]] == [1, 2]
    assert first_page["total"] == 3
    assert first_page["filters"] == {
        "search": "логин",
        "search_case_insensitive": True,
        "search_normalized": "логин",
        "is_archive": True,
    }
    assert first_page["next_page"] is not None
    assert [case["id"] for case in second_page["results"]] == [3]
    assert second_page["next_page"] is None
    assert [case["id"] for case in archived["results"]] == [3]
    assert "search" not in client.params


def test_case_list_local_paging_repeats_filters_and_returns_integer_next_page():
    class ScopedCaseListClient:
        config = type("Config", (), {"project_id": 13, "page_size": 100})()

        def __init__(self, cases):
            self.cases = cases
            self.params = None

        def paginate(self, _path, *, params, page, page_size, operation, include_total=False):
            del page, page_size, include_total
            if operation == "label_list":
                return {"results": [{"id": 83, "name": "smoke"}], "next_page": None}
            self.params = dict(params)
            project = params.get("project")
            return {
                "results": [dict(case) for case in self.cases if case.get("project") == project],
                "next_page": None,
            }

        def close(self):
            pass

    cases = [
        {"id": 1, "project": 13, "name": "Логин smoke", "is_archive": False},
        {"id": 2, "project": 13, "name": "ЛОГИН smoke", "is_archive": False},
        {"id": 3, "project": 13, "name": "Логин smoke", "is_archive": True},
        {"id": 4, "project": 13, "name": "Логин only", "is_archive": True},
        {"id": 5, "project": 13, "name": "ЛОГИН SMOKE", "is_archive": True},
        {"id": 99, "project": 7, "name": "Логин smoke", "is_archive": True},
    ]
    client = ScopedCaseListClient(cases)
    service = service_module.TestyService(client)
    arguments = {
        "project_id": 13,
        "suite_id": 487,
        "labels": "83",
        "search": "логин smoke",
        "search_case_insensitive": True,
        "archived_only": True,
        "page_size": 1,
    }

    first = service.case_list(page=1, **arguments)
    second = service.case_list(page=2, **arguments)

    assert [case["id"] for case in first["results"]] == [3]
    assert first["total"] == 2
    assert first["next_page"] == 2
    assert [case["id"] for case in second["results"]] == [5]
    assert second["next_page"] is None
    expected_filters = {
        "search": "логин smoke",
        "search_case_insensitive": True,
        "search_normalized": "логин smoke",
        "archived_only": True,
    }
    assert first["filters"] == second["filters"] == expected_filters
    assert client.params == {
        "project": 13,
        "ordering": "id",
        "suite": 487,
        "labels": "83",
        "is_archive": "true",
    }


def test_case_list_page_past_the_end_returns_empty_page_with_total():
    service = service_module.TestyService(_CaseListClient([{"id": 1}], total=250, last_page=3))

    result = service.case_list(page=4, page_size=100)

    assert result == {"results": [], "next_page": None, "total": 250}


def test_case_list_not_found_inside_the_range_is_not_swallowed():
    service = service_module.TestyService(_CaseListClient([{"id": 1}], total=250, last_page=2))

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_list(page=3, page_size=100)

    assert exc_info.value.code == "not_found"


def test_case_list_first_page_not_found_is_not_swallowed():
    service = service_module.TestyService(_CaseListClient([], last_page=0))

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_list(page=1)

    assert exc_info.value.code == "not_found"


class _CaseStatsClient:
    """Отдаёт страницы кейсов и словарь меток проекта для проверки агрегата"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, cases, *, labels=None, page_size=2):
        self.cases = cases
        self.labels = PROJECT_LABELS if labels is None else labels
        self.page_size = page_size
        self.params = []

    def paginate(self, _path, *, params, page, page_size, operation, include_total=False):
        del page_size, include_total
        if operation == "label_list":
            return {"results": [dict(item) for item in self.labels], "next_page": None}
        self.params.append(dict(params))
        start = (page - 1) * self.page_size
        chunk = self.cases[start : start + self.page_size]
        return {
            "results": [dict(case) for case in chunk],
            "next_page": f"page-{page + 1}" if start + self.page_size < len(self.cases) else None,
            "total": len(self.cases),
        }


def test_case_stats_counts_labels_including_the_empty_ones():
    cases = [
        {"labels": [{"id": 1, "name": "status:new"}, {"id": 2, "name": "smoke"}]},
        {"labels": [{"id": 1, "name": "status:new"}]},
        {"labels": []},
    ]
    client = _CaseStatsClient(cases)

    result = service_module.TestyService(client).case_stats(group_by="label")

    assert result["group_by"] == "label"
    assert result["total"] == 3
    assert result["results"] == [
        {"key": 1, "name": "status:new", "cases_count": 2},
        {"key": 2, "name": "smoke", "cases_count": 1},
        {"key": 3, "name": "status:auto", "cases_count": 0},
        {"key": 4, "name": "status:rev", "cases_count": 0},
    ]
    assert len(client.params) == 2


def test_case_stats_groups_suites_and_honours_the_suite_filter():
    cases = [
        {"suite": {"id": 487, "name": "Аналитика"}},
        {"suite": {"id": 487, "name": "Аналитика"}},
        {"suite": {"id": 515, "name": "География"}},
    ]
    client = _CaseStatsClient(cases)

    result = service_module.TestyService(client).case_stats(group_by="suite", suite_id=487)

    assert result["total"] == 3
    assert result["results"] == [
        {"key": 487, "name": "Аналитика", "cases_count": 2},
        {"key": 515, "name": "География", "cases_count": 1},
    ]
    assert all(params["suite"] == 487 for params in client.params)


def test_case_stats_splits_active_and_archived_cases():
    cases = [{"is_archive": False}, {"is_archive": True}, {"is_archive": True}]
    client = _CaseStatsClient(cases)

    result = service_module.TestyService(client).case_stats(group_by="is_archive")

    assert result["total"] == 3
    assert result["results"] == [
        {"key": True, "name": "archived", "cases_count": 2},
        {"key": False, "name": "active", "cases_count": 1},
    ]
    assert all(params["is_archive"] == "true" for params in client.params)


def test_case_stats_rejects_unknown_group_by():
    service = service_module.TestyService(_CaseStatsClient([]))

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_stats(group_by="author")

    assert exc_info.value.code == "validation_error"
    assert exc_info.value.operation == "case_stats"
    assert "author" in str(exc_info.value)


def test_case_list_pages_cover_every_case_when_the_service_fixes_the_order():
    """Обход страниц возвращает каждый кейс ровно один раз: порядок задаёт сервис, а не выдача API"""

    class DriftingClient:
        config = type("Config", (), {"project_id": 13, "page_size": 100})()
        ids = list(range(1, 205))

        def __init__(self):
            self.calls = 0

        def paginate(self, _path, *, params, page, page_size, operation, include_total=False):
            del page_size, operation, include_total
            self.calls += 1
            ordered = self.ids if params.get("ordering") == "id" else self.ids[self.calls :] + self.ids[: self.calls]
            chunk = ordered[(page - 1) * 100 : page * 100]
            return {
                "results": [{"id": case_id} for case_id in chunk],
                "next_page": None if len(chunk) < 100 else "next",
                "total": len(ordered),
            }

    service = service_module.TestyService(DriftingClient())
    seen: list[int] = []
    page = 1
    while True:
        result = service.case_list(page=page, page_size=100)
        seen += [case["id"] for case in result["results"]]
        if result["next_page"] is None:
            break
        page += 1

    assert sorted(seen) == list(range(1, 205))


def test_case_list_retries_search_with_yo_replacement():
    yo_search = "одноимённ"
    client = _LabelListClient([])
    service = service_module.TestyService(client)

    result = service.case_list(project_id=13, search=yo_search)
    case_calls = [call for call in client.calls if call["operation"] == "case_list"]
    assert len(case_calls) == 2
    assert case_calls[0]["params"]["search"] == yo_search
    assert case_calls[1]["params"]["search"] == yo_search.replace("ё", "е")
    assert result["search_effective"] == yo_search.replace("ё", "е")


def test_case_list_search_without_yo_runs_once():
    client = _LabelListClient([])
    service = service_module.TestyService(client)

    service.case_list(project_id=13, search="plain")
    assert len([call for call in client.calls if call["operation"] == "case_list"]) == 1


def test_case_list_search_with_yo_on_second_page_runs_once():
    yo_search = "одноимённ"
    client = _LabelListClient([])
    service = service_module.TestyService(client)

    service.case_list(project_id=13, search=yo_search, page=2)
    assert len([call for call in client.calls if call["operation"] == "case_list"]) == 1
    assert client.calls[0]["params"]["search"] == yo_search


def test_public_client_review_bundle_uses_one_record_target(monkeypatch):
    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append({"name": name, "arguments": arguments})
        return {}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.review_bundle(plan_test_id=22808)
    client.review_bundle(case_id=5189)

    assert captured == [
        {"name": "testy_review_bundle", "arguments": {"plan_test_id": 22808}},
        {"name": "testy_review_bundle", "arguments": {"case_id": 5189}},
    ]


def test_test_update_returns_compact_before_and_after():
    class CompactClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.patched = False

        def request(self, _method, _url, *, json=None, operation=""):
            if _method == "GET":
                del json, operation
                return self._record()
            self.patched = True
            return {"ok": True}

        def _record(self):
            return {
                "id": 7,
                "case": 5189,
                "name": "T1",
                "assignee": None if not self.patched else 12,
                "assignee_username": "gregory" if not self.patched else "other",
                "updated_at": "2026-01-01" if not self.patched else "2026-01-02",
                "plan": 3,
                "status": "in_progress" if not self.patched else "passed",
            }

        def paginate(self, _path, *, params, page, page_size, operation):
            del params, page, page_size, operation
            return {"results": [self._record()], "next_page": None}

        def close(self):
            pass

    client = CompactClient()
    service = service_module.TestyService(client)
    result = service.test_update(7, {"assignee": 12})

    compact_keys = {"id", "case", "name", "assignee", "assignee_username", "updated_at"}
    assert set(result["before"]) == compact_keys
    assert set(result["after"]) == compact_keys
    assert result["before"]["assignee_username"] == "gregory"
    assert result["after"]["assignee"] == 12
    assert result["verification_status"] == "verified"
    assert result["changed_fields"] == ["assignee"]


class StatefulCaseClient:
    """Имитирует Testy с изменяемым кейсом, метками проекта и управляемыми сбоями"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(
        self,
        case,
        labels,
        *,
        write_error=None,
        apply_on_error=None,
        reconcile_error=None,
        read_error=None,
        drift_after_first_read=False,
        mismatch=False,
        drop_labels=False,
    ):
        self.case = copy.deepcopy(case)
        self.labels = [dict(item) for item in labels]
        self.puts = 0
        self.reads = 0
        self.label_calls = []
        self.write_error = write_error
        self.apply_on_error = apply_on_error
        self.reconcile_error = reconcile_error
        self.read_error = read_error
        self.drift_after_first_read = drift_after_first_read
        self.mismatch = mismatch
        self.drop_labels = drop_labels

    def close(self):
        pass

    def paginate(self, _path, *, params=None, page=1, page_size=200, operation=None):
        del page, page_size
        if operation == "label_list":
            self.label_calls.append(dict(params or {}))
            project_id = (params or {}).get("project")
            if project_id is not None and str(project_id) != str(self.case.get("project")):
                return {"results": [], "next_page": None}
            return {"results": [dict(item) for item in self.labels], "next_page": None}
        raise AssertionError(f"unexpected paginated Testy operation {operation}")

    def _apply(self, payload, *, attributes=True, labels=True):
        for field in ("name", "suite", "project", "scenario", "expected", "setup", "teardown", "description"):
            if field in payload:
                self.case[field] = payload[field]
        if attributes and "attributes" in payload:
            self.case["attributes"] = dict(payload["attributes"])
        if labels and "labels" in payload:
            self.case["labels"] = [dict(item) for item in payload["labels"]]
        self.case["version"] = int(self.case.get("version", 0)) + 1

    def request(self, _method, _path, *, json=None, operation=None, params=None):
        del params
        if operation == "case_get":
            self.reads += 1
            if self.read_error is not None:
                raise self.read_error
            if self.reads > 1 and self.reconcile_error is not None:
                raise self.reconcile_error
            snapshot = copy.deepcopy(self.case)
            if self.drift_after_first_read and self.reads == 1:
                self.case["version"] = int(self.case["version"]) + 1
            return snapshot
        if operation == "case_update":
            self.puts += 1
            if self.write_error is not None:
                if self.apply_on_error == "all":
                    self._apply(json)
                elif self.apply_on_error == "labels":
                    self._apply(json, attributes=False)
                raise self.write_error
            self._apply(json, attributes=not self.mismatch, labels=not self.drop_labels)
            return {"id": self.case["id"]}
        raise AssertionError(f"unexpected Testy operation {operation}")


PROJECT_LABELS = [
    {"id": 1, "name": "status:new", "color": "blue"},
    {"id": 2, "name": "smoke", "color": "green"},
    {"id": 3, "name": "status:auto", "color": "grey"},
    {"id": 4, "name": "status:rev", "color": "yellow"},
]

CURRENT_PROJECT_LABELS = [
    {"id": 51, "name": "new", "color": "blue"},
    {"id": 52, "name": "smoke", "color": "green"},
    {"id": 49, "name": "auto", "color": "grey"},
    {"id": 53, "name": "rev", "color": "yellow"},
]


def primary_case(**overrides):
    """Возвращает кейс основного сценария синхронизации метаданных"""

    case = {
        "id": 7,
        "name": "Поиск блогов по стране",
        "project": 13,
        "version": 7,
        "attributes": {},
        "labels": [{"id": 1, "name": "status:new"}, {"id": 2, "name": "smoke"}],
    }
    case.update(overrides)
    return case


def current_case(**overrides):
    """Возвращает аналогичный кейс проекта с bare lifecycle names"""

    case = primary_case(
        project=9,
        labels=[{"id": 51, "name": "new"}, {"id": 52, "name": "smoke"}],
    )
    case.update(overrides)
    return case

@pytest.mark.parametrize(
    ("case_factory", "labels", "project_id", "expected"),
    [
        (
            primary_case,
            PROJECT_LABELS,
            13,
            {
                "automation": (3, "status:auto"),
                "manual_unreviewed": (1, "status:new"),
                "reviewed": (4, "status:rev"),
            },
        ),
        (
            current_case,
            CURRENT_PROJECT_LABELS,
            9,
            {
                "automation": (49, "auto"),
                "manual_unreviewed": (51, "new"),
                "reviewed": (53, "rev"),
            },
        ),
    ],
)
def test_lifecycle_roles_resolve_against_the_selected_project(case_factory, labels, project_id, expected):
    client = StatefulCaseClient(case_factory(), labels)
    service = service_module.TestyService(client)

    assert service._resolve_lifecycle_roles(project_id) == expected
    assert client.label_calls == [{"project": project_id}]


def test_lifecycle_role_matching_normalizes_only_strip_and_casefold():
    assert service_module._match_lifecycle_role(
        [{"id": "49", "name": "  AUTO "}], "automation"
    ) == (49, "  AUTO ")


def test_autotest_metadata_sync_blocks_missing_role_before_noop_put():
    labels = [item for item in CURRENT_PROJECT_LABELS if item["name"] != "rev"]
    case = current_case(
        attributes={"auto_name": "test_search_by_country"},
        labels=[{"id": 52, "name": "smoke"}, {"id": 49, "name": "auto"}],
    )
    client = StatefulCaseClient(case, labels)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=False)

    error = exc_info.value
    assert error.code == "not_found"
    assert error.data["stage"] == "label_resolution"
    assert error.data["partial_mutation"] == "none"
    assert error.data["role"] == "reviewed"
    assert error.data["candidate_spellings"] == ["rev", "status:rev"]
    assert error.data["matched_labels"] == []
    assert client.puts == 0


def test_autotest_metadata_sync_blocks_ambiguous_role_without_first_wins_put():
    labels = [*CURRENT_PROJECT_LABELS, {"id": 54, "name": "status:new"}]
    client = StatefulCaseClient(current_case(), labels)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=False)

    error = exc_info.value
    assert error.code == "ambiguous"
    assert error.data["stage"] == "label_resolution"
    assert error.data["role"] == "manual_unreviewed"
    assert {item["name"] for item in error.data["matched_labels"]} == {"new", "status:new"}
    assert client.puts == 0



def test_autotest_metadata_sync_rejects_blank_auto_name_before_transport():
    for auto_name in ("", "   ", "\n\t"):
        client = StatefulCaseClient(primary_case(), PROJECT_LABELS)
        service = service_module.TestyService(client)

        with pytest.raises(service_module.TestyError) as excinfo:
            service.autotest_metadata_sync(7, auto_name, replace_status_new=True)

        error = excinfo.value
        assert error.code == "validation_error"
        assert error.operation == "autotest_metadata_sync"
        assert error.resource == "case:7"
        assert error.data == {
            "status": "blocked",
            "case_id": 7,
            "stage": "input_validation",
            "partial_mutation": "none",
        }
        assert client.reads == 0
        assert client.puts == 0


def test_autotest_metadata_sync_rejects_blank_auto_name_at_the_schema():
    server = server_module.build_server(FakeService)
    result = invoke(
        server,
        "testy_autotest_metadata_sync",
        {"case_id": 7, "auto_name": "", "replace_status_new": True},
    )

    assert result.is_error is True
    assert result.structured_content["code"] == "validation_error"
    assert "auto_name" in result.structured_content["message"]
    assert result.structured_content["data"]["errors"] == ["auto_name: '' should be non-empty"]


def test_autotest_metadata_sync_blocks_when_the_case_is_missing():
    client = StatefulCaseClient(
        primary_case(),
        PROJECT_LABELS,
        read_error=service_module.TestyError("not_found", "Testy resource was not found", operation="case_get"),
    )
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    error = excinfo.value
    assert error.code == "not_found"
    assert error.retryable is False
    assert error.data["stage"] == "precondition_read"
    assert error.data["partial_mutation"] == "none"
    assert client.puts == 0


def test_autotest_metadata_sync_blocks_without_a_concurrency_token_and_without_put():
    case = primary_case()
    del case["version"]
    client = StatefulCaseClient(case, PROJECT_LABELS)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    error = excinfo.value
    assert error.code == "upstream_error"
    assert error.data["stage"] == "precondition_read"
    assert error.data["partial_mutation"] == "none"
    assert client.puts == 0


def test_autotest_metadata_sync_rejects_a_stale_token_without_put():
    client = StatefulCaseClient(primary_case(), PROJECT_LABELS, drift_after_first_read=True)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    error = excinfo.value
    assert error.code == "conflict"
    assert error.retryable is False
    assert error.data["stage"] == "write"
    assert error.data["partial_mutation"] == "none"
    assert client.puts == 0


@pytest.mark.parametrize(
    ("case_factory", "project_labels", "expected_labels", "expected_ids", "automation_name", "manual_name", "reviewed_name"),
    [
        (primary_case, PROJECT_LABELS, ["smoke", "status:auto", "status:rev"], {2, 3, 4}, "status:auto", "status:new", "status:rev"),
        (current_case, CURRENT_PROJECT_LABELS, ["auto", "rev", "smoke"], {49, 52, 53}, "auto", "new", "rev"),
    ],
)
def test_autotest_metadata_sync_verifies_the_primary_flow(
    case_factory, project_labels, expected_labels, expected_ids, automation_name, manual_name, reviewed_name
):
    client = StatefulCaseClient(case_factory(), project_labels)
    service = service_module.TestyService(client)

    result = service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    assert client.puts == 1
    assert result == {
        "status": "verified",
        "case_id": 7,
        "auto_name": "test_search_by_country",
        "labels": expected_labels,
        "status_new_replaced": True,
        "changed_fields": ["attributes.auto_name", "labels"],
        "version": 8,
        "proof": (
            f"metadata sync proof: auto_name=test_search_by_country; label={automation_name} verified for Testy case 7; "
            f"{manual_name} replaced with {reviewed_name}"
        ),
    }
    assert client.case["attributes"]["auto_name"] == "test_search_by_country"
    assert {item["id"] for item in client.case["labels"]} == expected_ids


@pytest.mark.parametrize(
    ("case_factory", "project_labels", "case_labels", "expected_labels", "automation_name"),
    [
        (primary_case, PROJECT_LABELS, [{"id": 2, "name": "smoke"}, {"id": 3, "name": "status:auto"}], ["smoke", "status:auto"], "status:auto"),
        (current_case, CURRENT_PROJECT_LABELS, [{"id": 52, "name": "smoke"}, {"id": 49, "name": "auto"}], ["auto", "smoke"], "auto"),
    ],
)
def test_autotest_metadata_sync_is_a_noop_when_the_target_state_holds(
    case_factory, project_labels, case_labels, expected_labels, automation_name
):
    case = case_factory(attributes={"auto_name": "test_search_by_country"}, labels=case_labels)
    client = StatefulCaseClient(case, project_labels)
    service = service_module.TestyService(client)

    result = service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    assert client.puts == 0
    assert result["status"] == "verified"
    assert result["version"] == 7
    assert result["changed_fields"] == []
    assert result["labels"] == expected_labels
    assert result["status_new_replaced"] is False
    assert result["proof"] == (
        f"metadata sync proof: auto_name=test_search_by_country; label={automation_name} verified for Testy case 7"
    )


@pytest.mark.parametrize(
    ("case_factory", "project_labels", "expected_labels", "expected_ids", "manual_name", "automation_name"),
    [
        (primary_case, PROJECT_LABELS, ["smoke", "status:auto", "status:new"], {1, 2, 3}, "status:new", "status:auto"),
        (current_case, CURRENT_PROJECT_LABELS, ["auto", "new", "smoke"], {49, 51, 52}, "new", "auto"),
    ],
)
def test_autotest_metadata_sync_adds_the_missing_automation_label(
    case_factory, project_labels, expected_labels, expected_ids, manual_name, automation_name
):
    case = case_factory(attributes={"auto_name": "test_search_by_country"})
    client = StatefulCaseClient(case, project_labels)
    service = service_module.TestyService(client)

    result = service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=False)

    assert client.puts == 1
    assert result["status"] == "verified"
    assert result["changed_fields"] == ["labels"]
    assert result["labels"] == expected_labels
    assert result["status_new_replaced"] is False
    assert {item["id"] for item in client.case["labels"]} == expected_ids
    assert manual_name in result["labels"]
    assert automation_name in result["labels"]


@pytest.mark.parametrize(
    ("case_factory", "project_labels", "case_labels", "expected_labels", "automation_name", "reviewed_name"),
    [
        (primary_case, PROJECT_LABELS, [{"id": 2, "name": "smoke"}, {"id": 3, "name": "status:auto"}], ["smoke", "status:auto"], "status:auto", "status:rev"),
        (current_case, CURRENT_PROJECT_LABELS, [{"id": 52, "name": "smoke"}, {"id": 49, "name": "auto"}], ["auto", "smoke"], "auto", "rev"),
    ],
)
def test_autotest_metadata_sync_without_manual_role_leaves_reviewed_role_untouched(
    case_factory, project_labels, case_labels, expected_labels, automation_name, reviewed_name
):
    case = case_factory(labels=case_labels)
    client = StatefulCaseClient(case, project_labels)
    service = service_module.TestyService(client)

    result = service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    assert client.puts == 1
    assert result["status"] == "verified"
    assert result["status_new_replaced"] is False
    assert result["changed_fields"] == ["attributes.auto_name"]
    assert result["labels"] == expected_labels
    assert reviewed_name not in {item["name"] for item in client.case["labels"]}
    assert result["proof"] == (
        f"metadata sync proof: auto_name=test_search_by_country; label={automation_name} verified for Testy case 7"
    )


def test_autotest_metadata_sync_preserves_every_unrelated_label_id():
    case = primary_case(
        labels=[
            {"id": 1, "name": "status:new"},
            {"id": 2, "name": "smoke"},
            {"id": 9, "name": "negative"},
            {"id": 11, "name": "azure_workitem_id:412"},
        ]
    )
    client = StatefulCaseClient(case, [*PROJECT_LABELS, {"id": 9, "name": "negative"}, {"id": 11, "name": "x"}])
    service = service_module.TestyService(client)

    result = service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    assert client.puts == 1
    assert result["labels"] == ["azure_workitem_id:412", "negative", "smoke", "status:auto", "status:rev"]
    assert {item["id"] for item in client.case["labels"]} == {2, 3, 4, 9, 11}

def test_autotest_metadata_sync_preserves_every_unrelated_label_id_in_current_dictionary():
    case = current_case(
        labels=[
            {"id": 51, "name": "new"},
            {"id": 52, "name": "smoke"},
            {"id": 60, "name": "negative"},
            {"id": 61, "name": "azure_workitem_id:412"},
        ]
    )
    client = StatefulCaseClient(
        case,
        [*CURRENT_PROJECT_LABELS, {"id": 60, "name": "negative"}, {"id": 61, "name": "other"}],
    )
    service = service_module.TestyService(client)

    result = service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    assert client.puts == 1
    assert result["labels"] == ["auto", "azure_workitem_id:412", "negative", "rev", "smoke"]
    assert {item["id"] for item in client.case["labels"]} == {49, 52, 53, 60, 61}


def test_autotest_metadata_sync_blocks_on_case_update_mismatch():
    client = StatefulCaseClient(primary_case(), PROJECT_LABELS, mismatch=True)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    error = excinfo.value
    assert error.code == "verification_failed"
    assert error.retryable is False
    assert error.data["stage"] == "final_verification"
    assert error.data["partial_mutation"] == "confirmed"
    assert error.data["case_id"] == 7
    assert error.data["auto_name"] is None
    assert error.data["labels"] == ["smoke", "status:auto", "status:rev"]


def test_autotest_metadata_sync_reconciles_a_lost_write_response_to_verified():
    write_error = service_module.TestyError("upstream_error", "Testy request failed", retryable=True)
    client = StatefulCaseClient(
        primary_case(), PROJECT_LABELS, write_error=write_error, apply_on_error="all"
    )
    service = service_module.TestyService(client)

    result = service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    assert client.puts == 1
    assert result["status"] == "verified"
    assert result["version"] == 8
    assert result["labels"] == ["smoke", "status:auto", "status:rev"]


def test_autotest_metadata_sync_reports_a_partial_write_as_confirmed():
    write_error = service_module.TestyError("upstream_error", "Testy request failed", retryable=True)
    client = StatefulCaseClient(
        primary_case(), PROJECT_LABELS, write_error=write_error, apply_on_error="labels"
    )
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    error = excinfo.value
    assert error.code == "upstream_error"
    assert error.retryable is True
    assert error.data["stage"] == "write"
    assert error.data["partial_mutation"] == "confirmed"
    assert client.puts == 1


def test_autotest_metadata_sync_reports_an_unreadable_reconciliation_as_possible():
    write_error = service_module.TestyError("upstream_error", "Testy request failed", retryable=True)
    client = StatefulCaseClient(
        primary_case(),
        PROJECT_LABELS,
        write_error=write_error,
        apply_on_error="none",
        reconcile_error=service_module.TestyError("upstream_error", "Testy request timed out", retryable=True),
    )
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    error = excinfo.value
    assert error.code == "upstream_error"
    assert error.data["stage"] == "write"
    assert error.data["partial_mutation"] == "possible"


def test_autotest_metadata_sync_reports_an_unchanged_case_after_a_lost_write_as_none():
    write_error = service_module.TestyError("upstream_error", "Testy request failed", retryable=True)
    client = StatefulCaseClient(primary_case(), PROJECT_LABELS, write_error=write_error, apply_on_error="none")
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True)

    assert excinfo.value.data["partial_mutation"] == "none"


def test_autotest_metadata_sync_surface_carries_no_upstream_secret_detail(monkeypatch):
    monkeypatch.setenv("TESTY_PASSWORD", "hunter2")
    secret = '{"password": "hunter2", "api_token": "sekrit"}'
    write_error = service_module.TestyError(
        "upstream_error",
        "Testy request failed",
        retryable=True,
        data={"upstream_detail": secret},
    )
    client = StatefulCaseClient(
        primary_case(),
        PROJECT_LABELS,
        write_error=write_error,
        apply_on_error="none",
        reconcile_error=service_module.TestyError(
            "upstream_error", "Testy request timed out", retryable=True, data={"upstream_detail": secret}
        ),
    )
    server = server_module.build_server(lambda: service_module.TestyService(client))

    result = invoke(
        server,
        "testy_autotest_metadata_sync",
        {"case_id": 7, "auto_name": "test_search_by_country", "replace_status_new": True},
    )

    assert result.is_error is True
    body = result.structured_content
    assert body["code"] == "upstream_error"
    assert body["data"] == {
        "status": "blocked",
        "case_id": 7,
        "stage": "write",
        "partial_mutation": "possible",
    }
    assert "hunter2" not in json.dumps(body, ensure_ascii=False)
    assert "sekrit" not in json.dumps(body, ensure_ascii=False)
    assert "hunter2" not in result.content[0].text
    error = McpError.from_body(body)
    assert "hunter2" not in str(error)
    assert "sekrit" not in error.data.__repr__()


def test_public_client_maps_autotest_metadata_sync_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.autotest_metadata_sync(7, "test_search_by_country", replace_status_new=True) == {
        "status": "verified"
    }
    assert captured == {
        "name": "testy_autotest_metadata_sync",
        "arguments": {"case_id": 7, "auto_name": "test_search_by_country", "replace_status_new": True},
    }


def test_autotest_metadata_sync_catalog_entry_and_capability():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    by_name = {tool.name: tool for tool in tools}
    tool = by_name["testy_autotest_metadata_sync"]

    assert tool.input_schema["required"] == ["case_id", "auto_name", "replace_status_new"]
    assert tool.input_schema["additionalProperties"] is False
    assert tool.input_schema["properties"]["case_id"]["minimum"] == 1
    assert tool.input_schema["properties"]["auto_name"]["minLength"] == 1
    assert tool.input_schema["properties"]["replace_status_new"]["type"] == "boolean"
    assert tool.annotations.idempotent_hint is True
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.read_only_hint is False

    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()
    assert "autotest_metadata_sync" in capabilities["case"]


def sample_schema_value(schema):
    """Возвращает валидное значение для объявленной схемы аргумента MCP-инструмента"""

    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "oneOf" in schema:
        return sample_schema_value(schema["oneOf"][0])
    declared = schema.get("type")
    if isinstance(declared, list):
        declared = next(item for item in declared if item != "null")
    if declared in {"integer", "number"}:
        return schema.get("minimum", 1)
    if declared == "string":
        return "x" * max(schema.get("minLength", 1), 1)
    if declared == "boolean":
        return False
    if declared == "array":
        return [copy.deepcopy(sample_schema_value(schema["items"])) for _ in range(schema.get("minItems", 0))]
    if declared == "object":
        return {name: sample_schema_value(child) for name, child in schema.get("properties", {}).items()}
    return None


class PermissiveService:
    """Отвечает на любой предметный вызов, чтобы проверить связку каталога и dispatch"""

    def __init__(self) -> None:
        self.client = type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()

    def capabilities(self):
        return {"case": ["get"]}

    def resolve_case_to_plan_test(self, *_arguments, **_keywords):
        return 7

    def __getattr__(self, name):
        def respond(*_arguments, **_keywords):
            return {"status": "ok"}

        return respond

    def close(self):
        pass


def test_tool_catalog_dispatches_every_declared_schema(monkeypatch, tmp_path):
    """Каждый объявленный инструмент проходит свою схему и доходит до предметного вызова"""

    monkeypatch.setenv("TESTY_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))
    monkeypatch.delenv("TESTY_ACCOUNT", raising=False)
    server = server_module.build_server(PermissiveService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    assert len({tool.name for tool in tools}) == len(tools)
    failures = []
    for tool in tools:
        arguments = {
            name: sample_schema_value(tool.input_schema["properties"][name])
            for name in tool.input_schema["required"]
        }
        if tool.name == "testy_review_bundle":
            arguments = {"plan_test_id": 7}
        if tool.name == "testy_account_use":
            continue
        result = invoke(server, tool.name, arguments)
        body = result.structured_content
        if result.is_error or body.get("code") in {"unsupported", "validation_error", "upstream_error"}:
            failures.append((tool.name, body.get("code"), body.get("message")))
    assert failures == []


def test_account_use_dispatch_reaches_account_switch(monkeypatch, tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": [
        {"alias": "qa", "url": "https://testy.example", "project_id": 13, "token": "test-token"}
    ]}), encoding="utf-8")
    monkeypatch.setenv("TESTY_ACCOUNTS_FILE", str(path))
    calls = []

    def request(client, method, url, **kwargs):
        calls.append((client.config.account, method, url))
        return {"username": "alice"}

    monkeypatch.setattr(transport_module.TestyClient, "request", request)
    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    try:
        server = server_module.build_server(lambda: service)
        result = invoke(server, "testy_account_use", {"alias": "qa"})
        assert calls == [("qa", "GET", endpoints_module.TestyApiEndpoints.users_me)]
        assert result.structured_content["data"]["username"] == "alice"
        assert result.structured_content["meta"]["account"] == "qa"
        assert service.client.config.account == "qa"
    finally:
        service.close()


def test_write_schemas_expose_declared_fields_and_validate_required_values():
    server = server_module.build_server(PermissiveService, profile="full")
    tools = {tool.name: tool for tool in asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools}
    expected = {
        "testy_case_create": ({"name", "project", "suite", "is_steps", "steps", "setup", "description", "attributes", "labels"}, ["name", "suite"]),
        "testy_plan_create": ({"name", "project", "started_at", "due_date", "parent", "description", "parameters"}, ["name", "project", "started_at", "due_date"]),
        "testy_suite_create": ({"name", "project", "parent", "description"}, ["name", "project"]),
        "testy_parameter_create": ({"data", "group_name", "project"}, ["data", "group_name"]),
    }
    for name, (properties, required) in expected.items():
        payload_schema = tools[name].input_schema["properties"]["payload"]
        assert properties <= set(payload_schema["properties"])
        assert payload_schema["required"] == required

    case_payload = tools["testy_case_create"].input_schema["properties"]["payload"]
    assert case_payload["additionalProperties"] is True
    assert tools["testy_plan_create"].input_schema["properties"]["payload"]["properties"]["started_at"]["description"]

    patch_properties = {
        "testy_case_update": {"name", "description", "setup", "scenario", "expected", "teardown", "estimate", "attributes", "labels", "steps", "step_patches"},
        "testy_status_update": {"name", "color"},
        "testy_label_update": {"name", "color"},
        "testy_parameter_update": {"data", "group_name"},
        "testy_result_update": {"status", "comment", "steps_results"},
    }
    for name, properties in patch_properties.items():
        patch_schema = tools[name].input_schema["properties"]["patch"]
        assert properties <= set(patch_schema["properties"])
        assert patch_schema["additionalProperties"] is False

    valid = {
        "testy_case_create": {"payload": {"name": "case", "suite": 1, "future": True}},
        "testy_plan_create": {
            "payload": {
                "name": "plan",
                "project": 13,
                "started_at": "2026-01-01T00:00:00Z",
                "due_date": "2026-01-02T00:00:00Z",
            }
        },
        "testy_suite_create": {"payload": {"name": "suite", "project": 13}},
        "testy_parameter_create": {"payload": {"data": "{}", "group_name": "group"}},
        "testy_case_update": {"case_id": 1, "patch": {"attributes": {}}, "expected_version": 1},
        "testy_status_update": {"status_id": 1, "patch": {"name": "status"}},
        "testy_label_update": {"label_id": 1, "patch": {"color": "#fff"}},
        "testy_parameter_update": {"parameter_id": 1, "patch": {"data": "{}"}},
        "testy_result_update": {"result_id": 1, "patch": {"status": "Passed"}},
    }
    for name, arguments in valid.items():
        result = invoke(server, name, arguments)
        assert result.is_error is False, (name, result.structured_content)
        invalid = copy.deepcopy(arguments)
        if "payload" in invalid:
            del invalid["payload"][expected.get(name, ({"name"}, ["name"]))[1][0]]
        else:
            del invalid["patch"]
        rejected = invoke(server, name, invalid)
        assert rejected.is_error is True
        assert rejected.structured_content["code"] == "validation_error"

    unknown = invoke(server, "testy_case_update", {"case_id": 1, "patch": {"unknown": True}, "expected_version": 1})
    assert unknown.is_error is True
    assert unknown.structured_content["code"] == "validation_error"



class StatusSetClient:
    """Имитирует Testy: запись плана, словарь статусов проекта и изменяемые результаты"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self, results=(), statuses=None, mismatch=False):
        self.results = {int(item["id"]): dict(item) for item in results}
        self.statuses = list(
            statuses if statuses is not None else [{"id": 1, "name": "Passed"}, {"id": 2, "name": "Failed"}]
        )
        self.mismatch = mismatch
        self.calls = []

    @staticmethod
    def _identifier(path):
        return int(str(path).rstrip("/").rsplit("/", 1)[-1])

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, operation))
        if operation == "plan_test_get":
            return {"id": 9, "project": 13, "case": 51}
        if operation == "case_get":
            return {"id": 51, "steps": [{"id": 17}, {"id": 23}]}
        if operation == "result_get":
            return dict(self.results[self._identifier(path)])
        if operation == "result_create":
            result_id = max(self.results, default=0) + 1
            self.results[result_id] = {
                "id": result_id,
                "test": json["test"],
                "project": 13,
                "status": 2 if self.mismatch else json["status"],
                "comment": json.get("comment"),
            }
            if "steps_results" in json:
                self.results[result_id]["steps_results"] = [
                    {"id": index, **step} for index, step in enumerate(json["steps_results"], 71)
                ]
            return {"id": result_id}
        if operation == "result_update":
            target = self.results[self._identifier(path)]
            target.update({key: 2 if self.mismatch and key == "status" else value for key, value in json.items()})
            return dict(target)
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, page, page_size=None, params=None, operation=None):
        if operation == "status_list":
            return {"results": [dict(item) for item in self.statuses], "next_page": None}
        if operation == "result_list":
            items = [dict(item) for item in self.results.values() if item["test"] == params["test"]]
            return {"results": items, "next_page": None}
        raise AssertionError(f"unexpected paginate {operation}")


@pytest.mark.parametrize("tool,arguments,existing", [
    ("testy_result_create", {"plan_test_id": 9, "status": "Passed"}, False),
    ("testy_result_update", {"result_id": 1, "patch": {"status": 1}, "expected_version": 3}, True),
    ("testy_plan_test_status_set", {"plan_test_id": 9, "status": "Passed"}, False),
    ("testy_plan_test_status_set", {"plan_test_id": 9, "status": "Passed"}, True),
])
@pytest.mark.parametrize("include_steps", [True, False])
def test_status_scope_question_and_explicit_choice(tool, arguments, existing, include_steps):
    steps = [{"id": 71, "step": 17, "status": 2}, {"id": 72, "step": 23, "status": None}]
    result = {"id": 1, "test": 9, "project": 13, "version": 3, "status": 2, "steps_results": steps}
    client = StatusSetClient([result] if existing else [])
    server = server_module.build_server(lambda: service_module.TestyService(client))
    question = invoke(server, tool, arguments).structured_content
    assert question["code"] == "needs_confirmation"
    assert question["message"].endswith("Проставить статус тесткейсу и всем шагам внутри?")
    assert question["data"]["choices"] == {"Кейсу и всем шагам": True, "Только тесткейсу": False}
    assert "Отмена" in question["data"]["cancel"]
    for empty in (None, "", "cancel"):
        refused = invoke(server, tool, {**arguments, "apply_to_steps": empty})
        assert refused.structured_content["code"] == "validation_error"
    assert all(method == "GET" for method, _ in client.calls)
    answer = invoke(server, tool, {**arguments, "apply_to_steps": include_steps})
    assert not answer.is_error, answer.structured_content
    assert [method for method, _ in client.calls if method != "GET"] == ["PATCH" if existing else "POST"]
    assert client.results[1]["status"] == 1
    if include_steps:
        assert client.results[1]["steps_results"] == [{**row, "status": 1} for row in steps]
    elif existing:
        assert client.results[1]["steps_results"] == steps
    else:
        assert "steps_results" not in client.results[1]


def test_status_scope_guards_and_same_status_step_repair():
    client = StatusSetClient()
    service = service_module.TestyService(client)
    args = {"plan_test_id": 9, "status": "Passed"}
    read = server_module.build_server(lambda: service, access="read")
    assert invoke(read, "testy_plan_test_status_set", args).structured_content["code"] == "read_only"
    assert not client.calls
    server = server_module.build_server(lambda: service)
    steps = [{"step": 17, "status": 2}, {"step": 23, "status": 1}]
    created = invoke(server, "testy_result_create", {**args, "steps_results": steps})
    assert not created.is_error
    client.results[1]["version"] = 3
    update = {"result_id": 1, "patch": {"status": 2}, "expected_version": 2}
    assert invoke(server, "testy_result_update", update).structured_content["code"] == "conflict"
    assert invoke(server, "testy_result_update", {"result_id": 1, "patch": {"comment": "ok"}}).is_error is False
    assert client.results[1]["steps_results"][0]["status"] == 2
    repair = invoke(server, "testy_plan_test_status_set", {**args, "apply_to_steps": True})
    assert repair.structured_content["data"]["changed_fields"] == ["steps_results"]
    assert client.results[1]["steps_results"][0]["status"] == 1
    assert service.plan_test_status_set(9, 1, apply_to_steps=True)["status"] == "no_change"


def test_status_scope_refuses_missing_step_ids_and_detects_ignored_step_updates():
    row = {"id": 71, "step": 17, "status": 2}
    client = StatusSetClient([{"test": 9, "project": 13, "status": 2, "id": 1, "steps_results": []}])
    service = service_module.TestyService(client)
    with pytest.raises(service_module.TestyError, match="no step result IDs"):
        service.result_update(1, {"status": 1}, apply_to_steps=True)
    assert client.results[1]["status"] == 2
    client.results[1]["steps_results"] = [row]
    original = client.request

    def ignore_steps(method, path, **kwargs):
        if method == "PATCH":
            kwargs["json"] = {"status": kwargs["json"]["status"]}
        return original(method, path, **kwargs)

    client.request = ignore_steps
    with pytest.raises(service_module.TestyError, match="verification_failed"):
        service.plan_test_status_set(9, 1, apply_to_steps=True)


def test_plan_test_status_set_creates_a_result_and_verifies_it():
    client = StatusSetClient()
    service = service_module.TestyService(client)

    result = service.plan_test_status_set(9, "Passed", comment="done", apply_to_steps=False)

    assert result["status"] == "verified"
    assert result["plan_test_id"] == 9
    assert result["status_id"] == 1
    assert result["status_name"] == "Passed"
    assert result["previous_status"] is None
    assert result["changed_fields"] == ["status", "comment"]
    assert result["proof"] == "plan status proof: plan_test=9; status=Passed; result=1"
    assert ("POST", "result_create") in client.calls
    assert all(operation != "result_update" for _, operation in client.calls)
    assert client.results[1]["comment"] == "done"


def test_plan_test_status_set_dry_run_reports_the_action_without_writing():
    client = StatusSetClient([{"id": 4, "test": 9, "project": 13, "status": 2}])
    service = service_module.TestyService(client)

    result = service.plan_test_status_set(9, "Passed", dry_run=True)

    assert result["status"] == "dry_run"
    assert result["action"] == "update"
    assert result["result_id"] == 4
    assert result["previous_status"] == 2
    assert client.results[4]["status"] == 2
    assert all(operation not in {"result_create", "result_update"} for _, operation in client.calls)


def test_plan_test_status_set_repeat_is_idempotent():
    client = StatusSetClient()
    service = service_module.TestyService(client)

    created = service.plan_test_status_set(9, "Passed", apply_to_steps=False)
    repeated = service.plan_test_status_set(9, "Passed")

    assert created["status"] == "verified"
    assert repeated["status"] == "no_change"
    assert repeated["result_id"] == created["result_id"]
    assert len(client.results) == 1
    assert sum(1 for _, operation in client.calls if operation == "result_create") == 1


def test_plan_test_status_set_rejects_an_unknown_status_with_the_available_names():
    client = StatusSetClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as error:
        service.plan_test_status_set(9, "Retest")

    assert error.value.code == "validation_error"
    assert "Available: Failed, Passed" in str(error.value)
    assert client.results == {}


def test_plan_test_status_set_reports_a_verification_mismatch():
    client = StatusSetClient(mismatch=True)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as error:
        service.plan_test_status_set(9, "Passed", apply_to_steps=False)

    assert error.value.code == "verification_failed"
    assert error.value.retryable is False
    assert str(error.value) == (
        "[verification_failed/plan_test_status_set] Testy did not confirm the requested result status"
    )
    assert error.value.data == {
        "verification_status": "mismatch",
        "result_id": 1,
        "expected_status": 1,
        "observed_status": 2,
        "expected_comment": False,
        "observed_comment": None,
        "stage": "verification",
        "partial_mutation": "possible",
    }

def test_result_read_publishes_version_for_safe_delete():
    class VersionedResultClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.deleted = False

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "result_get":
                if self.deleted:
                    raise service_module.TestyError("not_found", "gone", operation=operation)
                return {"id": 7, "current_version": 3}
            if operation == "result_delete":
                self.deleted = True
                return None
            raise AssertionError(f"unexpected operation {operation}")

    service = service_module.TestyService(VersionedResultClient())

    assert service.result_get(7)["version"] == 3
    result = service.result_delete(7, expected_version=3, confirmation="7")

    assert result["verification_status"] == "verified"
    assert result["before"]["version"] == 3

def test_plan_test_status_set_catalog_entry_and_capability():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    tool = next(item for item in tools if item.name == "testy_plan_test_status_set")

    assert tool.input_schema["required"] == ["plan_test_id", "status"]
    assert tool.input_schema["additionalProperties"] is False
    assert tool.input_schema["properties"]["plan_test_id"]["minimum"] == 1
    assert tool.input_schema["properties"]["status"]["type"] == ["string", "integer"]
    assert tool.annotations.idempotent_hint is True
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.open_world_hint is False

    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()
    assert "status_set" in capabilities["plan_test"]


def test_public_client_maps_plan_test_status_set_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.plan_test_status_set(9, "Passed", comment="done") == {"status": "verified"}
    assert captured == {
        "name": "testy_plan_test_status_set",
        "arguments": {"plan_test_id": 9, "status": "Passed", "comment": "done"},
    }

    client.plan_test_status_set(9, 1, dry_run=True)
    assert captured == {
        "name": "testy_plan_test_status_set",
        "arguments": {"plan_test_id": 9, "status": 1, "dry_run": True},
    }


@pytest.mark.parametrize(
    ("case_factory", "project_labels", "manual_name", "reviewed_name", "expected_labels", "expected_ids"),
    [
        (primary_case, PROJECT_LABELS, "status:new", "status:rev", ["smoke", "status:rev"], {2, 4}),
        (current_case, CURRENT_PROJECT_LABELS, "new", "rev", ["rev", "smoke"], {52, 53}),
    ],
)
def test_case_review_finish_removes_manual_role_and_adds_reviewed_role(
    case_factory, project_labels, manual_name, reviewed_name, expected_labels, expected_ids
):
    client = StatefulCaseClient(case_factory(), project_labels)
    service = service_module.TestyService(client)

    result = service.case_review_finish(7, expected_version=7)

    assert result["status"] == "verified"
    assert result["case_id"] == 7
    assert result["removed"] == [manual_name]
    assert result["added"] == [reviewed_name]
    assert result["labels"] == expected_labels
    assert result["changed_fields"] == ["labels"]
    assert result["proof"].startswith(
        f"review finish proof: case=7; labels={','.join(expected_labels)}; version="
    )
    assert {item["id"] for item in client.case["labels"]} == expected_ids
    assert client.puts == 1


@pytest.mark.parametrize(
    ("case_factory", "project_labels", "case_labels", "expected_labels"),
    [
        (primary_case, PROJECT_LABELS, [{"id": 2, "name": "smoke"}, {"id": 4, "name": "status:rev"}], ["smoke", "status:rev"]),
        (current_case, CURRENT_PROJECT_LABELS, [{"id": 52, "name": "smoke"}, {"id": 53, "name": "rev"}], ["rev", "smoke"]),
    ],
)
def test_case_review_finish_repeat_is_no_change(case_factory, project_labels, case_labels, expected_labels):
    case = case_factory(labels=case_labels)
    client = StatefulCaseClient(case, project_labels)
    service = service_module.TestyService(client)

    result = service.case_review_finish(7, expected_version=7)

    assert result["status"] == "no_change"
    assert result["removed"] == []
    assert result["added"] == []
    assert result["labels"] == expected_labels
    assert client.puts == 0


@pytest.mark.parametrize(
    ("case_factory", "project_labels", "manual_name", "reviewed_name", "labels_before", "labels_after"),
    [
        (primary_case, PROJECT_LABELS, "status:new", "status:rev", ["smoke", "status:new"], ["smoke", "status:rev"]),
        (current_case, CURRENT_PROJECT_LABELS, "new", "rev", ["new", "smoke"], ["rev", "smoke"]),
    ],
)
def test_case_review_finish_dry_run_reports_the_transition_without_writing(
    case_factory, project_labels, manual_name, reviewed_name, labels_before, labels_after
):
    client = StatefulCaseClient(case_factory(), project_labels)
    service = service_module.TestyService(client)

    result = service.case_review_finish(7, expected_version=7, dry_run=True)

    assert result["status"] == "dry_run"
    assert result["action"] == "update"
    assert result["removed"] == [manual_name]
    assert result["added"] == [reviewed_name]
    assert result["labels_before"] == labels_before
    assert result["labels_after"] == labels_after
    assert client.puts == 0



def test_case_review_finish_rejects_a_stale_version_without_writing():
    client = StatefulCaseClient(primary_case(), PROJECT_LABELS, drift_after_first_read=True)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.case_review_finish(7, expected_version=7)

    assert excinfo.value.code == "conflict"
    assert client.puts == 0


@pytest.mark.parametrize(
    ("case_factory", "project_labels"),
    [
        (primary_case, [item for item in PROJECT_LABELS if item["name"] != "status:rev"]),
        (current_case, [item for item in CURRENT_PROJECT_LABELS if item["name"] != "rev"]),
    ],
)
def test_case_review_finish_blocks_when_reviewed_role_is_missing_from_the_project(case_factory, project_labels):
    client = StatefulCaseClient(case_factory(), project_labels)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.case_review_finish(7, expected_version=7)

    error = excinfo.value
    assert error.code == "not_found"
    assert error.operation == "case_review_finish"
    assert error.data["role"] == "reviewed"
    assert error.data["matched_labels"] == []
    assert client.puts == 0


def test_case_review_finish_blocks_ambiguous_reviewed_role_without_put():
    labels = [*CURRENT_PROJECT_LABELS, {"id": 54, "name": "status:rev"}]
    client = StatefulCaseClient(current_case(), labels)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.case_review_finish(7, expected_version=7)

    error = excinfo.value
    assert error.code == "ambiguous"
    assert error.operation == "case_review_finish"
    assert error.data["role"] == "reviewed"
    assert {item["name"] for item in error.data["matched_labels"]} == {"rev", "status:rev"}
    assert client.puts == 0


def test_case_review_finish_reports_a_verification_mismatch():
    client = StatefulCaseClient(primary_case(), PROJECT_LABELS, drop_labels=True)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as excinfo:
        service.case_review_finish(7, expected_version=7)

    assert excinfo.value.code == "verification_failed"
    assert "did not confirm the review finish for case 7" in str(excinfo.value)


def test_case_review_finish_catalog_entry_and_capability():
    server = server_module.build_server(FakeService)
    tools = asyncio.run(server.get_request_handler("tools/list").handler(None, None)).tools
    tool = next(item for item in tools if item.name == "testy_case_review_finish")

    assert tool.input_schema["required"] == ["case_id", "expected_version"]
    assert tool.input_schema["additionalProperties"] is False
    assert tool.input_schema["properties"]["case_id"]["minimum"] == 1
    assert tool.input_schema["properties"]["expected_version"]["oneOf"] == [
        {"type": "string"},
        {"type": "integer"},
    ]
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.idempotent_hint is True
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.open_world_hint is False

    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()
    assert "review_finish" in capabilities["case"]


def test_public_client_maps_case_review_finish_arguments(monkeypatch):
    captured = {}

    def fake_call_tool(_self, name, arguments):
        captured.update(name=name, arguments=arguments)
        return {"status": "verified"}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    assert client.case_review_finish(7, expected_version=7) == {"status": "verified"}
    assert captured == {
        "name": "testy_case_review_finish",
        "arguments": {"case_id": 7, "expected_version": 7},
    }

    client.case_review_finish(7, expected_version="7", dry_run=True)
    assert captured == {
        "name": "testy_case_review_finish",
        "arguments": {"case_id": 7, "expected_version": "7", "dry_run": True},
    }


class InstanceProbeClient:
    """Отвечает на зонды маршрутов и на системную статистику без сети"""

    config = type("Config", (), {"project_id": 13, "base_url": "https://example.invalid"})()

    def __init__(self, *, present, statistics=None):
        self.present = set(present)
        self.statistics = statistics
        self.probes = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.probes.append(path)
        if path == "/api/v2/system/statistics/":
            return self.statistics
        if path in self.present:
            raise transport_module.TestyError(
                "validation_error",
                "Testy rejected the request",
                operation=operation,
                status_code=400,
                data={"upstream_detail": "{}"},
            )
        raise transport_module.TestyError(
            "not_found", "Testy resource was not found", operation=operation, status_code=404
        )

    def close(self):
        pass


def fingerprint_paths():
    """Читает поставленный с пакетом route-fingerprint"""

    return json.loads(service_module.ROUTE_FINGERPRINT_PATH.read_text(encoding="utf-8"))


def test_shipped_route_fingerprint_matches_its_own_digest():
    """Хэш поставленного fingerprint пересчитывается из его же пар путь/наличие"""

    payload = fingerprint_paths()
    canonical = json.dumps(
        [[item["path"], item["expected_exists"]] for item in payload["paths"]],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert payload["sha256"] == "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert payload["ref"]
    assert any(item["expected_exists"] is False for item in payload["paths"])


def test_instance_info_confirms_a_matching_instance():
    """Все зонды совпали с fingerprint: инстанс подтверждён и version-поля нет"""

    payload = fingerprint_paths()
    expected = [item["path"] for item in payload["paths"] if item["expected_exists"]]
    client = InstanceProbeClient(present=expected, statistics={"cases_count": 10})
    service = service_module.TestyService(client)

    result = service.instance_info()

    assert result["route_fingerprint"]["match"] == "match"
    assert result["route_fingerprint"]["mismatches"] == []
    assert result["route_fingerprint"]["ref"] == payload["ref"]
    assert result["route_fingerprint"]["sha256"] == payload["sha256"]
    assert result["version_field"] is None
    assert result["base_url"] == "https://example.invalid"
    assert result["project_id"] == 13
    assert len(client.probes) == len(payload["paths"]) + 1


def test_instance_info_reports_a_missing_route_as_removed_drift():
    """Пропавший коллекционный маршрут — drift:removed с точной записью"""

    payload = fingerprint_paths()
    expected = [item["path"] for item in payload["paths"] if item["expected_exists"]]
    gone = expected[0]
    client = InstanceProbeClient(present=expected[1:])
    service = service_module.TestyService(client)

    result = service.instance_info()

    assert result["route_fingerprint"]["match"] == "drift:removed"
    assert result["route_fingerprint"]["mismatches"] == [
        {"path": gone, "expected_exists": True, "observed_exists": False}
    ]


def test_instance_info_reports_a_resolving_control_as_added_drift():
    """Контрольный отсутствующий маршрут, ответивший JSON, — drift:added"""

    payload = fingerprint_paths()
    expected = [item["path"] for item in payload["paths"] if item["expected_exists"]]
    client = InstanceProbeClient(present=[*expected, "/api/v2/plans/"])
    service = service_module.TestyService(client)

    result = service.instance_info()

    assert result["route_fingerprint"]["match"] == "drift:added"
    assert result["route_fingerprint"]["mismatches"] == [
        {"path": "/api/v2/plans/", "expected_exists": False, "observed_exists": True}
    ]


def test_instance_info_reads_a_version_like_field_when_the_instance_has_one():
    """Поле, похожее на версию, возвращается строкой ключ=значение"""

    payload = fingerprint_paths()
    expected = [item["path"] for item in payload["paths"] if item["expected_exists"]]
    client = InstanceProbeClient(present=expected, statistics={"projects_count": 15, "testy_version": "2.41.0"})
    service = service_module.TestyService(client)

    assert service.instance_info()["version_field"] == "testy_version=2.41.0"


def test_comment_get_reads_one_comment():
    """testy_comment_get отдаёт комментарий без списка"""

    client = RecordingClient()
    service = service_module.TestyService(client)

    result = service.comment_get(411)

    assert result["id"] == 411
    assert client.calls == [("GET", "/api/v2/comments/411/", None, "comment_get", None)]


def test_case_get_requests_a_displayed_version():
    """Версия кейса передаётся параметром запроса, а не отдельным чтением"""

    client = RecordingClient()
    service = service_module.TestyService(client)

    service.case_get(411, version=2)

    assert client.calls == [("GET", "/api/v2/cases/411/", None, "case_get", {"ver": 2})]


def test_public_client_maps_comment_get_instance_info_and_case_version(monkeypatch):
    """Публичные обёртки передают аргументы новых инструментов один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.comment_get(13)
    client.instance_info()
    client.case_get(7)
    client.case_get(7, version="2")

    assert captured == [
        ("testy_comment_get", {"comment_id": 13}),
        ("testy_instance_info", {}),
        ("testy_case_get", {"case_id": 7}),
        ("testy_case_get", {"case_id": 7, "version": "2"}),
    ]

def test_public_client_maps_plan_statuses_and_suite_list(monkeypatch):
    """Публичные обёртки changed MCP tools передают аргументы один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"results": []}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.plan_statuses(233)
    client.suite_list(project_id=13, page=2, page_size=50)

    assert captured == [
        ("testy_plan_statuses", {"plan_id": 233}),
        ("testy_suite_list", {"project_id": 13, "page": 2, "page_size": 50}),
    ]


def test_comment_get_and_instance_info_survive_the_mcp_dispatch():
    """Оба новых чтения доходят до сервиса через dispatch и объявлены закрытыми"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    for name in ("testy_comment_get", "testy_instance_info", "testy_case_get"):
        assert tools[name].annotations.read_only_hint is True
        assert tools[name].input_schema["additionalProperties"] is False
    assert "version" in tools["testy_case_get"].input_schema["properties"]
    assert tools["testy_case_get"].input_schema["required"] == ["case_id"]

    comment = invoke(
        server_module.build_server(lambda: service_module.TestyService(RecordingClient())),
        "testy_comment_get",
        {"comment_id": 411},
    )
    assert comment.is_error is False
    assert comment.structured_content["data"]["id"] == 411

    payload = fingerprint_paths()
    expected = [item["path"] for item in payload["paths"] if item["expected_exists"]]
    probe = InstanceProbeClient(present=expected, statistics={"cases_count": 6006})
    attested = invoke(
        server_module.build_server(lambda: service_module.TestyService(probe), profile="full"),
        "testy_instance_info",
        {},
    )
    assert attested.is_error is False
    data = attested.structured_content["data"]
    assert data["route_fingerprint"]["match"] == "match"
    assert data["route_fingerprint"]["sha256"] == payload["sha256"]


class ReadSurfaceClient:
    """Отвечает на новые чтения фиксированными формами без сети"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self):
        self.calls = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((operation, path, params))
        if operation in {"suite_union", "role_list", "group_list", "project_members"}:
            return {"count": 2, "results": [{"id": 1}, {"id": 2}]}
        return {"operation": operation}

    def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False):
        self.calls.append((operation, path, params))
        body = {"results": [{"id": 1}, {"id": 2}], "next_page": None}
        if include_total:
            body["total"] = 2
        return body

    def close(self):
        pass


def test_new_reads_hit_their_documented_routes():
    """23 новых чтения вызывают свои маршруты и параметры, включая обязательные фильтры"""

    client = ReadSurfaceClient()
    service = service_module.TestyService(client)

    assert service.plan_breadcrumbs(233) == {"operation": "plan_breadcrumbs"}
    assert service.plan_ancestors(233) == {"operation": "plan_ancestors"}
    assert service.plan_subtree(233) == {"operation": "plan_subtree"}
    service.plan_activity(233)
    service.plan_activity(233, statuses_only=True)
    service.plan_histogram(233, start_date="2026-01-01", end_date="2026-02-01")
    service.plan_statistics_project(project_id=13)
    service.plan_assignee_progress(project_id=13, parent=233, assignee=11)
    service.suite_breadcrumbs(741)
    service.suite_ancestors(741)
    service.suite_subtree(741)
    service.suite_plans(741)
    service.suite_union(project_id=13)
    service.suite_union(project_id=13, count_only=True)
    service.project_get(13)
    service.project_members(project_id=13)
    service.project_progress(13)
    service.user_get(35)
    service.label_get(1)
    service.role_list()
    service.role_get(1)
    service.role_permissions()
    service.group_list()
    service.group_get(2)
    service.case_search(search="country", project_id=13)

    assert client.calls[:3] == [
        ("plan_breadcrumbs", "/api/v2/testplans/233/breadcrumbs/", None),
        ("plan_ancestors", "/api/v2/testplans/233/ancestors/", None),
        ("plan_subtree", "/api/v2/testplans/233/descendants-tree/", None),
    ]
    assert ("plan_activity", "/api/v2/testplans/233/activity/", None) in client.calls
    assert ("plan_activity", "/api/v2/testplans/233/activity/statuses/", None) in client.calls
    assert ("plan_histogram", "/api/v2/testplans/233/histogram/", {"start_date": "2026-01-01", "end_date": "2026-02-01"}) in client.calls
    assert ("plan_statistics_project", "/api/v2/testplans/statistics/", {"project": 13}) in client.calls
    assert (
        "plan_assignee_progress",
        "/api/v2/testplans/assignee-progress/",
        {"project": 13, "parent": 233, "assignee": 11},
    ) in client.calls
    assert ("suite_subtree", "/api/v2/suites/741/descendants-tree/", None) in client.calls
    assert ("suite_plans", "/api/v2/suites/741/plans/", None) in client.calls
    assert ("project_members", "/api/v2/projects/13/members/", None) in client.calls
    assert ("role_permissions", "/api/v2/roles/permissions/", None) in client.calls
    assert ("case_search", "/api/v2/cases/search/", {"project": 13, "search": "country"}) in client.calls


def test_suite_union_count_is_read_from_the_union_response():
    """Число наборов берётся из ответа объединения, а не из отсутствующего маршрута"""

    client = ReadSurfaceClient()
    service = service_module.TestyService(client)

    assert service.suite_union(project_id=13, count_only=True) == {"project_id": 13, "count": 2}
    assert not any("union-count" in str(call) for call in client.calls)


def test_plan_tests_list_filters_and_ordering_are_local():
    """Статус, исполнитель, поиск и порядок записей применяются к разрешённому списку"""

    class RecordsClient:
        config = type("Config", (), {"project_id": 13, "page_size": 100})()

        def request(self, method, path, *, json=None, operation, params=None):
            if operation == "plan_get":
                return {"id": 233, "project": 13}
            if operation in {"status_list"}:
                return {"results": [{"id": 1, "name": "Passed"}], "next_page": None, "total": 1}
            return {"results": []}

        def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False, **_kwargs):
            return {
                "results": [
                    {"id": 3, "case": 9, "case_name": "beta", "name": "beta", "plan": 233, "status": 1, "assignee": 11},
                    {"id": 2, "case": 8, "case_name": "Alpha", "name": "Alpha", "plan": 233, "status": 1, "assignee": 12},
                    {"id": 1, "case": 7, "case_name": "gamma", "name": "gamma", "plan": 233, "status": 4, "assignee": 11},
                ],
                "next_page": None,
                "total": 3,
            }

        def close(self):
            pass

    service = service_module.TestyService(RecordsClient())

    assert [item["id"] for item in service.plan_tests_list(233, direct=True, assignee=11)["results"]] == [3, 1]
    assert [item["id"] for item in service.plan_tests_list(233, direct=True, search="alph")["results"]] == [2]
    assert [item["id"] for item in service.plan_tests_list(233, direct=True, ordering="name")["results"]] == [2, 3, 1]
    assert [item["id"] for item in service.plan_tests_list(233, direct=True, ordering="-name")["results"]] == [1, 3, 2]

    with pytest.raises(transport_module.TestyError) as raised:
        service.plan_tests_list(233, direct=True, ordering="name; drop")
    assert raised.value.code == "validation_error"


def test_case_list_server_search_uses_the_search_route():
    """search_backend=server уходит в серверный поиск и помечает ответ"""

    client = ReadSurfaceClient()
    service = service_module.TestyService(client)

    payload = service.case_list(search="ui", search_backend="server")

    assert payload["backend"] == "server"
    assert payload["next_page"] is None
    assert client.calls == [("case_search", "/api/v2/cases/search/", {"project": 13, "search": "ui"})]

    with pytest.raises(transport_module.TestyError) as raised:
        service.case_list(search="ui", search_backend="unknown")
    assert raised.value.code == "validation_error"


def test_public_client_maps_the_new_read_surface(monkeypatch):
    """Публичные обёртки передают аргументы всех новых чтений один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.plan_breadcrumbs(233)
    client.plan_ancestors(233)
    client.plan_subtree(233)
    client.plan_activity(233, statuses_only=True)
    client.plan_histogram(233, start_date="2026-01-01", end_date="2026-02-01")
    client.plan_statistics_project(13)
    client.plan_assignee_progress(project_id=13, parent=233, assignee=11)
    client.suite_breadcrumbs(741)
    client.suite_ancestors(741)
    client.suite_subtree(741)
    client.suite_plans(741)
    client.suite_union(project_id=13, count_only=True)
    client.project_get(13)
    client.project_members(13, page=2)
    client.project_progress(13)
    client.user_get(35)
    client.label_get(1)
    client.role_list(page=2, page_size=5)
    client.role_get(1)
    client.role_permissions()
    client.group_list()
    client.group_get(2)
    client.case_search("ui", project_id=13)
    client.plan_list(search="regress", parameter=7)
    client.plan_tests_list(233, status="Passed", assignee=11, search="a", ordering="-id")
    client.case_list(search="ui", search_backend="server")

    assert captured == [
        ("testy_plan_breadcrumbs", {"plan_id": 233}),
        ("testy_plan_ancestors", {"plan_id": 233}),
        ("testy_plan_subtree", {"plan_id": 233}),
        ("testy_plan_activity", {"plan_id": 233, "statuses_only": True}),
        ("testy_plan_histogram", {"plan_id": 233, "start_date": "2026-01-01", "end_date": "2026-02-01"}),
        ("testy_plan_statistics_project", {"project_id": 13}),
        ("testy_plan_assignee_progress", {"project_id": 13, "parent": 233, "assignee": 11}),
        ("testy_suite_breadcrumbs", {"suite_id": 741}),
        ("testy_suite_ancestors", {"suite_id": 741}),
        ("testy_suite_subtree", {"suite_id": 741}),
        ("testy_suite_plans", {"suite_id": 741}),
        ("testy_suite_union", {"project_id": 13, "count_only": True}),
        ("testy_project_get", {"project_id": 13}),
        ("testy_project_members", {"project_id": 13, "page": 2, "page_size": 100}),
        ("testy_project_progress", {"project_id": 13}),
        ("testy_user_get", {"user_id": 35}),
        ("testy_label_get", {"label_id": 1}),
        ("testy_role_list", {"page": 2, "page_size": 5}),
        ("testy_role_get", {"role_id": 1}),
        ("testy_role_permissions", {}),
        ("testy_group_list", {"page": 1, "page_size": 100}),
        ("testy_group_get", {"group_id": 2}),
        ("testy_case_search", {"search": "ui", "project_id": 13}),
        ("testy_plan_list", {"page": 1, "page_size": 100, "search": "regress", "parameter": 7}),
        (
            "testy_plan_tests_list",
            {"plan_id": 233, "page": 1, "page_size": 100, "status": "Passed", "assignee": 11, "search": "a", "ordering": "-id"},
        ),
        ("testy_case_list", {"page": 1, "page_size": 100, "is_archive": False, "search": "ui", "search_backend": "server"}),
    ]


def test_extended_lists_forward_their_new_filters_through_the_catalog():
    """testy_plan_list, testy_plan_tests_list и testy_case_list доходят с новыми фильтрами"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    assert "search" in tools["testy_plan_list"].input_schema["properties"]
    assert "parameter" in tools["testy_plan_list"].input_schema["properties"]
    assert {"status", "assignee", "search", "ordering"} <= set(tools["testy_plan_tests_list"].input_schema["properties"])
    assert tools["testy_case_list"].input_schema["properties"]["search_backend"]["enum"] == ["local", "server"]

    client = ReadSurfaceClient()
    service = service_module.TestyService(client)
    server = server_module.build_server(lambda: service)

    plan = invoke(server, "testy_plan_list", {"project_id": 13, "search": "regress", "parameter": 7})
    assert plan.is_error is False
    records = invoke(server, "testy_plan_tests_list", {"plan_id": 233, "project_id": 13, "ordering": "-id"})
    assert records.is_error is False
    cases = invoke(server, "testy_case_list", {"search": "ui", "search_backend": "server"})
    assert cases.is_error is False
    assert cases.structured_content["data"]["backend"] == "server"


def test_every_new_read_tool_is_declared_read_only_and_closed():
    """Новые чтения объявлены read-only, закрытыми и различаются по обязательным аргументам"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    for name in (
        "testy_plan_breadcrumbs",
        "testy_plan_ancestors",
        "testy_plan_subtree",
        "testy_plan_activity",
        "testy_plan_histogram",
        "testy_plan_statistics_project",
        "testy_plan_assignee_progress",
        "testy_suite_breadcrumbs",
        "testy_suite_ancestors",
        "testy_suite_subtree",
        "testy_suite_plans",
        "testy_suite_union",
        "testy_project_get",
        "testy_project_members",
        "testy_project_progress",
        "testy_user_get",
        "testy_label_get",
        "testy_role_list",
        "testy_role_get",
        "testy_role_permissions",
        "testy_group_list",
        "testy_group_get",
        "testy_case_search",
    ):
        tool = tools[name]
        assert tool.annotations.read_only_hint is True
        assert tool.input_schema["additionalProperties"] is False
    assert tools["testy_plan_histogram"].input_schema["required"] == ["plan_id", "start_date", "end_date"]
    assert tools["testy_plan_assignee_progress"].input_schema["required"] == ["project_id", "parent", "assignee"]
    assert tools["testy_suite_union"].input_schema["required"] == []
    assert tools["testy_case_search"].input_schema["required"] == ["search"]


class RunRecordingClient:
    """Ведёт прогоны проекта как upstream: список, создание, переименование и слияние"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, *, runs=None, default_only=True):
        self.runs = {int(run["id"]): dict(run) for run in (runs or [])}
        self.default_only = default_only
        self.calls = []

    @staticmethod
    def _run_id(path: str) -> int:
        """Возвращает id прогона из пути /api/v2/testrun/{id}/..."""

        return int(path.strip("/").split("/")[3])

    def _page(self, params):
        runs = list(self.runs.values())
        if params.get("default_only"):
            runs = runs[:1]
        return {"results": runs, "next_page": None, "total": len(runs)}

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if method == "GET" and path == "/api/v2/testrun/":
            return {"id": 5, "name": "created", "project": 13}
        if method == "POST" and path == "/api/v2/testrun/":
            run_id = max(self.runs, default=0) + 1
            self.runs[run_id] = {"id": run_id, "name": json["name"], "project": 13, "tests_count": 0}
            return dict(self.runs[run_id])
        if path.endswith("/delete/preview/") or path.endswith("/remove-tests-preview/"):
            return [{"id": 1, "name": "test"}]
        if method == "POST" and path.endswith("/remove-tests/"):
            run = self.runs[self._run_id(path)]
            run["tests_count"] = max(0, run["tests_count"] - 1)
            return None
        if method == "POST" and path.endswith("/rename/"):
            run_id = self._run_id(path)
            self.runs[run_id]["name"] = json["name"]
            return dict(self.runs[run_id])
        if method == "POST" and path.endswith("/add-tests/"):
            self.runs[self._run_id(path)]["tests_count"] += 1
            return dict(self.runs[self._run_id(path)])
        if method == "DELETE" and path.startswith("/api/v2/testrun/"):
            self.runs.pop(self._run_id(path), None)
            return None
        if method == "GET" and path.startswith("/api/v2/testrun/"):
            run_id = self._run_id(path)
            if run_id not in self.runs:
                raise transport_module.TestyError(
                    "not_found", "Testy resource was not found", operation=operation, status_code=404
                )
            return dict(self.runs[run_id])
        return {"results": []}

    def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False, **_kwargs):
        self.calls.append(("GET", path, None, operation, params))
        body = self._page(params or {})
        if include_total:
            body["total"] = len(body["results"])
        return body

    def close(self):
        pass


def test_test_run_surface_reads_writes_and_verifies():
    """Прогоны: список, чтение, создание с проверкой имени, переименование и удаление"""

    client = RunRecordingClient(runs=[{"id": 5, "name": "default", "project": 13, "tests_count": 3}])
    service = service_module.TestyService(client)

    listed = service.test_run_list(plan_id=233, test_id=16351)
    assert listed["total"] == 1
    assert ("GET", "/api/v2/testrun/", None, "test_run_list", {"project": 13, "plan": 233, "test": 16351}) in client.calls

    assert service.test_run_get(5)["name"] == "default"

    with pytest.raises(transport_module.TestyError) as conflict:
        service.test_run_create({"name": "default", "project": 13})
    assert conflict.value.code == "conflict"

    created = service.test_run_create({"name": "created", "project": 13})
    assert created["verification_status"] == "verified"
    assert created["after"]["name"] == "created"

    renamed = service.test_run_rename(6, "renamed", expected_name="created")
    assert renamed["verification_status"] == "verified"
    assert renamed["name"] == "renamed"

    with pytest.raises(transport_module.TestyError) as stale:
        service.test_run_rename(6, "again", expected_name="created")
    assert stale.value.code == "conflict"


def test_test_run_add_and_remove_tests_verify_the_count():
    """Добавление и снятие тестов сверяют счётчик прогона и требуют подтверждения"""

    client = RunRecordingClient(runs=[{"id": 5, "name": "run", "project": 13, "tests_count": 2}])
    service = service_module.TestyService(client)

    added = service.test_run_add_tests(5, {"select_all": True}, expected_tests_count=2, confirmation="5")
    assert added["verification_status"] == "verified"
    assert added["tests_count_before"] == 2 and added["tests_count_after"] == 3

    with pytest.raises(transport_module.TestyError) as mismatch:
        service.test_run_add_tests(5, {"select_all": True}, expected_tests_count=99, confirmation="5")
    assert mismatch.value.code == "conflict"

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.test_run_add_tests(5, {"select_all": True}, expected_tests_count=3, confirmation="4")
    assert wrong_confirmation.value.code == "validation_error"

    preview = service.test_run_remove_tests(5, {"included_tests": [1]}, expected_tests_count=3, dry_run=True)
    assert preview["verification_status"] == "dry_run"
    assert preview["preview"] == [{"id": 1, "name": "test"}]

    removed = service.test_run_remove_tests(
        5, {"included_tests": [1]}, expected_tests_count=3, dry_run=False, confirmation="5"
    )
    assert removed["verification_status"] == "verified"

    with pytest.raises(transport_module.TestyError) as empty_selection:
        service.test_run_remove_tests(5, {}, expected_tests_count=3, dry_run=True)
    assert empty_selection.value.code == "validation_error"


def test_test_run_delete_refuses_the_default_run_and_verifies_removal():
    """Удаление прогона отвергает прогон по умолчанию и подтверждает исчезновение"""

    client = RunRecordingClient(
        runs=[{"id": 5, "name": "default", "project": 13, "tests_count": 2}, {"id": 6, "name": "extra", "project": 13}]
    )
    service = service_module.TestyService(client)

    with pytest.raises(transport_module.TestyError) as refused:
        service.test_run_delete(5, dry_run=False, confirmation="5")
    assert refused.value.code == "conflict"

    preview = service.test_run_delete(6, dry_run=True)
    assert preview == {"id": 6, "dry_run": True, "preview": [{"id": 1, "name": "test"}], "verification_status": "dry_run"}

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.test_run_delete(6, dry_run=False, confirmation="5")
    assert wrong_confirmation.value.code == "validation_error"

    removed = service.test_run_delete(6, dry_run=False, confirmation="6")
    assert removed["verification_status"] == "verified"


def test_test_run_rename_merge_reports_partial_mutation():
    """Слияние при конфликте имён возвращает partial_mutation и цель слияния"""

    client = RunRecordingClient(runs=[{"id": 5, "name": "target", "project": 13}, {"id": 6, "name": "source", "project": 13}])

    def rename_with_merge(method, path, *, json=None, operation, params=None):
        """Сливает исходный прогон в целевой: после вызова исходный id исчезает"""

        if method == "POST" and path.endswith("/rename/"):
            client.calls.append((method, path, json, operation, params))
            client.runs.pop(RunRecordingClient._run_id(path), None)
            return dict(client.runs[5])
        return RunRecordingClient.request(client, method, path, json=json, operation=operation, params=params)

    client.request = rename_with_merge
    service = service_module.TestyService(client)

    merged = service.test_run_rename(6, "target", expected_name="source", merge_on_conflict=True)
    assert merged["verification_status"] == "partial_mutation"
    assert merged["merged_into"] == 5


def test_public_client_maps_the_test_run_surface(monkeypatch):
    """Публичные обёртки прогонов передают аргументы один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.test_run_list(project_id=13, plan_id=233, test_id=16351, add_tests_count=True)
    client.test_run_get(5)
    client.test_run_create({"name": "run"})
    client.test_run_rename(5, "renamed", expected_name="run", merge_on_conflict=True, plan_id=233)
    client.test_run_add_tests(5, {"select_all": True}, expected_tests_count=2, confirmation="5")
    client.test_run_remove_tests(5, {"included_tests": [1]}, expected_tests_count=3, dry_run=True)
    client.test_run_delete(5, dry_run=True)
    client.result_list(16351, test_run_id=5)

    assert captured == [
        ("testy_test_run_list", {"page": 1, "page_size": 100, "project_id": 13, "plan_id": 233, "test_id": 16351, "add_tests_count": True}),
        ("testy_test_run_get", {"run_id": 5}),
        ("testy_test_run_create", {"payload": {"name": "run"}}),
        (
            "testy_test_run_rename",
            {"run_id": 5, "name": "renamed", "expected_name": "run", "merge_on_conflict": True, "plan_id": 233},
        ),
        (
            "testy_test_run_add_tests",
            {"run_id": 5, "payload": {"select_all": True}, "expected_tests_count": 2, "confirmation": "5"},
        ),
        (
            "testy_test_run_remove_tests",
            {"run_id": 5, "payload": {"included_tests": [1]}, "expected_tests_count": 3, "dry_run": True},
        ),
        ("testy_test_run_delete", {"run_id": 5, "dry_run": True}),
        ("testy_result_list", {"test_id": 16351, "page": 1, "page_size": 100, "test_run_id": 5}),
    ]


def test_test_run_tools_are_declared_after_the_read_surface():
    """Инструменты прогонов объявлены read-only либо destructive по смыслу операции"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    for name in ("testy_test_run_list", "testy_test_run_get"):
        assert tools[name].annotations.read_only_hint is True
        assert tools[name].input_schema["additionalProperties"] is False
    for name in (
        "testy_test_run_create",
        "testy_test_run_rename",
        "testy_test_run_add_tests",
        "testy_test_run_remove_tests",
        "testy_test_run_delete",
    ):
        assert tools[name].annotations.read_only_hint is False
    assert tools["testy_test_run_delete"].annotations.destructive_hint is True
    assert tools["testy_test_run_remove_tests"].input_schema["required"] == [
        "run_id",
        "payload",
        "expected_tests_count",
        "dry_run",
    ]
    assert "test_run" in service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()


class BulkClient:
    """Отвечает как upstream на массовые операции с кейсами, наборами и записями плана"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, *, plan_cases=None, archived=(), copies=None, suite_copies=None, case_names=None):
        self.calls = []
        self.plan_cases = set(plan_cases or [])
        self.archived = set(archived)
        self.copies = copies or []
        self.suite_copies = suite_copies or []
        self.case_names = dict(case_names or {})

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if operation == "plan_get":
            return {"id": 233, "project": 13}
        if operation == "case_get":
            case_id = int(path.strip("/").split("/")[3])
            return {
                "id": case_id,
                "name": self.case_names.get(case_id, f"case-{case_id}"),
                "is_archive": case_id in self.archived,
            }
        if operation == "suite_get":
            suite_id = int(path.strip("/").split("/")[3])
            return {"id": suite_id, "name": f"suite-{suite_id}"}
        if path.endswith("/add-to-testplans/") or path.endswith("/add-to-testplans-tree/"):
            self.plan_cases |= {9, 10}
            return None
        if path.endswith("/bulk-copy/") or path.endswith("/bulk-copy-tree/"):
            return self.copies
        if path.endswith("/suites/copy/"):
            return self.suite_copies
        if path.endswith("/tests/bulk-update/excluded-results/"):
            return [{"id": 1, "name": "excluded"}]
        if path.endswith("/tests/bulk-update/") or path.endswith("/tests/bulk-update-tree/"):
            return [{"id": 11}, {"id": 12}]
        return {"results": []}

    def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False, **_kwargs):
        self.calls.append(("GET", path, None, operation, params))
        records = [
            {"id": case_id, "case": case_id, "case_name": f"case-{case_id}", "plan": 233}
            for case_id in sorted(self.plan_cases)
        ]
        return {"results": records, "next_page": None, "total": len(records)}

    def close(self):
        pass


def test_case_add_to_plans_keeps_membership_and_requires_confirmation():
    """Массовое добавление кейсов в план не заменяет состав и требует подтверждения плана"""

    client = BulkClient(plan_cases=[1, 2])
    service = service_module.TestyService(client)

    with pytest.raises(transport_module.TestyError) as stale:
        service.case_add_to_plans(233, {"included_cases": [9]}, expected_case_ids=[1], confirmation="233")
    assert stale.value.code == "conflict"

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.case_add_to_plans(233, {"included_cases": [9]}, expected_case_ids=[1, 2], confirmation="9")
    assert wrong_confirmation.value.code == "validation_error"

    clean = BulkClient(plan_cases=[1, 2])
    service = service_module.TestyService(clean)
    result = service.case_add_to_plans(233, {"included_cases": [9, 10]}, expected_case_ids=[1, 2], confirmation="233")
    assert result["verification_status"] == "verified"
    assert result["before_case_ids"] == [1, 2]
    assert result["added_case_ids"] == [9, 10]
    assert result["after_case_ids"] == [1, 2, 9, 10]
    assert (
        "POST",
        "/api/v2/cases/add-to-testplans/",
        {"included_cases": [9, 10], "project": 13, "test_plans": [233]},
        "case_add_to_plans",
        None,
    ) in clean.calls


def test_case_add_to_plans_rejects_an_archived_selected_case():
    """Архивный кейс в выборе отвергается до записи"""

    client = BulkClient(plan_cases=[1], archived=[9])
    service = service_module.TestyService(client)

    with pytest.raises(transport_module.TestyError) as archived:
        service.case_add_to_plans(233, {"included_cases": [9]}, expected_case_ids=[1], confirmation="233")
    assert archived.value.code == "validation_error"
    assert "--allow-testplans" not in str(archived.value)


def test_case_bulk_copy_reads_every_copy_and_maps_unique_sources():
    """Пакетное копирование читает каждую копию и строит карту источник→копия по именам"""

    client = BulkClient(copies=[{"id": 91}, {"id": 92}], case_names={91: "case-10"})
    service = service_module.TestyService(client)

    payload = service.case_bulk_copy({"included_cases": [10], "dst_project": 13})

    assert payload["created"] == [
        {"id": 91, "name": "case-10", "suite": None},
        {"id": 92, "name": "case-92", "suite": None},
    ]
    assert payload["copied_count"] == 2
    assert payload["source_to_copy"] == {"10": 91}
    assert payload["unmapped_source_ids"] == []
    assert payload["verification_status"] == "verified"
    assert (
        "POST",
        "/api/v2/cases/bulk-copy/",
        {"included_cases": [10], "dst_project": 13},
        "case_bulk_copy",
        None,
    ) in client.calls


def test_suite_copy_reads_every_copy_back():
    """Копирование набора подтверждается чтением каждой копии"""

    client = BulkClient(suite_copies=[{"id": 71}])
    service = service_module.TestyService(client)

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.suite_copy(741, confirmation="71")
    assert wrong_confirmation.value.code == "validation_error"

    result = service.suite_copy(741, confirmation="741", dst_parent_id=750)
    assert result["verification_status"] == "verified"
    assert result["created"] == [{"id": 71, "name": "suite-71"}]
    assert (
        "POST",
        "/api/v2/suites/copy/",
        {"suites": [{"id": 741}], "dst_suite_id": 750},
        "suite_copy",
        None,
    ) in client.calls


def test_plan_test_bulk_update_previews_before_it_applies():
    """Массовое изменение записей плана сначала считается превью и требует подтверждения"""

    client = BulkClient()
    service = service_module.TestyService(client)

    preview = service.plan_test_bulk_update({"project": 13, "plan_id": 233}, dry_run=True)
    assert preview == {"dry_run": True, "preview": [{"id": 1, "name": "excluded"}], "verification_status": "dry_run"}

    with pytest.raises(transport_module.TestyError) as missing_project:
        service.plan_test_bulk_update({}, dry_run=True)
    assert missing_project.value.code == "validation_error"

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.plan_test_bulk_update({"project": 13, "plan_id": 233}, dry_run=False, confirmation="9")
    assert wrong_confirmation.value.code == "validation_error"

    applied = service.plan_test_bulk_update({"project": 13, "plan_id": 233}, dry_run=False, confirmation="233")
    assert applied["updated_test_ids"] == [11, 12]
    assert applied["verification_status"] == "verified"
    assert "no rollback" in applied["note"]


def test_public_client_maps_the_bulk_write_surface(monkeypatch):
    """Публичные обёртки массовых записей передают аргументы один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.case_add_to_plans(233, {"included_cases": [9]}, expected_case_ids=[1], confirmation="233")
    client.case_add_to_plans(
        233, {"included_suites": [7]}, expected_case_ids=[1], confirmation="233", include_suite_tree=True
    )
    client.case_bulk_copy({"included_cases": [9]}, include_suite_tree=True)
    client.suite_copy(741, confirmation="741", dst_project_id=13, new_name="copy")
    client.plan_test_bulk_update({"project": 13, "plan_id": 233}, dry_run=True)
    client.plan_test_bulk_update(
        {"project": 13, "plan_id": 233}, dry_run=False, confirmation="233", include_suite_tree=True
    )

    assert captured == [
        (
            "testy_case_add_to_plans",
            {"plan_id": 233, "payload": {"included_cases": [9]}, "expected_case_ids": [1], "confirmation": "233"},
        ),
        (
            "testy_case_add_to_plans",
            {
                "plan_id": 233,
                "payload": {"included_suites": [7]},
                "expected_case_ids": [1],
                "confirmation": "233",
                "include_suite_tree": True,
            },
        ),
        ("testy_case_bulk_copy", {"payload": {"included_cases": [9]}, "include_suite_tree": True}),
        ("testy_suite_copy", {"suite_id": 741, "confirmation": "741", "dst_project_id": 13, "new_name": "copy"}),
        ("testy_plan_test_bulk_update", {"payload": {"project": 13, "plan_id": 233}, "dry_run": True}),
        (
            "testy_plan_test_bulk_update",
            {"payload": {"project": 13, "plan_id": 233}, "dry_run": False, "confirmation": "233", "include_suite_tree": True},
        ),
    ]


def test_bulk_write_tools_declare_their_safety_contracts():
    """Массовые записи объявлены закрытыми схемами с обязательными проверками"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    for name in (
        "testy_case_add_to_plans",
        "testy_case_bulk_copy",
        "testy_suite_copy",
        "testy_plan_test_bulk_update",
    ):
        assert tools[name].annotations.read_only_hint is False
        assert tools[name].input_schema["additionalProperties"] is False
    assert tools["testy_case_add_to_plans"].input_schema["required"] == [
        "plan_id",
        "payload",
        "expected_case_ids",
        "confirmation",
    ]
    assert tools["testy_suite_copy"].input_schema["required"] == ["suite_id", "confirmation"]
    assert tools["testy_plan_test_bulk_update"].input_schema["required"] == ["payload", "dry_run"]


class AttributeClient:
    """Отвечает как upstream на словарь атрибутов и на удаление результатов по атрибуту"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, *, attributes=None, deleted=False, plan_results=None):
        self.calls = []
        self.attributes = list(attributes or [{"id": 5, "name": "auto", "type": "select"}])
        self.deleted = deleted
        self.plan_results = plan_results or {}

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if operation == "plan_get":
            return {"id": 233, "project": 13}
        if operation == "plan_test_get":
            return {"id": int(path.strip("/").split("/")[3]), "project": 13, "case": 1}
        if operation == "attribute_list":
            return self.attributes
        if operation == "attribute_create":
            self.attributes.append({"id": 7, **json})
            return {"id": 7, **json}
        if operation == "attribute_get":
            attribute_id = int(path.strip("/").split("/")[3])
            if self.deleted or not any(item["id"] == attribute_id for item in self.attributes):
                raise transport_module.TestyError(
                    "not_found", "Testy resource was not found", operation=operation, status_code=404
                )
            item = next(item for item in self.attributes if item["id"] == attribute_id)
            if method == "PATCH" and json:
                item.update(json)
            return dict(item)
        if operation == "attribute_update":
            attribute_id = int(path.strip("/").split("/")[3])
            for item in self.attributes:
                if item["id"] == attribute_id:
                    item.update(json)
            return {"id": attribute_id, **json}
        if operation == "attribute_delete":
            self.attributes = [item for item in self.attributes if item["id"] != int(path.strip("/").split("/")[3])]
            return None
        if operation == "result_attributes_clear":
            self.plan_results = {key: [] for key in self.plan_results}
            return None
        if operation == "attribute_content_types":
            return [{"id": 1, "app_label": "tests_description", "model": "testcase", "name": "Testcase"}]
        return {"results": []}

    def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False, **_kwargs):
        self.calls.append(("GET", path, None, operation, params))
        if operation == "result_list":
            test_id = int((params or {}).get("test", 0))
            results = list(self.plan_results.get(test_id, []))
            return {"results": results, "next_page": None, "total": len(results)}
        records = [{"id": 4001, "case": 1, "case_name": "one", "plan": 233}]
        return {"results": records, "next_page": None, "total": len(records)}

    def close(self):
        pass


def test_attribute_surface_reads_writes_and_verifies():
    """Атрибуты: словарь, типы содержимого, создание с проверкой имени, изменение и удаление"""

    client = AttributeClient(attributes=[{"id": 5, "name": "auto", "type": "select"}])
    service = service_module.TestyService(client)

    assert service.attribute_list(project_id=13)[0]["name"] == "auto"
    assert service.attribute_content_types() == [
        {"id": 1, "app_label": "tests_description", "model": "testcase", "name": "Testcase"}
    ]

    with pytest.raises(transport_module.TestyError) as duplicate:
        service.attribute_create({"name": "auto", "type": "select", "applied_to": {"testcase": True}})
    assert duplicate.value.code == "conflict"

    created = service.attribute_create({"name": "fresh", "type": "select", "applied_to": {"testcase": True}})
    assert created["verification_status"] == "verified"

    with pytest.raises(transport_module.TestyError) as stale:
        service.attribute_update(5, {"name": "other"}, expected_name="stale")
    assert stale.value.code == "conflict"

    updated = service.attribute_update(5, {"name": "renamed"}, expected_name="auto")
    assert updated["verification_status"] == "verified"
    assert updated["after"]["name"] == "renamed"

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.attribute_delete(5, confirmation="6")
    assert wrong_confirmation.value.code == "validation_error"

    removed = service.attribute_delete(5, confirmation="5")
    assert removed["verification_status"] == "verified"


def test_result_attributes_clear_previews_locally_and_verifies_removal():
    """Удаление результатов по атрибуту считает превью локально и проверяет остаток"""

    client = AttributeClient(plan_results={4001: [{"id": 1, "attributes": {"auto": "yes"}}]})
    service = service_module.TestyService(client)

    preview = service.result_attributes_clear(
        233, attribute_name="auto", attribute_value="yes", dry_run=True
    )
    assert preview["dry_run"] is True
    assert preview["affected_test_ids"] == [4001]
    assert "no preview route" in preview["note"]

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.result_attributes_clear(
            233, attribute_name="auto", attribute_value="yes", dry_run=False, confirmation="9"
        )
    assert wrong_confirmation.value.code == "validation_error"

    applied = service.result_attributes_clear(
        233, attribute_name="auto", attribute_value="yes", dry_run=False, confirmation="233"
    )
    assert applied["verification_status"] == "verified"
    assert applied["remaining_test_ids"] == []
    assert (
        "DELETE",
        "/api/v2/results/attributes/",
        None,
        "result_attributes_clear",
        {"plan": 233, "attribute_name": "auto", "attribute_value": "yes"},
    ) in client.calls


def test_public_client_maps_the_attribute_surface(monkeypatch):
    """Публичные обёртки атрибутов передают аргументы один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.attribute_list(project_id=13)
    client.attribute_list()
    client.attribute_content_types()
    client.attribute_create({"name": "a", "type": "select", "applied_to": {}})
    client.attribute_update(5, {"name": "b"}, expected_name="a")
    client.attribute_delete(5, confirmation="5")
    client.result_attributes_clear(233, attribute_name="auto", attribute_value="yes", dry_run=True)
    client.result_attributes_clear(
        233, attribute_name="auto", attribute_value="yes", dry_run=False, confirmation="233", max_tests=10
    )

    assert captured == [
        ("testy_attribute_list", {"project_id": 13}),
        ("testy_attribute_list", {}),
        ("testy_attribute_content_types", {}),
        ("testy_attribute_create", {"payload": {"name": "a", "type": "select", "applied_to": {}}}),
        ("testy_attribute_update", {"attribute_id": 5, "patch": {"name": "b"}, "expected_name": "a"}),
        ("testy_attribute_delete", {"attribute_id": 5, "confirmation": "5"}),
        (
            "testy_result_attributes_clear",
            {"plan_id": 233, "attribute_name": "auto", "attribute_value": "yes", "dry_run": True},
        ),
        (
            "testy_result_attributes_clear",
            {
                "plan_id": 233,
                "attribute_name": "auto",
                "attribute_value": "yes",
                "dry_run": False,
                "confirmation": "233",
                "max_tests": 10,
            },
        ),
    ]


def test_attribute_tools_declare_their_contracts():
    """Атрибуты объявлены закрытыми схемами, удаление помечено destructive"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    for name in ("testy_attribute_list", "testy_attribute_content_types"):
        assert tools[name].annotations.read_only_hint is True
    for name in ("testy_attribute_create", "testy_attribute_update"):
        assert tools[name].annotations.read_only_hint is False
    for name in ("testy_attribute_delete", "testy_result_attributes_clear"):
        assert tools[name].annotations.destructive_hint is True
    assert tools["testy_attribute_create"].input_schema["properties"]["payload"]["properties"]["type"]["type"] == "integer"
    assert "applied_to" in tools["testy_attribute_create"].description
    assert tools["testy_attribute_update"].input_schema["required"] == ["attribute_id", "patch", "expected_name"]
    assert "attributes_clear" in service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()["result"]


class ProfileClient:
    """Отвечает как upstream на уведомления и профиль аккаунта"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self):
        self.calls = []
        self.settings = [
            {"action_code": "test_plan", "verbose_name": "Test plan", "enabled": True},
            {"action_code": "test_run", "verbose_name": "Test run", "enabled": False},
        ]
        self.profile = {"id": 35, "first_name": "Григорий", "last_name": "Шаяхметов", "email": "x@example.invalid"}
        self.config = {"ui": {"drawer_size_test_case_details": 500}}

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if operation == "notification_settings":
            return [dict(item) for item in self.settings]
        if operation in ("notification_enable", "notification_disable"):
            enabled = operation == "notification_enable"
            for code in (json or {}).get("settings", []):
                for item in self.settings:
                    if item["action_code"] == code:
                        item["enabled"] = enabled
            return f"{operation} ok"
        if operation == "me_get":
            return dict(self.profile)
        if operation == "me_update":
            self.profile.update(json or {})
            return dict(self.profile)
        if operation == "me_config_get":
            return dict(self.config)
        if operation == "me_config_update":
            self.config.update(json or {})
            return dict(self.config)
        array = path.strip("/").split("/")
        if operation == "user_get" and len(array) >= 4 and array[3] == "me":
            return dict(self.profile)
        return {"results": []}

    def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False, **_kwargs):
        self.calls.append(("GET", path, None, operation, params))
        if operation == "notification_list":
            return {"results": [{"id": 1, "unread": True}], "next_page": None, "total": 1}
        return {"results": [], "next_page": None, "total": 0}

    def close(self):
        pass


def test_notification_surface_reads_marks_and_verifies_settings():
    """Уведомления: список, словарь настроек, пометка прочтения и проверка включённости"""

    client = ProfileClient()
    service = service_module.TestyService(client)

    assert service.notification_list()["total"] == 1
    assert [item["action_code"] for item in service.notification_settings()] == ["test_plan", "test_run"]

    service.notification_mark_as(unread=False, notification_ids=[1])
    assert (
        "POST",
        "/api/v2/notifications/mark-as/",
        {"unread": False, "notifications": [1]},
        "notification_mark_as",
        None,
    ) in client.calls

    enabled = service.notification_enable(["test_run"])
    assert enabled["verification_status"] == "verified"
    assert enabled["state"] == {"test_run": True}

    disabled = service.notification_disable(["test_plan"])
    assert disabled["state"] == {"test_plan": False}

    with pytest.raises(transport_module.TestyError) as empty:
        service.notification_disable([])
    assert empty.value.code == "validation_error"


def test_me_surface_reads_updates_and_refuses_credential_fields():
    """Профиль: чтение, обновление имени и отказ на поля доступа и учётных данных"""

    client = ProfileClient()
    service = service_module.TestyService(client)

    assert service.me_get()["first_name"] == "Григорий"
    assert service.me_config_get() == {"ui": {"drawer_size_test_case_details": 500}}

    updated = service.me_update({"first_name": "Гриша"})
    assert updated["verification_status"] == "verified"
    assert updated["after"]["first_name"] == "Гриша"

    for patch in ({"email": "x@example.invalid"}, {"is_superuser": True}, {"password": "secret"}, {}):
        with pytest.raises(transport_module.TestyError) as refused:
            service.me_update(patch)
        assert refused.value.code == "validation_error"
    assert not any(call[3] == "me_update" and call[2] for call in client.calls if "first_name" not in (call[2] or {}))

    assert service.me_config_update({"ui": {"drawer_size_test_case_details": 600}})["ui"]["drawer_size_test_case_details"] == 600
    with pytest.raises(transport_module.TestyError) as empty_config:
        service.me_config_update({})
    assert empty_config.value.code == "validation_error"


def test_public_client_maps_the_notification_and_profile_surface(monkeypatch):
    """Публичные обёртки уведомлений и профиля передают аргументы один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.notification_list(page=2, page_size=5)
    client.notification_settings()
    client.notification_mark_as(unread=True)
    client.notification_mark_as(unread=False, notification_ids=[1, 2])
    client.notification_enable(["test_run"])
    client.notification_disable(["test_plan"])
    client.me_get()
    client.me_update({"first_name": "A"})
    client.me_config_get()
    client.me_config_update({"ui": {}})

    assert captured == [
        ("testy_notification_list", {"page": 2, "page_size": 5}),
        ("testy_notification_settings", {}),
        ("testy_notification_mark_as", {"unread": True}),
        ("testy_notification_mark_as", {"unread": False, "notification_ids": [1, 2]}),
        ("testy_notification_enable", {"settings": ["test_run"]}),
        ("testy_notification_disable", {"settings": ["test_plan"]}),
        ("testy_me_get", {}),
        ("testy_me_update", {"patch": {"first_name": "A"}}),
        ("testy_me_config_get", {}),
        ("testy_me_config_update", {"patch": {"ui": {}}}),
    ]


def test_notification_and_profile_tools_declare_their_contracts():
    """Уведомления и профиль объявлены закрытыми схемами с безопасными аннотациями"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    for name in ("testy_notification_list", "testy_notification_settings", "testy_me_get", "testy_me_config_get"):
        assert tools[name].annotations.read_only_hint is True
        assert tools[name].input_schema["additionalProperties"] is False
    for name in (
        "testy_notification_mark_as",
        "testy_notification_enable",
        "testy_notification_disable",
        "testy_me_update",
        "testy_me_config_update",
    ):
        assert tools[name].annotations.read_only_hint is False
        assert tools[name].annotations.destructive_hint is not True
    assert tools["testy_notification_mark_as"].annotations.idempotent_hint is True
    assert tools["testy_notification_enable"].input_schema["required"] == ["settings"]
    assert "first_name" in tools["testy_me_update"].input_schema["properties"]["patch"]["properties"]
    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()
    assert capabilities["notification"] == ["list", "settings", "mark_as", "enable", "disable"]
    assert capabilities["me"] == ["get", "update", "config_get", "config_update"]


class AccessClient:
    """Отвечает как upstream на роли, группы и администрирование проекта"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, *, members=None, roles=None, groups=None, projects=None, private=False):
        self.calls = []
        self.members = members if members is not None else [{"id": 11, "username": "a", "roles": [1]}]
        self.roles = {int(item["id"]): dict(item) for item in (roles or [{"id": 1, "name": "User", "permissions": [1]}])}
        self.groups = {int(item["id"]): dict(item) for item in (groups or [])}
        self.projects = {int(item["id"]): dict(item) for item in (projects or [{"id": 13, "name": "MLG - TOP"}])}
        self.private = private

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        parts = path.strip("/").split("/")
        if operation == "role_get":
            role = self.roles.get(int(parts[3]))
            if role is None:
                raise transport_module.TestyError("not_found", "Testy resource was not found", operation=operation, status_code=404)
            return dict(role)
        if operation == "role_create":
            role_id = max(self.roles, default=0) + 1
            self.roles[role_id] = {"id": role_id, **json}
            return dict(self.roles[role_id])
        if operation == "role_update":
            role_id = int(parts[3])
            self.roles[role_id].update(json or {})
            return dict(self.roles[role_id])
        if operation == "role_delete":
            self.roles.pop(int(parts[3]), None)
            return None
        if operation in ("role_assign", "role_unassign"):
            user_id = (json or {}).get("user")
            for member in self.members:
                if member["id"] == user_id:
                    member["roles"] = sorted(set(member.get("roles", [])) | set((json or {}).get("roles", [])))
                    if operation == "role_unassign":
                        member["roles"] = []
            return {"assign": "ok"} if operation == "role_assign" else {"Role removed successfully": True}
        if operation == "group_get":
            group = self.groups.get(int(parts[3]))
            if group is None:
                raise transport_module.TestyError("not_found", "Testy resource was not found", operation=operation, status_code=404)
            return dict(group)
        if operation == "group_create":
            group_id = max(self.groups, default=0) + 1
            self.groups[group_id] = {"id": group_id, **json}
            return dict(self.groups[group_id])
        if operation == "group_update":
            group_id = int(parts[3])
            self.groups[group_id].update(json or {})
            return dict(self.groups[group_id])
        if operation == "group_delete":
            self.groups.pop(int(parts[3]), None)
            return None
        if operation == "project_access_request":
            return {"detail": "Access request created"}
        if operation == "project_get":
            project = self.projects.get(int(parts[3]))
            if project is None:
                raise transport_module.TestyError("not_found", "Testy resource was not found", operation=operation, status_code=404)
            return dict(project)
        if operation == "project_create":
            project_id = max(self.projects, default=0) + 1
            self.projects[project_id] = {"id": project_id, **json}
            return dict(self.projects[project_id])
        if operation == "project_update":
            if self.private:
                raise transport_module.TestyError(
                    "validation_error",
                    "This project is private and cannot be changed",
                    operation=operation,
                    status_code=400,
                )
            project_id = int(parts[3])
            self.projects[project_id].update(json or {})
            return dict(self.projects[project_id])
        if operation == "project_delete":
            self.projects.pop(int(parts[3]), None)
            return None
        return {"results": []}

    def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False, **_kwargs):
        self.calls.append(("GET", path, None, operation, params))
        if operation == "project_members":
            return {"results": [dict(member) for member in self.members], "next_page": None, "total": len(self.members)}
        return {"results": [], "next_page": None, "total": 0}

    def close(self):
        pass


def test_role_surface_creates_updates_assigns_and_removes():
    """Роли: создание, изменение, выдача и снятие с проверкой состава проекта"""

    client = AccessClient()
    service = service_module.TestyService(client)

    created = service.role_create("Sandbox role", [1])
    assert created["verification_status"] == "verified"

    with pytest.raises(transport_module.TestyError) as stale:
        service.role_update(1, {"name": "other"}, expected_name="stale")
    assert stale.value.code == "conflict"
    updated = service.role_update(1, {"name": "Renamed"}, expected_name="User")
    assert updated["verification_status"] == "verified"

    with pytest.raises(transport_module.TestyError) as stale_snapshot:
        service.role_assign(13, 11, [1], mode="add", expected_member_snapshot=[99], confirmation="13")
    assert stale_snapshot.value.code == "conflict"

    assigned = service.role_assign(13, 11, [2], mode="replace", expected_member_snapshot=[11], confirmation="13")
    assert assigned["roles_before"] == [1]
    assert assigned["roles_after"] == [1, 2]
    assert assigned["verification_status"] == "verified"
    assert any(call[0] == "PUT" and call[3] == "role_assign" for call in client.calls)

    preview = service.role_unassign(13, 11, dry_run=True)
    assert preview["roles_to_remove"] == [1, 2]
    assert preview["verification_status"] == "dry_run"

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.role_unassign(13, 11, dry_run=False, confirmation="9")
    assert wrong_confirmation.value.code == "validation_error"

    removed = service.role_unassign(13, 11, dry_run=False, confirmation="13")
    assert removed["verification_status"] == "verified"
    assert removed["still_member"] is True

    with pytest.raises(transport_module.TestyError) as wrong_role_confirmation:
        service.role_delete(1, confirmation="2")
    assert wrong_role_confirmation.value.code == "validation_error"
    assert service.role_delete(1, confirmation="1")["verification_status"] == "verified"


def test_group_and_project_surface_verifies_every_write():
    """Группы и проекты: создание, изменение, удаление, запрос доступа и запрет приватного проекта"""

    client = AccessClient()
    service = service_module.TestyService(client)

    group = service.group_create("Sandbox group", [1])
    assert group["verification_status"] == "verified"
    assert service.group_update(1, {"name": "Renamed group"}, expected_name="Sandbox group")["verification_status"] == "verified"
    assert service.group_delete(1, confirmation="1")["verification_status"] == "verified"

    assert service.project_access_request(13, reason="need access")["requested"] is True
    project = service.project_create("Sandbox project", description="sandbox")
    assert project["verification_status"] == "verified"
    project_id = project["id"]
    assert (
        service.project_update(project_id, {"description": "updated"}, expected_name="Sandbox project")["verification_status"]
        == "verified"
    )

    snapshot = service.project_delete(project_id, confirmation=str(project_id))
    assert snapshot["verification_status"] == "verified"
    assert snapshot["snapshot"]["members"] == [11]

    with pytest.raises(transport_module.TestyError) as wrong_confirmation:
        service.project_delete(13, confirmation="9")
    assert wrong_confirmation.value.code == "validation_error"

    private = AccessClient(private=True)
    service = service_module.TestyService(private)
    with pytest.raises(transport_module.TestyError) as forbidden:
        service.project_update(13, {"description": "x"}, expected_name="MLG - TOP")
    assert forbidden.value.code == "project_change_forbidden"


def test_public_client_maps_the_rbac_and_project_surface(monkeypatch):
    """Публичные обёртки RBAC и проектов передают аргументы один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 1}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.role_create("r", [1])
    client.role_update(1, {"name": "r2"}, expected_name="r")
    client.role_delete(1, confirmation="1")
    client.role_assign(13, 11, [1], expected_member_snapshot=[11], confirmation="13")
    client.role_assign(13, 11, [1], expected_member_snapshot=[11], confirmation="13", mode="replace")
    client.role_unassign(13, 11, dry_run=True)
    client.role_unassign(13, 11, dry_run=False, confirmation="13")
    client.group_create("g", [1])
    client.group_update(1, {"name": "g2"}, expected_name="g")
    client.group_delete(1, confirmation="1")
    client.project_access_request(13, reason="why")
    client.project_create("p", description="d")
    client.project_update(13, {"description": "d2"}, expected_name="p")
    client.project_delete(13, confirmation="13")

    assert captured[:4] == [
        ("testy_role_create", {"name": "r", "permissions": [1]}),
        ("testy_role_update", {"role_id": 1, "patch": {"name": "r2"}, "expected_name": "r"}),
        ("testy_role_delete", {"role_id": 1, "confirmation": "1"}),
        (
            "testy_role_assign",
            {"project_id": 13, "user_id": 11, "roles": [1], "expected_member_snapshot": [11], "confirmation": "13"},
        ),
    ]
    assert captured[4][1]["mode"] == "replace"
    assert captured[5] == ("testy_role_unassign", {"project_id": 13, "user_id": 11, "dry_run": True})
    assert captured[6] == ("testy_role_unassign", {"project_id": 13, "user_id": 11, "dry_run": False, "confirmation": "13"})
    assert captured[7:] == [
        ("testy_group_create", {"name": "g", "permissions": [1]}),
        ("testy_group_update", {"group_id": 1, "patch": {"name": "g2"}, "expected_name": "g"}),
        ("testy_group_delete", {"group_id": 1, "confirmation": "1"}),
        ("testy_project_access_request", {"project_id": 13, "reason": "why"}),
        ("testy_project_create", {"name": "p", "description": "d"}),
        ("testy_project_update", {"project_id": 13, "patch": {"description": "d2"}, "expected_name": "p"}),
        ("testy_project_delete", {"project_id": 13, "confirmation": "13"}),
    ]


def test_rbac_and_project_tools_declare_their_contracts():
    """RBAC и проекты объявлены закрытыми схемами с destructive там, где есть удаление"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    for name in (
        "testy_role_create",
        "testy_role_update",
        "testy_role_assign",
        "testy_project_access_request",
        "testy_project_create",
        "testy_project_update",
        "testy_group_create",
        "testy_group_update",
    ):
        assert tools[name].annotations.read_only_hint is False
        assert tools[name].annotations.destructive_hint is not True
        assert tools[name].input_schema["additionalProperties"] is False
    for name in ("testy_role_delete", "testy_role_unassign", "testy_group_delete", "testy_project_delete"):
        assert tools[name].annotations.destructive_hint is True
    assert tools["testy_role_assign"].input_schema["required"] == [
        "project_id",
        "user_id",
        "roles",
        "expected_member_snapshot",
        "confirmation",
    ]
    assert tools["testy_role_unassign"].input_schema["required"] == ["project_id", "user_id", "dry_run"]
    assert tools["testy_project_delete"].input_schema["required"] == ["project_id", "confirmation"]
    capabilities = service_module.TestyService(
        type("Client", (), {"config": type("Config", (), {"project_id": 13})()})()
    ).capabilities()
    assert "assign" in capabilities["role"] and "unassign" in capabilities["role"]
    assert "delete" in capabilities["group"]
    assert {"create", "update", "delete", "access"} <= set(capabilities["project"])


class ProjectTestsClient:
    """Отвечает на проектную коллекцию записей плана и запоминает параметры"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, page=None):
        self.calls = []
        self.page = page or {
            "results": [{"id": 1, "name": "record", "case": 42, "plan": 233, "last_status": 2}],
            "next_page": 2,
            "total": 183,
        }

    def paginate(self, path, *, params=None, page=1, page_size=None, operation, include_total=False, **_kwargs):
        self.calls.append({"path": path, "params": dict(params or {}), "page": page, "page_size": page_size,
                           "operation": operation, "include_total": include_total})
        return dict(self.page)

    def close(self):
        pass


def test_project_wide_records_use_the_tests_collection():
    """Проектный срез записей читается одной страницей коллекции tests с фильтрами upstream"""

    client = ProjectTestsClient()
    service = service_module.TestyService(client)

    result = service.plan_tests_list(
        project_id=13, status="Passed", assignee=35, search="сорт", ordering="-id", page=2, page_size=50
    )

    call = client.calls[0]
    assert call["path"] == endpoints_module.TestyApiEndpoints.tests
    assert call["params"] == {"project": 13, "status": "Passed", "assignee": 35, "search": "сорт", "ordering": "-id"}
    assert call["include_total"] is True
    assert call["page"] == 2 and call["page_size"] == 50
    assert result["total"] == 183
    assert result["next_page"] == 2
    assert result["results"][0]["id"] == 1


def test_project_wide_records_project_the_requested_fields():
    """Проектный срез поддерживает ту же проекцию полей, что и плановый"""

    client = ProjectTestsClient()
    service = service_module.TestyService(client)

    result = service.plan_tests_list(project_id=13, fields=["compact"])

    assert result["results"][0] == {"id": 1, "case": {"id": 42, "name": "record"}, "name": "record", "plan": 233}


def test_project_wide_records_project_status_and_assignee_fields():
    """Проектный срез разрешает прямые поля статуса и исполнителя без полного payload"""

    client = ProjectTestsClient()
    service = service_module.TestyService(client)

    result = service.plan_tests_list(
        project_id=13,
        fields=["id", "plan", "last_status", "last_status_name", "assignee"],
    )

    assert result["results"][0] == {
        "id": 1,
        "plan": 233,
        "last_status": 2,
        "last_status_name": None,
        "assignee": None,
    }

def test_project_wide_records_require_a_scope_and_refuse_direct():
    """Без плана и проекта отказ, а direct без плана не имеет смысла"""

    service = service_module.TestyService(ProjectTestsClient())

    with pytest.raises(transport_module.TestyError) as no_scope:
        service.plan_tests_list()
    assert no_scope.value.code == "validation_error"

    with pytest.raises(transport_module.TestyError) as direct:
        service.plan_tests_list(project_id=13, direct=True)
    assert direct.value.code == "validation_error"


def test_client_wrapper_maps_the_project_scope(monkeypatch):
    """Обёртка опускает plan_id, когда запрошен проектный срез"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"results": []}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.plan_tests_list(233, status="Passed")
    client.plan_tests_list(project_id=13, assignee=35)

    assert captured[0][1]["plan_id"] == 233
    assert "plan_id" not in captured[1][1]
    assert captured[1][1]["project_id"] == 13
    assert captured[1][1]["assignee"] == 35


def test_plan_tests_list_contract_declares_the_project_scope():
    """Схема инструмента допускает проектный срез и называет его в описании"""

    tool = next(item for item in server_module.tool_definitions() if item.name == "testy_plan_tests_list")
    assert tool.input_schema.get("required") == []
    assert "project_id" in tool.input_schema["properties"]
    assert "whole" in tool.description and "project" in tool.description
    fields = next(item for item in server_module.tool_definitions() if item.name == "testy_plan_tests_list").input_schema["properties"]["fields"]["items"]["enum"]
    assert {"last_status", "last_status_name", "assignee"} <= set(fields)


def test_guessed_payload_contracts_are_documented():
    """Описания называют ключи, которые иначе пришлось бы выяснять ошибками upstream"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}

    suite = tools["testy_suite_update"]
    for field in ("name", "description", "parent", "attributes"):
        assert field in suite.description
    assert "name" in suite.input_schema["properties"]["patch"]["description"]

    for name, keys in (
        ("testy_case_bulk_copy", ("project", "current_suite", "included_cases", "dst_project", "dst_suite")),
        ("testy_case_add_to_plans", ("project", "current_suite", "included_cases")),
        ("testy_plan_test_bulk_update", ("project", "plan_id", "conflicting_tests")),
    ):
        description = tools[name].description
        for key in keys:
            assert key in description, (name, key)

def test_mcp_surface_facts_are_documented():
    """Описание MCP-поверхности фиксирует проверенные факты о поведении upstream"""

    tools = {tool.name: tool for tool in server_module.tool_definitions()}
    expected_phrases = {
        "testy_plan_subtree": ("has_children", "children"),
        "testy_plan_assignee_progress": ("child plans", "leaf plan returns no rows"),
        "testy_suite_union": ("page_size=1", "no `page`/`page_size`"),
        "testy_project_members": ("full permission objects",),
        "testy_project_progress": ("Plans without records are omitted",),
        "testy_user_get": ("does not include project-membership roles",),
        "testy_case_update": (
            "patch.attributes",
            "custom attribute name",
            "current_version",
            "testy_case_version_restore",
            "step_patches",
            "sort_order",
            "may delete the attachment resource",
            "full list",
        ),
        "testy_attribute_delete": ("delete_customattribute",),
        "testy_attribute_create": ("integer `type` id", "object-valued", "applied_to"),
        "testy_case_list": ("not a recursive subtree filter", "configured project"),
        "testy_case_stats": ("directly attached cases",),
        "testy_plan_list": ("ordered by plan name", "no ordering argument"),
        "testy_plan_get": ("not its complete case membership",),
        "testy_plan_tests_list": ("response envelope", "last_status_name", "direct projections", "status` field itself"),
        "testy_review_bundle": ("max_cases=100", "plan-membership bundle"),
        "testy_case_create": ("every step must include `name`", "case-level `scenario`/`expected`"),
        "testy_case_update_batch": ("stops at the first failure", "completed_case_ids"),
        "testy_comment_list": ("may omit `total`",),
        "testy_status_get": ("cannot provide the `expected_version`",),
        "testy_plan_statuses": ("one plan", "no project-scoped variant"),
        "testy_suite_list": ("no name-search or subtree filter", "cases_count", "total_cases_count"),
        "testy_suite_update": ("raw upstream `response`",),
        "testy_case_tests": ("no `project_id` argument",),
        "testy_test_results_union": ("comments are represented", "not a separate comments array"),
        "testy_plan_copy": ("does not include the copied case membership",),
        "testy_user_list": ("global Testy user directory", "not filtered by project membership"),
        "testy_test_update": ("resource key is `test_id`",),
        "testy_plan_test_bulk_update": ("selection keys such as", "without local key validation"),
        "testy_notification_settings": ("not the backend setting id",),
        "testy_notification_mark_as": ("non-empty `notification_ids`",),
        "testy_notification_disable": ("does not resolve action codes",),
        "testy_role_create": ("upstream `add_role` permission",),
        "testy_role_list": ("instance-wide list",),
        "testy_group_list": ("no `project_id` filter",),
        "testy_parameter_create": ("delete_parameter", "reversible delete path"),
        "testy_parameter_delete": ("upstream `delete_parameter` permission",),
    }
    for name, phrases in expected_phrases.items():
        description = tools[name].description
        for phrase in phrases:
            assert phrase in description, (name, phrase)


def test_public_client_maps_suite_update_arguments(monkeypatch):
    """Публичная обёртка передаёт patch и expected_version один в один"""

    captured = []

    def fake_call_tool(_self, name, arguments):
        captured.append((name, arguments))
        return {"id": 497}

    monkeypatch.setattr(McpClient, "call_tool", fake_call_tool)
    client = object.__new__(McpClient)

    client.suite_update(497, {"name": "[test] renamed"}, expected_version="v1")

    assert captured == [
        ("testy_suite_update", {"suite_id": 497, "patch": {"name": "[test] renamed"}, "expected_version": "v1"})
    ]


# --- Профили каталога и безопасный исход записи ---------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
CONSUMER_SKILLS = (
    "testy-autotest-metadata",
    "testy-case-contract",
    "testy-case-search",
    "testy-manual-review",
    "testy-review-finish",
)
PROFILE_ADDITIONS = {
    "testy_capabilities",
    "testy_config",
    "testy_automation_coverage",
    "testy_review_bundle",
    "testy_plan_tree",
    "testy_case_review_finish",
    "testy_autotest_metadata_sync",
    "testy_case_version_restore",
    "testy_project_members",
    "testy_attribute_create",
    "testy_case_add_to_plans",
}


def profile_env(**overrides: str) -> dict[str, str]:
    """Собирает окружение без настроек Testy и без сети"""

    env = {name: value for name, value in os.environ.items() if not name.startswith("TESTY_")}
    env["TESTY_ENV_FILE"] = "/nonexistent/testy-profiles-missing.env"
    env.update(overrides)
    return env


def stdio_probe(env: dict[str, str], args: list[str] | None = None, call: tuple[str, dict] | None = None):
    """Запускает STDIO-сервер и возвращает каталог и результат вызова"""

    async def run_check():
        params = StdioServerParameters(
            command=sys.executable,
            args=args or ["-m", "testy_mcp.server"],
            env=env,
        )
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            listed = await session.list_tools()
            result = await session.call_tool(*call) if call else None
            return listed, result

    return asyncio.run(run_check())


def test_stdio_scaffolds_registry_without_overriding_legacy(tmp_path):
    env = profile_env(XDG_CONFIG_HOME=str(tmp_path), TESTY_ENV_FILE="", TESTY_URL="https://testy.example",
                      TESTY_PROJECT_ID="13", TESTY_API_TOKEN="test-token")
    _, result = stdio_probe(env, call=("testy_config", {}))
    config = result.structured_content["data"]
    path = tmp_path / "testy" / "accounts.json"
    assert config["account"] is None and config["configured"]
    assert config["project_id"] == 13 and config["base_url"] == "https://testy.example"
    assert config["accounts_file"] == str(path)
    assert json.loads(__import__("testy_mcp._accounts", fromlist=["_strip_jsonc"])._strip_jsonc(path.read_text())) == {"active": None, "accounts": []}


def console_script() -> str:
    """Возвращает путь к установленной точке входа testy-mcp-server"""

    candidate = Path(sys.executable).with_name("testy-mcp-server")
    return str(candidate) if candidate.is_file() else "testy-mcp-server"


def test_core_profile_includes_the_profile_additions():
    """Core сохраняет добавки, которых нет в текстах потребительских скиллов"""

    assert PROFILE_ADDITIONS <= set(server_module.CORE_TOOL_NAMES)
    assert len(server_module.CORE_TOOL_NAMES) == 67


def test_core_profile_is_a_subset_of_the_full_catalog():
    """Core не переименовывает и не дополняет полный каталог"""

    full = {tool.name for tool in server_module.tool_definitions()}
    assert set(server_module.CORE_TOOL_NAMES) <= full


def test_consumer_skills_use_only_core_tools():
    """Пять потребительских скиллов вызывают только инструменты профиля core"""

    mentioned: set[str] = set()
    for skill in CONSUMER_SKILLS:
        for path in (REPO_ROOT / "skills" / skill).rglob("*.md"):
            mentioned |= set(re.findall(r"testy_[a-z][a-z_]+", path.read_text(encoding="utf-8")))
    assert {"testy_review_bundle", "testy_case_review_finish"} <= mentioned
    assert sorted(mentioned - set(server_module.CORE_TOOL_NAMES)) == []


def test_full_profile_handshake_lists_every_tool():
    """TESTY_MCP_PROFILE=full отдаёт полный каталог"""

    listed, _ = stdio_probe(profile_env(TESTY_MCP_PROFILE="full"))
    assert len(listed.tools) == 142
    assert "testy_project_delete" in {tool.name for tool in listed.tools}


def test_default_profile_handshake_serves_the_core_catalog():
    """Незаданный TESTY_MCP_PROFILE отдаёт core, а не весь каталог"""

    listed, _ = stdio_probe(profile_env(TESTY_MCP_PROFILE=""))
    assert {tool.name for tool in listed.tools} == set(server_module.CORE_TOOL_NAMES)
    assert server_module.resolve_profile(None) == "core"


def test_catalog_is_built_once_per_profile_and_access():
    """Повторный handshake не пересобирает 138 описаний"""

    first = server_module.tool_definitions()
    assert server_module.tool_definitions() is first
    assert server_module.select_tools("core") is server_module.select_tools("core")
    assert server_module.select_tools("core") is not server_module.select_tools("full")


def test_every_tool_declares_a_readable_title():
    """Заголовок выводится из имени и совпадает у каталога и у handshake"""

    titles = {tool.name: tool.title for tool in server_module.tool_definitions()}
    assert titles["testy_plan_tests_list"] == "Plan tests list"
    assert titles["testy_config"] == "Config"
    assert all(title and "_" not in title for title in titles.values())


def test_real_client_accepts_the_declared_output_schema():
    """Клиент MCP валидирует structuredContent по outputSchema, поэтому ответ обязан совпасть"""

    listed, result = stdio_probe(profile_env(), call=("testy_config", {}))
    schema = next(tool for tool in listed.tools if tool.name == "testy_config").output_schema
    assert schema["required"] == ["ok", "data", "meta"]
    assert schema["properties"]["ok"] == {"const": True}
    assert result.is_error is False
    assert result.structured_content["ok"] is True
    assert set(result.structured_content) == {"ok", "data", "meta"}


def test_every_tool_declares_the_success_envelope():
    """Ошибка схемы сломала бы все успешные ответы, поэтому конверт объявлен везде"""

    for tool in server_module.tool_definitions():
        assert tool.output_schema == server_module.SUCCESS_ENVELOPE_SCHEMA, tool.name


def test_config_reports_the_active_profile_and_tool_count():
    """testy_config называет профиль и размер активного каталога"""

    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    core = invoke(server_module.build_server(lambda: service), "testy_config", {}).structured_content["data"]
    full = invoke(server_module.build_server(lambda: service, profile="full"), "testy_config", {}).structured_content["data"]

    assert core["profile"] == "core"
    assert core["tool_count"] == len(server_module.CORE_TOOL_NAMES)
    assert full["profile"] == "full"
    assert full["tool_count"] == len(server_module.tool_definitions())
    assert core["access"] == "write"


def test_core_profile_handshake_lists_only_the_core_catalog():
    """TESTY_MCP_PROFILE=core отдаёт ровно 63 инструмента и валидирует аргументы"""

    listed, result = stdio_probe(profile_env(TESTY_MCP_PROFILE="core"), call=("testy_case_get", {}))
    assert {tool.name for tool in listed.tools} == set(server_module.CORE_TOOL_NAMES)
    assert len(listed.tools) == 67
    assert result.structured_content["code"] == "validation_error"


def test_core_profile_refuses_a_tool_outside_the_profile_without_reaching_the_service():
    """Инструмент вне профиля получает unsupported до обращения к сервису"""

    class StrictService:
        def __init__(self) -> None:
            pass

        def project_delete(self, **_arguments):
            raise AssertionError("a tool outside the profile must not reach the service")

        def close(self) -> None:
            pass

    server = server_module.build_server(StrictService, profile="core")
    result = invoke(server, "testy_project_delete", {"project_id": 5, "confirmation": "5"})

    assert result.is_error
    assert result.structured_content["code"] == "unsupported"


def test_invalid_profile_exits_with_code_two_before_the_handshake(tmp_path):
    """Неизвестный профиль завершает обе точки входа кодом 2 до STDIO"""

    attempts = [
        [sys.executable, "-m", "testy_mcp.server", "--profile", "bogus"],
        [sys.executable, "-m", "testy_mcp.server"],
        [console_script(), "--profile", "bogus"],
        [console_script()],
    ]
    environments = [
        profile_env(),
        profile_env(TESTY_MCP_PROFILE="everything"),
        profile_env(),
        profile_env(TESTY_MCP_PROFILE="everything"),
    ]
    for command, environment in zip(attempts, environments):
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=120,
            env=environment,
            input="",
            cwd=tmp_path,
        )
        assert completed.returncode == 2, (command, completed.stderr)
        assert "profile" in completed.stderr.lower()


def test_cli_profile_wins_over_the_environment():
    """Аргумент --profile перекрывает TESTY_MCP_PROFILE"""

    listed, _ = stdio_probe(
        profile_env(TESTY_MCP_PROFILE="full"), ["-m", "testy_mcp.server", "--profile", "core"]
    )
    assert len(listed.tools) == 67


def test_public_client_runs_the_default_core_and_the_full_profile():
    """Незаданный профиль — core; full включает каталог целиком"""

    with McpClient(env={"TESTY_ENV_FILE": "/nonexistent/testy-missing.env", "TESTY_MCP_PROFILE": ""}) as client:
        core = client.call_tool("testy_capabilities")
        with pytest.raises(McpError) as refused:
            client.call_tool("testy_project_delete", {"project_id": 5, "confirmation": "5"})
    assert core["active_profile"] == "core"
    assert sorted(core["active_tools"]) == sorted(server_module.CORE_TOOL_NAMES)
    assert refused.value.code == "unsupported"

    with McpClient(env={"TESTY_ENV_FILE": "/nonexistent/testy-missing.env", "TESTY_MCP_PROFILE": "full"}) as client:
        full = client.call_tool("testy_capabilities")
    assert "active_profile" not in full
    assert "active_tools" not in full


def read_only_env(**overrides: str) -> dict[str, str]:
    """Собирает окружение в режиме только чтения"""

    values = {"TESTY_MCP_ACCESS": "read", "TESTY_URL": "https://testy.example", "TESTY_PROJECT_ID": "13"}
    values.update(overrides)
    return profile_env(**values)


def test_read_access_hides_every_write_tool_from_the_catalog():
    """TESTY_MCP_ACCESS=read объявляет только инструменты с readOnlyHint"""

    listed, _ = stdio_probe(read_only_env())
    declared = {
        tool.name for tool in server_module.select_tools("core", "read")
    }
    assert {tool.name for tool in listed.tools} == declared
    assert "testy_case_get" in declared
    assert "testy_case_update" not in {tool.name for tool in listed.tools}


def test_read_access_refuses_a_write_tool_before_the_service():
    """Прямой вызов записывающего инструмента получает read_only, а не unsupported"""

    class StrictService:
        def __init__(self) -> None:
            pass

        def case_update(self, *_arguments, **_keyword):
            raise AssertionError("a write tool must not reach the service in read mode")

        def close(self) -> None:
            pass

    server = server_module.build_server(StrictService, access="read")
    result = invoke(server, "testy_case_update", {"case_id": 1, "patch": {}, "expected_version": 1})

    assert result.is_error
    assert result.structured_content["code"] == "read_only"
    assert "TESTY_MCP_ACCESS" in result.structured_content["message"]


def test_read_access_still_reports_the_refused_names_in_capabilities():
    """Матрица возможностей называет режим доступа и объясняет отказ"""

    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    server = server_module.build_server(lambda: service, access="read")

    payload = invoke(server, "testy_capabilities", {}).structured_content["data"]

    assert payload["active_access"] == "read"
    assert "read" in payload["access_note"]


def test_unset_or_unknown_access_keeps_writes_or_fails_closed(monkeypatch):
    """Пустое значение — полный доступ; неизвестное в файле закрывает записи"""

    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert transport_module.TestyConfig.from_mapping(lambda name, default: None).access == "write"

    values = {transport_module.ACCESS_ENV_NAME: "writ"}
    assert transport_module.TestyConfig.from_mapping(lambda name, default: values.get(name, default)).access == "read"


def test_read_access_blocks_a_mutation_before_the_http_request():
    """Вторая линия: транспорт отклоняет запись, не обращаясь к сессии"""

    class Session:
        cookies: ClassVar[dict] = {}

        def request(self, *args, **kwargs):
            raise AssertionError("a read-only session must not send a mutating request")

        def close(self):
            pass

    config = transport_module.TestyConfig(
        "https://testy", 13, "token", "Bearer", None, None, True, 1, 100, _access="read"
    )
    client = transport_module.TestyClient(config, Session())

    with pytest.raises(transport_module.TestyError) as refused:
        client.request("POST", "/api/v2/cases/", json={}, operation="case_create")

    assert refused.value.code == "read_only"
    assert "TESTY_MCP_ACCESS" in str(refused.value)


def test_access_flag_wins_over_the_environment():
    """--access перекрывает TESTY_MCP_ACCESS и валидируется при старте"""

    listed, _ = stdio_probe(
        read_only_env(TESTY_MCP_ACCESS="write"), ["-m", "testy_mcp.server", "--access", "read"]
    )
    assert {tool.name for tool in listed.tools} == {
        tool.name for tool in server_module.select_tools("core", "read")
    }

    completed = subprocess.run(
        [sys.executable, "-m", "testy_mcp.server", "--access", "readonly"],
        capture_output=True,
        text=True,
        timeout=60,
        env=profile_env(),
        input="",
    )
    assert completed.returncode == 2
    assert "--access" in completed.stderr


class ProbeResponse:
    def __init__(self, *, ok: bool = True, status_code: int = 200, payload=None) -> None:
        self.ok = ok
        self.status_code = status_code
        self._payload = payload
        self.content = b"{}"
        self.headers: dict[str, str] = {}

    def json(self):
        if self._payload is None:
            raise ValueError("no payload")
        return self._payload


class ProbeSession:
    cookies: ClassVar[dict] = {}

    def __init__(self, responses=None) -> None:
        self.responses = list(responses or [])
        self.calls: list[tuple[str, str]] = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        outcome = self.responses.pop(0) if self.responses else ProbeResponse(payload={"id": 1})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def close(self) -> None:
        pass


def probe_client(session) -> transport_module.TestyClient:
    """Собирает транспортный клиент на заданной сессии"""

    config = transport_module.TestyConfig("https://testy", 13, "token", "Bearer", None, None, True, 1, 100)
    return transport_module.TestyClient(config, session)


def test_mutating_timeout_has_an_unknown_outcome_and_is_not_retryable():
    """Таймаут записи не предлагается повторять и не гарантирует отсутствие изменений"""

    session = ProbeSession([requests.Timeout("slow")])
    with pytest.raises(transport_module.TestyError) as caught:
        probe_client(session).request("POST", "/api/v2/results/", operation="result_create")

    assert caught.value.retryable is False
    assert caught.value.data == {"outcome": "unknown", "partial_mutation": "possible", "method": "POST"}
    assert session.calls == [("POST", "https://testy/api/v2/results/")]


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_read_timeout_is_retried_until_a_page_arrives(method, monkeypatch):
    """Таймаут чтения повторяется: одна неудачная попытка не роняет вызов"""

    monkeypatch.setattr(transport_module.time, "sleep", lambda _seconds: None)
    session = ProbeSession([requests.Timeout("slow")])
    payload = probe_client(session).request(method, "/api/v2/results/", operation="result_list")

    assert payload == {"id": 1}
    assert len(session.calls) == 2


def test_exhausted_read_retries_stay_retryable_without_a_write_outcome(monkeypatch):
    """Исчерпание попыток чтения отдаёт прежнюю повторяемую ошибку"""

    monkeypatch.setattr(transport_module.time, "sleep", lambda _seconds: None)
    session = ProbeSession([requests.Timeout("slow"), requests.Timeout("slow"), requests.Timeout("slow")])
    with pytest.raises(transport_module.TestyError) as caught:
        probe_client(session).request("GET", "/api/v2/results/", operation="result_list")

    assert caught.value.retryable is True
    assert caught.value.data is None
    assert len(session.calls) == 3


def test_options_is_never_retried():
    """Повторяется только чтение GET/HEAD; прочие методы идут один раз"""

    session = ProbeSession([requests.Timeout("slow")])
    with pytest.raises(transport_module.TestyError) as caught:
        probe_client(session).request("OPTIONS", "/api/v2/results/", operation="result_list")

    assert caught.value.data is None
    assert session.calls == [("OPTIONS", "https://testy/api/v2/results/")]


def test_rate_limited_read_waits_for_retry_after_and_succeeds(monkeypatch):
    """429 с Retry-After повторяется после советованной паузы"""

    slept = []
    monkeypatch.setattr(transport_module.time, "sleep", slept.append)
    limited = ProbeResponse(ok=False, status_code=429)
    limited.headers = {"Retry-After": "1"}

    payload = probe_client(ProbeSession([limited])).request("GET", "/api/v2/cases/", operation="case_list")

    assert payload == {"id": 1}
    assert slept == [1.0]


def test_server_error_read_is_retried_and_the_dead_response_is_closed(monkeypatch):
    """503, затем 200: промежуточный ответ закрывается, вызов succeeds"""

    monkeypatch.setattr(transport_module.time, "sleep", lambda _seconds: None)
    closed = []
    failing = ProbeResponse(ok=False, status_code=503)
    failing.close = lambda: closed.append(True)
    session = ProbeSession([failing])

    payload = probe_client(session).request("GET", "/api/v2/cases/", operation="case_list")

    assert payload == {"id": 1}
    assert closed == [True]
    assert len(session.calls) == 2


def test_retry_after_accepts_an_http_date_and_truncates_a_long_wait(monkeypatch):
    """HTTP-date читается, а чрезмерная пауза обрезается до безопасной"""

    monkeypatch.setattr(transport_module.random, "uniform", lambda _a, _b: 0.0)
    moment = datetime.now(UTC) + timedelta(seconds=600)
    header = format_datetime(moment, usegmt=True)

    assert transport_module.retry_delay(0, type("R", (), {"headers": {"Retry-After": header}})()) == 2.0
    assert transport_module.retry_delay(0, type("R", (), {"headers": {"Retry-After": "garbage"}})()) == 0.2
    assert transport_module.retry_delay(3, type("R", (), {"headers": {}})()) == 0.4


def test_write_is_never_retried(monkeypatch):
    """Запись не повторяется даже при 503: исход записи неизвестен"""

    slept = []
    monkeypatch.setattr(transport_module.time, "sleep", slept.append)
    session = ProbeSession([ProbeResponse(ok=False, status_code=503)])

    with pytest.raises(transport_module.TestyError) as caught:
        probe_client(session).request("POST", "/api/v2/results/", json={}, operation="result_create")

    assert slept == []
    assert len(session.calls) == 1
    assert caught.value.data["partial_mutation"] == "possible"


def test_mutating_server_error_is_not_retryable_and_stays_redacted():
    """5xx на записи даёт неопределённый исход с очищенной деталью"""

    session = ProbeSession([ProbeResponse(ok=False, status_code=502, payload={"password": "hunter2"})])
    with pytest.raises(transport_module.TestyError) as caught:
        probe_client(session).request("PATCH", "/api/v2/testcases/1/", json={}, operation="case_update")

    assert caught.value.retryable is False
    assert caught.value.data["outcome"] == "unknown"
    assert caught.value.data["partial_mutation"] == "possible"
    assert "hunter2" not in json.dumps(caught.value.data)


def test_mutating_non_json_success_has_an_unknown_outcome():
    """Успешный не-JSON ответ на запись тоже не является доказательством"""

    session = ProbeSession([ProbeResponse(payload=None)])
    with pytest.raises(transport_module.TestyError) as caught:
        probe_client(session).request("POST", "/api/v2/results/", json={}, operation="result_create")

    assert caught.value.retryable is False
    assert caught.value.data["outcome"] == "unknown"
    assert caught.value.data["method"] == "POST"


def test_preview_post_is_not_recorded_as_a_mutation():
    """Превью-запросы не помечают вызов как запись"""

    session = ProbeSession()
    client = probe_client(session)
    token = transport_module.begin_mutation_tracking()
    try:
        assert transport_module.mutation_recorded() is False
        client.request("POST", "/api/v2/testrun/1/remove-tests-preview/", json={}, operation="test_run_remove_preview")
        assert transport_module.mutation_recorded() is False
        client.request("POST", "/api/v2/results/", json={}, operation="result_create")
        assert transport_module.mutation_recorded() is True
    finally:
        transport_module.end_mutation_tracking(token)
    assert transport_module.mutation_recorded() is False


class PreviewService:
    """Имитирует превью-запрос, после которого операция падает"""

    def __init__(self) -> None:
        self.client = probe_client(ProbeSession())

    def result_get(self, result_id):
        self.client.request("POST", "/api/v2/results/", json={}, operation="result_create")
        raise transport_module.TestyError("not_found", "Testy resource was not found", operation="result_get")

    def close(self) -> None:
        pass


def test_error_after_a_recorded_write_becomes_a_non_retryable_verification_failure():
    """Ошибка чтения после успешной записи описывает неопределённый исход"""

    body = invoke(server_module.build_server(PreviewService), "testy_result_get", {"result_id": 1}).structured_content

    assert body["code"] == "verification_failed"
    assert body["retryable"] is False
    assert body["data"]["outcome"] == "unknown"
    assert body["data"]["partial_mutation"] == "possible"
    assert body["data"]["stage"] == "verification"
    assert body["data"]["observed_code"] == "not_found"


class PreviewThenFailService:
    """Падает после превью-запроса, который не является записью"""

    def __init__(self) -> None:
        self.client = probe_client(ProbeSession())

    def result_get(self, result_id):
        self.client.request(
            "POST", "/api/v2/testrun/1/remove-tests-preview/", json={}, operation="test_run_remove_preview"
        )
        raise transport_module.TestyError("not_found", "Testy resource was not found", operation="result_get")

    def close(self) -> None:
        pass


def test_error_after_a_preview_post_keeps_the_original_error():
    """Успешное превью не превращает последующую ошибку в ошибку проверки записи"""

    body = invoke(
        server_module.build_server(PreviewThenFailService), "testy_result_get", {"result_id": 1}
    ).structured_content

    assert body["code"] == "not_found"
    assert "partial_mutation" not in (body.get("data") or {})


ONE_WRITE_RECORD = {"written": False}


class OneWriteService:
    """Пишет один раз за всё время жизни сервиса

    Чтение получает собственный сервис на вызов, поэтому «писать один раз» держится
    на общем признаке класса: тест проверяет маркер записи между вызовами, а не
    время жизни одного объекта.
    """

    def __init__(self) -> None:
        self.client = probe_client(ProbeSession())

    def result_get(self, result_id):
        if not ONE_WRITE_RECORD["written"]:
            ONE_WRITE_RECORD["written"] = True
            self.client.request("POST", "/api/v2/results/", json={}, operation="result_create")
        raise transport_module.TestyError("upstream_error", "Testy returned an unexpected error", operation="result_get")

    def close(self) -> None:
        pass


def call_concurrently(server, calls):
    """Выполняет несколько вызовов в одном событийном цикле, как хост в одной сессии"""

    handler = server.get_request_handler("tools/call")

    async def run_all():
        return await asyncio.gather(
            *[
                handler.handler(
                    SimpleNamespace(session=None),
                    types.CallToolRequestParams(name=name, arguments=arguments),
                )
                for name, arguments in calls
            ]
        )

    return asyncio.run(run_all())


def test_two_reads_run_in_parallel_on_their_own_services():
    """Два чтения не сериализуются: у каждого свой сервис и свой клиент"""

    barrier = threading.Barrier(2, timeout=10)
    services: list[object] = []

    class SlowReadService:
        def __init__(self) -> None:
            services.append(self)

        def case_get(self, case_id, *, version=None):
            # Only a truly concurrent run gets past this barrier.
            barrier.wait()
            return {"id": case_id}

        def close(self) -> None:
            pass

    server = server_module.build_server(SlowReadService)
    first, second = call_concurrently(
        server,
        [("testy_case_get", {"case_id": 1}), ("testy_case_get", {"case_id": 2})],
    )

    assert first.structured_content["data"] == {"id": 1}
    assert second.structured_content["data"] == {"id": 2}
    # The shared service plus one service per read.
    assert len(services) == 3


def test_cancelled_read_waits_for_its_thread_before_closing_the_service():
    """Отмена не рвёт сессию под работающим запросом: сервис закрывается после потока"""

    events: list[str] = []

    class BlockingReadService:
        def __init__(self) -> None:
            self.client = probe_client(ProbeSession())

        def case_get(self, case_id, *, version=None):
            events.append("work-start")
            time.sleep(0.2)
            events.append("work-end")
            return {"id": case_id}

        def close(self) -> None:
            events.append("close")

    server = server_module.build_server(BlockingReadService)
    handler = server.get_request_handler("tools/call")

    async def run_and_cancel():
        task = asyncio.create_task(
            handler.handler(
                SimpleNamespace(session=None),
                types.CallToolRequestParams(name="testy_case_get", arguments={"case_id": 1}),
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run_and_cancel())

    # The worker finished before the session was closed, and it was closed exactly once.
    assert events == ["work-start", "work-end", "close"]


def test_two_writes_are_serialised_behind_one_lock():
    """Записи идут по очереди: иначе две правки одного ресурса наложатся"""

    order: list[str] = []
    inside = threading.Lock()
    overlaps = 0

    class SlowWriteService:
        def __init__(self) -> None:
            self.client = probe_client(ProbeSession())

        def case_update(self, case_id, patch, *, expected_version, dry_run=False, confirmation=None):
            nonlocal overlaps
            with inside:
                order.append(f"start {case_id}")
            time.sleep(0.15)
            with inside:
                order.append(f"end {case_id}")
                if len(order) == 3:
                    overlaps += 1
            return {"id": case_id, "verification_status": "verified"}

        def close(self) -> None:
            pass

    server = server_module.build_server(SlowWriteService)
    call_concurrently(
        server,
        [
            ("testy_case_update", {"case_id": 1, "patch": {}, "expected_version": 1}),
            ("testy_case_update", {"case_id": 2, "patch": {}, "expected_version": 1}),
        ],
    )

    assert overlaps == 0
    assert len(order) == 4
    assert order[0].startswith("start") and order[1].startswith("end")


def test_each_read_closes_its_own_service_after_the_call():
    """Сервис чтения закрывается сразу после вызова, чтобы сессии не копились"""

    closed: list[int] = []

    class ReadService:
        def __init__(self) -> None:
            self.index = len(closed)

        def case_get(self, case_id, *, version=None):
            return {"id": case_id}

        def close(self) -> None:
            closed.append(self.index)

    server = server_module.build_server(ReadService)
    call_concurrently(server, [("testy_case_get", {"case_id": case}) for case in (1, 2, 3)])

    # One service per read; the shared one is closed by the lifespan, not by a call.
    assert len(closed) == 3


def test_read_service_is_closed_even_when_the_call_fails():
    """Сервис чтения закрывается и при исключении, иначе сессии копятся"""

    closed: list[int] = []

    class FailingReadService:
        def __init__(self) -> None:
            self.index = len(closed)

        def case_get(self, case_id, *, version=None):
            raise transport_module.TestyError("upstream_error", "boom", operation="case_get")

        def close(self) -> None:
            closed.append(self.index)

    server = server_module.build_server(FailingReadService)
    result = invoke(server, "testy_case_get", {"case_id": 1})

    assert result.is_error is True
    # The failing read service and the shared service at shutdown are the same one here:
    # only the per-call service is closed inside the call.
    assert len(closed) == 1


def test_progress_is_reported_per_page_only_when_the_host_asks():
    """Отчёт о страницах идёт, только если хост прислал progress token"""

    progress_module = importlib.import_module("testy_mcp._progress")
    calls: list[tuple] = []
    token = progress_module.begin_progress(lambda page, total: calls.append((page, total)))
    try:
        service_module.TestyService._all_results(
            lambda page: {"results": [{"id": page}], "next_page": page + 1 if page < 2 else None}
        )
    finally:
        progress_module.end_progress(token)

    assert calls == [(1, None), (2, None)]
    progress_module.report_page(3)
    assert calls == [(1, None), (2, None)]


def test_progress_callback_exists_only_with_a_progress_token():
    """Без токена отчёт не отправляется; с токеном — по завершённой странице"""

    session = SimpleNamespace(report_progress=lambda *arguments: None)

    async def build(meta):
        return server_module._progress_callback(
            SimpleNamespace(session=session),
            types.CallToolRequestParams(name="testy_case_list", arguments={}, _meta=meta),
        )

    with_token = asyncio.run(build({"progress_token": "token-1"}))
    without = server_module._progress_callback(
        SimpleNamespace(session=session),
        types.CallToolRequestParams(name="testy_case_list", arguments={}),
    )

    assert callable(with_token)
    assert without is None


def test_transport_logs_a_retry_to_stderr_without_the_url():
    """Диагностика идёт в stderr и не содержит адреса и аргументов"""

    log_module = importlib.import_module("testy_mcp._log")
    log = log_module.logger()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s testy-mcp %(message)s"))
    previous = list(log.handlers)
    log.handlers = [handler]
    try:
        transport_module._report_retry("case_list", 0, "429")
    finally:
        log.handlers = previous

    written = stream.getvalue()
    assert "case_list" in written
    assert "testy" in written
    assert "https://" not in written


def test_log_level_setting_accepts_a_name_and_falls_back_on_a_typo():
    """TESTY_LOG_LEVEL читает имя уровня; опечатка не включает отладку"""

    log_module = importlib.import_module("testy_mcp._log")

    assert log_module._level("debug") == logging.DEBUG
    assert log_module._level("") == logging.WARNING
    assert log_module._level("chatty") == logging.WARNING
    assert log_module.logger().propagate is False


def test_version_flag_prints_the_package_version_without_starting_mcp():
    """--version отвечает без MCP-соединения и без настроек"""

    completed = subprocess.run(
        [sys.executable, "-m", "testy_mcp.server", "--version"],
        capture_output=True,
        text=True,
        timeout=60,
        env=profile_env(),
    )

    assert completed.returncode == 0
    assert completed.stdout.strip() == server_module._server_version()
    assert completed.stderr == ""


def test_write_markers_do_not_leak_between_tool_calls():
    """Маркер записи живёт в пределах одного вызова инструмента"""

    ONE_WRITE_RECORD["written"] = False
    server = server_module.build_server(OneWriteService)
    first = invoke(server, "testy_result_get", {"result_id": 1}).structured_content
    second = invoke(server, "testy_result_get", {"result_id": 1}).structured_content

    assert first["code"] == "verification_failed"
    assert first["data"]["partial_mutation"] == "possible"
    assert second["code"] == "upstream_error"
    assert "data" not in second


# --- Верификация записей, аддитивное добавление в план и полная пагинация ---


class ResultCreateClient:
    """Имитирует создание результата, словарь статусов и чтение канонической записи"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self, created=None):
        self.created = {"id": 501} if created is None else created
        self.read_back = None
        self.applied = None
        self.calls = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if operation == "plan_test_get":
            return {"id": 9, "project": 13}
        if operation == "result_create":
            record = {"id": 501, "test": json["test"], "status": json["status"]}
            record.update({key: json[key] for key in ("comment", "steps_results") if key in json})
            self.applied = record
            return self.created
        if operation == "result_get":
            return dict(self.read_back if self.read_back is not None else self.applied)
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, params=None, page=1, page_size=None, operation=None):
        assert path == endpoints_module.TestyApiEndpoints.statuses
        assert params == {"project": 13}
        assert operation == "status_list"
        return {"results": [{"id": 1, "name": "Passed"}, {"id": 2, "name": "Failed"}], "next_page": None}


def test_result_create_verifies_every_requested_field():
    """Создание результата сверяет с канонической записью только запрошенные поля"""

    steps = [{"step": 1, "status": 1}, {"step": 2, "status": 2}]
    canonical = {
        "id": 501,
        "test": 9,
        "status": 1,
        "comment": "checked",
        "steps_results": [{"step": 1, "status": 1}, {"step": 2, "status": 2}],
    }

    matching_client = ResultCreateClient()
    matching_client.read_back = dict(canonical)
    matching = service_module.TestyService(matching_client).result_create(
        9, "Passed", comment="checked", steps_results=steps
    )
    assert matching["verification_status"] == "verified"
    assert matching["id"] == 501
    assert matching["after"] == canonical
    assert [call for call in matching_client.calls if call[0] == "POST"] == [
        (
            "POST",
            endpoints_module.TestyApiEndpoints.results,
            {"status": 1, "test": 9, "comment": "checked", "steps_results": steps},
            "result_create",
            None,
        )
    ]
    detail_reads = [
        call
        for call in matching_client.calls
        if call[0] == "GET"
        and call[1] == endpoints_module.TestyApiEndpoints.results_detail.format(result_id=501)
    ]
    assert len(detail_reads) == 1

    mismatched_read_backs = {
        "missing status": {key: value for key, value in canonical.items() if key != "status"},
        "other plan test": {**canonical, "test": 10},
        "changed comment": {**canonical, "comment": "other"},
        "changed steps": {
            **canonical,
            "steps_results": [{"step": 1, "status": 2}, {"step": 2, "status": 2}],
        },
        "missing id": {key: value for key, value in canonical.items() if key != "id"},
    }
    for label, read_back in mismatched_read_backs.items():
        client = ResultCreateClient()
        client.read_back = read_back
        result = service_module.TestyService(client).result_create(
            9, "Passed", comment="checked", steps_results=steps
        )
        assert result["verification_status"] == "mismatch", label

    unrequested_client = ResultCreateClient()
    unrequested_client.read_back = {"id": 501, "test": 9, "status": 1}
    unrequested = service_module.TestyService(unrequested_client).result_create(9, "Passed", apply_to_steps=False)
    assert unrequested["verification_status"] == "verified"
    post = next(call for call in unrequested_client.calls if call[0] == "POST")
    assert post[2] == {"status": 1, "test": 9}


@pytest.mark.parametrize(
    "created",
    [{}, {"id": 0}, {"id": -3}, {"id": True}],
    ids=["empty", "zero", "negative", "boolean"],
)
def test_result_create_rejects_a_missing_or_non_positive_id(created):
    """Создание результата без положительного идентификатора не читает запись"""

    client = ResultCreateClient(created=created)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.result_create(9, "Passed", apply_to_steps=False)

    assert exc_info.value.code == "upstream_error"
    assert exc_info.value.operation == "result_create"
    assert [call[1] for call in client.calls if call[0] == "POST"] == [
        endpoints_module.TestyApiEndpoints.results
    ]
    assert all(call[3] != "result_get" for call in client.calls)


class AdditivePlanClient:
    """Имитирует прямую членскую запись плана и аддитивное добавление кейсов"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self, *, case_ids=(51,), apply=True, fail=False, concurrent=()):
        self.case_ids = list(case_ids)
        self.apply = apply
        self.fail = fail
        self.concurrent = list(concurrent)
        self.calls = []

    # Each fixture case id belongs to one suite; Testy needs that suite as current_suite.
    suites = {51: 300, 61: 301}

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if operation == "plan_get":
            return {"id": 5, "project": 13}
        if operation == "case_get":
            case_id = int(path.rsplit("/", 2)[-2])
            return {"id": case_id, "suite": {"id": self.suites[case_id]}}
        if operation == "case_add_to_plans":
            if self.fail:
                raise service_module.TestyError(
                    "validation_error",
                    "Testy rejected the additive selection",
                    operation="case_add_to_plans",
                )
            assert json["current_suite"] is not None
            if self.apply:
                self.case_ids.extend(json["included_cases"])
                self.case_ids.extend(self.concurrent)
            return {"id": 5}
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, params=None, page=1, page_size=None, operation=None):
        assert path == endpoints_module.TestyApiEndpoints.testplans_union
        assert params == {"project": 13, "parent": 5}
        assert operation == "plan_tests_list"
        self.calls.append(("PAGINATE", path, params, page))
        records = [{"id": 10, "plan": 5, "name": "Plan child"}]
        records.extend({"id": 5000 + case_id, "plan": 5, "case": case_id} for case_id in self.case_ids)
        return {"results": records, "next_page": None}


def test_plan_add_sends_only_missing_ids_and_keeps_a_concurrent_addition():
    """Аддитивное добавление отправляет только недостающие кейсы и сохраняет чужую вставку"""

    client = AdditivePlanClient(case_ids=[51], concurrent=[99])
    service = service_module.TestyService(client)

    result = service.plan_cases_add(5, [61], expected_case_ids=[51], confirmation="5")

    assert result == {
        "id": 5,
        "before_case_ids": [51],
        "after_case_ids": [51, 61, 99],
        "added_case_ids": [61, 99],
        "verification_status": "verified",
    }
    posts = [call for call in client.calls if call[0] == "POST"]
    assert posts == [
        (
            "POST",
            endpoints_module.TestyApiEndpoints.cases_add_to_testplans,
            {"project": 13, "current_suite": 301, "included_cases": [61], "test_plans": [5]},
            "case_add_to_plans",
            None,
        )
    ]
    assert all(call[0] != "PATCH" for call in client.calls)


def test_plan_add_reports_a_mismatch_when_the_case_did_not_join():
    """Не появившийся после POST кейс даёт mismatch без замены состава"""

    client = AdditivePlanClient(case_ids=[51], apply=False)
    service = service_module.TestyService(client)

    result = service.plan_cases_add(5, [61], expected_case_ids=[51], confirmation="5")

    assert result["before_case_ids"] == [51]
    assert result["after_case_ids"] == [51]
    assert result["verification_status"] == "mismatch"
    assert len([call for call in client.calls if call[0] == "POST"]) == 1
    assert all(call[0] != "PATCH" for call in client.calls)


def test_plan_add_skips_the_write_for_an_idempotent_no_op():
    """Уже присутствующий кейс не вызывает ни POST, ни PATCH"""

    client = AdditivePlanClient(case_ids=[51, 61])
    service = service_module.TestyService(client)

    result = service.plan_cases_add(5, [61], expected_case_ids=[51, 61], confirmation="5")

    assert result == {
        "id": 5,
        "before_case_ids": [51, 61],
        "after_case_ids": [51, 61],
        "added_case_ids": [],
        "verification_status": "verified",
    }
    assert all(call[0] not in {"POST", "PUT", "PATCH", "DELETE"} for call in client.calls)
    assert [call[3] for call in client.calls if call[0] != "PAGINATE"] == ["plan_get"]


def test_plan_add_refuses_confirmation_and_snapshot_drift_before_any_write():
    """Неверное подтверждение и устаревший снимок состава исключают запись"""

    client = AdditivePlanClient(case_ids=[51])
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as confirmation_error:
        service.plan_cases_add(5, [61], expected_case_ids=[51], confirmation="999")
    assert confirmation_error.value.code == "validation_error"

    with pytest.raises(service_module.TestyError) as snapshot_error:
        service.plan_cases_add(5, [61], expected_case_ids=[99], confirmation="5")
    assert snapshot_error.value.code == "conflict"

    assert all(call[0] not in {"POST", "PATCH"} for call in client.calls)


def test_plan_add_refuses_an_empty_selection_instead_of_adding_the_whole_suite():
    """Пустой included_cases не означает «весь сьют»: вызов останавливается до запроса"""

    client = AdditivePlanClient(case_ids=[51])
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_add_to_plans(5, {"project": 13, "current_suite": 300, "included_cases": []}, expected_case_ids=[51], confirmation="5")

    assert exc_info.value.code == "validation_error"
    assert "whole suite" in str(exc_info.value)
    assert all(call[0] not in {"POST", "PATCH"} for call in client.calls)


def test_plan_add_groups_cases_by_their_own_suite():
    """Маршрут требует current_suite, поэтому кейсы разных сьютов идут отдельными запросами"""

    client = AdditivePlanClient(case_ids=[], apply=True)
    service = service_module.TestyService(client)

    result = service.plan_cases_add(5, [51, 61], expected_case_ids=[], confirmation="5")

    posts = [call[2] for call in client.calls if call[0] == "POST"]
    assert posts == [
        {"project": 13, "current_suite": 300, "included_cases": [51], "test_plans": [5]},
        {"project": 13, "current_suite": 301, "included_cases": [61], "test_plans": [5]},
    ]
    assert result["added_case_ids"] == [51, 61]
    assert result["verification_status"] == "verified"


def test_bulk_copy_refuses_an_empty_selection_instead_of_copying_the_suite():
    """Пустой included_cases у bulk-copy копирует весь сьют upstream и потому отклоняется"""

    class BulkClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation))
            return []

        def close(self):
            pass

    client = BulkClient()
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_bulk_copy({"project": 13, "current_suite": 300, "included_cases": [], "dst_project": 13, "dst_suite": 300})

    assert exc_info.value.code == "validation_error"
    assert "whole suite" in str(exc_info.value)
    assert not client.calls


def test_bulk_copy_accepts_an_explicit_selection():
    """Явный список кейсов проходит и не требует select_all"""

    class BulkClient:
        config = type("Config", (), {"project_id": 13})()

        def __init__(self):
            self.calls = []

        def request(self, method, path, *, json=None, operation, params=None):
            self.calls.append((method, path, json, operation))
            if operation == "case_bulk_copy":
                return [{"id": 91}]
            return {"id": 91, "name": "copy", "suite": {"id": 300}}

        def close(self):
            pass

    client = BulkClient()
    service = service_module.TestyService(client)

    result = service.case_bulk_copy({"project": 13, "current_suite": 300, "included_cases": [51], "dst_project": 13, "dst_suite": 300})

    assert result["copied_count"] == 1
    assert result["verification_status"] == "verified"


def test_plan_add_does_not_fall_back_to_membership_replacement():
    """Отказ аддитивного маршрута не заменяется полной перезаписью состава"""

    client = AdditivePlanClient(case_ids=[51], fail=True)
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.plan_cases_add(5, [61], expected_case_ids=[51], confirmation="5")

    assert exc_info.value.code == "validation_error"
    assert "additive selection" in str(exc_info.value)
    assert all(call[0] != "PATCH" for call in client.calls)


class FullCollectionClient:
    """Отдаёт коллекции Testy страницами по 200 записей с DRF-ссылкой next"""

    config = type("Config", (), {"project_id": 13, "page_size": 100})()

    def __init__(self, results, attachments):
        self.sources = {
            endpoints_module.TestyApiEndpoints.results: results,
            endpoints_module.TestyApiEndpoints.attachments: attachments,
        }
        self.calls = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        if operation == "plan_test_get":
            return {"id": 9, "project": 13}
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, params=None, page=1, page_size=None, operation=None):
        params = dict(params or {})
        self.calls.append(("PAGINATE", path, params, page, page_size, operation))
        source = self.sources[path]
        start = (page - 1) * 200
        chunk = source[start : start + 200]
        next_page = (
            f"https://<internal host>test{path}?page={page + 1}" if start + 200 < len(source) else None
        )
        return {"results": [dict(item) for item in chunk], "next_page": next_page}


def test_result_and_attachment_lists_expose_every_upstream_page():
    """Локальные страницы списков собираются из всех upstream-страниц"""

    results = [{"id": number, "status": 1, "current_version": number} for number in range(1, 206)]
    attachments = [{"id": number, "name": f"file-{number}"} for number in range(1, 206)]
    client = FullCollectionClient(results, attachments)
    service = service_module.TestyService(client)

    first = service.result_list(9, page=1, page_size=200)
    assert [item["id"] for item in first["results"]] == list(range(1, 201))
    assert first["total"] == 205
    assert isinstance(first["next_page"], int)
    assert first["next_page"] == 2
    assert [item["version"] for item in first["results"]] == list(range(1, 201))

    second_100 = service.result_list(9, page=2, page_size=100)
    assert [item["id"] for item in second_100["results"]] == list(range(101, 201))
    assert second_100["total"] == 205
    assert isinstance(second_100["next_page"], int)
    assert second_100["next_page"] == 3

    second_200 = service.result_list(9, page=2, page_size=200)
    assert [item["id"] for item in second_200["results"]] == list(range(201, 206))
    assert second_200["total"] == 205
    assert second_200["next_page"] is None

    beyond = service.result_list(9, page=3, page_size=200)
    assert beyond == {"results": [], "total": 205, "next_page": None}

    offset = len(client.calls)
    filtered = service.result_list(9, test_run_id=77, page=1, page_size=200)
    assert [item["id"] for item in filtered["results"]] == list(range(1, 201))
    filtered_calls = [
        call
        for call in client.calls[offset:]
        if call[0] == "PAGINATE" and call[1] == endpoints_module.TestyApiEndpoints.results
    ]
    assert [call[3] for call in filtered_calls] == [1, 2]
    assert all(call[2] == {"project": 13, "test": 9, "test_runs": 77} for call in filtered_calls)
    assert all(call[4] == 200 for call in filtered_calls)

    first_attachments = service.attachment_list(project_id=13, page=1, page_size=100)
    assert [item["id"] for item in first_attachments["results"]] == list(range(1, 101))
    assert first_attachments["total"] == 205
    assert isinstance(first_attachments["next_page"], int)
    assert first_attachments["next_page"] == 2

    second_attachments = service.attachment_list(project_id=13, page=2, page_size=100)
    assert [item["id"] for item in second_attachments["results"]] == list(range(101, 201))
    assert second_attachments["total"] == 205
    assert isinstance(second_attachments["next_page"], int)
    assert second_attachments["next_page"] == 3

    last_attachments = service.attachment_list(project_id=13, page=2, page_size=200)
    assert [item["id"] for item in last_attachments["results"]] == list(range(201, 206))
    assert last_attachments["next_page"] is None

    beyond_attachments = service.attachment_list(project_id=13, page=3, page_size=200)
    assert beyond_attachments == {"results": [], "total": 205, "next_page": None}

    attachment_calls = [
        call
        for call in client.calls
        if call[0] == "PAGINATE" and call[1] == endpoints_module.TestyApiEndpoints.attachments
    ]
    assert attachment_calls
    assert all(call[2] == {"project": 13} for call in attachment_calls)
    assert all(call[4] == 200 for call in attachment_calls)


class PagingBoundaryClient:
    """Имитирует повторяющиеся и продолжающиеся дольше лимита next-страницы"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self, next_pages):
        self.next_pages = next_pages
        self.pages = []

    def request(self, method, path, *, json=None, operation, params=None):
        if operation == "plan_test_get":
            return {"id": 9, "project": 13}
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, params=None, page=1, page_size=None, operation=None):
        self.pages.append(page)
        return {"results": [{"id": page}], "next_page": self.next_pages.get(page)}


def test_pagination_cycles_and_page_caps_never_return_a_partial_list(monkeypatch):
    """Цикл next или превышение лимита страниц дают ошибку вместо усечённого списка"""

    cycle = PagingBoundaryClient(
        {
            1: "https://<internal host>test/api/v2/results/?page=2",
            2: "https://<internal host>test/api/v2/results/?page=2",
        }
    )
    with pytest.raises(service_module.TestyError) as cycle_error:
        service_module.TestyService(cycle).result_list(9)
    assert cycle_error.value.code == "upstream_error"
    assert "did not advance" in str(cycle_error.value)
    assert cycle.pages == [1, 2]

    monkeypatch.setattr(service_module, "MAX_PAGINATION_PAGES", 2)
    capped = PagingBoundaryClient(
        {
            1: "https://<internal host>test/api/v2/results/?page=2",
            2: "https://<internal host>test/api/v2/results/?page=3",
        }
    )
    with pytest.raises(service_module.TestyError) as cap_error:
        service_module.TestyService(capped).result_list(9)
    assert cap_error.value.code == "upstream_error"
    assert "safety limit" in str(cap_error.value)
    assert capped.pages == [1, 2]


class SingleScanStatusClient:
    """Имитирует запись плана с 205 результатами на двух upstream-страницах"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self):
        self.result_pages = []
        self.served = []

    def request(self, method, path, *, json=None, operation, params=None):
        if operation == "plan_test_get":
            return {"id": 9, "project": 13}
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, params=None, page=1, page_size=None, operation=None):
        if path == endpoints_module.TestyApiEndpoints.statuses:
            return {"results": [{"id": 1, "name": "Passed"}], "next_page": None}
        assert path == endpoints_module.TestyApiEndpoints.results
        assert params == {"project": 13, "test": 9}
        assert page_size == 200
        self.result_pages.append(page)
        if page == 1:
            records = [{"id": number, "test": 9, "project": 13, "status": 1} for number in range(1, 200)]
            records.append({"id": 500, "test": 9, "project": 13, "status": 1})
            next_page = "https://<internal host>test/api/v2/results/?page=2"
        else:
            records = [{"id": number, "test": 9, "project": 13, "status": 1} for number in range(200, 205)]
            next_page = None
        self.served.append(len(records))
        return {"results": records, "next_page": next_page}


def test_plan_test_status_set_scans_the_result_collection_once():
    """Смена статуса читает все результаты записи плана одним проходом"""

    client = SingleScanStatusClient()
    service = service_module.TestyService(client)

    result = service.plan_test_status_set(9, "Passed")

    assert result["status"] == "no_change"
    assert result["result_id"] == 500
    assert client.served == [200, 5]
    assert client.result_pages == [1, 2]


class ReviewBundleContextClient:
    """Считает повторные чтения плана, иерархии и состава для review_bundle"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self):
        self.plan_get_calls = 0
        self.hierarchy_calls = 0
        self.union_pages = []
        self.history_calls = []
        self.comment_calls = []
        self.case_ids = []

    def request(self, method, path, *, json=None, operation, params=None):
        if operation == "plan_test_get":
            return {"id": 1001, "plan": 7, "project": 13, "case": 2}
        if operation == "plan_get":
            self.plan_get_calls += 1
            return {"id": 7, "project": 13}
        if operation == "plan_tree":
            self.hierarchy_calls += 1
            return {
                "data": [
                    {
                        "id": 7,
                        "tests": [{"id": 1001}, {"id": 2003}, {"id": 2004}, {"id": 2005}],
                    }
                ]
            }
        if operation == "case_get":
            case_id = int(path.rstrip("/").rsplit("/", 1)[-1])
            self.case_ids.append(case_id)
            return {"id": case_id, "name": f"case-{case_id}"}
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, params=None, page=1, page_size=None, operation=None):
        if operation == "plan_tests_list":
            self.union_pages.append(page)
            assert params == {"project": 13, "parent": 7}
            if page == 1:
                return {
                    "results": [
                        {"id": 1001, "plan": 7, "case": 2},
                        {"id": 2002, "plan": 7, "case": 2},
                        {"id": 2003, "plan": 7, "case": 1},
                    ],
                    "next_page": "https://<internal host>test/api/v2/testplans/union?page=2",
                }
            return {
                "results": [
                    {"id": 2004, "plan": 7, "case": 3},
                    {"id": 2005, "plan": 7, "case": 4},
                ],
                "next_page": None,
            }
        if operation == "case_history":
            self.history_calls.append((path, page, page_size))
            return {"results": [], "next_page": None}
        if operation == "comment_list":
            self.comment_calls.append((path, params, page, page_size))
            return {"results": [], "next_page": None}
        raise AssertionError(f"unexpected paginate {operation}")


def test_review_bundle_bounds_unique_cases_and_loads_context_once():
    """review_bundle ограничивает уникальные кейсы и не перечитывает план и иерархию"""

    bounded_client = ReviewBundleContextClient()
    bounded = service_module.TestyService(bounded_client).review_bundle(plan_test_id=1001, max_cases=2)

    assert len(bounded["tests"]) == 2
    assert {int(item["case"]["id"]) for item in bounded["tests"]} == {1, 2}
    assert 1001 in {int(item["plan_test"]["id"]) for item in bounded["tests"]}
    assert bounded["truncated"]["cases"] is True
    assert bounded_client.plan_get_calls == 1
    assert bounded_client.hierarchy_calls == 1
    assert bounded_client.union_pages == [1]
    assert len(bounded_client.history_calls) == 2
    assert all(call[2] == 200 for call in bounded_client.history_calls)
    assert bounded["truncated"]["history"] is False
    assert len(bounded_client.comment_calls) == 2
    assert all(call[3] == 200 for call in bounded_client.comment_calls)
    assert bounded["truncated"]["comments"] is False

    full_client = ReviewBundleContextClient()
    full = service_module.TestyService(full_client).review_bundle(plan_test_id=1001, max_cases=None)

    assert len(full["tests"]) == 4
    assert {int(item["case"]["id"]) for item in full["tests"]} == {1, 2, 3, 4}
    assert full["truncated"] == {"cases": False, "history": False, "comments": False}
    assert full_client.plan_get_calls == 1
    assert full_client.hierarchy_calls == 1
    assert full_client.union_pages == [1, 2]
    assert len(full_client.history_calls) == 4
    assert all(call[2] == 200 for call in full_client.history_calls)
    assert len(full_client.comment_calls) == 4
    assert all(call[3] == 200 for call in full_client.comment_calls)


class ResolveCaseClient:
    """Имитирует поиск записи кейса в своём и чужом проекте"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self, *, project, plan_test_id):
        self.project = project
        self.plan_test_id = plan_test_id
        self.request_calls = []
        self.paginate_calls = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.request_calls.append((method, path, operation))
        if operation == "case_get":
            return {"id": 555, "project": self.project}
        if operation == "plan_get":
            return {"id": 5, "project": self.project}
        if operation == "plan_tree":
            return {"data": [{"id": 5, "tests": []}]}
        raise AssertionError(f"unexpected operation {operation}")

    def paginate(self, path, *, params=None, page=1, page_size=None, operation=None):
        self.paginate_calls.append((path, params, page, page_size, operation))
        if operation == "case_tests":
            return {"results": [{"id": self.plan_test_id, "case": 555}], "next_page": None}
        if operation == "plan_list":
            return {"results": [{"id": 5, "project": self.project}], "next_page": None}
        if operation == "plan_tests_list":
            return {"results": [{"id": self.plan_test_id, "plan": 5, "case": 555}], "next_page": None}
        raise AssertionError(f"unexpected paginate {operation}")


def test_review_bundle_resolves_a_configured_project_case_through_case_tests():
    """Кейс настроенного проекта разрешается одним case_tests без обхода планов"""

    configured = ResolveCaseClient(project=13, plan_test_id=4242)
    resolved = service_module.TestyService(configured).resolve_case_to_any_plan_test(555)

    assert resolved == 4242
    assert [call[4] for call in configured.paginate_calls] == ["case_tests"]
    case_tests_call = configured.paginate_calls[0]
    assert case_tests_call[0] == endpoints_module.TestyApiEndpoints.test_case_tests.format(case_id=555)
    assert case_tests_call[2:4] == (1, 200)

    foreign = ResolveCaseClient(project=77, plan_test_id=5151)
    resolved = service_module.TestyService(foreign).resolve_case_to_any_plan_test(555)

    assert resolved == 5151
    operations = [call[4] for call in foreign.paginate_calls]
    assert "case_tests" not in operations
    assert operations.count("plan_list") == 1
    assert operations.count("plan_tests_list") == 1
    plan_list_call = next(call for call in foreign.paginate_calls if call[4] == "plan_list")
    assert plan_list_call[0] == endpoints_module.TestyApiEndpoints.testplans
    assert plan_list_call[1] == {"project": 77}
    union_call = next(call for call in foreign.paginate_calls if call[4] == "plan_tests_list")
    assert union_call[0] == endpoints_module.TestyApiEndpoints.testplans_union
    assert union_call[1] == {"project": 77, "parent": 5}
    assert any(operation == "plan_tree" for _, _, operation in foreign.request_calls)


class BatchUpdateClient:
    """Имитирует пакетные обновления кейсов с ошибками на выбранных идентификаторах"""

    config = type("Config", (), {"project_id": 13})()

    def __init__(self, errors=None):
        self.errors = dict(errors or {})
        self.names = {}
        self.calls = []

    def request(self, method, path, *, json=None, operation, params=None):
        self.calls.append((method, path, json, operation, params))
        case_id = int(path.rstrip("/").rsplit("/", 1)[-1])
        if operation == "case_get":
            if case_id in self.errors:
                raise self.errors[case_id]
            return {
                "id": case_id,
                "project": 13,
                "version": 4,
                "name": self.names.get(case_id, f"case-{case_id}"),
                "steps": [],
            }
        if operation == "case_update":
            self.names[case_id] = json["name"]
            return {"id": case_id}
        raise AssertionError(f"unexpected operation {operation}")

    def close(self):
        pass


def _batch_updates():
    return [
        {"case_id": 5, "patch": {"name": "first"}, "expected_version": 4},
        {"case_id": 6, "patch": {"name": "second"}, "expected_version": 4},
    ]


def test_case_update_batch_is_not_retryable_after_a_partial_success():
    """Частично выполненный batch не предлагается повторять целиком"""

    client = BatchUpdateClient(
        {
            6: service_module.TestyError(
                "upstream_error",
                "Testy read timed out",
                operation="case_get",
                retryable=True,
            )
        }
    )
    service = service_module.TestyService(client)

    with pytest.raises(service_module.TestyError) as exc_info:
        service.case_update_batch(_batch_updates())

    error = exc_info.value
    assert error.code == "upstream_error"
    assert error.retryable is False
    assert error.data["completed_case_ids"] == [5]
    assert error.data["failed_case_ids"] == [6]
    assert [item["verification_status"] for item in error.data["results"]] == ["verified", "failed"]

    first_case_error = BatchUpdateClient(
        {5: service_module.TestyError("validation_error", "bad patch", operation="case_get")}
    )
    with pytest.raises(service_module.TestyError) as first_error_info:
        service_module.TestyService(first_case_error).case_update_batch(_batch_updates())

    first_error = first_error_info.value
    assert first_error.retryable is False
    assert first_error.data["completed_case_ids"] == []
    assert first_error.data["failed_case_ids"] == [5]
    assert all(call[3] != "case_update" for call in first_case_error.calls)

    uncertain_error = BatchUpdateClient(
        {
            5: service_module.TestyError(
                "upstream_error",
                "Testy outcome is unknown",
                operation="case_get",
                retryable=True,
                data={"partial_mutation": "possible"},
            )
        }
    )
    with pytest.raises(service_module.TestyError) as uncertain_info:
        service_module.TestyService(uncertain_error).case_update_batch(_batch_updates())

    assert uncertain_info.value.retryable is False
    assert uncertain_info.value.data["completed_case_ids"] == []


def test_config_and_overview_expose_the_setup_path_without_a_secret(monkeypatch, tmp_path):
    """Онбординг объясняет настройку из ответа MCP, в том числе при явном пути"""

    for name in transport_module.ENV_SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTY_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setattr(transport_module, "LOADED_ENV_FILE", None)
    service = service_module.TestyService(transport_module.TestyClient(settings_without_credentials()))
    server = server_module.build_server(lambda: service)

    payload = invoke(server, "testy_config", {}).structured_content
    config = payload["data"]
    overview = service_module.TestyService(FakeService).overview()

    assert config["configured"] is False
    message = config["first_message"]
    assert all(key in message for key in ("TESTY_URL", "TESTY_PROJECT_ID", "TESTY_API_TOKEN"))
    help_text = config["help"]
    for action in ("добавь аккаунт Testy", "открой админку Testy"):
        assert action in message and action in help_text.splitlines()[0]
    assert "Вручную:\n1. Откройте файл настроек" in help_text
    assert str(tmp_path / "missing.env") in help_text
    assert str(transport_module.HOME_CONFIG_PATH) not in help_text
    assert all(key in help_text for key in ("TESTY_URL", "TESTY_DEV_URL", "TESTY_PROJECT_ID", "TESTY_API_TOKEN"))
    assert "/projects/" in help_text
    assert "Покажи один тест-кейс из моего проекта в Тейсти" in help_text
    assert any(entry["name"] == "testy-onboarding" for entry in overview["skills"])
