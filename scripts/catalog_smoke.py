#!/usr/bin/env python3
"""Проверяет, что checkout поднимает MCP-каталог, совпадающий с объявленным числом"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def declared_tools() -> int:
    """Читает объявленное число инструментов из описания пакета"""

    project = tomllib.loads((ROOT / "testy-mcp/pyproject.toml").read_text(encoding="utf-8"))["project"]
    match = re.search(r"(\d+) tools", str(project.get("description", "")))
    if match is None:
        raise SystemExit("catalog smoke: pyproject.toml does not declare the tool count")
    return int(match.group(1))


def main() -> int:
    """Сверяет живой каталог checkout с объявленным числом инструментов"""

    os.environ["TESTY_ENV_FILE"] = str(ROOT / "testy-mcp/.catalog-smoke-missing.env")
    completed = subprocess.run(
        [sys.executable, str(ROOT / "skills/testy-create-skill/scripts/skill_gate.py"), "catalog", "--repo-root", str(ROOT)],
        capture_output=True,
        text=True,
        check=True,
    )
    catalog = json.loads(completed.stdout)
    if catalog.get("status") != "ready":
        raise SystemExit(f"catalog smoke: {catalog.get('status')}: {catalog.get('errors')}")
    tools = len(catalog["tools"])
    expected = declared_tools()
    if tools != expected:
        raise SystemExit(f"catalog smoke: {tools} tools, declared {expected}")
    print(f"catalog smoke: {tools} tools")
    return 0


if __name__ == "__main__":
    sys.exit(main())
