#!/usr/bin/env python3
"""Проверяет релизные метаданные плагина testy: версии, identity, каталог и документацию"""

from __future__ import annotations

import importlib.metadata as metadata
import json
import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
READMES = ("README.md", "README.ru.md")


def read_json(relative: str) -> dict[str, Any]:
    """Читает JSON-манифест репозитория"""

    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def assert_all(condition: bool, message: str) -> None:
    """Завершает проверку сообщением, если инвариант релиза нарушен"""

    if not condition:
        raise SystemExit(f"release metadata: {message}")


def declared_tool_count(description: str, relative: str) -> int:
    """Извлекает объявленное число инструментов из описания пакета"""

    match = re.search(r"(\d+) tools", description)
    assert_all(match is not None, f"{relative} must declare the tool count")
    return int(match.group(1))


def main() -> int:
    """Сверяет версии, манифесты, кол-во инструментов и записи документации"""

    os.environ["TESTY_ENV_FILE"] = str(ROOT / "testy-mcp/.release-check-missing.env")
    sys.path.insert(0, str(ROOT / "testy-mcp"))

    plugin = read_json(".claude-plugin/plugin.json")
    entry = read_json(".claude-plugin/marketplace.json")["plugins"][0]
    portable = read_json("plugin.json")
    portable_mcp = read_json("mcp.json")
    gemini = read_json("gemini-extension.json")
    claude_mcp = read_json(".mcp.json")
    package_manifest = read_json("package.json")
    project = tomllib.loads((ROOT / "testy-mcp/pyproject.toml").read_text(encoding="utf-8"))["project"]
    package = project["version"]

    assert_all(package_manifest["version"] == plugin["version"], f"package.json {package_manifest['version']} != {plugin['version']}")
    assert_all(entry["name"] == plugin["name"] == "testy", "the marketplace entry name must be 'testy'")
    assert_all(entry["version"] == plugin["version"], f"marketplace {entry['version']} != {plugin['version']}")
    assert_all(portable["$schema"] == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json", "plugin.json schema")
    assert_all(portable["name"] == plugin["name"], "plugin.json name")
    assert_all(portable["version"] == plugin["version"], f"plugin.json {portable['version']} != {plugin['version']}")
    assert_all(portable_mcp["$schema"] == "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", "mcp.json schema")
    assert_all(sorted(portable_mcp["mcpServers"]) == ["api"], "mcp.json must declare only 'api'")
    assert_all(portable_mcp["mcpServers"]["api"]["command"] == "./bin/testy-mcp-server", "mcp.json launcher")
    assert_all(bool((ROOT / "bin/testy-mcp-server").stat().st_mode & 0o111), "the launcher must be executable")
    assert_all(gemini["name"] == "testy", "gemini-extension name")
    assert_all(gemini["version"] == plugin["version"], f"gemini {gemini['version']} != {plugin['version']}")
    assert_all(sorted(gemini["mcpServers"]) == ["api"], "gemini-extension must declare only 'api'")
    assert_all(sorted(claude_mcp["mcpServers"]) == ["api"], ".mcp.json must declare only 'api'")
    assert_all(set(plugin.get("userConfig", {})) == {
        "testy_dev_url",
        "testy_url",
        "testy_project_id",
        "testy_username",
        "testy_password",
        "testy_api_token",
        "testy_env_file",
        "testy_mcp_access",
    }, "the Claude userConfig keys changed without the gate")

    installed = metadata.version("testy-mcp")
    assert_all(package == installed, f"pyproject {package} != installed handshake {installed}")
    lock = tomllib.loads((ROOT / "testy-mcp/uv.lock").read_text(encoding="utf-8"))
    locked = next(item["version"] for item in lock["package"] if item["name"] == "testy-mcp")
    assert_all(locked == package, f"uv.lock pins {locked} but pyproject declares {package}")

    from testy_mcp.server import tool_definitions

    catalog = len(tool_definitions())
    declared = declared_tool_count(str(project.get("description", "")), "pyproject.toml")
    assert_all(declared == catalog, f"pyproject declares {declared} tools; the catalog has {catalog}")
    for name in READMES:
        text = (ROOT / name).read_text(encoding="utf-8")
        match = re.search(r"(\d+)\s+(?:tools|инструмент)", text)
        assert_all(match is not None, f"{name} must declare the tool count")
        documented = int(match.group(1))
        assert_all(documented == catalog, f"{name} declares {documented} tools; the catalog has {catalog}")

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    latest = next(line for line in changelog.splitlines() if line.startswith("## "))
    assert_all(latest.startswith(f"## {plugin['version']} — "), f"latest CHANGELOG heading is {latest!r}")
    assert_all(
        f"Плагин {plugin['version']}, пакет `testy-mcp` {package}." in changelog,
        f"the {plugin['version']} entry must name plugin {plugin['version']} and package {package}",
    )
    agents = " ".join((ROOT / "AGENTS.md").read_text(encoding="utf-8").split())
    assert_all(
        f"plugin `{plugin['version']}`" in agents and f"package `{package}`" in agents,
        "AGENTS.md must state the current plugin and package versions",
    )
    print(f"release metadata: ok; plugin {plugin['version']}, package {package}, catalog {catalog} tools")
    return 0


if __name__ == "__main__":
    sys.exit(main())
