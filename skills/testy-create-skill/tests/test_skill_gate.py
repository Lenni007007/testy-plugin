"""Проверяет машинные гейты создания скиллов Testy на временных git-репозиториях"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
GATE_SCRIPT = REPO_ROOT / "skills" / "testy-create-skill" / "scripts" / "skill_gate.py"
sys.path.insert(0, str(GATE_SCRIPT.parent))

import skill_gate  # noqa: E402


SKILL_NAME = "testy-fixture-op"

READ_ONLY_SKILL = """---
name: @name@
description: 'Поставляется плагином Testy, нужен его MCP-сервер. Показывает тестовый ресурс. Только чтение. Используйте, когда нужно получить тестовый ресурс.'
compatibility: 'Requires the testy plugin: its MCP server provides the read tool this skill calls.'
---

# Fixture Read

Owns the fixture read and never writes to Testy.

## Input

Accept one case id and refuse the request when it is missing.

## Testy access

Read the connection context with `testy_config` first. If `configured` is `false`, name the returned `settings_template` and `setup_command` and stop. Never call Testy HTTP endpoints.

- `testy_fixture_read` — read the fixture resource.

## Workflow

1. Read `testy_config`.
2. Call `testy_fixture_read` and render the result.

## Output

Report in Russian, quoting the tool payload verbatim.

```
{"status":"verified"}
```

## Rules

- Never guess a case id.

## Related Sources

- the plugin's own `README.md`
"""

WRITE_SKILL = """---
name: @name@
description: 'Поставляется плагином Testy, нужен его MCP-сервер. Меняет статус одного кейса за одну запись с проверкой результата. Используйте, когда нужно задать тестовый статус.'
compatibility: 'Requires the testy plugin: its MCP server provides the read and write tools this skill calls.'
---

# Fixture Op

Owns the fixture write sequence and never delegates it.

## Input

Accept one case id and one status; refuse the request when either is missing.

## Testy access

Read the connection context with `testy_config` first. If `configured` is `false`, name the returned `settings_template` and `setup_command` and stop. If `access` is `read`, the session cannot change Testy: report that, name `TESTY_MCP_ACCESS` in the settings file, and stop. Never call Testy HTTP endpoints.

- `testy_fixture_read` — read the current fixture resource;
- `testy_fixture_op` — set the fixture status in one verified write.

## Workflow

1. Read `testy_config`.
2. Read the current resource with `testy_fixture_read`.
3. Ask for the explicit authorization, then call `testy_fixture_op` with `dry_run` first.

## Output

Report in Russian, quoting the tool payload verbatim.

```
{"status":"verified"}
```

## Rules

- Never write without explicit user authorization.
- Always take a fresh read of the current version before the write.
- Verify every write by re-reading the resource.
- Stop after the first error and report the partial result.

## Related Sources

- the plugin's own `README.md`
"""

CONTRIBUTOR_SKILL = """---
name: @name@
description: 'Инструмент репозитория исходников плагина Testy. Проверяет тестовый интерфейс в исходниках. Используйте, когда разработчику нужен отчёт об интерфейсе.'
compatibility: 'Requires the testy-plugin source repository: the checkout with testy-mcp/.'
disable-model-invocation: true
---

# Fixture Tooling

Owns the fixture inspection and never delegates it to a consumer skill.

## Input

Accept one fixture name and refuse the request when it is missing.

## Testy access

Read the checkout directly and never call Testy: the workflow needs no credentials, no
HTTP endpoint, and no MCP session.

## Workflow

1. Read the fixture resource of the checkout.
2. Print the report.

## Output

Report in Russian, quoting the tool payload verbatim.

```
{"status":"verified"}
```

## Rules

- Never write to the checkout.

## Related Sources

- `testy-mcp/testy_mcp/server.py`
"""

SERVER_TEMPLATE = '''"""Fixture MCP server."""


class _Annotations:
    """Повторяет аннотации безопасности MCP-инструмента."""

    def __init__(self, read_only, destructive, idempotent, open_world):
        self.read_only_hint = read_only
        self.destructive_hint = destructive
        self.idempotent_hint = idempotent
        self.open_world_hint = open_world


class _Tool:
    """Описывает объявленный fixture-инструмент."""

    def __init__(
        self, name, description, schema, *, read_only=False, destructive=False, idempotent=False, open_world=False
    ):
        self.name = name
        self.description = description
        self.input_schema = schema
        self.annotations = _Annotations(read_only, destructive, idempotent, open_world)


def _schema(properties, required=None):
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


def _tool(name, description, schema, *, read_only=False, destructive=False, idempotent=False, open_world=False):
    return _Tool(
        name,
        description,
        schema,
        read_only=read_only,
        destructive=destructive,
        idempotent=idempotent,
        open_world=open_world,
    )


def tool_definitions():
    return [
@DEFINITIONS@    ]


async def call_tool(_request, params):
    """Fixture dispatch."""

    dispatch = {
@DISPATCH@    }
    return dispatch
'''

SERVICE_TEMPLATE = '''"""Fixture service."""


class TestyService:
    """Fixture service."""

    def capabilities(self):
        return @CAPABILITIES@

@METHODS@
'''

CLIENT_TEMPLATE = '''"""Fixture client."""


class TestyMcpClient:
    """Fixture client."""

@METHODS@
'''

PACKAGE_TESTS_TEMPLATE = '''"""Fixture package tests."""


@TESTS@
'''

README_TEMPLATE = """# testy

Current release: plugin version — `@PLUGIN_VERSION@`, package version — `@PACKAGE_VERSION@`.

## Install

```bash
omp plugin install testy@mlg-qa
```

## Skills

| Skill | Purpose |
|---|---|
@SKILL_ROW@

## MCP server

`testy-mcp-server` exposes @TOOL_COUNT@ tools over the Testy REST API.

Skills are also invoked by name: @AUTOCOMPLETE@.
"""

README_RU_TEMPLATE = """# testy

Текущий релиз: plugin version — `@PLUGIN_VERSION@`, package version — `@PACKAGE_VERSION@`.

## Установка

```bash
omp plugin install testy@mlg-qa
```

## Скиллы

| Скилл | Назначение |
|---|---|
@SKILL_ROW@

## MCP-сервер

`testy-mcp-server` — stdio-сервер с @TOOL_COUNT@ инструментами над REST API Тейсти.

Скиллы вызываются и по имени: @AUTOCOMPLETE@.
"""

CHANGELOG_HEADER = """# История изменений

"""

MCP_CONFIG = """{
  "mcpServers": {
    "api": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "${CLAUDE_PLUGIN_ROOT}/testy-mcp", "testy-mcp-server"],
      "env": {
        "TESTY_URL": "${user_config.testy_url}",
        "TESTY_PROJECT_ID": "${user_config.testy_project_id}",
        "TESTY_USERNAME": "${user_config.testy_username}",
        "TESTY_PASSWORD": "${user_config.testy_password}",
        "TESTY_API_TOKEN": "${user_config.testy_api_token}"
      }
    }
  }
}
"""

CLAUDE_MANIFEST = """{
  "name": "testy",
  "version": "@PLUGIN_VERSION@",
  "userConfig": {
    "testy_url": {"type": "string", "title": "Testy URL", "description": "Base URL of the instance."},
    "testy_project_id": {"type": "string", "title": "Project", "description": "Default project id."},
    "testy_username": {"type": "string", "title": "Login", "description": "Account login."},
    "testy_password": {"type": "string", "title": "Password", "description": "Account password.", "sensitive": true},
    "testy_api_token": {"type": "string", "title": "Token", "description": "Static API token.", "sensitive": true}
  }
}
"""

AGENT_PLUGIN_MANIFEST = """{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
  "name": "testy",
  "version": "@PLUGIN_VERSION@"
}
"""

AGENT_PLUGIN_MCP = """{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
  "mcpServers": {
    "api": {
      "type": "stdio",
      "command": "./bin/testy-mcp-server",
      "args": []
    }
  }
}
"""

AGENT_PLUGIN_LAUNCHER = "#!/bin/sh\nexit 0\n"

GEMINI_MANIFEST = """{
  "name": "testy",
  "version": "@PLUGIN_VERSION@",
  "mcpServers": {
    "api": {
      "command": "uvx",
      "args": ["--from", "${extensionPath}/testy-mcp", "testy-mcp-server"],
      "cwd": "${extensionPath}"
    }
  }
}
"""


@dataclass(frozen=True)
class ToolSpec:
    """Описывает инструмент fixture-сервера"""

    name: str
    description: str
    method: str
    properties: dict
    required: list
    annotations: str = ""


CONFIG_TOOL = ToolSpec(
    name="testy_config",
    description="Return the resolved non-secret Testy configuration.",
    method="config",
    properties={},
    required=[],
    annotations=", read_only=True",
)
READ_TOOL = ToolSpec(
    name="testy_fixture_read",
    description="Read a fixture resource.",
    method="fixture_read",
    properties={"case_id": {"type": "integer", "minimum": 1}},
    required=["case_id"],
    annotations=", read_only=True",
)
OP_TOOL = ToolSpec(
    name="testy_fixture_op",
    description="Set the fixture status in one verified write.",
    method="fixture_op",
    properties={"case_id": {"type": "integer", "minimum": 1}, "status": {"type": "string", "minLength": 1}},
    required=["case_id", "status"],
    annotations=", idempotent=True",
)
LEGACY_TOOL = ToolSpec(
    name="testy_fixture_legacy",
    description="Legacy fixture resource.",
    method="fixture_legacy",
    properties={"case_id": {"type": "integer", "minimum": 1}},
    required=["case_id"],
    annotations=", read_only=True",
)
CANON_TOOLS = [
    ToolSpec(
        name="testy_autotest_metadata_sync",
        description="Bind a case to its autotest in one verified write.",
        method="autotest_metadata_sync",
        properties={
            "case_id": {"type": "integer", "minimum": 1},
            "auto_name": {"type": "string", "minLength": 1},
            "replace_status_new": {"type": "boolean"},
        },
        required=["case_id", "auto_name", "replace_status_new"],
        annotations=", destructive=True, idempotent=True",
    ),
    ToolSpec(
        name="testy_case_get",
        description="Get one Testy case.",
        method="case_get",
        properties={"case_id": {"type": "integer", "minimum": 1}},
        required=["case_id"],
        annotations=", read_only=True",
    ),
    ToolSpec(
        name="testy_case_version_restore",
        description="Restore a case version.",
        method="case_restore_version",
        properties={
            "case_id": {"type": "integer", "minimum": 1},
            "version": {"type": "integer", "minimum": 1},
            "expected_version": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "confirmation": {"type": "string"},
        },
        required=["case_id", "version", "expected_version", "confirmation"],
        annotations=", destructive=True",
    ),
    ToolSpec(
        name="testy_case_update",
        description="Apply an allowed patch with read-modify-write preservation.",
        method="case_update",
        properties={
            "case_id": {"type": "integer", "minimum": 1},
            "patch": {"type": "object"},
            "expected_version": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
        },
        required=["case_id", "patch", "expected_version"],
    ),
    ToolSpec(
        name="testy_case_labels_add",
        description="Add labels to a case without removing existing ones.",
        method="case_labels_add",
        properties={"case_id": {"type": "integer", "minimum": 1}, "labels": {"type": "array"}},
        required=["case_id", "labels"],
    ),
    ToolSpec(
        name="testy_case_labels_remove",
        description="Remove labels from a case after version and confirmation checks.",
        method="case_labels_remove",
        properties={
            "case_id": {"type": "integer", "minimum": 1},
            "labels": {"type": "array"},
            "expected_version": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "confirmation": {"type": "string"},
        },
        required=["case_id", "labels", "expected_version", "confirmation"],
        annotations=", destructive=True",
    ),
]


@dataclass
class Fixture:
    """Хранит собранный fixture-репозиторий и его ожидаемые поверхности"""

    root: Path
    skill_name: str
    tools: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    catalog: list[dict] = field(default_factory=list)


def _write(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _git(root: Path, *arguments: str) -> None:
    environment = {
        **os.environ,
        "GIT_AUTHOR_NAME": "gate",
        "GIT_AUTHOR_EMAIL": "gate@example.com",
        "GIT_COMMITTER_NAME": "gate",
        "GIT_COMMITTER_EMAIL": "gate@example.com",
    }
    subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )


def _server_source(tools: list[ToolSpec]) -> str:
    definitions = "".join(
        f'        _tool("{tool.name}", "{tool.description}", _schema({tool.properties!r}, {tool.required!r})'
        f"{tool.annotations}),\n"
        for tool in tools
    )
    dispatch = "".join(
        f'            "{tool.name}": lambda: service.{tool.method}(params["case_id"]),\n' for tool in tools
    )
    return SERVER_TEMPLATE.replace("@DEFINITIONS@", definitions).replace("@DISPATCH@", dispatch)


def _service_source(tools: list[ToolSpec], capabilities: dict[str, list[str]]) -> str:
    methods = "".join(
        f'    def {tool.method}(self, case_id):\n        """Fixture method."""\n\n        return {{"id": case_id}}\n\n'
        for tool in tools
    )
    return SERVICE_TEMPLATE.replace("@CAPABILITIES@", repr(capabilities)).replace("@METHODS@", methods)


def _client_source(tools: list[ToolSpec]) -> str:
    methods = "".join(
        f'    def {tool.method}(self, case_id):\n        """Fixture client method."""\n\n'
        f'        return self.call_tool("{tool.name}", {{"case_id": case_id}})\n\n'
        for tool in tools
    )
    return CLIENT_TEMPLATE.replace("@METHODS@", methods)


def _package_tests_source(tools: list[ToolSpec]) -> str:
    tests = "".join(
        f'def test_public_client_maps_{tool.method}_arguments():\n    assert "{tool.name}"\n\n\n'
        f'def test_{tool.method}_catalog_entry():\n    assert "{tool.name}"\n    assert "{tool.description}"\n\n\n'
        for tool in tools
    )
    return PACKAGE_TESTS_TEMPLATE.replace("@TESTS@", tests)


def _readme(
    *, skill_row: str, tool_count: int, plugin_version: str, package_version: str, autocomplete: str, name: str = "README.md"
) -> str:
    template = README_TEMPLATE if name == "README.md" else README_RU_TEMPLATE
    return (
        template.replace("@SKILL_ROW@", skill_row)
        .replace("@TOOL_COUNT@", str(tool_count))
        .replace("@PLUGIN_VERSION@", plugin_version)
        .replace("@PACKAGE_VERSION@", package_version)
        .replace("@AUTOCOMPLETE@", autocomplete)
    )


def _pyproject(version: str, tool_count: int) -> str:
    return (
        "[project]\n"
        'name = "testy-mcp"\n'
        f'version = "{version}"\n'
        f'description = "Testy MCP server: {tool_count} tools over the Testy REST API"\n'
    )


def _uv_lock(version: str) -> str:
    return f'version = 1\n\n[[package]]\nname = "testy-mcp"\nversion = "{version}"\n'


def _changelog(version: str, package_version: str, extra: str = "") -> str:
    return (
        CHANGELOG_HEADER
        + f"## {version} — 2026-09-20\n\nПлагин {version}, пакет `testy-mcp` {package_version}.\n{extra}\n"
        + "## 0.2.24 — 2026-09-19\n\nПлагин 0.2.24, пакет `testy-mcp` 0.2.18.\n"
    )


def build_repo(
    root: Path,
    *,
    scope: str,
    op_at_base: bool = False,
    legacy_at_base: bool = False,
    plugin_version: str | None = None,
    package_version: str | None = None,
    extra_tools: tuple[ToolSpec, ...] = (),
    skill_name: str = SKILL_NAME,
    skill_source: Path | None = None,
    skill_template: str | None = None,
) -> Fixture:
    """Собирает base-коммит и рабочие правки fixture-репозитория"""

    base_readme = _readme(
        skill_row="",
        tool_count=2,
        plugin_version="0.2.24",
        package_version="0.2.18",
        autocomplete="`$testy-fixture-read`",
    )
    base_tools = [CONFIG_TOOL, READ_TOOL, *extra_tools]
    if op_at_base:
        base_tools.append(dataclasses.replace(OP_TOOL, description="Set the fixture resource."))
    if legacy_at_base:
        base_tools.append(LEGACY_TOOL)
    _write(root, "testy-mcp/testy_mcp/server.py", _server_source(base_tools))
    _write(root, "testy-mcp/testy_mcp/_service.py", _service_source(base_tools, {"fixture": ["read"]}))
    _write(root, "testy-mcp/testy_mcp/client.py", _client_source(base_tools))
    _write(root, "testy-mcp/tests/test_server.py", _package_tests_source(base_tools))
    _write(root, "testy-mcp/pyproject.toml", _pyproject("0.2.18", len(base_tools)))
    _write(root, "testy-mcp/uv.lock", _uv_lock("0.2.18"))
    _write(root, ".claude-plugin/plugin.json", CLAUDE_MANIFEST.replace("@PLUGIN_VERSION@", "0.2.24"))
    _write(
        root,
        ".claude-plugin/marketplace.json",
        '{"plugins": [{"name": "testy", "version": "0.2.24", "source": "./"}]}\n',
    )
    _write(root, ".mcp.json", MCP_CONFIG)
    _write(root, "plugin.json", AGENT_PLUGIN_MANIFEST.replace("@PLUGIN_VERSION@", "0.2.24"))
    _write(root, "mcp.json", AGENT_PLUGIN_MCP)
    _write(root, "bin/testy-mcp-server", AGENT_PLUGIN_LAUNCHER)
    os.chmod(root / "bin/testy-mcp-server", 0o755)
    _write(root, "gemini-extension.json", GEMINI_MANIFEST.replace("@PLUGIN_VERSION@", "0.2.24"))
    _write(root, ".gitignore", "__pycache__/\n*.py[cod]\n")
    _write(root, "README.md", base_readme)
    _write(root, "README.ru.md", _readme(
        skill_row="",
        tool_count=2,
        plugin_version="0.2.24",
        package_version="0.2.18",
        autocomplete="`$testy-fixture-read`",
        name="README.ru.md",
    ))
    _write(root, "CHANGELOG.md", _changelog("0.2.24", "0.2.18"))
    _write(root, "AGENTS.md", "Current release: plugin `0.2.24`, package `0.2.18`.\n")
    _git(root, "init")
    _git(root, "add", "-A")
    _git(root, "-c", "commit.gpgsign=false", "commit", "-m", "base")

    resolved_plugin = plugin_version or "0.2.25"
    resolved_package = package_version or ("0.2.19" if scope == "mcp-extension" else "0.2.18")
    if scope == "mcp-extension":
        current_tools = [CONFIG_TOOL, READ_TOOL, *extra_tools, OP_TOOL]
        _write(root, "testy-mcp/testy_mcp/server.py", _server_source(current_tools))
        _write(root, "testy-mcp/testy_mcp/_service.py", _service_source(current_tools, {"fixture": ["read", "write"]}))
        _write(root, "testy-mcp/testy_mcp/client.py", _client_source(current_tools))
        _write(root, "testy-mcp/tests/test_server.py", _package_tests_source(current_tools))
        _write(root, "testy-mcp/pyproject.toml", _pyproject(resolved_package, len(current_tools)))
        _write(root, "testy-mcp/uv.lock", _uv_lock(resolved_package))
        tools = [OP_TOOL.name]
        capabilities = ["fixture:write"]
        skill_body = WRITE_SKILL
    else:
        tools = []
        capabilities = []
        skill_body = READ_ONLY_SKILL
    tool_count = len(current_tools) if scope == "mcp-extension" else len(base_tools)
    _write(root, ".claude-plugin/plugin.json", CLAUDE_MANIFEST.replace("@PLUGIN_VERSION@", resolved_plugin))
    _write(root, "plugin.json", AGENT_PLUGIN_MANIFEST.replace("@PLUGIN_VERSION@", resolved_plugin))
    _write(root, "gemini-extension.json", GEMINI_MANIFEST.replace("@PLUGIN_VERSION@", resolved_plugin))
    _write(
        root,
        ".claude-plugin/marketplace.json",
        f'{{"plugins": [{{"name": "testy", "version": "{resolved_plugin}", "source": "./"}}]}}\n',
    )
    updates = {
        "README.md": _readme(
            skill_row=f"| `{skill_name}` | Fixture capability |",
            tool_count=tool_count,
            plugin_version=resolved_plugin,
            package_version=resolved_package,
            autocomplete=f"`${skill_name}`",
        ),
        "README.ru.md": _readme(
            skill_row=f"| `{skill_name}` | Fixture capability |",
            tool_count=tool_count,
            plugin_version=resolved_plugin,
            package_version=resolved_package,
            autocomplete=f"`${skill_name}`",
            name="README.ru.md",
        ),
    }
    for name, content in updates.items():
        _write(root, name, content)
    _write(
        root,
        "CHANGELOG.md",
        _changelog(resolved_plugin, resolved_package, extra=f"\n- Добавлен скилл `{skill_name}`.\n"),
    )
    _write(root, "AGENTS.md", f"Current release: plugin `{resolved_plugin}`, package `{resolved_package}`.\n")
    if skill_source is not None:
        _write(root, f"skills/{skill_name}/SKILL.md", skill_source.read_text(encoding="utf-8"))
    else:
        _write(root, f"skills/{skill_name}/SKILL.md", (skill_template or skill_body).replace("@name@", skill_name))
    return Fixture(
        root=root,
        skill_name=skill_name,
        tools=tools,
        capabilities=capabilities,
        catalog=skill_gate.collect_tool_catalog(root),
    )


class GateTestCase(unittest.TestCase):
    """Даёт временный git-репозиторий и обёртки над гейтом"""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fixture: Fixture | None = None

    def build(self, scope: str, **options) -> Fixture:
        self.fixture = build_repo(self.root, scope=scope, **options)
        return self.fixture

    def refresh_catalog(self) -> list[dict]:
        assert self.fixture is not None
        self.fixture.catalog = skill_gate.collect_tool_catalog(self.root)
        return self.fixture.catalog

    def report(self, scope: str, phase: str = "draft") -> skill_gate.Report:
        fixture = self.fixture
        assert fixture is not None
        validator = skill_gate.validate_draft if phase == "draft" else skill_gate.validate_release
        return validator(
            self.root, fixture.skill_name, scope, fixture.tools, fixture.capabilities, fixture.catalog, "HEAD"
        )

    def errors(self, scope: str, phase: str = "draft") -> str:
        return "\n".join(self.report(scope, phase).errors)

    def edit(self, relative: str, old: str, new: str) -> None:
        path = self.root / relative
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), encoding="utf-8")


class CatalogTests(GateTestCase):
    def test_catalog_reads_the_current_checkout(self) -> None:
        catalog = skill_gate.collect_tool_catalog(REPO_ROOT)

        index = {item["name"]: item for item in catalog}
        self.assertIn("testy_config", index)
        self.assertIn("testy_autotest_metadata_sync", index)
        self.assertIn("testy_plan_test_status_set", index)
        self.assertTrue(index["testy_config"]["read_only"])
        self.assertTrue(index["testy_plan_test_status_set"]["idempotent"])
        self.assertTrue(all(item["open_world"] is False for item in catalog))
        self.assertTrue(all(item["additional_properties"] is False for item in catalog))

    def test_catalog_restores_the_environment(self) -> None:
        previous = os.environ.get("TESTY_ENV_FILE")
        skill_gate.collect_tool_catalog(REPO_ROOT)

        self.assertEqual(os.environ.get("TESTY_ENV_FILE"), previous)

    def write_frontmatter(self, block: str) -> Path:
        path = self.root / "SKILL.md"
        path.write_text(f"---\n{block}---\n\nbody\n", encoding="utf-8")
        return path

    def test_parse_frontmatter_reads_the_three_fields(self) -> None:
        path = self.write_frontmatter(
            "name: testy-x\n"
            "description: 'Поставляется плагином Testy, нужен его MCP-сервер. Режим: только чтение.'\n"
            "compatibility: 'Requires the testy plugin: its MCP server.'\n"
        )

        fields = skill_gate.parse_frontmatter(path)

        self.assertEqual(fields["name"], "testy-x")
        self.assertEqual(fields["description"], "Поставляется плагином Testy, нужен его MCP-сервер. Режим: только чтение.")
        self.assertEqual(fields["compatibility"], "Requires the testy plugin: its MCP server.")

    def test_parse_frontmatter_rejects_an_unquoted_colon_scalar(self) -> None:
        path = self.write_frontmatter("name: testy-x\ndescription: Поставляется плагином Testy, нужен его MCP-сервер. Режим: только чтение.\n")

        with self.assertRaisesRegex(ValueError, "colon followed by a space"):
            skill_gate.parse_frontmatter(path)

    def test_parse_frontmatter_rejects_an_unclosed_quote(self) -> None:
        path = self.write_frontmatter("name: testy-x\ndescription: 'Поставляется плагином Testy, нужен его MCP-сервер.\n")

        with self.assertRaisesRegex(ValueError, "never closes"):
            skill_gate.parse_frontmatter(path)

    def test_parse_frontmatter_decodes_escaped_single_quotes(self) -> None:
        path = self.write_frontmatter("name: testy-x\ndescription: 'the project''s dictionary'\n")

        self.assertEqual(skill_gate.parse_frontmatter(path)["description"], "the project's dictionary")

    def test_parse_frontmatter_reads_a_double_quoted_scalar(self) -> None:
        path = self.write_frontmatter('name: testy-x\ndescription: "a: b"\n')

        self.assertEqual(skill_gate.parse_frontmatter(path)["description"], "a: b")

    def test_parse_frontmatter_rejects_a_duplicate_field(self) -> None:
        path = self.write_frontmatter("name: testy-x\nname: testy-y\n")

        with self.assertRaisesRegex(ValueError, "declared twice"):
            skill_gate.parse_frontmatter(path)

    def test_every_shipped_skill_frontmatter_parses_as_yaml(self) -> None:
        roots = sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        self.assertGreaterEqual(len(roots), 8)

        for path in roots:
            with self.subTest(skill=path.parent.name):
                fields = skill_gate.parse_frontmatter(path)
                self.assertEqual(fields["name"], path.parent.name)
                self.assertIn("Используйте, когда", fields["description"])
                self.assertLessEqual(len(fields["description"]), 1024)
                self.assertTrue(fields["description"].startswith((
                    "Поставляется плагином Testy, нужен его MCP-сервер.",
                    "Инструмент репозитория исходников плагина Testy.",
                )))
                self.assertTrue(fields["compatibility"].startswith((
                    "Requires the testy plugin:",
                    "Requires the testy-plugin source repository:",
                )))


class DraftGateTests(GateTestCase):
    def test_draft_is_ready_for_a_read_only_skill(self) -> None:
        self.build("skill-only")

        report = self.report("skill-only")

        self.assertEqual(report.errors, [])
        self.assertEqual(
            report.checks,
            ["name", "frontmatter", "sections", "arguments", "assets", "scripts", "tool-catalog", "changed-paths"],
        )

    def test_draft_is_ready_for_a_contributor_skill(self) -> None:
        self.build("skill-only", skill_template=CONTRIBUTOR_SKILL)

        report = self.report("skill-only")

        self.assertEqual(report.errors, [])
        self.assertEqual(
            report.checks,
            ["name", "frontmatter", "sections", "arguments", "assets", "scripts", "tool-catalog", "changed-paths"],
        )

    def test_draft_blocks_a_contributor_marker_that_is_not_true(self) -> None:
        self.build("skill-only")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "compatibility: 'Requires the testy plugin: its MCP server provides the read tool this skill calls.'",
            "compatibility: 'Requires the testy plugin: its MCP server provides the read tool this skill calls.'\n"
            "disable-model-invocation: false",
        )

        self.assertIn("unsupported fields: disable-model-invocation", self.errors("skill-only"))

    def test_draft_blocks_a_contributor_skill_with_a_consumer_frontmatter(self) -> None:
        self.build("skill-only", skill_template=CONTRIBUTOR_SKILL)
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "description: 'Инструмент репозитория исходников плагина Testy.",
            "description: 'Поставляется плагином Testy, нужен его MCP-сервер.",
        )

        self.assertIn("description must start with 'Инструмент репозитория исходников плагина Testy.'", self.errors("skill-only"))

    def test_draft_rejects_legacy_english_description_prefix(self) -> None:
        self.build("skill-only")
        self.edit(f"skills/{SKILL_NAME}/SKILL.md", "Поставляется плагином Testy, нужен его MCP-сервер.", "Shipped by the testy plugin and needs its MCP server.")
        self.assertIn("description must start with 'Поставляется плагином Testy, нужен его MCP-сервер.'", self.errors("skill-only"))

    def test_draft_requires_russian_trigger(self) -> None:
        self.build("skill-only")
        self.edit(f"skills/{SKILL_NAME}/SKILL.md", "Используйте, когда", "Use when")
        self.assertIn("description must contain 'Используйте, когда'", self.errors("skill-only"))

    def test_read_only_description_blocks_write_tools(self) -> None:
        self.build("mcp-extension")
        self.edit(f"skills/{SKILL_NAME}/SKILL.md", "Используйте, когда", "Только чтение. Используйте, когда")
        self.assertIn("the skill declares read-only use but calls testy_fixture_op", self.errors("mcp-extension"))

    def test_draft_blocks_a_harness_argument_placeholder(self) -> None:
        self.build("skill-only")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "Accept one case id and refuse the request when it is missing.",
            "Accept $ARGUMENTS and refuse the request when it is missing.",
        )

        self.assertIn("forbidden the Claude Code $ARGUMENTS placeholder", self.errors("skill-only"))

    def test_draft_blocks_an_indexed_argument_placeholder(self) -> None:
        self.build("skill-only")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "Accept one case id and refuse the request when it is missing.",
            "Accept $0 and refuse the request when it is missing.",
        )

        self.assertIn("forbidden an indexed $N argument placeholder", self.errors("skill-only"))

    def test_draft_blocks_an_unknown_tool_reference(self) -> None:
        self.build("skill-only")
        self.edit(f"skills/{SKILL_NAME}/SKILL.md", "`testy_fixture_read`", "`testy_missing_tool`")

        self.assertIn("unknown tool references: testy_missing_tool", self.errors("skill-only"))

    def test_draft_blocks_a_missing_asset(self) -> None:
        self.build("skill-only")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "## Related Sources",
            "## Related Sources\n\n- `references/missing.md`",
        )

        self.assertIn("references/missing.md does not exist", self.errors("skill-only"))

    def test_draft_blocks_an_orphan_asset(self) -> None:
        self.build("skill-only")
        _write(self.root, f"skills/{SKILL_NAME}/references/orphan.md", "orphan\n")

        self.assertIn("references/orphan.md is not mentioned in SKILL.md", self.errors("skill-only"))

    def test_draft_blocks_a_network_script(self) -> None:
        self.build("skill-only")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "## Related Sources",
            "## Related Sources\n\n- `scripts/probe.py`",
        )
        _write(self.root, f"skills/{SKILL_NAME}/scripts/probe.py", "import requests\n")

        self.assertIn("scripts/probe.py imports the network module requests", self.errors("skill-only"))

    def test_draft_blocks_a_read_only_skill_that_calls_a_write_tool(self) -> None:
        self.build("mcp-extension")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "Owns the fixture write sequence and never delegates it.",
            "Owns the fixture read and is read-only.",
        )

        self.assertIn("the skill declares read-only use but calls testy_fixture_op", self.errors("mcp-extension"))

    def test_draft_blocks_a_write_workflow_without_the_partial_failure_rule(self) -> None:
        self.build("mcp-extension")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "- Stop after the first error and report the partial result.",
            "- Stop after the first error.",
        )

        self.assertIn("must state the partial-failure behaviour", self.errors("mcp-extension"))

    def test_draft_blocks_a_write_workflow_without_the_read_only_stop_path(self) -> None:
        """Скилл записи, не сказавший про режим read, иначе придумает обход"""

        self.build("mcp-extension")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            " If `access` is `read`, the session cannot change Testy: report that, name `TESTY_MCP_ACCESS` in the settings file, and stop.",
            "",
        )

        self.assertIn("must state the read-only session stop path and name TESTY_MCP_ACCESS", self.errors("mcp-extension"))

    def test_draft_blocks_an_unsupported_section(self) -> None:
        self.build("skill-only")
        self.edit(f"skills/{SKILL_NAME}/SKILL.md", "## Output", "## Extra Notes\n\nnotes\n\n## Output")

        self.assertIn("unsupported sections: Extra Notes", self.errors("skill-only"))

    def test_draft_blocks_a_consumer_skill_without_the_russian_output_rule(self) -> None:
        """Пользовательский вывод скилла обязан быть русским: без этого модель переводит пути"""

        self.build("skill-only")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "Report in Russian, quoting the tool payload verbatim.\n\n",
            "",
        )

        self.assertIn("must require the user-facing answer in Russian", self.errors("skill-only"))

    def test_draft_allows_a_contributor_skill_without_the_russian_output_rule(self) -> None:
        """Contributor-скилл — инструмент разработчика, его вывод остаётся английским"""

        self.build("skill-only", skill_template=CONTRIBUTOR_SKILL)
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "Report in Russian, quoting the tool payload verbatim.\n\n",
            "",
        )

        self.assertEqual(self.report("skill-only").errors, [])

    def test_draft_blocks_a_non_canonical_frontmatter_field(self) -> None:
        self.build("skill-only")
        self.edit(
            f"skills/{SKILL_NAME}/SKILL.md",
            "compatibility: 'Requires the testy plugin: its MCP server provides the read tool this skill calls.'",
            "compatibility: 'Requires the testy plugin: its MCP server provides the read tool this skill calls.'\nlicense: MIT",
        )

        self.assertIn("unsupported fields: license", self.errors("skill-only"))

    def test_accounts_skill_uses_only_read_tools(self) -> None:
        tools = tuple(ToolSpec(name="testy_account_" + action, description="Local account setup",
                               method="account_" + action, properties={}, required=[], annotations=", read_only=True")
                      for action in ("add", "list", "use"))
        tools += (ToolSpec(name="testy_admin", description="Local administration", method="admin",
                           properties={}, required=[], annotations=", read_only=True"),)
        self.build("skill-only", extra_tools=tools, skill_name="testy-accounts",
                   skill_source=REPO_ROOT / "skills" / "testy-accounts" / "SKILL.md")
        self.assertEqual(self.report("skill-only").errors, [])

    def test_shipped_autotest_metadata_skill_satisfies_the_canon(self) -> None:
        self.build(
            "skill-only",
            extra_tools=tuple(CANON_TOOLS),
            skill_name="testy-autotest-metadata",
            skill_source=REPO_ROOT / "skills" / "testy-autotest-metadata" / "SKILL.md",
        )

        report = self.report("skill-only")

        self.assertEqual(report.errors, [])
        self.assertIn("tool-catalog", report.checks)

    def test_skill_only_allows_package_tests_but_blocks_package_code(self) -> None:
        self.build("skill-only")
        _write(self.root, "testy-mcp/tests/test_server.py", '"""changed tests"""\n')

        report = self.report("skill-only")
        self.assertFalse(any(error.startswith("changed-paths:") for error in report.errors))

        _write(self.root, "testy-mcp/testy_mcp/_service.py", '"""changed"""\n')
        self.assertIn("skill-only must not change the MCP package", self.errors("skill-only"))


class SkillOnlyReleaseTests(GateTestCase):
    def test_skill_only_release_is_ready(self) -> None:
        self.build("skill-only")
        _write(self.root, "testy-mcp/tests/test_server.py", '"""changed tests"""\n')

        report = self.report("skill-only", phase="release")

        self.assertEqual(report.errors, [])
        self.assertIn("docs", report.checks)
        self.assertIn("versions", report.checks)
        self.assertIn("changelog", report.checks)

    def test_skill_only_release_blocks_a_package_version_bump(self) -> None:
        self.build("skill-only")
        _write(self.root, "testy-mcp/pyproject.toml", _pyproject("0.2.19", 1))

        errors = self.errors("skill-only", phase="release")

        self.assertIn("skill-only must not change the package version", errors)
        self.assertIn("skill-only must not change the MCP package", errors)

    def test_skill_only_release_blocks_a_stale_readme_row(self) -> None:
        self.build("skill-only")
        self.edit("README.md", f"| `{SKILL_NAME}` | Fixture capability |", "| `testy-other` | Fixture capability |")

        self.assertIn("README.md needs a skills-table row", self.errors("skill-only", phase="release"))

    def test_skill_only_release_blocks_a_readme_without_the_qualified_install_target(self) -> None:
        """Голое имя testy ставит посторонний npm-пакет: README обязан называть testy@mlg-qa"""

        self.build("skill-only")
        self.edit("README.md", "omp plugin install testy@mlg-qa", "omp plugin install testy")

        self.assertIn(
            "README.md installs a bare plugin name (testy); the target must carry the marketplace qualifier",
            self.errors("skill-only", phase="release"),
        )

    def test_skill_only_release_blocks_a_missing_changelog_entry(self) -> None:
        self.build("skill-only")
        _write(self.root, "CHANGELOG.md", _changelog("0.2.24", "0.2.18"))

        self.assertIn("the latest CHANGELOG heading must be", self.errors("skill-only", phase="release"))

    def test_skill_only_release_blocks_a_stale_readme_tool_count(self) -> None:
        self.build("skill-only")
        self.edit("README.md", "exposes 2 tools", "exposes 4 tools")

        self.assertIn("README.md declares 4 tools; the catalog has 2", self.errors("skill-only", phase="release"))

    def test_skill_only_release_allows_a_file_relocated_into_the_skill_tree(self) -> None:
        self.build("skill-only")
        _write(self.root, ".omp/skills/relocated/notes.md", "notes\n")
        # The workstation's global excludes may ignore .omp; the fixture must control its own repo.
        _git(self.root, "add", "-f", ".omp/skills/relocated/notes.md")
        _git(
            self.root,
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "OMP layout",
            "--",
            ".omp/skills/relocated/notes.md",
        )
        (self.root / "skills/relocated").mkdir()
        _git(self.root, "mv", ".omp/skills/relocated/notes.md", "skills/relocated/notes.md")

        report = self.report("skill-only", phase="release")

        self.assertEqual(report.errors, [])

    def test_skill_only_release_blocks_a_deletion_outside_the_scope(self) -> None:
        self.build("skill-only")
        _write(self.root, "testy-mcp/notes.md", "notes\n")
        _git(self.root, "add", "testy-mcp/notes.md")
        _git(self.root, "-c", "commit.gpgsign=false", "commit", "-m", "notes", "--", "testy-mcp/notes.md")
        (self.root / "testy-mcp/notes.md").unlink()

        self.assertIn(
            "testy-mcp/notes.md is outside the skill-only release scope",
            self.errors("skill-only", phase="release"),
        )

    def test_skill_only_release_blocks_a_version_outside_the_scope(self) -> None:
        self.build("skill-only")
        _write(self.root, "testy-mcp/notes.md", "notes\n")

        self.assertIn("testy-mcp/notes.md is outside the skill-only release scope", self.errors("skill-only", phase="release"))

    def test_skill_only_release_allows_shipped_artifact_paths(self) -> None:
        self.build("skill-only")
        _write(self.root, "extensions/example/index.ts", "export default function () {}\n")
        _write(self.root, ".github/example.yml", "name: example\n")
        _write(self.root, "notes/outside.txt", "outside\n")

        errors = self.errors("skill-only", phase="release")

        self.assertNotIn("extensions/example/index.ts is outside", errors)
        self.assertNotIn(".github/example.yml is outside", errors)
        self.assertIn("notes/outside.txt is outside the skill-only release scope", errors)


class McpExtensionReleaseTests(GateTestCase):
    def test_mcp_extension_release_is_ready_for_a_new_tool(self) -> None:
        self.build("mcp-extension")

        report = self.report("mcp-extension", phase="release")

        self.assertEqual(report.errors, [])
        self.assertIn("mcp-surfaces", report.checks)

    def test_mcp_extension_release_is_ready_for_a_changed_tool(self) -> None:
        self.build("mcp-extension", op_at_base=True)

        self.assertEqual(self.report("mcp-extension", phase="release").errors, [])

    def test_mcp_extension_blocks_an_unchanged_tool(self) -> None:
        self.build("mcp-extension", op_at_base=True)
        self.edit(
            "testy-mcp/testy_mcp/server.py",
            '"Set the fixture status in one verified write."',
            '"Set the fixture resource."',
        )

        self.assertIn("is unchanged against HEAD", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_missing_dispatcher(self) -> None:
        self.build("mcp-extension")
        self.edit(
            "testy-mcp/testy_mcp/server.py",
            '            "testy_fixture_op": lambda: service.fixture_op(params["case_id"]),\n',
            "",
        )

        self.assertIn("testy_fixture_op has no call_tool dispatch entry", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_non_canonical_service_method_name(self) -> None:
        self.build("mcp-extension")
        self.edit(
            "testy-mcp/testy_mcp/_service.py", "def fixture_op(self, case_id)", "def fixture_op_v2(self, case_id)"
        )
        self.edit(
            "testy-mcp/testy_mcp/server.py",
            'service.fixture_op(params["case_id"])',
            'service.fixture_op_v2(params["case_id"])',
        )

        self.assertIn("needs the TestyService method fixture_op, found fixture_op_v2", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_missing_client_method(self) -> None:
        self.build("mcp-extension")
        self.edit("testy-mcp/testy_mcp/client.py", 'call_tool("testy_fixture_op"', 'call_tool("testy_fixture_read"')

        errors = self.errors("mcp-extension")

        self.assertIn("testy_fixture_op must be called by exactly one TestyMcpClient method, found []", errors)

    def test_mcp_extension_blocks_a_missing_capability(self) -> None:
        self.build("mcp-extension")
        self.edit("testy-mcp/testy_mcp/_service.py", "{'fixture': ['read', 'write']}", "{'fixture': ['read']}")

        self.assertIn("capabilities() does not declare fixture:write", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_missing_package_tests(self) -> None:
        self.build("mcp-extension")
        self.edit(
            "testy-mcp/tests/test_server.py",
            'def test_public_client_maps_fixture_op_arguments():\n    assert "testy_fixture_op"\n\n\n',
            "",
        )

        self.assertIn("needs a public-client contract test for testy_fixture_op", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_an_open_world_annotation(self) -> None:
        self.build("mcp-extension")
        self.edit(
            "testy-mcp/testy_mcp/server.py",
            '_schema({\'case_id\': {\'type\': \'integer\', \'minimum\': 1}, \'status\': {\'type\': \'string\', \'minLength\': 1}}, '
            "['case_id', 'status']), idempotent=True)",
            '_schema({\'case_id\': {\'type\': \'integer\', \'minimum\': 1}, \'status\': {\'type\': \'string\', \'minLength\': 1}}, '
            "['case_id', 'status']), idempotent=True, open_world=True)",
        )
        assert self.fixture is not None
        self.refresh_catalog()

        self.assertIn("must not declare openWorldHint=true", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_stale_tool_count(self) -> None:
        self.build("mcp-extension")
        _write(self.root, "testy-mcp/pyproject.toml", _pyproject("0.2.19", 4))

        self.assertIn("pyproject.toml declares 4 tools; the catalog has 3", self.errors("mcp-extension", phase="release"))

    def test_mcp_extension_blocks_a_stale_readme_tool_count(self) -> None:
        self.build("mcp-extension")
        self.edit("README.md", "exposes 3 tools", "exposes 4 tools")

        self.assertIn("README.md declares 4 tools; the catalog has 3", self.errors("mcp-extension", phase="release"))

    def test_mcp_extension_blocks_a_package_version_mismatch(self) -> None:
        self.build("mcp-extension", package_version="0.2.20")

        errors = self.errors("mcp-extension", phase="release")

        self.assertIn("the package patch must rise by exactly 1: 0.2.18 -> 0.2.20", errors)

    def test_mcp_extension_blocks_a_stale_uv_lock(self) -> None:
        self.build("mcp-extension")
        _write(self.root, "testy-mcp/uv.lock", _uv_lock("0.2.18"))

        self.assertIn("uv.lock pins 0.2.18 but pyproject declares 0.2.19", self.errors("mcp-extension", phase="release"))

    def test_mcp_extension_blocks_a_second_mcp_server(self) -> None:
        self.build("mcp-extension")
        _write(
            self.root,
            ".mcp.json",
            '{"mcpServers": {"api": {"command": "uvx", "args": ["--from", "${CLAUDE_PLUGIN_ROOT}/testy-mcp", "x"]},'
            ' "jira": {"command": "uvx", "args": ["jira-mcp"]}}}\n',
        )

        self.assertIn("must declare the single server key 'api'", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_portable_placeholder_in_env(self) -> None:
        self.build("mcp-extension")
        _write(
            self.root,
            "mcp.json",
            '{"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", "mcpServers": {"api": '
            '{"type": "stdio", "command": "./bin/testy-mcp-server", "env": {"TESTY_MCP_PROFILE": "${TESTY_MCP_PROFILE:-}"}}}}\n',
        )

        self.assertIn("env TESTY_MCP_PROFILE must not use a placeholder", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_an_env_value_claude_code_would_not_expand(self) -> None:
        self.build("mcp-extension")
        _write(
            self.root,
            ".mcp.json",
            '{"mcpServers": {"api": {"command": "uvx", "args": ["--from", "${CLAUDE_PLUGIN_ROOT}/testy-mcp", "x"],'
            ' "env": {"TESTY_URL": "${TESTY_URL:-}"}}}}\n',
        )

        self.assertIn("may reference user_config only", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_settings_variable_without_a_prompt(self) -> None:
        self.build("mcp-extension")
        _write(
            self.root,
            ".mcp.json",
            '{"mcpServers": {"api": {"command": "uvx", "args": ["--from", "${CLAUDE_PLUGIN_ROOT}/testy-mcp", "x"],'
            ' "env": {"TESTY_URL": "${user_config.testy_url}"}}}}\n',
        )

        self.assertIn("must map TESTY_PROJECT_ID", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_user_config_option_without_a_description(self) -> None:
        self.build("mcp-extension")
        _write(
            self.root,
            ".claude-plugin/plugin.json",
            CLAUDE_MANIFEST.replace("@PLUGIN_VERSION@", "0.2.25").replace(
                '"description": "Default project id."', '"description": ""'
            ),
        )

        self.assertIn("userConfig testy_project_id must declare description", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_portable_absolute_command(self) -> None:
        self.build("mcp-extension")
        _write(
            self.root,
            "mcp.json",
            '{"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", "mcpServers": {"api": '
            '{"type": "stdio", "command": "uvx", "args": ["--from", "${PLUGIN_ROOT}/testy-mcp", "testy-mcp-server"]}}}\n',
        )

        self.assertIn("must launch the plugin-relative ./bin/testy-mcp-server", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_stale_portable_version(self) -> None:
        self.build("mcp-extension")
        _write(self.root, "plugin.json", AGENT_PLUGIN_MANIFEST.replace("@PLUGIN_VERSION@", "0.2.26"))

        self.assertIn("plugin.json version 0.2.26 differs from .claude-plugin/plugin.json 0.2.25", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_removed_tool_still_referenced(self) -> None:
        self.build("mcp-extension", legacy_at_base=True)
        _write(
            self.root,
            "testy-mcp/tests/test_server.py",
            _package_tests_source([CONFIG_TOOL, READ_TOOL, OP_TOOL, LEGACY_TOOL]),
        )

        self.assertIn("testy_fixture_legacy was removed from the catalog", self.errors("mcp-extension"))

    def test_mcp_extension_blocks_a_plugin_version_without_a_bump(self) -> None:
        self.build("mcp-extension", plugin_version="0.2.24")

        self.assertIn("the plugin patch must rise by exactly 1: 0.2.24 -> 0.2.24", self.errors("mcp-extension", phase="release"))


class CommandLineTests(GateTestCase):
    def _run(self, repo_root: Path, *arguments: str) -> tuple[int, dict]:
        completed = subprocess.run(
            [sys.executable, str(GATE_SCRIPT), "check", "--repo-root", str(repo_root), *arguments],
            capture_output=True,
            text=True,
        )
        return completed.returncode, json.loads(completed.stdout)

    def test_check_command_reports_ready_for_a_complete_fixture(self) -> None:
        self.build("skill-only")

        returncode, payload = self._run(
            self.root,
            "--skill",
            SKILL_NAME,
            "--scope",
            "skill-only",
            "--phase",
            "draft",
            "--base-ref",
            "HEAD",
        )

        self.assertEqual(returncode, 0)
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["errors"], [])

    def test_check_command_prints_blocked_json_and_exits_one(self) -> None:
        returncode, payload = self._run(
            REPO_ROOT,
            "--skill",
            "testy-missing-skill",
            "--scope",
            "skill-only",
            "--phase",
            "draft",
            "--base-ref",
            "HEAD",
        )

        self.assertEqual(returncode, 1)
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["phase"], "draft")
        self.assertEqual(payload["skill"], "testy-missing-skill")
        self.assertTrue(any("is missing" in error for error in payload["errors"]))

    def test_check_command_rejects_unpaired_tool_arguments(self) -> None:
        self.build("skill-only")

        returncode, payload = self._run(
            self.root,
            "--skill",
            SKILL_NAME,
            "--scope",
            "mcp-extension",
            "--phase",
            "draft",
            "--tool",
            "testy_fixture_op",
        )

        self.assertEqual(returncode, 1)
        self.assertIn("matching pairs", payload["errors"][0])

    def test_check_command_allows_a_runtime_change_without_a_tool_pair(self) -> None:
        """Runtime-правка без нового инструмента остаётся mcp-extension, а не блокируется

        AGENTS.md требует mcp-extension для любого изменения `testy-mcp/` вне тестов, а
        правка общей инструкции инструмент не добавляет. Пара `--tool`/`--capability`
        тогда не называет ни одной поверхности, но scope и его повышения версий остаются.
        """

        self.build("mcp-extension")

        returncode, payload = self._run(
            self.root, "--skill", SKILL_NAME, "--scope", "mcp-extension", "--phase", "draft"
        )

        self.assertEqual(payload["errors"], [])
        self.assertEqual(returncode, 0)
        self.assertIn("mcp-surfaces", payload["checks"])

    def test_check_command_blocks_a_root_outside_the_source_checkout(self) -> None:
        outside = self.root / "installed-copy"
        outside.mkdir()

        completed = subprocess.run(
            [sys.executable, str(GATE_SCRIPT), "catalog", "--repo-root", str(outside)],
            capture_output=True,
            text=True,
        )

        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("testy-mcp/ is missing", payload["errors"][0])
        self.assertNotIn("Traceback", completed.stderr)

    def test_check_command_blocks_a_copy_without_git_history(self) -> None:
        installed = self.root / "installed-copy"
        (installed / "testy-mcp").mkdir(parents=True)

        completed = subprocess.run(
            [sys.executable, str(GATE_SCRIPT), "catalog", "--repo-root", str(installed)],
            capture_output=True,
            text=True,
        )

        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("is not a git checkout", payload["errors"][0])
        self.assertNotIn("Traceback", completed.stderr)

    def test_check_command_rejects_tool_arguments_for_skill_only(self) -> None:
        self.build("skill-only")

        returncode, payload = self._run(
            self.root,
            "--skill",
            SKILL_NAME,
            "--scope",
            "skill-only",
            "--phase",
            "draft",
            "--tool",
            "testy_fixture_op",
        )

        self.assertEqual(returncode, 1)
        self.assertIn("accepts neither", payload["errors"][0])


if __name__ == "__main__":
    unittest.main()
