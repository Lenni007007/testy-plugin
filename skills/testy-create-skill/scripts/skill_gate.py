#!/usr/bin/env python3
"""Проверяет структуру, MCP-поверхности и релизные метаданные скиллов Testy

Гейт знает два класса скиллов: consumer — поставляемый скилл, который ходит в Testy
только через MCP-сервер плагина, и contributor — инструмент разработчика самого
плагина, помеченный `disable-model-invocation: true`. Класс задаёт контракт
frontmatter и набор применимых проверок: правила доступа к Testy и запрет
нестандартных импортов в скриптах — контракт consumer-класса.

Гейты работают только на стандартной библиотеке. Каталог инструментов читается
импортом текущего checkout, base-снимки — через `git show`, без импорта и
исполнения base-кода.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


SKILL_PREFIX = "testy-"
NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DESCRIPTION_PREFIX = "Поставляется плагином Testy, нужен его MCP-сервер."
COMPATIBILITY_PREFIX = "Requires the testy plugin:"
FRONTMATTER_FIELDS = ("name", "description", "compatibility")
CONTRIBUTOR_FIELD = "disable-model-invocation"
CONTRIBUTOR_DESCRIPTION_PREFIX = "Инструмент репозитория исходников плагина Testy."
CONTRIBUTOR_COMPATIBILITY_PREFIX = "Requires the testy-plugin source repository:"
REQUIRED_SECTIONS = ("Input", "Testy access", "Workflow", "Output", "Rules", "Related Sources")
SECTION_ORDER = ("Input", "Required Context", "Testy access", "Workflow", "Output", "Rules", "Related Sources")
CALL_SECTIONS = ("Testy access", "Workflow")
TOOL_REFERENCE = re.compile(r"\btesty_[a-z][a-z0-9_]*\b")
NON_TOOL_REFERENCES = frozenset({"testy_mcp"})
ASSET_REFERENCE = re.compile(r"(?:references|scripts)/[A-Za-z0-9_][A-Za-z0-9_./-]*")
FORBIDDEN_SKILL_PATTERNS = (
    (re.compile(r"https?://"), "direct HTTP endpoint"),
    (re.compile(r"\bcurl\b"), "curl invocation"),
    (re.compile(r"\brequests\.(?:get|post|put|patch|delete|request)\b"), "requests call"),
    (re.compile(r"\burllib\b"), "urllib usage"),
    (re.compile(r"\bos\.environ\b"), "environment variable access"),
    (re.compile(r"\.config/testy"), "home settings file access"),
    (re.compile(r"TESTY_PROJECT_ID\s*[:=]\s*\d"), "fixed project id"),
)
INSTALL_TARGET = re.compile(r"omp plugin install ([^\s`]+)")
INLINE_CODE = re.compile(r"`[^`\n]*`")
RUSSIAN_OUTPUT_MARKER = re.compile(r"\b(?:in|Report in|printed in|answered in)\s+Russian\b|на русском", re.IGNORECASE)
ARGUMENT_PLACEHOLDER_PATTERNS = (
    (re.compile(r"\$ARGUMENTS\b"), "the Claude Code $ARGUMENTS placeholder"),
    (re.compile(r"\$\{CLAUDE_[A-Z_]+\}"), "a Claude Code ${CLAUDE_*} variable"),
    (re.compile(r"\$\d+\b"), "an indexed $N argument placeholder"),
    (re.compile(r"\$@"), "an OMP $@ argument placeholder"),
)
WRITE_WORKFLOW_MARKERS = (
    (("authoriz", "explicit"), "the explicit user authorization requirement"),
    (("fresh read", "re-read", "current version"), "the fresh read of the current resource"),
    (("verif",), "verification by re-reading the written resource"),
    (("stop",), "the stop-after-error behaviour"),
    (("partial",), "the partial-failure behaviour"),
)
SAFETY_ARGUMENTS = ("expected_version", "confirmation", "expected_case_ids")
FORBIDDEN_SCRIPT_MODULES = frozenset(
    {"urllib", "http", "socket", "ssl", "ftplib", "smtplib", "telnetlib", "xmlrpc", "requests", "httpx", "aiohttp"}
)
MCP_SOURCES = {
    "server": "testy-mcp/testy_mcp/server.py",
    "service": "testy-mcp/testy_mcp/_service.py",
    "client": "testy-mcp/testy_mcp/client.py",
}
MCP_CONFIG_PATH = ".mcp.json"
AGENT_PLUGIN_MANIFEST_PATH = "plugin.json"
AGENT_PLUGIN_MCP_PATH = "mcp.json"
AGENT_PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
AGENT_PLUGIN_MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
AGENT_PLUGIN_LAUNCHER = "bin/testy-mcp-server"
GEMINI_MANIFEST_PATH = "gemini-extension.json"
CLAUDE_MANIFEST_PATH = ".claude-plugin/plugin.json"
SETTINGS_VARIABLES = ("TESTY_URL", "TESTY_PROJECT_ID", "TESTY_USERNAME", "TESTY_PASSWORD", "TESTY_API_TOKEN")
PACKAGE_TESTS_PATH = "testy-mcp/tests/test_server.py"
ALIAS_MARKERS = ("deprecated", "alias", "legacy")
COMMON_RELEASE_PATHS = (
    "skills/",
    "README.md",
    "README.ru.md",
    "llms.txt",
    "LICENSE",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "ruff.toml",
    "scripts/",
    "AGENTS.md",
    ".gitignore",
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    "package.json",
    "extensions/",
    ".github/",
    # Version-bearing manifests: every release rewrites their `version`.
    AGENT_PLUGIN_MANIFEST_PATH,
    GEMINI_MANIFEST_PATH,
)
SKILL_ONLY_FORBIDDEN_PATHS = (MCP_CONFIG_PATH, AGENT_PLUGIN_MCP_PATH, "bin/")
ALLOWED_RELEASE_PATHS = {
    "skill-only": COMMON_RELEASE_PATHS + ("testy-mcp/tests/",),
    "mcp-extension": COMMON_RELEASE_PATHS
    + ("mcp.json", "bin/")
    + (".mcp.json", "testy-mcp/pyproject.toml", "testy-mcp/uv.lock", "testy-mcp/testy_mcp/", "testy-mcp/tests/"),
}


@dataclass
class Report:
    """Накапливает имена выполненных проверок и найденные нарушения"""

    checks: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def check(self, name: str) -> None:
        if name not in self.checks:
            self.checks.append(name)

    def fail(self, name: str, message: str) -> None:
        self.check(name)
        self.errors.append(f"{name}: {message}")


@dataclass
class Surfaces:
    """Хранит разобранные AST-поверхности MCP-сервера"""

    tool_order: list[str] = field(default_factory=list)
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    dispatch: dict[str, dict[str, Any]] = field(default_factory=dict)
    service_methods: dict[str, str] = field(default_factory=dict)
    client_methods: dict[str, str] = field(default_factory=dict)
    client_callers: dict[str, list[str]] = field(default_factory=dict)
    capabilities: dict[str, list[str]] = field(default_factory=dict)

    def duplicate_tools(self) -> list[str]:
        seen: set[str] = set()
        duplicates: list[str] = []
        for name in self.tool_order:
            if name in seen and name not in duplicates:
                duplicates.append(name)
            seen.add(name)
        return duplicates


@dataclass
class SkillBody:
    """Хранит разобранное тело скилла"""

    titles: list[str]
    headings: list[str]
    sections: dict[str, str]
    ownership: str


def _run_git(repo_root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def _git_show(repo_root: Path, base_ref: str, relative: str) -> str | None:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), "show", f"{base_ref}:{relative}"],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return None
    return completed.stdout


def changed_paths(repo_root: Path, base_ref: str) -> set[str]:
    """Возвращает пути, отличающиеся от base-ref, вместе с неотслеживаемыми файлами

    Переименования раскрываются намеренно: гейт видит и старый, и новый путь, поэтому
    перенос файла из `testy-mcp/` не спрячется за парой.
    """

    tracked = _run_git(repo_root, "diff", "--name-only", "--no-renames", base_ref).splitlines()
    untracked = _run_git(repo_root, "ls-files", "--others", "--exclude-standard").splitlines()
    return {line.strip() for line in (*tracked, *untracked) if line.strip()}


def released_paths(repo_root: Path, base_ref: str) -> set[str]:
    """Возвращает пути для проверки релизной области: переименование — это новый путь

    Здесь переименования определяются, а не раскрываются: перенос файла внутри
    разрешённых путей виден одним новым путём, поэтому переезд скилла в `skills/` не
    читается как изменение вне области. Удаление файла без пары остаётся изменением и
    по-прежнему проверяется.
    """

    tracked = _run_git(repo_root, "diff", "--name-only", base_ref).splitlines()
    untracked = _run_git(repo_root, "ls-files", "--others", "--exclude-standard").splitlines()
    return {line.strip() for line in (*tracked, *untracked) if line.strip()}


def _dump(node: ast.AST) -> str:
    return ast.dump(node, include_attributes=False)


def _is_name(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _is_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))


def _class_methods(tree: ast.Module, class_name: str) -> dict[str, ast.AST]:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {child.name: child for child in node.body if _is_function(child)}
    return {}


def _service_calls(node: ast.AST) -> list[str]:
    """Возвращает имена методов TestyService, вызванных из узла"""

    methods: list[str] = []
    for call in ast.walk(node):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        if isinstance(call.func.value, ast.Name) and call.func.value.id == "service":
            methods.append(call.func.attr)
    return methods


def _server_surfaces(source: str) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    tree = ast.parse(source)
    order: list[str] = []
    tools: dict[str, dict[str, Any]] = {}
    dispatch: dict[str, dict[str, Any]] = {}
    for node in ast.walk(tree):
        if _is_function(node) and node.name == "tool_definitions":
            for call in ast.walk(node):
                if not isinstance(call, ast.Call) or not _is_name(call.func, "_tool"):
                    continue
                if not call.args or not isinstance(call.args[0], ast.Constant) or not isinstance(call.args[0].value, str):
                    continue
                name = call.args[0].value
                annotations = {
                    keyword.arg: ast.literal_eval(keyword.value)
                    for keyword in call.keywords
                    if keyword.arg is not None and isinstance(keyword.value, ast.Constant)
                }
                description = (
                    call.args[1].value if len(call.args) > 1 and isinstance(call.args[1], ast.Constant) else ""
                )
                order.append(name)
                tools[name] = {
                    "dump": _dump(call),
                    "description": str(description),
                    "annotations": annotations,
                }
        if _is_function(node) and node.name == "call_tool":
            for statement in ast.walk(node):
                if not isinstance(statement, ast.Assign) or not isinstance(statement.value, ast.Dict):
                    continue
                if not any(_is_name(target, "dispatch") for target in statement.targets):
                    continue
                for key, value in zip(statement.value.keys, statement.value.values):
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        dispatch[key.value] = {"dump": _dump(value), "service_methods": _service_calls(value)}
    return order, tools, dispatch


def _service_surfaces(source: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    tree = ast.parse(source)
    methods = _class_methods(tree, "TestyService")
    capabilities: dict[str, list[str]] = {}
    capabilities_method = methods.get("capabilities")
    if capabilities_method is not None:
        for node in ast.walk(capabilities_method):
            if not isinstance(node, ast.Return) or not isinstance(node.value, ast.Dict):
                continue
            for key, value in zip(node.value.keys, node.value.values):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    continue
                if not isinstance(value, ast.List):
                    continue
                items = [item.value for item in value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
                if len(items) == len(value.elts):
                    capabilities[key.value] = items
    return {name: _dump(node) for name, node in methods.items()}, capabilities


def _client_surfaces(source: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    tree = ast.parse(source)
    methods = _class_methods(tree, "TestyMcpClient")
    callers: dict[str, list[str]] = {}
    for name, node in methods.items():
        for call in ast.walk(node):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                continue
            if call.func.attr != "call_tool":
                continue
            if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
                callers.setdefault(call.args[0].value, []).append(name)
    return {name: _dump(node) for name, node in methods.items()}, callers


def collect_mcp_surfaces(repo_root: Path, base_ref: str | None = None) -> Surfaces:
    """Собирает MCP-поверхности текущего checkout или base-снимка через git show"""

    surfaces = Surfaces()
    sources: dict[str, str | None] = {}
    for key, relative in MCP_SOURCES.items():
        if base_ref is None:
            path = repo_root / relative
            sources[key] = path.read_text(encoding="utf-8") if path.is_file() else None
        else:
            sources[key] = _git_show(repo_root, base_ref, relative)
    if sources["server"]:
        surfaces.tool_order, surfaces.tools, surfaces.dispatch = _server_surfaces(sources["server"])
    if sources["service"]:
        surfaces.service_methods, surfaces.capabilities = _service_surfaces(sources["service"])
    if sources["client"]:
        surfaces.client_methods, surfaces.client_callers = _client_surfaces(sources["client"])
    return surfaces


def _drop_foreign_package(package_root: Path) -> None:
    """Убирает из кэша импортов чужую копию пакета, чтобы читать текущий checkout"""

    cached = [name for name in sys.modules if name == "testy_mcp" or name.startswith("testy_mcp.")]
    foreign = [name for name in cached if not str(getattr(sys.modules[name], "__file__", "")).startswith(str(package_root))]
    if foreign:
        for name in cached:
            sys.modules.pop(name, None)


def collect_tool_catalog(repo_root: Path) -> list[dict[str, Any]]:
    """Читает каталог инструментов текущего checkout, не читая креды и не создавая настройки"""

    package_root = (repo_root / "testy-mcp").resolve()
    missing_env = Path(tempfile.gettempdir()) / "testy-skill-gate-missing.env"
    previous_env = os.environ.get("TESTY_ENV_FILE")
    previous_path = list(sys.path)
    os.environ["TESTY_ENV_FILE"] = str(missing_env)
    _drop_foreign_package(package_root)
    sys.path.insert(0, str(package_root))
    try:
        module = importlib.import_module("testy_mcp.server")
        definitions = module.tool_definitions()
    finally:
        sys.path[:] = previous_path
        if previous_env is None:
            os.environ.pop("TESTY_ENV_FILE", None)
        else:
            os.environ["TESTY_ENV_FILE"] = previous_env
    catalog: list[dict[str, Any]] = []
    for tool in definitions:
        schema = tool.input_schema
        annotations = tool.annotations
        catalog.append(
            {
                "name": tool.name,
                "description": tool.description or "",
                "required": list(schema.get("required", [])),
                "properties": sorted(schema.get("properties", {})),
                "read_only": bool(getattr(annotations, "read_only_hint", False)),
                "destructive": bool(getattr(annotations, "destructive_hint", False)),
                "idempotent": bool(getattr(annotations, "idempotent_hint", False)),
                "open_world": bool(getattr(annotations, "open_world_hint", False)),
                "additional_properties": schema.get("additionalProperties"),
            }
        )
    return catalog


def _public_tool(item: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if key != "additional_properties"}


def yaml_scalar(key: str, raw: str) -> str:
    """Читает значение frontmatter по правилам YAML-скаляра одной строки

    Фронтматтер разбирает не этот гейт, а YAML-парсер харнесса: незакавыченное
    `description: Поставляется ... режим: чтение` роняет загрузку скилла с
    `Failed to parse YAML frontmatter`, и скилл молча исчезает из каталога.
    Поэтому значение принимается только в форме, которую YAML прочитает тем же
    текстом: plain-скаляр без `: `, ` #` и ведущих индикаторов, либо кавычка,
    которая закрыта в этой же строке.
    """

    value = raw.strip()
    if not value:
        raise ValueError(f"{key} is empty; a frontmatter value is required")
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise ValueError(f"{key} opens a single-quoted YAML scalar that never closes on this line")
        return value[1:-1].replace("''", "'")
    if value.startswith('"'):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as error:
            raise ValueError(f"{key} is not a closed double-quoted YAML scalar ({error.msg})") from error
        if not isinstance(parsed, str):
            raise ValueError(f"{key} must be a string, not {type(parsed).__name__}")
        return parsed
    if value[0] in "-?:,[]{}#&*!|>'\"%@`":
        raise ValueError(f"{key} starts with the YAML indicator {value[0]!r}; quote the value")
    for token, reason in ((": ", "a colon followed by a space"), (" #", "a space before a comment")):
        if token in value:
            raise ValueError(f"{key} contains {reason}; wrap the whole value in single quotes")
    if "\t" in value or raw != raw.rstrip(" "):
        raise ValueError(f"{key} contains stray whitespace; wrap the whole value in single quotes")
    return value


def parse_frontmatter(path: Path) -> dict[str, str]:
    """Разбирает построчный frontmatter скилла и проверяет каждый скаляр как YAML"""

    block, _ = _split_frontmatter(path.read_text(encoding="utf-8"))
    fields: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"frontmatter line without a key: {line!r}")
        key, value = line.split(":", 1)
        name = key.strip()
        if name in fields:
            raise ValueError(f"frontmatter field {name!r} is declared twice")
        fields[name] = yaml_scalar(name, value)
    return fields


def _split_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---\n"):
        raise ValueError("SKILL.md must start with a frontmatter block")
    end = text.find("\n---", 4)
    if end == -1:
        raise ValueError("SKILL.md frontmatter block is not closed")
    return text[4:end], text[end + 4 :]


def _parse_body(body: str) -> SkillBody:
    titles: list[str] = []
    headings: list[str] = []
    sections: dict[str, list[str]] = {}
    ownership: list[str] = []
    current: list[str] | None = None
    for line in body.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            headings.append(name)
            current = sections.setdefault(name, [])
        elif line.startswith("# "):
            titles.append(line[2:].strip())
            current = None
        elif current is None:
            ownership.append(line)
        else:
            current.append(line)
    return SkillBody(
        titles=titles,
        headings=headings,
        sections={name: "\n".join(content).strip() for name, content in sections.items()},
        ownership="\n".join(ownership).strip(),
    )


def _declared_skills(repo_root: Path) -> dict[str, list[str]]:
    declared: dict[str, list[str]] = {}
    root = repo_root / "skills"
    if root.is_dir():
        for path in sorted(root.glob("*/SKILL.md")):
            try:
                name = parse_frontmatter(path).get("name", "")
            except (OSError, ValueError):
                continue
            if name:
                declared.setdefault(name, []).append(str(path.relative_to(repo_root)))
    return declared


def _imported_modules(tree: ast.Module) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
    return modules


def _string_constants(node: ast.AST) -> set[str]:
    return {
        item.value
        for item in ast.walk(node)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    }


def _validate_name(report: Report, repo_root: Path, skill_name: str) -> bool:
    report.check("name")
    if not NAME_PATTERN.fullmatch(skill_name) or not skill_name.startswith(SKILL_PREFIX) or len(skill_name) > 64:
        report.fail(
            "name",
            f"{skill_name!r} must start with {SKILL_PREFIX!r}, match {NAME_PATTERN.pattern}, and stay within 64 characters",
        )
    skill_file = repo_root / "skills" / skill_name / "SKILL.md"
    if not skill_file.is_file():
        report.fail("name", f"{skill_file.relative_to(repo_root)} is missing")
        return False
    relative = str(skill_file.relative_to(repo_root))
    others = [path for path in _declared_skills(repo_root).get(skill_name, []) if path != relative]
    if others:
        report.fail("name", f"the skill name {skill_name!r} is already declared by {', '.join(others)}")
    return True


def skill_class(fields: dict[str, str]) -> str:
    """Определяет класс скилла по frontmatter: consumer или contributor

    Класс задаёт единственное поле: contributor-скилл помечен
    `disable-model-invocation: true`, поэтому модель не вызывает его сама, и запуск
    возможен только явной командой `/skill:<name>`. Любое другое значение поля —
    в том числе `false` — класса не объявляет, и поле становится недопустимым.
    """

    return "contributor" if fields.get(CONTRIBUTOR_FIELD) == "true" else "consumer"


def _validate_frontmatter(report: Report, skill_name: str, fields: dict[str, str]) -> str:
    report.check("frontmatter")
    contributor = skill_class(fields) == "contributor"
    allowed = set(FRONTMATTER_FIELDS) | ({CONTRIBUTOR_FIELD} if contributor else set())
    missing = [name for name in FRONTMATTER_FIELDS if name not in fields]
    extra = sorted(set(fields) - allowed)
    if missing:
        report.fail("frontmatter", f"missing fields: {', '.join(missing)}")
    if extra:
        report.fail("frontmatter", f"unsupported fields: {', '.join(extra)}")
    if fields.get("name") != skill_name:
        report.fail("frontmatter", f"name must equal the skill directory name {skill_name!r}")
    description = fields.get("description", "")
    description_prefix = CONTRIBUTOR_DESCRIPTION_PREFIX if contributor else DESCRIPTION_PREFIX
    if not description.startswith(description_prefix):
        report.fail("frontmatter", f"description must start with {description_prefix!r}")
    if "Используйте, когда" not in description:
        report.fail("frontmatter", "description must contain 'Используйте, когда'")
    if len(description) > 1024:
        report.fail("frontmatter", f"description is {len(description)} characters; the limit is 1024")
    compatibility = fields.get("compatibility", "")
    compatibility_prefix = CONTRIBUTOR_COMPATIBILITY_PREFIX if contributor else COMPATIBILITY_PREFIX
    if not compatibility.startswith(compatibility_prefix):
        report.fail("frontmatter", f"compatibility must start with {compatibility_prefix!r}")
    return description


def _validate_sections(report: Report, parsed: SkillBody, text: str, *, contributor: bool) -> None:
    report.check("sections")
    if len(parsed.titles) != 1:
        report.fail("sections", f"the body needs exactly one '# ' title, found {len(parsed.titles)}")
    if not parsed.ownership:
        report.fail("sections", "the ownership paragraph between the title and the first '## ' section is empty")
    duplicates = sorted({name for name in parsed.headings if parsed.headings.count(name) > 1})
    if duplicates:
        report.fail("sections", f"duplicated sections: {', '.join(duplicates)}")
    unknown = sorted(set(parsed.headings) - set(SECTION_ORDER))
    if unknown:
        report.fail("sections", f"unsupported sections: {', '.join(unknown)}")
    missing = [name for name in REQUIRED_SECTIONS if name not in parsed.sections]
    if missing:
        report.fail("sections", f"missing sections: {', '.join(missing)}")
    positions = [SECTION_ORDER.index(name) for name in parsed.headings if name in SECTION_ORDER]
    if positions != sorted(positions):
        report.fail("sections", f"sections are out of order; the canon order is {' -> '.join(SECTION_ORDER)}")
    for name in REQUIRED_SECTIONS:
        if name in parsed.sections and not parsed.sections[name]:
            report.fail("sections", f"the section '## {name}' is empty")
    if contributor:
        return
    # Правила доступа ниже — контракт consumer-скилла: он ходит в Testy только через
    # MCP-сервер. Contributor-скилл работает с исходником плагина, поэтому он вправе
    # называть upstream-эндпоинты, путь binding'а в домашнем каталоге и запрещённый
    # fallback (`curl`) — на них эти же правила и ссылаются.
    access = parsed.sections.get("Testy access", "")
    if "testy_config" not in access:
        report.fail("sections", "'## Testy access' must read the connection context with testy_config")
    for marker in ("configured", "settings_template", "setup_command"):
        if marker not in access:
            report.fail("sections", f"'## Testy access' must name {marker} for the unconfigured stop path")
    for pattern, description in FORBIDDEN_SKILL_PATTERNS:
        match = pattern.search(text)
        if match:
            report.fail("sections", f"forbidden {description}: {match.group(0)!r}")
    # The plugin's product language is Russian: the server's user-facing text already is,
    # and a skill that answers elsewhere makes the model translate exact paths and commands.
    output = parsed.sections.get("Output", "")
    if not RUSSIAN_OUTPUT_MARKER.search(output):
        report.fail(
            "sections",
            "'## Output' must require the user-facing answer in Russian, for example 'Report in Russian, shaped by ...'",
        )


def _validate_argument_placeholders(report: Report, text: str) -> None:
    """Отклоняет харнесс-специфичные плейсхолдеры аргументов: входы скилла — проза"""

    report.check("arguments")
    for pattern, description in ARGUMENT_PLACEHOLDER_PATTERNS:
        match = pattern.search(text)
        if match:
            report.fail(
                "arguments",
                f"forbidden {description}: {match.group(0)!r}; declare the input in prose "
                "and validate it in the MCP tool schema",
            )


def _skill_files(root: Path) -> list[Path]:
    """Перечисляет файлы подсистемы скилла, пропуская байткод-кэш"""

    return [path for path in sorted(root.rglob("*")) if path.is_file() and "__pycache__" not in path.parts]


def _validate_assets(report: Report, directory: Path, text: str) -> None:
    report.check("assets")
    referenced = set(ASSET_REFERENCE.findall(text))
    for reference in sorted(referenced):
        if ".." in Path(reference).parts:
            report.fail("assets", f"{reference} escapes the skill directory")
        elif not (directory / reference).is_file():
            report.fail("assets", f"{reference} does not exist inside the skill directory")
    present: set[str] = set()
    for base in ("references", "scripts"):
        root = directory / base
        if not root.is_dir():
            continue
        present.update(str(path.relative_to(directory)) for path in _skill_files(root))
    for orphan in sorted(present - referenced):
        report.fail("assets", f"{orphan} is not mentioned in SKILL.md")


def _validate_scripts(report: Report, directory: Path, *, contributor: bool) -> None:
    report.check("scripts")
    root = directory / "scripts"
    if not root.is_dir():
        return
    for path in _skill_files(root):
        relative = path.relative_to(directory)
        if path.suffix != ".py":
            report.fail("scripts", f"{relative} must be a Python file")
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError) as error:
            report.fail("scripts", f"{relative} is not valid Python: {error}")
            continue
        if contributor:
            # Инструмент репозитория по устройству импортирует соседние скрипты того же
            # скилла, пакет `testy_mcp` и MCP SDK: он собирает и измеряет checkout, а не
            # ходит в Testy через MCP. Запрет на нестандартные импорты — контракт
            # consumer-скилла.
            continue
        for module in _imported_modules(tree):
            top = module.split(".")[0]
            if top in FORBIDDEN_SCRIPT_MODULES:
                report.fail("scripts", f"{relative} imports the network module {module}")
            elif top not in sys.stdlib_module_names:
                report.fail("scripts", f"{relative} imports the non-stdlib module {module}")


def _validate_tool_catalog(
    report: Report,
    parsed: SkillBody,
    text: str,
    description: str,
    catalog_index: dict[str, dict[str, Any]],
) -> None:
    report.check("tool-catalog")
    references = set(TOOL_REFERENCE.findall(text)) - NON_TOOL_REFERENCES
    unknown = sorted(token for token in references if token not in catalog_index)
    if unknown:
        report.fail("tool-catalog", f"unknown tool references: {', '.join(unknown)}")
    called: set[str] = set()
    for name in CALL_SECTIONS:
        called.update(TOOL_REFERENCE.findall(parsed.sections.get(name, "")))
    called -= NON_TOOL_REFERENCES
    write_tools = sorted(
        token for token in called if token in catalog_index and not catalog_index[token]["read_only"]
    )
    if ("только чтение" in description.lower() or "read-only" in parsed.ownership.lower()) and write_tools:
        report.fail("tool-catalog", f"the skill declares read-only use but calls {', '.join(write_tools)}")
    if not write_tools:
        return
    lowered = text.lower()
    for alternatives, requirement in WRITE_WORKFLOW_MARKERS:
        if not any(word in lowered for word in alternatives):
            report.fail("tool-catalog", f"a write workflow must state {requirement}")
    # A write skill meets a read-only session too: the catalog hides its tools, so an
    # unstated stop path turns into a guessed workaround. The check is textual because
    # the mode only exists at runtime.
    if "testy_mcp_access" not in lowered:
        report.fail(
            "tool-catalog",
            "a write workflow must state the read-only session stop path and name TESTY_MCP_ACCESS",
        )
    for token in write_tools:
        for argument in SAFETY_ARGUMENTS:
            if argument in catalog_index[token]["required"] and argument not in text:
                report.fail("tool-catalog", f"{token} requires {argument}; state it in the skill")


def _validate_changed_paths(
    report: Report, repo_root: Path, scope: str, base_ref: str, phase: str
) -> None:
    report.check("changed-paths")
    if scope == "skill-only":
        forbidden = sorted(
            path
            for path in changed_paths(repo_root, base_ref)
            if (path.startswith("testy-mcp/") and not path.startswith("testy-mcp/tests/"))
            or any(path == entry or path.startswith(entry) for entry in SKILL_ONLY_FORBIDDEN_PATHS)
            or (
                path in (AGENT_PLUGIN_MANIFEST_PATH, GEMINI_MANIFEST_PATH)
                and not _version_only_change(repo_root, base_ref, path)
            )
        )
        if forbidden:
            report.fail("changed-paths", f"skill-only must not change the MCP package: {', '.join(forbidden)}")
    if phase != "release":
        return
    allowed = ALLOWED_RELEASE_PATHS[scope]
    for path in sorted(released_paths(repo_root, base_ref)):
        if not any(path == entry or path.startswith(entry) for entry in allowed):
            report.fail("changed-paths", f"{path} is outside the {scope} release scope")


def _version_only_change(repo_root: Path, base_ref: str, relative: str) -> bool:
    """Сообщает, что манифест изменился только в поле version"""

    base = _git_show(repo_root, base_ref, relative)
    if base is None:
        return False
    path = repo_root / relative
    if not path.is_file():
        return False
    try:
        before = json.loads(base)
        after = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    before.pop("version", None)
    after.pop("version", None)
    return before == after


def _load_manifest(report: Report, repo_root: Path, relative: str) -> dict[str, Any] | None:
    path = repo_root / relative
    if not path.is_file():
        report.fail("mcp-surfaces", f"{relative} is missing")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        report.fail("mcp-surfaces", f"{relative} is not valid JSON: {error}")
        return None


def _reference(report: Report, relative: str, servers: dict[str, Any], needle: str) -> None:
    if sorted(servers) != ["api"]:
        report.fail("mcp-surfaces", f"{relative} must declare the single server key 'api', found {sorted(servers)}")
        return
    server = servers["api"]
    if not isinstance(server, dict):
        report.fail("mcp-surfaces", f"{relative} server 'api' must be an object")
        return
    haystack = [server.get("command", ""), *(server.get("args") or [])]
    if not any(needle in str(item) for item in haystack):
        report.fail("mcp-surfaces", f"{relative} must reference the package as {needle}")


def _validate_portable_mcp(report: Report, repo_root: Path) -> None:
    config = _load_manifest(report, repo_root, AGENT_PLUGIN_MCP_PATH)
    if config is None:
        return
    if config.get("$schema") != AGENT_PLUGIN_MCP_SCHEMA:
        report.fail("mcp-surfaces", f"{AGENT_PLUGIN_MCP_PATH} must declare the Agent Plugins schema {AGENT_PLUGIN_MCP_SCHEMA}")
    servers = config.get("mcpServers")
    if not isinstance(servers, dict):
        report.fail("mcp-surfaces", f"{AGENT_PLUGIN_MCP_PATH} must declare an mcpServers object")
        return
    if sorted(servers) != ["api"]:
        report.fail("mcp-surfaces", f"{AGENT_PLUGIN_MCP_PATH} must declare the single server key 'api', found {sorted(servers)}")
        return
    server = servers["api"]
    if not isinstance(server, dict) or server.get("type") != "stdio":
        report.fail("mcp-surfaces", f"{AGENT_PLUGIN_MCP_PATH} server 'api' must be a stdio entry")
        return
    if server.get("command") != f"./{AGENT_PLUGIN_LAUNCHER}":
        report.fail(
            "mcp-surfaces",
            f"{AGENT_PLUGIN_MCP_PATH} must launch the plugin-relative ./{AGENT_PLUGIN_LAUNCHER}: "
            "the spec never expands placeholders in command, and Cursor expands none at all",
        )
    for name, value in (server.get("env") or {}).items():
        if name in {"PLUGIN_ROOT", "PLUGIN_DATA"}:
            report.fail("mcp-surfaces", f"{AGENT_PLUGIN_MCP_PATH} must not set the reserved variable {name}")
        elif "${" in str(value):
            report.fail(
                "mcp-surfaces",
                f"{AGENT_PLUGIN_MCP_PATH} env {name} must not use a placeholder: portable clients pass it literally",
            )
    launcher = repo_root / AGENT_PLUGIN_LAUNCHER
    if not launcher.is_file() or not launcher.stat().st_mode & 0o111:
        report.fail("mcp-surfaces", f"{AGENT_PLUGIN_LAUNCHER} must exist and be executable")


def _validate_portable_manifest(report: Report, repo_root: Path) -> None:
    manifest = _load_manifest(report, repo_root, AGENT_PLUGIN_MANIFEST_PATH)
    if manifest is None:
        return
    if manifest.get("$schema") != AGENT_PLUGIN_SCHEMA:
        report.fail("mcp-surfaces", f"{AGENT_PLUGIN_MANIFEST_PATH} must declare the Agent Plugins schema {AGENT_PLUGIN_SCHEMA}")
    if manifest.get("name") != "testy":
        report.fail("mcp-surfaces", f"{AGENT_PLUGIN_MANIFEST_PATH} name must be 'testy', found {manifest.get('name')!r}")
    claude = _load_manifest(report, repo_root, ".claude-plugin/plugin.json")
    if claude is not None and manifest.get("version") != claude.get("version"):
        report.fail(
            "mcp-surfaces",
            f"{AGENT_PLUGIN_MANIFEST_PATH} version {manifest.get('version')} differs from "
            f".claude-plugin/plugin.json {claude.get('version')}",
        )


def _validate_claude_manifest(report: Report, repo_root: Path) -> None:
    """Проверяет нативный prompt Claude Code и его подстановку в env сервера"""

    manifest = _load_manifest(report, repo_root, CLAUDE_MANIFEST_PATH)
    if manifest is None:
        return
    options = manifest.get("userConfig") or {}
    if not isinstance(options, dict):
        report.fail("mcp-surfaces", f"{CLAUDE_MANIFEST_PATH} userConfig must be an object")
        return
    for key, option in options.items():
        if not isinstance(option, dict):
            report.fail("mcp-surfaces", f"{CLAUDE_MANIFEST_PATH} userConfig {key} must be an object")
            continue
        for option_field in ("type", "title", "description"):
            if not option.get(option_field):
                report.fail(
                    "mcp-surfaces", f"{CLAUDE_MANIFEST_PATH} userConfig {key} must declare {option_field}"
                )
    config = _load_manifest(report, repo_root, MCP_CONFIG_PATH)
    if config is None:
        return
    servers = config.get("mcpServers") or {}
    env = (servers.get("api") or {}).get("env") or {}
    # The literal is a placeholder prefix, not an f-string: braces are data here.
    prefix = "${user_config."
    missing = [name for name in SETTINGS_VARIABLES if prefix not in str(env.get(name, ""))]
    if missing:
        report.fail(
            "mcp-surfaces",
            f"{MCP_CONFIG_PATH} must map {', '.join(missing)} from the {CLAUDE_MANIFEST_PATH} userConfig prompt",
        )
    for name, value in env.items():
        if "${" in str(value) and not str(value).startswith("${user_config."):
            report.fail(
                "mcp-surfaces",
                f"{MCP_CONFIG_PATH} env {name} may reference user_config only: Claude Code expands no other placeholder",
            )


def _validate_mcp_config(report: Report, repo_root: Path) -> None:
    config = _load_manifest(report, repo_root, MCP_CONFIG_PATH)
    if config is not None:
        _reference(report, MCP_CONFIG_PATH, config.get("mcpServers") or {}, "${CLAUDE_PLUGIN_ROOT}/testy-mcp")
    _validate_claude_manifest(report, repo_root)
    _validate_portable_mcp(report, repo_root)
    _validate_portable_manifest(report, repo_root)
    gemini = _load_manifest(report, repo_root, GEMINI_MANIFEST_PATH)
    if gemini is not None:
        if gemini.get("name") != "testy":
            report.fail("mcp-surfaces", f"{GEMINI_MANIFEST_PATH} name must be 'testy', found {gemini.get('name')!r}")
        _reference(report, GEMINI_MANIFEST_PATH, gemini.get("mcpServers") or {}, "${extensionPath}/testy-mcp")


def _validate_tool_tests(report: Report, repo_root: Path, tool: str, base_ref: str, changed: bool) -> None:
    path = repo_root / PACKAGE_TESTS_PATH
    if not path.is_file():
        report.fail("mcp-surfaces", f"{PACKAGE_TESTS_PATH} is missing")
        return
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    public_client = False
    behaviour = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        if tool not in _string_constants(node):
            continue
        if "public_client" in node.name:
            public_client = True
        else:
            behaviour = True
    if not public_client:
        report.fail("mcp-surfaces", f"{PACKAGE_TESTS_PATH} needs a public-client contract test for {tool}")
    if not behaviour:
        report.fail("mcp-surfaces", f"{PACKAGE_TESTS_PATH} needs a service, catalog, or dispatch test for {tool}")
    if changed and _git_show(repo_root, base_ref, PACKAGE_TESTS_PATH) == source:
        report.fail("mcp-surfaces", f"{PACKAGE_TESTS_PATH} must change with the {tool} surface")


def _validate_removed_tools(report: Report, repo_root: Path, base: Surfaces, current: Surfaces) -> None:
    removed = sorted(set(base.tools) - set(current.tools))
    if not removed:
        return
    sources = {key: (repo_root / relative) for key, relative in MCP_SOURCES.items()}
    sources["tests"] = repo_root / PACKAGE_TESTS_PATH
    sources["config"] = repo_root / MCP_CONFIG_PATH
    for token in removed:
        for label, path in sources.items():
            if path.is_file() and token in path.read_text(encoding="utf-8"):
                report.fail("mcp-surfaces", f"{token} was removed from the catalog but {path.relative_to(repo_root)} still references it")
        skills_root = repo_root / "skills"
        if not skills_root.is_dir():
            continue
        for path in sorted(skills_root.rglob("*")):
            if path.is_file() and path.suffix in {".md", ".py"} and token in path.read_text(encoding="utf-8"):
                report.fail("mcp-surfaces", f"{token} was removed from the catalog but {path.relative_to(repo_root)} still references it")


def _validate_mcp_surfaces(
    report: Report,
    repo_root: Path,
    tools: list[str],
    capabilities: list[str],
    catalog_index: dict[str, dict[str, Any]],
    base_ref: str,
) -> None:
    report.check("mcp-surfaces")
    current = collect_mcp_surfaces(repo_root)
    base = collect_mcp_surfaces(repo_root, base_ref)
    declared = set(current.tools)
    for name in current.duplicate_tools():
        report.fail("mcp-surfaces", f"{name} is declared twice by tool_definitions()")
    if len(current.tool_order) != len(catalog_index):
        report.fail(
            "mcp-surfaces",
            f"tool_definitions() declares {len(current.tool_order)} tools but the checkout exposes {len(catalog_index)}",
        )
    for name in sorted(declared - set(current.dispatch)):
        report.fail("mcp-surfaces", f"{name} has no call_tool dispatch entry")
    for name in sorted(set(current.dispatch) - declared):
        report.fail("mcp-surfaces", f"call_tool dispatches {name}, which tool_definitions() does not declare")
    _validate_removed_tools(report, repo_root, base, current)
    for name in sorted(declared):
        description = current.tools[name]["description"].lower()
        if any(marker in description for marker in ALIAS_MARKERS):
            report.fail("mcp-surfaces", f"{name} is marked as an alias or deprecated surface")
    _validate_mcp_config(report, repo_root)
    for index, tool in enumerate(tools):
        capability = capabilities[index] if index < len(capabilities) else ""
        _validate_tool_surface(report, repo_root, tool, capability, catalog_index, current, base, base_ref)


def _validate_tool_surface(
    report: Report,
    repo_root: Path,
    tool: str,
    capability: str,
    catalog_index: dict[str, dict[str, Any]],
    current: Surfaces,
    base: Surfaces,
    base_ref: str,
) -> None:
    surface = current.tools.get(tool)
    if surface is None:
        report.fail("mcp-surfaces", f"{tool} is not declared by tool_definitions()")
        return
    entry = catalog_index.get(tool)
    if entry is None:
        report.fail("mcp-surfaces", f"{tool} is missing from the current catalog")
        return
    base_surface = base.tools.get(tool)
    if base_surface is not None and base_surface["dump"] == surface["dump"]:
        report.fail("mcp-surfaces", f"{tool} is unchanged against {base_ref}; a new or changed surface is required")
    if entry["additional_properties"] is not False:
        report.fail("mcp-surfaces", f"{tool} must declare a closed input schema")
    if entry["open_world"] or surface["annotations"].get("open_world") is True:
        report.fail("mcp-surfaces", f"{tool} must not declare openWorldHint=true")
    if entry["read_only"] and surface["annotations"].get("read_only") is not True:
        report.fail("mcp-surfaces", f"{tool} is read-only but does not declare read_only=True")
    dispatch = current.dispatch.get(tool)
    expected_method = tool.removeprefix("testy_")
    if dispatch is None:
        report.fail("mcp-surfaces", f"{tool} has no call_tool dispatch entry")
    else:
        methods = dispatch["service_methods"]
        if len(methods) != 1:
            report.fail("mcp-surfaces", f"{tool} dispatch must call exactly one TestyService method, found {methods}")
        elif methods[0] not in current.service_methods:
            report.fail("mcp-surfaces", f"{tool} dispatches TestyService.{methods[0]}, which does not exist")
        elif base_surface is None and methods[0] != expected_method:
            report.fail(
                "mcp-surfaces", f"{tool} needs the TestyService method {expected_method}, found {methods[0]}"
            )
    callers = current.client_callers.get(tool, [])
    if len(callers) != 1:
        report.fail("mcp-surfaces", f"{tool} must be called by exactly one TestyMcpClient method, found {callers}")
    elif base_surface is None:
        if callers[0] != expected_method:
            report.fail("mcp-surfaces", f"{tool} needs the public client method {expected_method}, found {callers[0]}")
    else:
        base_callers = base.client_callers.get(tool, [])
        if base_callers != callers:
            report.fail("mcp-surfaces", f"{tool} must keep its public client method {base_callers or [expected_method]}")
    domain, separator, operation = capability.partition(":")
    if not separator or not domain or not operation:
        report.fail("mcp-surfaces", f"capability {capability!r} must be <domain>:<operation>")
    elif operation not in current.capabilities.get(domain, []):
        report.fail("mcp-surfaces", f"capabilities() does not declare {capability}")
    _validate_tool_tests(report, repo_root, tool, base_ref, base_surface is not None)


def validate_draft(
    repo_root: Path,
    skill_name: str,
    scope: str,
    tools: list[str],
    capabilities: list[str],
    catalog: list[dict[str, Any]],
    base_ref: str,
    *,
    phase: str = "draft",
) -> Report:
    """Проверяет структуру скилла, каталог инструментов и MCP-поверхности на фазе draft"""

    report = Report()
    catalog_index = {item["name"]: item for item in catalog}
    if not _validate_name(report, repo_root, skill_name):
        return report
    skill_file = repo_root / "skills" / skill_name / "SKILL.md"
    text = skill_file.read_text(encoding="utf-8")
    try:
        fields = parse_frontmatter(skill_file)
        _, body = _split_frontmatter(text)
    except ValueError as error:
        report.fail("frontmatter", str(error))
        return report
    description = _validate_frontmatter(report, skill_name, fields)
    contributor = skill_class(fields) == "contributor"
    parsed = _parse_body(body)
    _validate_sections(report, parsed, text, contributor=contributor)
    _validate_argument_placeholders(report, text)
    _validate_assets(report, skill_file.parent, text)
    _validate_scripts(report, skill_file.parent, contributor=contributor)
    _validate_tool_catalog(report, parsed, text, description, catalog_index)
    _validate_changed_paths(report, repo_root, scope, base_ref, phase)
    if scope == "mcp-extension":
        _validate_mcp_surfaces(report, repo_root, tools, capabilities, catalog_index, base_ref)
    return report


def _plugin_version(repo_root: Path) -> str:
    return json.loads((repo_root / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]


def _marketplace_version(repo_root: Path) -> str:
    manifest = json.loads((repo_root / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    return manifest["plugins"][0]["version"]


def _package_version(repo_root: Path) -> str:
    project = tomllib.loads((repo_root / "testy-mcp/pyproject.toml").read_text(encoding="utf-8"))
    return project["project"]["version"]


def _lock_version(repo_root: Path) -> str | None:
    lock = tomllib.loads((repo_root / "testy-mcp/uv.lock").read_text(encoding="utf-8"))
    for package in lock.get("package", []):
        if package.get("name") == "testy-mcp":
            return package.get("version")
    return None


def _base_plugin_version(repo_root: Path, base_ref: str) -> str | None:
    source = _git_show(repo_root, base_ref, ".claude-plugin/plugin.json")
    return json.loads(source)["version"] if source is not None else None


def _base_package_version(repo_root: Path, base_ref: str) -> str | None:
    source = _git_show(repo_root, base_ref, "testy-mcp/pyproject.toml")
    if source is None:
        return None
    return tomllib.loads(source)["project"]["version"]


def _patch_bump(previous: str | None, current: str) -> int | None:
    if previous is None:
        return None
    try:
        base_parts = [int(part) for part in previous.split(".")]
        current_parts = [int(part) for part in current.split(".")]
    except ValueError:
        return None
    if len(base_parts) != 3 or len(current_parts) != 3 or base_parts[:2] != current_parts[:2]:
        return None
    return current_parts[2] - base_parts[2]


def _tool_count(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    return int(match.group(1)) if match else None


def validate_release(
    repo_root: Path,
    skill_name: str,
    scope: str,
    tools: list[str],
    capabilities: list[str],
    catalog: list[dict[str, Any]],
    base_ref: str,
) -> Report:
    """Проверяет релизные метаданные поверх draft-гейта"""

    report = validate_draft(repo_root, skill_name, scope, tools, capabilities, catalog, base_ref, phase="release")
    report.check("docs")
    report.check("versions")
    report.check("changelog")
    readmes = [name for name in ("README.md", "README.ru.md") if (repo_root / name).is_file()]
    if "README.md" not in readmes:
        report.fail("docs", "README.md is missing")
    for name in readmes:
        readme_text = (repo_root / name).read_text(encoding="utf-8")
        if f"`{skill_name}`" not in readme_text:
            report.fail("docs", f"{name} needs a skills-table row for `{skill_name}`")
        if f"${skill_name}" not in readme_text:
            report.fail("docs", f"{name} needs the ${skill_name} autocomplete mention")
    plugin_version = _plugin_version(repo_root)
    marketplace_version = _marketplace_version(repo_root)
    package_version = _package_version(repo_root)
    if marketplace_version != plugin_version:
        report.fail("versions", f"marketplace entry {marketplace_version} differs from plugin.json {plugin_version}")
    previous_plugin = _base_plugin_version(repo_root, base_ref)
    if _patch_bump(previous_plugin, plugin_version) != 1:
        report.fail("versions", f"the plugin patch must rise by exactly 1: {previous_plugin} -> {plugin_version}")
    previous_package = _base_package_version(repo_root, base_ref)
    if scope == "skill-only":
        if package_version != previous_package:
            report.fail("versions", f"skill-only must not change the package version: {previous_package} -> {package_version}")
    else:
        if _patch_bump(previous_package, package_version) != 1:
            report.fail("versions", f"the package patch must rise by exactly 1: {previous_package} -> {package_version}")
        lock_version = _lock_version(repo_root)
        if lock_version != package_version:
            report.fail("versions", f"uv.lock pins {lock_version} but pyproject declares {package_version}")
    expected = len(catalog)
    pyproject_count = _tool_count(re.compile(r"(\d+)\s+tools"), _pyproject_description(repo_root))
    if pyproject_count != expected:
        report.fail("versions", f"pyproject.toml declares {pyproject_count} tools; the catalog has {expected}")
    for name in readmes:
        readme_text = (repo_root / name).read_text(encoding="utf-8")
        readme_count = _tool_count(re.compile(r"(\d+)\s+(?:tools|инструмент)"), readme_text)
        if readme_count != expected:
            report.fail("versions", f"{name} declares {readme_count} tools; the catalog has {expected}")
    agents = " ".join((repo_root / "AGENTS.md").read_text(encoding="utf-8").split())
    if f"plugin `{plugin_version}`" not in agents or f"package `{package_version}`" not in agents:
        report.fail("versions", f"AGENTS.md current release must state plugin `{plugin_version}` and package `{package_version}`")
    for name in readmes:
        normalized = " ".join((repo_root / name).read_text(encoding="utf-8").split())
        if f"plugin version — `{plugin_version}`" not in normalized:
            report.fail("versions", f"{name} must state plugin version `{plugin_version}`")
        if f"package version — `{package_version}`" not in normalized:
            report.fail("versions", f"{name} must state package version `{package_version}`")
    changelog = (repo_root / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = [line for line in changelog.splitlines() if line.startswith("## ")]
    if not headings or not headings[0].startswith(f"## {plugin_version} — "):
        report.fail("changelog", f"the latest CHANGELOG heading must be '## {plugin_version} — <date>'")
    else:
        entry = _changelog_entry(changelog)
        expected_line = f"Плагин {plugin_version}, пакет `testy-mcp` {package_version}."
        if expected_line not in entry:
            report.fail("changelog", f"the {plugin_version} entry must state {expected_line!r}")
    if f"v{plugin_version}" in set(_run_git(repo_root, "tag", "--list").split()):
        report.fail("changelog", f"the tag v{plugin_version} already exists")
    for name in readmes:
        _check_install_targets(report, name, (repo_root / name).read_text(encoding="utf-8"))
    return report


def _check_install_targets(report: Report, name: str, readme: str) -> None:
    """Требует квалифицированную цель установки в каждом README

    Голое имя `testy` разрешается в посторонний npm-пакет, поэтому README обязан
    называть `testy@mlg-qa` и предупреждать о ловушке: без квалификатора агент,
    читающий README, воспроизводит именно сломанную установку.
    """

    report.check("docs")
    # The qualifier must be on the command itself: the warning paragraph also names
    # `testy@mlg-qa`, so a mere substring check would pass on prose alone.
    # An inline backtick span is prose quoting a command (often the wrong one in a
    # warning); only a fenced command block is an instruction the reader will run.
    prose_stripped = INLINE_CODE.sub("", readme)
    targets = INSTALL_TARGET.findall(prose_stripped)
    if not targets:
        report.fail("docs", f"{name} must show `omp plugin install <plugin>@<marketplace>`")
    missing = sorted(target for target in targets if "@" not in target)
    if missing:
        report.fail(
            "docs",
            f"{name} installs a bare plugin name ({', '.join(missing)}); the target must carry the marketplace qualifier, `testy@mlg-qa`",
        )


def _pyproject_description(repo_root: Path) -> str:
    project = tomllib.loads((repo_root / "testy-mcp/pyproject.toml").read_text(encoding="utf-8"))
    return str(project["project"].get("description", ""))


def _changelog_entry(text: str) -> str:
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if line.startswith("## ")), None)
    if start is None:
        return ""
    end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
    return "\n".join(lines[start:end])


def _blocked_payload(phase: str, scope: str, skill: str, tools: list[str], message: str) -> dict[str, Any]:
    return {
        "status": "blocked",
        "phase": phase,
        "scope": scope,
        "skill": skill,
        "tools": tools,
        "checks": [],
        "errors": [message],
    }


def repository_error(repo_root: Path) -> str | None:
    """Проверяет, что --repo-root указывает на git-чекаут исходников плагина

    Скилл поставляется в составе плагина, поэтому его скрипт можно запустить и из
    установленной копии, где нет ни `testy-mcp/`, ни git-истории: тогда гейт обязан
    ответить понятной ошибкой вместо стектрейса `git`.
    """

    if not (repo_root / "testy-mcp").is_dir():
        return f"{repo_root} is not a testy-plugin source checkout: testy-mcp/ is missing"
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
        )
    except OSError as error:
        return f"git is not available: {error}"
    if completed.returncode != 0 or completed.stdout.strip() != "true":
        return f"{repo_root} is not a git checkout: the gate reads base snapshots from git"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Machine gates for authoring Testy plugin skills")
    subparsers = parser.add_subparsers(dest="command", required=True)
    catalog_parser = subparsers.add_parser("catalog", help="print the tool catalog of the current checkout")
    catalog_parser.add_argument("--repo-root", default=".")
    check_parser = subparsers.add_parser("check", help="validate one authored skill")
    check_parser.add_argument("--repo-root", default=".")
    check_parser.add_argument("--skill", required=True)
    check_parser.add_argument("--scope", required=True, choices=("skill-only", "mcp-extension"))
    check_parser.add_argument("--phase", required=True, choices=("draft", "release"))
    check_parser.add_argument("--base-ref", default="HEAD")
    check_parser.add_argument("--tool", action="append", default=[])
    check_parser.add_argument("--capability", action="append", default=[])
    arguments = parser.parse_args(argv)
    repo_root = Path(arguments.repo_root).resolve()
    root_error = repository_error(repo_root)
    if root_error is not None:
        payload = {"status": "blocked", "command": arguments.command, "checks": [], "errors": [root_error]}
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    if arguments.command == "catalog":
        catalog = collect_tool_catalog(repo_root)
        print(json.dumps({"status": "ready", "tools": [_public_tool(item) for item in catalog]}, ensure_ascii=False))
        return 0
    tools = list(arguments.tool)
    capabilities = list(arguments.capability)
    if arguments.scope == "mcp-extension":
        if bool(tools) != bool(capabilities) or (tools and len(tools) != len(capabilities)):
            payload = _blocked_payload(
                arguments.phase,
                arguments.scope,
                arguments.skill,
                tools,
                "mcp-extension takes --tool and --capability in matching pairs, or neither",
            )
            print(json.dumps(payload, ensure_ascii=False))
            return 1
        # A missing pair is refused above; an empty pair is a runtime change that adds no
        # tool (a shared instruction, an argument-validation fix). That change still moves
        # the package, so it keeps this scope and its version bumps, and only the per-tool
        # surface checks are skipped, because no surface was named.
    elif tools or capabilities:
        payload = _blocked_payload(
            arguments.phase,
            arguments.scope,
            arguments.skill,
            tools,
            "skill-only accepts neither --tool nor --capability",
        )
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    catalog = collect_tool_catalog(repo_root)
    if arguments.phase == "draft":
        report = validate_draft(repo_root, arguments.skill, arguments.scope, tools, capabilities, catalog, arguments.base_ref)
    else:
        report = validate_release(
            repo_root, arguments.skill, arguments.scope, tools, capabilities, catalog, arguments.base_ref
        )
    payload = {
        "status": "ready" if not report.errors else "blocked",
        "phase": arguments.phase,
        "scope": arguments.scope,
        "skill": arguments.skill,
        "tools": tools,
        "checks": report.checks,
        "errors": report.errors,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if payload["status"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
