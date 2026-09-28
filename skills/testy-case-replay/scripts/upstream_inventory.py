#!/usr/bin/env python3
"""Строит детерминированный снимок upstream Testy и кандидатов бизнес-сценариев.

Скрипт читает публичный GitLab API проекта (commit/ref resolution, tree, raw files)
через stdlib urllib без credentials, без клона и без записи HTML или живых данных.
Снимок хранит только нормализованные идентификаторы, пути, symbols/test names,
route/method и digest исходного файла.

Инварианты:

* ``generated_at`` равен дате коммита, а не wall clock, поэтому повторный прогон
  на том же ref даёт побайтово тот же JSON и ``--check`` возвращает пустой drift.
* любая неполная загрузка, неизвестный ref или структурно пустая секция
  завершает работу ненулевым кодом и не трогает предыдущий output;
* запись в output атомарная (temp file + os.replace) и происходит только после
  успешной сборки и проверки снимка;
* ``--check`` ничего не пишет, печатает ``added``/``removed``/``changed`` и
  возвращает 1 при непустом drift;
* ``--candidates`` печатает стабильный JSON кандидатов в stdout; кандидаты
  никогда не попадают в файл снимка, иначе ``--check`` видел бы drift.

Редукция кандидатов в сценарии (pairwise по независимым schema-параметрам)
выполняется следующим этапом поверх этого вывода: входные оси для неё даёт
каталог сценариев, а не этот инвентарь.

Схема снимка (все коллекции отсортированы, ключи стабильны):

* ``schema_version``, ``generated_at`` (дата коммита);
* ``source``: ``url``, ``api``, ``project_id``, ``ref_requested``, ``ref_kind``,
  ``commit``, ``commit_short``, ``committed_at``;
* ``files``: ``{path, digest, bytes}`` по каждому прочитанному raw-файлу;
* ``routes``: ``{path, method, view, name, source}`` на каждую пару route/method;
* ``websockets``: ``{path, view, source}``;
* ``models``: ``{file, name, bases, fields, enum_fields}``;
* ``enums``: ``{file, name, bases, members[{name, value}]}``;
* ``permissions``: ``codenames``, ``codename_symbols``, ``classes``,
  ``action_groups``, ``base_permissions``;
* ``tests``: ``files``, ``groups``, ``expectations`` (view names, HTTP-методы,
  ожидаемые статусы, codename-символы по каждому тесту), ``negative_error_symbols``;
* ``docs``: ``sections``, ``flow_sections``, ``flows`` (заголовки rst), ``labels``;
* ``swagger``: ``operations`` — ``{file, symbol, method}``;
* ``coverage``: счётчики разобранных секций.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import http
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Sequence


SCHEMA_VERSION = 1
PROJECT_PATH_DEFAULT = "testy/testy"
API_SUFFIX = "/api/v4"
USER_AGENT = "testy-case-replay-upstream-inventory/1"

# Приложения, чьи v2 urls монтирует backend/testy/root/api/v2/urls.py.
# Несовпадение состава include-ов считается неполной загрузкой и падает.
V2_APPS = ("core", "tests_description", "tests_representation", "users", "comments")

MODEL_FILES = (
    "backend/testy/core/models.py",
    "backend/testy/tests_description/models.py",
    "backend/testy/tests_representation/models.py",
)
ENUM_FILES = (
    "backend/testy/core/choices.py",
    "backend/testy/tests_representation/choices.py",
    "backend/testy/users/choices.py",
)
PERMISSION_FILES = (
    "backend/testy/core/permissions.py",
    "backend/testy/users/choices.py",
)
ERROR_MESSAGES_FILE = "backend/tests/error_messages.py"
TEST_CONSTANTS_FILE = "backend/tests/constants.py"

TESTS_TREE_PATH = "backend/tests/test_api/v2"
DOCS_TREE_PATH = "docs/html/_sources"
DOCS_FLOW_SECTIONS = ("test_suites_cases", "test_plans_results", "project_administration")
SWAGGER_TREE_PATH = "backend/testy/swagger/v2"

# Группы upstream-тестов, названные в плане покрытия.
TEST_GROUP_RULES = (
    ("permissions", ("test_permissions.py",)),
    ("product_owner_use_cases", ("test_product_owner_backend_use_cases.py",)),
    ("plan_statistics", ("statistic",)),
    ("plan_runs", ("testrun", "runs")),
)

CODENAME_ENUM = "UserAllowedPermissionCodenames"
PERMISSION_ACTION_CLASS = "ProjectPermission.Actions"
LIFECYCLE_ACTION_GROUPS = ("admin", "admin_bulk", "superuser")

DESTRUCTIVE_NAME_RE = re.compile(r"(^|_)(delete|destroy|archive|remove|restore|finish|replace|clear|unassign)(_|$)")
NEGATIVE_STATUSES = frozenset({400, 401, 403, 404, 405, 409, 422, 429, 500, 502, 503})
HTTP_STATUS_BY_NAME = {member.name: member.value for member in http.HTTPStatus}

TREE_PAGE_LIMIT = 50
DEFAULT_TIMEOUT = 30.0
DEFAULT_RETRIES = 3

MAX_AST_BYTES = 4 * 1024 * 1024


def _pairwise_value_key(value: Any) -> str:
    """Возвращает стабильный ключ сортировки значения оси."""

    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(value)


def pairwise_cases(axes: dict[str, Sequence[Any]]) -> list[dict[str, Any]]:
    """Строит минимальный детерминированный набор, покрывающий все пары значений.

    Каждая пара осей получает отдельную строку с нужными значениями и базовыми
    значениями остальных осей. Поэтому генератор не строит декартово произведение
    и не создаёт взрывной объём данных; при одной оси он сохраняет все её значения.
    """

    names = sorted(str(name) for name in axes)
    values = {
        name: sorted(list(axes[name]), key=_pairwise_value_key)
        for name in names
    }
    if any(not values[name] for name in names):
        raise ValueError("pairwise axes must contain at least one value")
    if not names:
        return [{}]
    baseline = {name: values[name][0] for name in names}
    rows: list[dict[str, Any]] = []
    if len(names) == 1:
        return [{names[0]: value} for value in values[names[0]]]
    for left_index, left in enumerate(names):
        for right in names[left_index + 1 :]:
            for left_value in values[left]:
                for right_value in values[right]:
                    row = dict(baseline)
                    row[left] = left_value
                    row[right] = right_value
                    if row not in rows:
                        rows.append(row)
    return rows


generate_pairwise = pairwise_cases


class UpstreamError(RuntimeError):
    """Неполная, недоступная или неожиданная upstream-выгрузка"""


# --------------------------------------------------------------------------
# HTTP / GitLab API
# --------------------------------------------------------------------------


RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


def _retry_delay(attempt: int, response: urllib.error.HTTPError | None = None) -> float:
    if response is not None:
        retry_after = response.headers.get("Retry-After") if response.headers else None
        if retry_after and retry_after.strip().isdigit():
            return min(30.0, max(0.5, float(retry_after.strip())))
    return min(8.0, 0.5 * (2**attempt))


def _http_get(url: str, *, timeout: float, retries: int, accept: str) -> bytes:
    """Читает URL без credentials, повторяя только временные сбои (включая 429)"""

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise UpstreamError(f"not found: {url}") from error
            if error.code not in RETRYABLE_STATUSES:
                raise UpstreamError(f"unexpected HTTP {error.code}: {url}") from error
            last_error = error
            if attempt < retries:
                time.sleep(_retry_delay(attempt, error))
                continue
        except (urllib.error.URLError, TimeoutError) as error:  # noqa: PERF203
            last_error = error
            if attempt < retries:
                time.sleep(_retry_delay(attempt))
                continue
    raise UpstreamError(f"unreachable: {url}: {last_error}")


class GitLabClient:
    """Минимальный read-only клиент публичного GitLab API"""

    def __init__(self, base_url: str, *, timeout: float = DEFAULT_TIMEOUT, retries: int = DEFAULT_RETRIES):
        self.base_url = self._normalize_base(base_url)
        self.timeout = timeout
        self.retries = retries
        self.project_id: int | None = None

    @staticmethod
    def _normalize_base(base_url: str) -> str:
        base = base_url.strip().rstrip("/")
        if base.endswith(".git"):
            base = base[: -len(".git")]
        if not base.startswith(("http://", "https://")):
            raise UpstreamError(f"upstream url must be http(s): {base_url!r}")
        return base

    @property
    def project_url(self) -> str:
        """Канонический URL проекта без слэша на конце"""

        return self.base_url

    @property
    def api_base(self) -> str:
        """Корень API того же хоста, что и upstream URL"""

        split = urllib.parse.urlsplit(self.base_url)
        return f"{split.scheme}://{split.netloc}{API_SUFFIX}"

    @property
    def project_path(self) -> str:
        """Namespace path проекта, выведенный из URL"""

        path = urllib.parse.urlsplit(self.base_url).path.strip("/")
        if not path:
            return PROJECT_PATH_DEFAULT
        return path

    def _api(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
        if self.project_id is None:
            raise UpstreamError("project id is not resolved")
        url = f"{self.api_base}/projects/{self.project_id}/{endpoint.lstrip('/')}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        raw = _http_get(url, timeout=self.timeout, retries=self.retries, accept="application/json")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise UpstreamError(f"invalid JSON from {url}") from error

    def _api_raw(self, endpoint: str, params: dict[str, Any]) -> bytes:
        if self.project_id is None:
            raise UpstreamError("project id is not resolved")
        url = f"{self.api_base}/projects/{self.project_id}/{endpoint.lstrip('/')}"
        url = f"{url}?{urllib.parse.urlencode(params)}"
        return _http_get(url, timeout=self.timeout, retries=self.retries, accept="text/plain")

    def resolve_project(self) -> int:
        """Находит id проекта по namespace path из upstream URL"""

        url = f"{self.api_base}/projects/{urllib.parse.quote(self.project_path, safe='')}"
        raw = _http_get(url, timeout=self.timeout, retries=self.retries, accept="application/json")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise UpstreamError(f"invalid project payload from {url}") from error
        project_id = payload.get("id")
        if not isinstance(project_id, int):
            raise UpstreamError(f"project id missing in payload from {url}")
        self.project_id = project_id
        return project_id

    def resolve_ref(self, ref: str) -> dict[str, Any]:
        """Разрешает ref в commit SHA, падая на неизвестном ref"""

        commit = self._api(
            f"repository/commits/{urllib.parse.quote(ref, safe='')}",
        )
        sha = commit.get("id")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise UpstreamError(f"ref {ref!r} did not resolve to a commit SHA")
        short = commit.get("short_id") if isinstance(commit.get("short_id"), str) else sha[:8]
        committed_at = commit.get("committed_date") or commit.get("created_at")
        if not isinstance(committed_at, str):
            raise UpstreamError(f"commit {sha} has no committed date")
        return {
            "commit": sha,
            "commit_short": short,
            "committed_at": committed_at,
            "ref_kind": self._ref_kind(ref),
        }

    def _ref_kind(self, ref: str) -> str:
        if re.fullmatch(r"[0-9a-f]{7,40}", ref):
            return "commit"
        for kind, endpoint in (("tag", "repository/tags/"), ("branch", "repository/branches/")):
            try:
                self._api(f"{endpoint}{urllib.parse.quote(ref, safe='')}")
                return kind
            except UpstreamError:
                continue
        return "unknown"

    def read_file(self, path: str, *, ref: str) -> bytes:
        """Читает raw-содержимое файла; используется resolved commit SHA"""

        return self._api_raw(
            f"repository/files/{urllib.parse.quote(path, safe='')}/raw",
            {"ref": ref},
        )

    def list_tree(self, path: str, *, ref: str) -> list[dict[str, Any]]:
        """Постранично выгружает дерево; обрыв пагинации считается неполной загрузкой"""

        entries: list[dict[str, Any]] = []
        page = 1
        while True:
            if page > TREE_PAGE_LIMIT:
                raise UpstreamError(f"tree listing for {path!r} exceeds {TREE_PAGE_LIMIT} pages")
            chunk = self._api(
                "repository/tree",
                {"ref": ref, "path": path, "recursive": "true", "per_page": 100, "page": page},
            )
            if not isinstance(chunk, list):
                raise UpstreamError(f"unexpected tree payload for {path!r}")
            entries.extend(entry for entry in chunk if isinstance(entry, dict))
            if len(chunk) < 100:
                return entries
            page += 1


# --------------------------------------------------------------------------
# AST-помощники
# --------------------------------------------------------------------------


class _Unresolved:
    """Маркер значения, которое нельзя вычислить статически"""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - отладочное представление
        return "<unresolved>"


UNRESOLVED = _Unresolved()


def _parse(source: str, path: str) -> ast.Module:
    if len(source.encode("utf-8", errors="ignore")) > MAX_AST_BYTES:
        raise UpstreamError(f"source too large to parse: {path}")
    try:
        return ast.parse(source)
    except SyntaxError as error:
        raise UpstreamError(f"cannot parse {path}: {error}") from error


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _target_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _const_map(tree: ast.Module) -> dict[str, Any]:
    """Собирает module-level литеральные константы (например _GET = 'get')"""

    consts: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = _target_name(node.targets[0])
            if name is None:
                continue
            try:
                consts[name] = ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError):
                continue
    return consts


def _literal(node: ast.AST, consts: dict[str, Any]) -> Any:
    """Статически вычислимое значение узла или UNRESOLVED"""

    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id, UNRESOLVED)
    if isinstance(node, ast.Attribute):
        return _dotted(node)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [_literal(element, consts) for element in node.elts]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _literal(node.left, consts)
        right = _literal(node.right, consts)
        try:
            return set(left) | set(right)
        except TypeError:
            return UNRESOLVED
    if isinstance(node, ast.Dict):
        keys = [_literal(key, consts) for key in node.keys]
        values = [_literal(value, consts) for value in node.values]
        return dict(zip(keys, values, strict=False))
    return UNRESOLVED


def _string_values(value: Any) -> list[str]:
    """Нормализует литерал в отсортированный список строк"""

    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return sorted({item for item in value if isinstance(item, str)})
    return []


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


# --------------------------------------------------------------------------
# Разбор urls.py и views.py
# --------------------------------------------------------------------------


def parse_registrations(source: str, path: str) -> list[dict[str, Any]]:
    """Извлекает router.register(prefix, ViewSet[, basename]) из v2 urls"""

    tree = _parse(source, path)
    consts = _const_map(tree)
    registrations = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _dotted(node.func) != "router.register":
            continue
        if not node.args:
            continue
        prefix = _literal(node.args[0], consts)
        view = _dotted(node.args[1]).split(".")[-1] if len(node.args) > 1 else None
        if not isinstance(prefix, str) or not view:
            continue
        basename = UNRESOLVED
        for keyword in node.keywords:
            if keyword.arg == "basename":
                basename = _literal(keyword.value, consts)
        registrations.append(
            {
                "prefix": prefix,
                "view": view,
                "basename": basename if isinstance(basename, str) else None,
            },
        )
    return sorted(registrations, key=lambda item: (item["prefix"], item["view"]))


def parse_explicit_paths(source: str, path: str) -> list[dict[str, Any]]:
    """Извлекает path(...) с as_view({'<method>': '<action>'}) и websocket as_asgi()"""

    tree = _parse(source, path)
    consts = _const_map(tree)
    routes = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _dotted(node.func) != "path":
            continue
        if len(node.args) < 2:
            continue
        pattern = _literal(node.args[0], consts)
        if not isinstance(pattern, str):
            continue
        view_call = node.args[1]
        view_name = None
        methods: list[str] = []
        kind = "http"
        if isinstance(view_call, ast.Call) and _dotted(view_call.func).endswith(".as_view"):
            view_name = _dotted(view_call.func).rsplit(".as_view", 1)[0].split(".")[-1]
            if view_call.args:
                mapping = _literal(view_call.args[0], consts)
                if isinstance(mapping, dict):
                    methods = sorted({str(key).upper() for key in mapping if isinstance(key, str)})
        elif isinstance(view_call, ast.Call) and _dotted(view_call.func).endswith(".as_asgi"):
            kind = "websocket"
            view_name = _dotted(view_call.func).rsplit(".as_asgi", 1)[0].split(".")[-1]
        else:
            raise UpstreamError(f"{path} has an unsupported path() target for {pattern!r}")
        route_name = None
        for keyword in node.keywords:
            if keyword.arg == "name":
                resolved = _literal(keyword.value, consts)
                route_name = resolved if isinstance(resolved, str) else None
        routes.append(
            {
                "pattern": pattern,
                "view": view_name,
                "methods": methods,
                "name": route_name,
                "kind": kind,
            },
        )
    return sorted(routes, key=lambda item: (item["pattern"], item["view"] or "", item["name"] or ""))


def parse_includes(source: str, path: str) -> list[str]:
    """Извлекает include('core.api.v2.urls') из root v2 urls"""

    tree = _parse(source, path)
    includes = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _dotted(node.func) != "include":
            continue
        if not node.args:
            continue
        target = _literal(node.args[0], _const_map(tree))
        if isinstance(target, str):
            includes.append(target)
    return sorted(set(includes))


def parse_view_classes(source: str, path: str) -> dict[str, dict[str, Any]]:
    """Извлекает http_method_names и @action-методы каждого ViewSet/GenericAPIView"""

    tree = _parse(source, path)
    consts = _const_map(tree)
    classes: dict[str, dict[str, Any]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        info: dict[str, Any] = {"http_method_names": None, "actions": []}
        for statement in node.body:
            if isinstance(statement, ast.Assign) and _target_name(statement.targets[0]) == "http_method_names":
                methods = _string_values(_literal(statement.value, consts))
                if methods:
                    info["http_method_names"] = sorted({method.lower() for method in methods})
            if not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in statement.decorator_list:
                if not isinstance(decorator, ast.Call) or _dotted(decorator.func).split(".")[-1] != "action":
                    continue
                keywords = {keyword.arg: keyword.value for keyword in decorator.keywords if keyword.arg}
                url_path = _string_values(_literal(keywords["url_path"], consts)) if "url_path" in keywords else []
                methods = _string_values(_literal(keywords["methods"], consts)) if "methods" in keywords else []
                detail = _literal(keywords["detail"], consts) if "detail" in keywords else False
                info["actions"].append(
                    {
                        "func": statement.name,
                        "url_path": url_path[0] if url_path else statement.name.replace("_", "-"),
                        "detail": detail is True,
                        "methods": sorted({method.upper() for method in methods}) or ["GET"],
                    },
                )
        info["actions"] = sorted(info["actions"], key=lambda item: (item["url_path"], item["func"]))
        classes[node.name] = info
    return classes


# --------------------------------------------------------------------------
# Разбор моделей, enum-ов и permissions
# --------------------------------------------------------------------------


def _enum_members(node: ast.ClassDef) -> list[dict[str, str | None]]:
    members = []
    for statement in node.body:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        name = _target_name(statement.targets[0])
        if name is None or name.startswith("_"):
            continue
        value: Any
        if isinstance(statement.value, ast.Tuple) and statement.value.elts:
            value = _literal(statement.value.elts[0], {})
        else:
            value = _literal(statement.value, {})
        if value is UNRESOLVED:
            rendered = None
        elif isinstance(value, str):
            rendered = value
        elif isinstance(value, bool):
            rendered = str(value)
        elif isinstance(value, int):
            rendered = str(value)
        else:
            rendered = None
        members.append({"name": name, "value": rendered})
    return sorted(members, key=lambda item: item["name"])


def _model_fields(node: ast.ClassDef) -> tuple[list[str], list[str]]:
    fields: list[str] = []
    enum_fields: list[str] = []
    for statement in node.body:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        name = _target_name(statement.targets[0])
        if name is None or name.startswith("_") or name == "objects":
            continue
        value = statement.value
        if not isinstance(value, ast.Call):
            continue
        callee = _dotted(value.func)
        if ".models." not in f".{callee}" and callee not in {"GenericRelation", "GenericForeignKey"}:
            continue
        fields.append(name)
        if any(keyword.arg == "choices" for keyword in value.keywords):
            enum_fields.append(name)
    return sorted(fields), sorted(enum_fields)


def parse_symbols(source: str, path: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Возвращает (модели с полями, enum/choices-классы с членами)"""

    tree = _parse(source, path)
    models: list[dict[str, Any]] = []
    enums: list[dict[str, Any]] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        base_names = sorted({_dotted(base).split(".")[-1] for base in node.bases})
        is_enum = any(name.endswith("Choices") or name in {"Enum", "IntEnum", "StrEnum"} for name in base_names)
        is_model = any(name.endswith("Model") or name.endswith("Mixin") for name in base_names)
        if is_enum:
            enums.append(
                {"file": path, "name": node.name, "bases": base_names, "members": _enum_members(node)},
            )
        elif is_model:
            fields, enum_fields = _model_fields(node)
            models.append(
                {
                    "file": path,
                    "name": node.name,
                    "bases": base_names,
                    "fields": fields,
                    "enum_fields": enum_fields,
                },
            )
    return (
        sorted(models, key=lambda item: (item["name"], item["file"])),
        sorted(enums, key=lambda item: (item["name"], item["file"])),
    )


def _collect_action_sets(node: ast.AST) -> list[str]:
    """Собирает строковые литералы из set/list-литералов класса (action-группы DRF)"""

    found: set[str] = set()
    for statement in getattr(node, "body", []):
        if isinstance(statement, ast.ClassDef):
            continue
        for inner in ast.walk(statement):
            if isinstance(inner, (ast.Set, ast.List)):
                found.update(_string_values(_literal(inner, {})))
    return sorted(found)


def parse_permissions(source: str, path: str) -> dict[str, Any]:
    """Извлекает permission-классы, action-группы, base-permissions и codename-символы"""

    tree = _parse(source, path)
    consts = _const_map(tree)
    classes: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    base_permissions: list[str] = []
    codename_symbols: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            if _target_name(node.targets[0]) == "BASE_PERMISSIONS":
                base_permissions = sorted(
                    {
                        _dotted(element).split(".")[-1]
                        for element in ast.walk(node.value)
                        if isinstance(element, ast.Name)
                    },
                )
        if not isinstance(node, ast.ClassDef):
            continue
        base_names = sorted({_dotted(base).split(".")[-1] for base in node.bases})
        if any(name.endswith("Choices") or name in {"Enum", "IntEnum", "StrEnum"} for name in base_names):
            continue
        classes.append(
            {
                "file": path,
                "name": node.name,
                "bases": base_names,
                "actions": _collect_action_sets(node),
            },
        )
        for statement in node.body:
            if not isinstance(statement, ast.ClassDef):
                continue
            local: dict[str, Any] = {}
            for inner in statement.body:
                if isinstance(inner, ast.Assign) and len(inner.targets) == 1:
                    name = _target_name(inner.targets[0])
                    if name is None or name.startswith("_"):
                        continue
                    local[name] = _literal(inner.value, {**consts, **local})
            for name, value in sorted(local.items()):
                actions = _string_values(value)
                if actions:
                    groups.append(
                        {
                            "class": f"{node.name}.{statement.name}",
                            "group": name,
                            "actions": actions,
                        },
                    )
    for candidate in ast.walk(tree):
        dotted = _dotted(candidate) if isinstance(candidate, ast.Attribute) else ""
        if dotted.startswith(f"{CODENAME_ENUM}."):
            codename_symbols.add(dotted.split(".", 1)[1])
    return {
        "classes": sorted(classes, key=lambda item: (item["file"], item["name"])),
        "action_groups": sorted(groups, key=lambda item: (item["class"], item["group"])),
        "base_permissions": base_permissions,
        "codename_symbols": sorted(codename_symbols),
    }


def parse_codenames(source: str, path: str) -> list[str]:
    """Возвращает значения enum-а UserAllowedPermissionCodenames"""

    _models, enums = parse_symbols(source, path)
    for enum in enums:
        if enum["name"] == CODENAME_ENUM:
            return sorted({member["value"] for member in enum["members"] if member["value"]})
    raise UpstreamError(f"{path} does not define {CODENAME_ENUM}")


def parse_error_symbols(source: str, path: str) -> list[str]:
    """Возвращает имена негативных ожиданий из backend/tests/error_messages.py"""

    tree = _parse(source, path)
    names = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = _target_name(node.targets[0])
            if name and not name.startswith("_"):
                names.append(name)
    return sorted(set(names))


# --------------------------------------------------------------------------
# Разбор тестов
# --------------------------------------------------------------------------


def parse_test_names(source: str, path: str) -> list[str]:
    """Возвращает отсортированные имена тестовых функций (Class::test или test)"""

    tree = _parse(source, path)
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for statement in node.body:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name.startswith(
                    "test",
                ):
                    names.add(f"{node.name}::{statement.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            names.add(node.name)
    return sorted(names)


def parse_view_name_maps(source: str, path: str) -> dict[str, dict[str, str]]:
    """Извлекает LIST_VIEW_NAMES/DETAIL_VIEW_NAMES из backend/tests/constants.py"""

    tree = _parse(source, path)
    maps: dict[str, dict[str, str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        name = _target_name(node.targets[0])
        if name is None or "VIEW_NAMES" not in name:
            continue
        value = _literal(node.value, {})
        if isinstance(value, dict):
            maps[name] = {key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, str)}
    return maps


def _resolve_view_lookup(node: ast.AST, maps: dict[str, dict[str, str]]) -> list[str]:
    """Разрешает LIST_VIEW_NAMES['project'] и DETAIL_VIEW_NAMES.get('project')"""

    if not isinstance(node, ast.Call):
        return []
    dotted = _dotted(node.func)
    if dotted.endswith(".get") and isinstance(node.func, ast.Attribute):
        container = _dotted(node.func.value)
        kind = "get"
    else:
        container = dotted
        kind = "subscript"
    table = maps.get(container)
    if not table:
        return []
    if kind == "get":
        if node.args:
            key = _literal(node.args[0], {})
            return [table[key]] if isinstance(key, str) and key in table else []
        return []
    if isinstance(node.func, ast.Attribute):
        return []
    return []


def parse_test_expectations(source: str, path: str, maps: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """Собирает по каждому тесту view names, HTTP-методы, статусы и codename-символы"""

    tree = _parse(source, path)
    records: list[dict[str, Any]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for statement in getattr(node, "body", []):
            if isinstance(statement, ast.ClassDef):
                visit(statement, f"{statement.name}::")
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name.startswith("test"):
                records.append(_test_record(path, f"{prefix}{statement.name}", statement, maps))

    visit(tree, "")
    return [record for record in records if _has_expectations(record)]


def _has_expectations(record: dict[str, Any]) -> bool:
    return bool(
        record["view_names"]
        or record["codenames"]
        or any(status >= 400 for status in record["expected_statuses"]),
    )


def _test_record(
    path: str,
    name: str,
    node: ast.AST,
    maps: dict[str, dict[str, str]],
) -> dict[str, Any]:
    view_names: set[str] = set()
    request_types: set[str] = set()
    statuses: set[int] = set()
    codenames: set[str] = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
            if inner.value.startswith("api:v2:"):
                view_names.add(inner.value)
        elif isinstance(inner, ast.Call):
            view_names.update(_resolve_view_lookup(inner, maps))
        elif isinstance(inner, ast.Attribute):
            dotted = _dotted(inner)
            if dotted.startswith("RequestType."):
                request_types.add(dotted.split(".", 1)[1])
            elif dotted.startswith(f"{CODENAME_ENUM}."):
                codenames.add(dotted.split(".", 1)[1])
            elif dotted.startswith("HTTPStatus."):
                code = HTTP_STATUS_BY_NAME.get(dotted.split(".", 1)[1])
                if code is not None:
                    statuses.add(int(code))
    return {
        "file": path,
        "test": name,
        "view_names": sorted(view_names),
        "request_types": sorted(request_types),
        "expected_statuses": sorted(statuses),
        "codenames": sorted(codenames),
    }


# --------------------------------------------------------------------------
# Разбор docs и swagger
# --------------------------------------------------------------------------


RST_UNDERLINE_CHARS = set("=~-^\"'+*#`:.")


def parse_docs_headings(source: str, path: str) -> list[dict[str, Any]]:
    """Извлекает заголовки и ref-метки из rst-текста документации"""

    lines = source.splitlines()
    headings: list[dict[str, Any]] = []
    order = 0
    for index, line in enumerate(lines[:-1]):
        title = line.strip()
        underline = lines[index + 1].strip()
        if not title or len(title) > 200:
            continue
        if len(underline) < 3 or underline[0] not in RST_UNDERLINE_CHARS:
            continue
        if set(underline) != {underline[0]} or len(underline) < len(title):
            continue
        order += 1
        headings.append({"path": path, "title": title, "level": underline[0], "order": order})
    return headings


def parse_rst_labels(source: str, path: str) -> list[str]:
    """Извлекает ``.. _label:`` метки документации"""

    labels = re.findall(r"^\.\.\s+_([A-Za-z0-9_.\-]+):\s*$", source, flags=re.MULTILINE)
    return sorted({f"{path}::{label}" for label in labels})


def parse_swagger_operations(source: str, path: str) -> list[dict[str, Any]]:
    """Извлекает schema-символы drf-yasg и декорируемый view-метод"""

    tree = _parse(source, path)
    operations = []
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        name = _target_name(node.targets[0])
        if name is None or not (name.endswith("_schema") or name.endswith("_decorator")):
            continue
        method = None
        for inner in ast.walk(node.value):
            if isinstance(inner, ast.keyword) and inner.arg == "name" and isinstance(inner.value, ast.Constant):
                if isinstance(inner.value.value, str):
                    method = inner.value.value
                    break
        operations.append({"file": path, "symbol": name, "method": method})
    return sorted(operations, key=lambda item: (item["symbol"], item["method"] or ""))


# --------------------------------------------------------------------------
# Сборка снимка
# --------------------------------------------------------------------------


def _normalize_route_pattern(pattern: str) -> str:
    """Нормализует django path pattern в стабильный вид"""

    normalized = re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", pattern)
    return f"/api/v2/{normalized.lstrip('/')}"


def _normalize_url_path(url_path: str) -> str:
    return url_path.strip("/")


def build_routes(files: dict[str, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Строит нормализованный инвентарь v2 route/method и websocket route"""

    includes = parse_includes(files[f"backend/testy/root/api/v2/urls.py"], "backend/testy/root/api/v2/urls.py")
    expected = {f"{app}.api.v2.urls" for app in V2_APPS}
    if set(includes) != expected:
        raise UpstreamError(
            f"unexpected v2 include layout: {sorted(set(includes))} != {sorted(expected)}",
        )

    routes: dict[tuple[str, str], dict[str, Any]] = {}
    websockets: list[dict[str, Any]] = []

    def add(path: str, methods: Iterable[str], view: str | None, name: str | None, source: str) -> None:
        for method in sorted({method.upper() for method in methods}):
            key = (path, method)
            candidate = {"path": path, "method": method, "view": view, "name": name, "source": source}
            existing = routes.get(key)
            if existing is None:
                routes[key] = candidate
                continue
            for field in ("view", "name"):
                values = sorted({value for value in (existing[field], candidate[field]) if value})
                existing[field] = values[0] if len(values) == 1 else "|".join(values)

    for app in V2_APPS:
        urls_path = f"backend/testy/{app}/api/v2/urls.py"
        views_path = f"backend/testy/{app}/api/v2/views.py"
        if urls_path not in files or views_path not in files:
            raise UpstreamError(f"missing v2 urls/views for app {app}")
        classes = parse_view_classes(files[views_path], views_path)
        for registration in parse_registrations(files[urls_path], urls_path):
            view_class = registration["view"]
            info = classes.get(view_class)
            if info is None:
                raise UpstreamError(f"{urls_path} registers unknown view {view_class}")
            allowed = info["http_method_names"]
            # http_method_names разбирается в нижнем регистре: сравнивать с ним нужно так же,
            # иначе вся CRUD-поверхность ViewSet с явным списком методов выпадает из снимка.
            allowed_set = {method.upper() for method in allowed} if allowed is not None else None
            prefix = registration["prefix"].strip("/")
            list_methods = ["GET", "POST"] if allowed_set is None else [m for m in ("GET", "POST") if m in allowed_set]
            detail_methods = (
                ["GET", "PUT", "PATCH", "DELETE"]
                if allowed_set is None
                else [m for m in ("GET", "PUT", "PATCH", "DELETE") if m in allowed_set]
            )
            add(f"/api/v2/{prefix}/", list_methods, view_class, None, urls_path)
            add(f"/api/v2/{prefix}/{{pk}}/", detail_methods, view_class, None, urls_path)
            for action in info["actions"]:
                url_path = _normalize_url_path(action["url_path"])
                if action["detail"]:
                    add(f"/api/v2/{prefix}/{{pk}}/{url_path}/", action["methods"], view_class, None, views_path)
                else:
                    add(f"/api/v2/{prefix}/{url_path}/", action["methods"], view_class, None, views_path)
        for route in parse_explicit_paths(files[urls_path], urls_path):
            if route["view"] is None:
                raise UpstreamError(f"{urls_path} has a path() without as_view: {route['pattern']}")
            if route["kind"] == "websocket":
                websockets.append(
                    {
                        "path": _normalize_route_pattern(route["pattern"]),
                        "view": route["view"],
                        "source": urls_path,
                    },
                )
                continue
            add(
                _normalize_route_pattern(route["pattern"]),
                route["methods"] or ["GET"],
                route["view"],
                route["name"],
                urls_path,
            )

    ordered = sorted(routes.values(), key=lambda item: (item["path"], item["method"]))
    return ordered, sorted(websockets, key=lambda item: item["path"])


def _tree_blob_paths(entries: Sequence[dict[str, Any]], root: str, *, suffix: str) -> list[str]:
    """Возвращает repo-relative пути blob-ов под root с нужным суффиксом"""

    prefix = f"{root}/"
    paths = []
    for entry in entries:
        if entry.get("type") != "blob":
            continue
        raw = entry.get("path")
        if not isinstance(raw, str):
            continue
        if raw.startswith(prefix):
            path = raw
        elif "/" not in raw:
            path = f"{prefix}{raw}"
        else:
            continue
        if path.startswith(prefix) and path.endswith(suffix):
            paths.append(path)
    return sorted(set(paths))


def _fetch_many(client: GitLabClient, paths: Sequence[str], *, commit: str, workers: int) -> dict[str, bytes]:
    """Читает файлы параллельно; первый сбой отменяет всю выгрузку"""

    from concurrent.futures import ThreadPoolExecutor

    results: dict[str, bytes] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(client.read_file, path, ref=commit): path for path in paths}
        for future, path in futures.items():
            results[path] = future.result()
    return results


def build_snapshot(
    client: GitLabClient,
    ref: str,
    *,
    workers: int = 4,
) -> dict[str, Any]:
    """Строит полный снимок, падая при неполной загрузке"""

    project_id = client.resolve_project()
    resolved = client.resolve_ref(ref)
    commit = resolved["commit"]

    required_paths = [
        "backend/testy/root/api/v2/urls.py",
        *[f"backend/testy/{app}/api/v2/urls.py" for app in V2_APPS],
        *[f"backend/testy/{app}/api/v2/views.py" for app in V2_APPS],
        *MODEL_FILES,
        *ENUM_FILES,
        *PERMISSION_FILES,
        ERROR_MESSAGES_FILE,
        TEST_CONSTANTS_FILE,
    ]
    tests_tree = client.list_tree(TESTS_TREE_PATH, ref=commit)
    docs_tree = client.list_tree(DOCS_TREE_PATH, ref=commit)
    swagger_tree = client.list_tree(SWAGGER_TREE_PATH, ref=commit)

    test_paths = [
        path
        for path in _tree_blob_paths(tests_tree, TESTS_TREE_PATH, suffix=".py")
        if Path(path).name.startswith("test_")
    ]
    docs_paths = [
        path
        for path in _tree_blob_paths(docs_tree, f"{DOCS_TREE_PATH}/text", suffix=".rst.txt")
    ]
    swagger_paths = [
        path
        for path in _tree_blob_paths(swagger_tree, SWAGGER_TREE_PATH, suffix=".py")
        if Path(path).name != "__init__.py"
    ]
    if not test_paths or not docs_paths or not swagger_paths:
        raise UpstreamError("upstream tree discovery returned an empty required section")

    docs_sections = sorted(
        {
            path[len(DOCS_TREE_PATH) + len("/text/") :].split("/", 1)[0]
            for path in docs_paths
            if path.startswith(f"{DOCS_TREE_PATH}/text/")
        },
    )
    missing_sections = [section for section in DOCS_FLOW_SECTIONS if section not in docs_sections]
    if missing_sections:
        raise UpstreamError(f"docs sections missing: {missing_sections}")

    with_test_files = sorted({*required_paths, *test_paths, *docs_paths, *swagger_paths})
    raw_files = _fetch_many(client, with_test_files, commit=commit, workers=workers)

    files = sorted(
        ({"path": path, "digest": _digest(raw), "bytes": len(raw)} for path, raw in raw_files.items()),
        key=lambda item: item["path"],
    )

    def text(path: str) -> str:
        try:
            return raw_files[path].decode("utf-8")
        except UnicodeDecodeError as error:
            raise UpstreamError(f"{path} is not valid UTF-8") from error

    sources = {path: text(path) for path in raw_files}

    urls_files = {
        f"backend/testy/{app}/api/v2/{name}": sources[f"backend/testy/{app}/api/v2/{name}"]
        for app in V2_APPS
        for name in ("urls.py", "views.py")
    }
    urls_files["backend/testy/root/api/v2/urls.py"] = sources["backend/testy/root/api/v2/urls.py"]
    routes, websockets = build_routes(urls_files)

    models: list[dict[str, Any]] = []
    enums: list[dict[str, Any]] = []
    for path in MODEL_FILES:
        parsed_models, parsed_enums = parse_symbols(sources[path], path)
        models.extend(parsed_models)
        enums.extend(parsed_enums)
    for path in ENUM_FILES:
        _parsed_models, parsed_enums = parse_symbols(sources[path], path)
        enums.extend(parsed_enums)

    permission_classes: list[dict[str, Any]] = []
    action_groups: list[dict[str, Any]] = []
    base_permissions: list[str] = []
    codename_symbols: set[str] = set()
    for path in PERMISSION_FILES:
        parsed = parse_permissions(sources[path], path)
        permission_classes.extend(parsed["classes"])
        action_groups.extend(parsed["action_groups"])
        base_permissions = sorted(set(base_permissions) | set(parsed["base_permissions"]))
        codename_symbols |= set(parsed["codename_symbols"])

    codenames = parse_codenames(sources["backend/testy/users/choices.py"], "backend/testy/users/choices.py")
    view_name_maps = parse_view_name_maps(sources[TEST_CONSTANTS_FILE], TEST_CONSTANTS_FILE)

    test_groups: list[dict[str, Any]] = []
    test_entries: list[dict[str, Any]] = []
    expectations: list[dict[str, Any]] = []
    for path in test_paths:
        names = parse_test_names(sources[path], path)
        test_entries.append({"file": path, "tests": names})
        groups = [
            group
            for group, needles in TEST_GROUP_RULES
            if any(needle in path.rsplit("/", 1)[-1] for needle in needles)
        ]
        if groups:
            test_groups.append({"file": path, "groups": sorted(groups), "tests": names})
        expectations.extend(parse_test_expectations(sources[path], path, view_name_maps))

    docs_flows: list[dict[str, Any]] = []
    docs_labels: list[str] = []
    for path in docs_paths:
        docs_flows.extend(parse_docs_headings(sources[path], path))
        docs_labels.extend(parse_rst_labels(sources[path], path))

    swagger_operations: list[dict[str, Any]] = []
    for path in swagger_paths:
        swagger_operations.extend(parse_swagger_operations(sources[path], path))

    coverage = _coverage(paths=docs_paths, test_paths=test_paths, expectations=expectations)
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": resolved["committed_at"],
        "source": {
            "url": client.project_url,
            "api": client.api_base,
            "project_id": project_id,
            "ref_requested": ref,
            "ref_kind": resolved["ref_kind"],
            "commit": commit,
            "commit_short": resolved["commit_short"],
            "committed_at": resolved["committed_at"],
        },
        "files": files,
        "routes": routes,
        "websockets": websockets,
        "models": sorted(models, key=lambda item: (item["file"], item["name"])),
        "enums": sorted(enums, key=lambda item: (item["file"], item["name"])),
        "permissions": {
            "codenames": codenames,
            "codename_symbols": sorted(codename_symbols),
            "classes": sorted(permission_classes, key=lambda item: (item["file"], item["name"])),
            "action_groups": sorted(action_groups, key=lambda item: (item["class"], item["group"])),
            "base_permissions": base_permissions,
        },
        "tests": {
            "files": sorted(test_entries, key=lambda item: item["file"]),
            "groups": sorted(test_groups, key=lambda item: item["file"]),
            "expectations": sorted(expectations, key=lambda item: (item["file"], item["test"])),
            "negative_error_symbols": parse_error_symbols(sources[ERROR_MESSAGES_FILE], ERROR_MESSAGES_FILE),
        },
        "docs": {
            "sections": docs_sections,
            "flow_sections": list(DOCS_FLOW_SECTIONS),
            "flows": sorted(docs_flows, key=lambda item: (item["path"], item["order"])),
            "labels": sorted(set(docs_labels)),
        },
        "swagger": {
            "operations": sorted(swagger_operations, key=lambda item: (item["file"], item["symbol"], item["method"] or "")),
        },
        "coverage": coverage,
    }
    _assert_snapshot_complete(snapshot)
    return snapshot


def _coverage(*, paths: Sequence[str], test_paths: Sequence[str], expectations: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "docs_files": len(paths),
        "test_files": len(test_paths),
        "test_expectations": len(expectations),
    }


def _assert_snapshot_complete(snapshot: dict[str, Any]) -> None:
    """Fail-closed проверка: пустые обязательные секции означают неполную выгрузку"""

    checks = {
        "routes": snapshot["routes"],
        "websockets": snapshot["websockets"],
        "models": snapshot["models"],
        "enums": snapshot["enums"],
        "permissions.codenames": snapshot["permissions"]["codenames"],
        "permissions.classes": snapshot["permissions"]["classes"],
        "tests.files": snapshot["tests"]["files"],
        "tests.negative_error_symbols": snapshot["tests"]["negative_error_symbols"],
        "docs.flows": snapshot["docs"]["flows"],
        "swagger.operations": snapshot["swagger"]["operations"],
        "files": snapshot["files"],
    }
    empty = sorted(name for name, value in checks.items() if not value)
    if empty:
        raise UpstreamError(f"incomplete extraction, empty sections: {empty}")


# --------------------------------------------------------------------------
# Drift
# --------------------------------------------------------------------------


def flatten_snapshot(snapshot: dict[str, Any]) -> dict[str, str]:
    """Превращает снимок в плоскую карту ключ→канонический JSON для diff-а"""

    flat: dict[str, str] = {}

    def put(key: str, value: Any) -> None:
        flat[key] = json.dumps(value, sort_keys=True, ensure_ascii=False)

    source = snapshot.get("source", {})
    for field in ("url", "project_id", "ref_kind", "commit"):
        put(f"source:{field}", source.get(field))

    for entry in snapshot.get("files", []):
        put(f"file:{entry['path']}", entry.get("digest"))

    for route in snapshot.get("routes", []):
        put(
            f"route:{route['path']} {route['method']}",
            {"view": route.get("view"), "name": route.get("name"), "source": route.get("source")},
        )

    for route in snapshot.get("websockets", []):
        put(f"websocket:{route['path']}", route.get("view"))

    for model in snapshot.get("models", []):
        put(f"model:{model['file']}::{model['name']}", {"fields": model.get("fields"), "enum_fields": model.get("enum_fields")})

    for enum in snapshot.get("enums", []):
        put(f"enum:{enum['file']}::{enum['name']}", enum.get("members"))

    for codename in snapshot.get("permissions", {}).get("codenames", []):
        put(f"codename:{codename}", True)

    for cls in snapshot.get("permissions", {}).get("classes", []):
        put(f"permission-class:{cls['file']}::{cls['name']}", {"bases": cls.get("bases"), "actions": cls.get("actions")})

    for group in snapshot.get("permissions", {}).get("action_groups", []):
        put(f"permission-group:{group['class']}::{group['group']}", group.get("actions"))

    for entry in snapshot.get("tests", {}).get("files", []):
        for test in entry.get("tests", []):
            put(f"test:{entry['file']}::{test}", True)

    for record in snapshot.get("tests", {}).get("expectations", []):
        put(f"expectation:{record['file']}::{record['test']}", record)

    for symbol in snapshot.get("tests", {}).get("negative_error_symbols", []):
        put(f"negative-symbol:{symbol}", True)

    for flow in snapshot.get("docs", {}).get("flows", []):
        put(f"doc-flow:{flow['path']}::{flow['order']}::{flow['title']}", flow.get("level"))

    for label in snapshot.get("docs", {}).get("labels", []):
        put(f"doc-label:{label}", True)

    for operation in snapshot.get("swagger", {}).get("operations", []):
        put(f"swagger:{operation['file']}::{operation['symbol']}", operation.get("method"))

    put("coverage", snapshot.get("coverage"))
    return flat


def diff_snapshots(previous: dict[str, Any], current: dict[str, Any]) -> dict[str, list[str]]:
    """Возвращает стабильный added/removed/changed по плоским ключам"""

    old = flatten_snapshot(previous)
    new = flatten_snapshot(current)
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(key for key in set(old) & set(new) if old[key] != new[key])
    return {"added": added, "removed": removed, "changed": changed}


# --------------------------------------------------------------------------
# Кандидаты бизнес-сценариев
# --------------------------------------------------------------------------


def slugify(value: str, *, limit: int = 80) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:limit].strip("-") or "item"


def _candidate(
    *,
    kind: str,
    domain: str,
    title: str,
    source_kind: str,
    source_path: str,
    source_symbol: str | None = None,
    method: str | None = None,
    path: str | None = None,
    view: str | None = None,
) -> dict[str, Any]:
    identity = "|".join(
        (
            kind,
            domain,
            source_kind,
            source_path,
            source_symbol or "",
            method or "",
            path or "",
            view or "",
            title,
        ),
    )
    suffix = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:8]  # noqa: S324 - стабильный id, не криптография
    readable = slugify(" ".join(filter(None, (domain, source_symbol or path or title, method or ""))), limit=64)
    return {
        "id": f"{kind}-{readable}-{suffix}",
        "kind": kind,
        "domain": domain,
        "title": title,
        "source_kind": source_kind,
        "source_path": source_path,
        "source_symbol": source_symbol,
        "method": method,
        "path": path,
        "view": view,
    }


def _resource_of(view_name: str) -> str:
    body = view_name.split("api:v2:", 1)[-1]
    return body.rsplit("-", 1)[0] if "-" in body else body


def parse_capabilities(source: str, path: str) -> dict[str, Any]:
    """Читает литеральный возврат TestyService.capabilities()"""

    tree = _parse(source, path)
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for statement in node.body:
            if not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) or statement.name != "capabilities":
                continue
            for inner in ast.walk(statement):
                if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Dict):
                    try:
                        value = ast.literal_eval(inner.value)
                    except (ValueError, TypeError, SyntaxError) as error:
                        raise UpstreamError(f"cannot read capabilities() literal in {path}") from error
                    if isinstance(value, dict):
                        return value
    raise UpstreamError(f"{path} does not define TestyService.capabilities() with a literal return")


def parse_skill_metadata(source: str, path: str) -> dict[str, str]:
    """Извлекает name из YAML-fence frontmatter SKILL.md"""

    name = Path(path).parent.name
    if source.startswith("---"):
        for line in source.split("---", 2)[1].splitlines():
            if line.startswith("name:"):
                name = line.split(":", 1)[1].strip().strip("'\"") or name
                break
    return {"name": name}


def _plugin_sources(repo_root: Path | None) -> tuple[dict[str, Any] | None, list[dict[str, str]], list[str]]:
    """Читает plugin capabilities и shipped skills; отсутствие источника не фатально"""

    capabilities: dict[str, Any] | None = None
    skills: list[dict[str, str]] = []
    skipped: list[str] = []
    if repo_root is None:
        return capabilities, skills, ["repo_root is not resolved: plugin candidates omitted"]

    service_path = repo_root / "testy-mcp" / "testy_mcp" / "_service.py"
    if service_path.is_file():
        capabilities = parse_capabilities(service_path.read_text(encoding="utf-8"), str(service_path.relative_to(repo_root)))
    else:
        skipped.append(f"missing {service_path}")

    skills_root = repo_root / "skills"
    if skills_root.is_dir():
        for skill_file in sorted(skills_root.glob("*/SKILL.md")):
            metadata = parse_skill_metadata(skill_file.read_text(encoding="utf-8"), str(skill_file.relative_to(repo_root)))
            skills.append({"path": str(skill_file.relative_to(repo_root)), "name": metadata["name"]})
    else:
        skipped.append(f"missing {skills_root}")
    return capabilities, skills, skipped


def build_candidates(snapshot: dict[str, Any], *, repo_root: Path | None = None) -> dict[str, Any]:
    """Строит стабильный список unreviewed-кандидатов без назначения бизнес-статуса"""

    candidates: dict[str, dict[str, Any]] = {}
    capabilities, skills, skipped = _plugin_sources(repo_root)

    def add(candidate: dict[str, Any]) -> None:
        candidates.setdefault(candidate["id"], candidate)

    routes = snapshot["routes"]
    for route in routes:
        resource = route["path"].strip("/").split("/")[2] if len(route["path"].strip("/").split("/")) > 2 else route["path"]
        add(
            _candidate(
                kind="operation",
                domain=resource,
                title=f"{route['method']} {route['path']}",
                source_kind="upstream_route",
                source_path=route["source"],
                source_symbol=route["view"],
                method=route["method"],
                path=route["path"],
                view=route["view"],
            ),
        )

    for group, operations in sorted((capabilities or {}).items()):
        if group in {"constraints", "unsupported"} or not isinstance(operations, list):
            continue
        for operation in sorted(operation for operation in operations if isinstance(operation, str)):
            add(
                _candidate(
                    kind="operation",
                    domain=group,
                    title=f"MCP capability {group}.{operation}",
                    source_kind="plugin_capability",
                    source_path="testy-mcp/testy_mcp/_service.py",
                    source_symbol=f"TestyService.capabilities.{group}.{operation}",
                    method=operation.upper() if operation.isupper() else None,
                ),
            )

    for record in snapshot["tests"]["expectations"]:
        domain = _resource_of(record["view_names"][0]) if record["view_names"] else "unknown"
        method = record["request_types"][0] if record["request_types"] else None
        view = record["view_names"][0] if record["view_names"] else None
        test_source = "upstream_permission_test" if "test_permissions" in record["file"] else "upstream_test"
        if record["codenames"] or record["view_names"]:
            add(
                _candidate(
                    kind="permission",
                    domain=domain,
                    title=f"Permission enforcement in {record['test']}",
                    source_kind=test_source,
                    source_path=record["file"],
                    source_symbol=record["test"],
                    method=method,
                    path=None,
                    view=view,
                ),
            )
        for status in record["expected_statuses"]:
            if status not in NEGATIVE_STATUSES:
                continue
            add(
                _candidate(
                    kind="negative",
                    domain=domain,
                    title=f"{record['test']} expects HTTP {status}",
                    source_kind=test_source,
                    source_path=record["file"],
                    source_symbol=record["test"],
                    method=method,
                    path=None,
                    view=view,
                ),
            )

    collection_routes = sorted(
        {route["path"] for route in routes if route["method"] == "GET" and "{" not in route["path"]},
    )
    for path in collection_routes:
        domain = path.strip("/").split("/")[2] if len(path.strip("/").split("/")) > 2 else path
        for rule, title in (
            ("pagination", f"Pagination over GET {path}"),
            ("empty-collection", f"Empty collection for GET {path}"),
        ):
            add(
                _candidate(
                    kind="boundary",
                    domain=domain,
                    title=title,
                    source_kind="upstream_route",
                    source_path="backend/testy",
                    source_symbol=f"boundary.{rule}",
                    method="GET",
                    path=path,
                ),
            )

    lifecycle_needles = ("archive", "restore", "recovery", "delete-preview", "delete_preview", "preview")
    for route in sorted(routes, key=lambda item: (item["path"], item["method"])):
        haystack = f"{route['path']} {route['view'] or ''}".lower()
        if any(needle in haystack for needle in lifecycle_needles):
            domain = route["path"].strip("/").split("/")[2] if len(route["path"].strip("/").split("/")) > 2 else route["path"]
            add(
                _candidate(
                    kind="boundary",
                    domain=domain,
                    title=f"Archive/restore lifecycle for {route['method']} {route['path']}",
                    source_kind="upstream_route",
                    source_path=route["source"],
                    source_symbol="boundary.archive_restore",
                    method=route["method"],
                    path=route["path"],
                ),
            )
        if route["method"] == "DELETE":
            domain = route["path"].strip("/").split("/")[2] if len(route["path"].strip("/").split("/")) > 2 else route["path"]
            add(
                _candidate(
                    kind="boundary",
                    domain=domain,
                    title=f"Destructive confirmation for DELETE {route['path']}",
                    source_kind="upstream_route",
                    source_path=route["source"],
                    source_symbol="boundary.destructive_confirmation",
                    method="DELETE",
                    path=route["path"],
                ),
            )

    if capabilities:
        constraints = capabilities.get("constraints")
        if isinstance(constraints, dict):
            for name, payload in sorted(constraints.items()):
                if not isinstance(payload, dict) or "expected_version" not in payload:
                    continue
                add(
                    _candidate(
                        kind="boundary",
                        domain=name.split("_", 1)[0],
                        title=f"Expected-version conflict for {name} writes",
                        source_kind="plugin_capability",
                        source_path="testy-mcp/testy_mcp/_service.py",
                        source_symbol=f"TestyService.capabilities.constraints.{name}.expected_version",
                        path=None,
                    ),
                )
        for group, operations in sorted(capabilities.items()):
            if not isinstance(operations, list):
                continue
            for operation in sorted(operation for operation in operations if isinstance(operation, str)):
                if not DESTRUCTIVE_NAME_RE.search(operation):
                    continue
                add(
                    _candidate(
                        kind="boundary",
                        domain=group,
                        title=f"Destructive confirmation for capability {group}.{operation}",
                        source_kind="plugin_capability",
                        source_path="testy-mcp/testy_mcp/_service.py",
                        source_symbol=f"TestyService.capabilities.{group}.{operation}",
                        method=operation.upper() if operation.isupper() else None,
                    ),
                )

    for group in snapshot["permissions"]["action_groups"]:
        if group["group"] not in LIFECYCLE_ACTION_GROUPS:
            continue
        for action in group["actions"]:
            add(
                _candidate(
                    kind="boundary",
                    domain="permissions",
                    title=f"Role ambiguity for lifecycle action {action}",
                    source_kind="upstream_permission",
                    source_path="backend/testy/core/permissions.py",
                    source_symbol=f"{group['class']}.{group['group']}.{action}",
                ),
            )

    for entry in snapshot["tests"]["groups"]:
        if "product_owner_use_cases" not in entry["groups"]:
            continue
        for test in entry["tests"]:
            add(
                _candidate(
                    kind="workflow",
                    domain="product_owner",
                    title=f"Product owner workflow {test}",
                    source_kind="upstream_test",
                    source_path=entry["file"],
                    source_symbol=test,
                ),
            )

    flows_by_path: dict[str, dict[str, Any]] = {}
    for flow in snapshot["docs"]["flows"]:
        current = flows_by_path.get(flow["path"])
        if current is None or flow["order"] < current["order"]:
            flows_by_path[flow["path"]] = flow
    for path, flow in sorted(flows_by_path.items()):
        section = path.split("/text/")[-1].split("/", 1)[0]
        if section not in DOCS_FLOW_SECTIONS:
            continue
        add(
            _candidate(
                kind="workflow",
                domain=section,
                title=f"Documented flow {flow['title']}",
                source_kind="upstream_docs",
                source_path=path,
                source_symbol=flow["title"],
            ),
        )

    for skill in skills:
        add(
            _candidate(
                kind="workflow",
                domain="plugin_skill",
                title=f"Shipped skill {skill['name']}",
                source_kind="shipped_skill",
                source_path=skill["path"],
                source_symbol=skill["name"],
            ),
        )

    ordered = sorted(candidates.values(), key=lambda item: (item["kind"], item["id"]))
    return {
        "schema_version": SCHEMA_VERSION,
        "source": snapshot["source"],
        "generated_at": snapshot["generated_at"],
        "count": len(ordered),
        "skipped": sorted(skipped),
        "candidates": ordered,
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_snapshot(path: Path, snapshot: dict[str, Any]) -> None:
    """Пишет снимок атомарно, не трогая старый файл при ошибке"""

    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(_canonical_json(snapshot))
        current_umask = os.umask(0)
        os.umask(current_umask)
        os.chmod(temp_name, 0o666 & ~current_umask)
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def default_repo_root() -> Path | None:
    """Ищет корень checkout подъёмом от scripts/upstream_inventory.py

    Скрипт поставляется внутри скилла и лежит в дереве `skills/`, поэтому жёсткая
    глубина вида `repo/skills/<skill>/scripts/` не годится: подъём ищет каталог,
    который содержит `testy-mcp/` и является корнем git-чекаута. Вне чекаута —
    например в установленной копии плагина, где нет ни `testy-mcp/`, ни истории —
    возвращается None, и вызывающие решают сами.
    """

    for candidate in Path(__file__).resolve().parents:
        if (candidate / "testy-mcp").is_dir() and (candidate / ".git").exists():
            return candidate
    return None


# --------------------------------------------------------------------------
# Route fingerprint
# --------------------------------------------------------------------------


FINGERPRINT_COLLECTION = re.compile(r"^/api/v2/[a-z-]+/$")
FINGERPRINT_CONTROLS = ("/api/v2/this-route-does-not-exist-xyz/", "/api/v2/plans/")


def fingerprint_paths(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Выбирает детерминированный список коллекционных маршрутов и контрольных отсутствующих"""

    existing = sorted(
        {route["path"] for route in snapshot.get("routes", []) if FINGERPRINT_COLLECTION.match(route["path"])},
    )
    entries = [{"path": path, "expected_exists": True} for path in existing]
    entries += [{"path": path, "expected_exists": False} for path in FINGERPRINT_CONTROLS]
    return sorted(entries, key=lambda item: item["path"])


def fingerprint_digest(entries: Sequence[dict[str, Any]]) -> str:
    """Считает sha256 от канонизированного JSON пар «путь, ожидаемое наличие» без сети"""

    canonical = json.dumps(
        [[item["path"], item["expected_exists"]] for item in entries],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_fingerprint(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Строит route-fingerprint живого инстанса из кода, а не из сети"""

    source = snapshot.get("source") or {}
    entries = fingerprint_paths(snapshot)
    return {
        "ref": source.get("commit_short") or source.get("commit"),
        "sha256": fingerprint_digest(entries),
        "paths": entries,
    }


def diff_fingerprints(previous: Any, current: dict[str, Any]) -> list[str]:
    """Возвращает стабильные расхождения двух fingerprint-списков"""

    if not isinstance(previous, dict) or not isinstance(previous.get("paths"), list):
        return ["fingerprint:missing"]
    def keyed(payload: dict[str, Any]) -> dict[str, bool]:
        return {
            str(item["path"]): bool(item["expected_exists"])
            for item in payload["paths"]
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        }

    old, new = keyed(previous), keyed(current)
    entries = [*(f"fingerprint:{path}" for path in sorted(set(new) - set(old)))]
    entries += [*(f"fingerprint:{path}" for path in sorted(set(old) - set(new)))]
    entries += [f"fingerprint:{path}" for path in sorted(set(old) & set(new)) if old[path] != new[path]]
    if previous.get("sha256") != current["sha256"] and not entries:
        entries.append("fingerprint:sha256")
    return sorted(entries)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="upstream_inventory.py",
        description="Строит детерминированный upstream-снимок Testy и кандидатов бизнес-сценариев",
    )
    parser.add_argument("--upstream-url", required=True, help="URL публичного GitLab проекта Testy")
    parser.add_argument("--ref", required=True, help="branch, tag или commit SHA; разрешается в commit")
    parser.add_argument("--output", help="путь к JSON-снимку (обязателен вне режима --candidates)")
    parser.add_argument("--fingerprint", help="путь к route-fingerprint живого инстанса")
    parser.add_argument("--check", action="store_true", help="сравнить с --output, ничего не писать")
    parser.add_argument("--candidates", action="store_true", help="напечатать JSON кандидатов в stdout")
    parser.add_argument("--repo-root", help="корень checkout для plugin capabilities и shipped skills")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="таймаут одного HTTP-запроса")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="повторы временных сбоев сети")
    parser.add_argument("--workers", type=int, default=4, help="параллельных чтений raw-файлов")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    output = Path(args.output).expanduser() if args.output else None
    if not args.candidates and output is None:
        print("error: --output is required unless --candidates is used", file=sys.stderr)
        return 2
    if args.check and output is None:
        print("error: --check requires --output", file=sys.stderr)
        return 2
    if args.check and not output.is_file():
        print(f"error: --check needs an existing snapshot at {output}", file=sys.stderr)
        return 2

    try:
        client = GitLabClient(args.upstream_url, timeout=args.timeout, retries=args.retries)
        snapshot = build_snapshot(client, args.ref, workers=args.workers)
    except UpstreamError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if args.check:
        try:
            previous = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            print(f"error: cannot read previous snapshot {output}: {error}", file=sys.stderr)
            return 2
        drift = diff_snapshots(previous, snapshot)
        if args.fingerprint:
            fingerprint_path = Path(args.fingerprint).expanduser()
            current = build_fingerprint(snapshot)
            try:
                stale = json.loads(fingerprint_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                print(f"error: cannot read fingerprint {fingerprint_path}: {error}", file=sys.stderr)
                return 2
            drift["fingerprint"] = diff_fingerprints(stale, current)
        print(_canonical_json(drift), end="")
        return 1 if any(drift.values()) else 0

    if args.candidates:
        candidates = build_candidates(
            snapshot,
            repo_root=Path(args.repo_root) if args.repo_root else default_repo_root(),
        )
        print(_canonical_json(candidates), end="")

    if output is not None:
        try:
            write_snapshot(output, snapshot)
        except OSError as error:
            print(f"error: cannot write {output}: {error}", file=sys.stderr)
            return 2

    if args.fingerprint:
        fingerprint_path = Path(args.fingerprint).expanduser()
        try:
            write_snapshot(fingerprint_path, build_fingerprint(snapshot))
        except OSError as error:
            print(f"error: cannot write {fingerprint_path}: {error}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
