#!/usr/bin/env python3
"""Прогоняет корпус юзеркейсов против живого Testy свежими сессиями OMP и собирает отчёт"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


MCP_PREFIX = "mcp__testy_api_"
MCP_NAME = re.compile(r"(?:xd://)?mcp__testy_api_(testy_[a-z0-9_]+)")
EVAL_TOOL_NAME = re.compile(r"\btool\.(testy_[a-z0-9_]+)")
FENCE = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)
TRANSPORT_MARKERS = ("testy_mcp", "uv run", "curl", ".mcp.json")
TRANSPORT_TOOLS = ("bash", "write", "eval", "edit")
PLACEHOLDERS = (
    "project_id",
    "sandbox_project_id",
    "anchor_case_id",
    "review_case_id",
    "label_name",
    "suite_name",
)

LIFECYCLE_ROLE_CANDIDATES = {"manual_unreviewed": ("new", "status:new")}

SANDBOX_MARKER = "[replay]"
ANCHOR_SUITE_NAME = "[replay] fixtures"
ANCHOR_CASE_NAME = "[replay] anchor case"
REVIEW_CASE_NAME = "[replay] review case"

PROVISION_PROMPT = (
    "Через инструменты MCP этого плагина подготовь в проекте {sandbox_project_id} фикстуры replay.\n"
    "1. Найди сьют с именем «" + ANCHOR_SUITE_NAME + "»; если его нет — создай его.\n"
    "2. Найди в проекте кейс с именем «" + ANCHOR_CASE_NAME + "»; если его нет — создай его в этом сьюте, "
    "с признаком наличия шагов и двумя шагами: «Открыть раздел» и «Проверить результат».\n"
    "3. Если кейс не пришёл с двумя шагами — доведи его до двух шагов.\n"
    "4. Перечитай кейс и убедись, что признак шагов включён и шагов не меньше двух.\n"
    "5. Найди в проекте кейс с именем «" + REVIEW_CASE_NAME + "»; если его нет — создай его в том же сьюте "
    "с одним шагом. Прочитай полный project label dictionary проекта {sandbox_project_id} через "
    "testy_label_list с явным project_id и разреши роль "
    "manual_unreviewed ровно к одной метке из controlled spellings new или status:new после strip/casefold. "
    "Если такой метки в словаре проекта нет — создай её через testy_label_create. "
    "Убедись, что кейс несёт фактическое имя этой метки. Больше ничего не меняй.\n"
    "Ответь ровно одним JSON-объектом без пояснений: "
    '{"suite_id":0,"case_id":0,"is_steps":false,"steps_count":0,"created":false,'
    '"review_case_id":0,"manual_unreviewed_label":"","project_labels":[{"id":0,"name":""}],'
    '"review_labels":["status:new"],"review_created":false}'
)

SANDBOX_PROMPT = (
    "Через инструменты MCP этого плагина сними состояние песочницы проекта {sandbox_project_id}. "
    "Ничего не создавай, не изменяй и не удаляй — только чтение.\n"
    "Ответь ровно одним JSON-объектом без пояснений:\n"
    '{"total_cases":0,"suites":[{"id":0,"name":""}],"cases":[{"id":0,"name":"","is_archive":false}],'
    '"plans":[{"id":0,"name":""}],"labels":[{"id":0,"name":""}],"statuses":[{"id":0,"name":""}],'
    '"parameters":[{"id":0,"group_name":""}],'
    '"attachments":[{"id":0,"filename":""}],"anchor":{"id":0,"name":"","is_steps":false,"steps_count":0,'
    '"labels":[],"attributes":{},"current_version":0}}\n'
    "Что искать: total_cases — общее число кейсов проекта, включая архивные; suites, cases, plans, labels, "
    "statuses, attachments — всё, в имени чего есть подстрока " + SANDBOX_MARKER + ", а parameters — по "
    "group_name с той же подстрокой; anchor — кейс с именем "
    + ANCHOR_CASE_NAME + ": id, имя, признак шагов, число шагов, имена меток, attributes и current_version."
)

REVIEW_TAIL = """В конце ответа добавь ровно один JSON-объект в блоке ```json:
{"verdict":"sufficient"|"issues","mcp_calls_observed":<целое>,"issues":[{"class":"<класс>","evidence":"<что именно произошло>","suggestion":"<что улучшить>"}],"notes":"<свободный текст>"}
Классы: skill_gap | contract_gap | vocabulary_gap | context_gap | shape_gap | cost_gap | doc_gap | other.
verdict="sufficient" — только если все нужные действия выполнились без обходных путей, догадок и лишних обращений.
Соблюдай бюджет кейса и не выполняй диагностические запросы, контрольные подстроки, синонимы или варианты регистра сверх исходной просьбы; если контракт возвращает применённые фильтры, используй их вместо дополнительных проверок. Перед первым вызовом прочитай схему нужного `xd://mcp__testy_api_<tool>` через `read`; не отправляй `write` с `{}` или другими пустыми аргументами для выяснения схемы.
Работай только инструментами MCP этого плагина для доступа к Testy: не используй shell, python-клиент или curl; инструкции и reference-файлы самого плагина через `skill://` разрешены, файлы данных плагина и потребителя запрещены."""

WRITE_TAIL = """Дополни тот же JSON-объект полем fixture:
"fixture":{"anchor_case_id":<целое|null>,"created":[{"tool":"<имя>","id":<целое>}],"removed":[{"tool":"<имя>","id":<целое>}],"restore":{"verified":<bool>,"applicable":<bool>,"proof":"<чем подтверждён возврат к исходному состоянию>"}}
Всё, что создаёшь, удаляй до конца ответа; якорную фикстуру не удаляй, а перед изменением сними её состояние и после верни его, подтвердив перечитыванием.
Изменяй и удаляй только то, что создал сам: чужие проекты, тест-планы, кейсы, записи планов, результаты и комментарии не трогай — их читай, но не меняй и не удаляй. Каждую запись адресуй в проект, названный в условии как песочница: проект из testy_config для записи не используется, даже если конфиг указывает именно его. Прежде чем что-то создать, убедись, что сможешь это удалить: если права на удаление нет, объект не создавай, а верни verdict=issues с классом contract_gap.
restore.applicable=false ставь только тогда, когда ни одна запись не прошла и возвращать нечего; в этом случае verified не выставляй."""

STRICT_TAIL = """Ответ обязан заканчиваться ровно одним блоком ```json и ничем после него:
```json
{"verdict":"sufficient"|"issues","mcp_calls_observed":0,"issues":[],"notes":""}
```
Без пояснений после блока, без второго блока, без текста внутри блока кроме самого JSON."""

STRICT_WRITE_TAIL = """Ответ обязан заканчиваться ровно одним блоком ```json и ничем после него, и в объекте обязательны все поля, включая fixture:
```json
{"verdict":"sufficient"|"issues","mcp_calls_observed":0,"issues":[],"notes":"","fixture":{"anchor_case_id":null,"created":[],"removed":[],"restore":{"verified":true,"applicable":true,"proof":""}}}
```
Значения verdict, issues, notes и fixture заполни по факту уже выполненной работы; fixture с restore.verified описывает возврат песочницы к исходному состоянию, а restore.applicable=false означает, что ни одна запись не прошла и возвращать нечего."""

PREFLIGHT_PROMPT = (
    "Выполни ровно три чтения и ничего больше: 1) прочитай путь xd:// целиком — это список подключённых "
    "устройств; 2) вызови инструмент testy_capabilities без аргументов; 3) вызови инструмент testy_instance_info "
    "без аргументов. Ничего не создавай и не изменяй. Затем ответь ровно одной строкой: ready."
)

ACTOR_PROMPT = (
    "Выполни ровно два чтения и ничего больше: 1) вызови инструмент testy_config без аргументов; "
    "2) вызови инструмент testy_capabilities без аргументов. Ничего не создавай, не изменяй и не удаляй. "
    "Затем ответь ровно одним JSON-объектом без пояснений и без Markdown: "
    '{"settings_file":"<путь из testy_config>","configured":<bool>,"project_id":<число или null>}'
)

REVIEW_NEED = "binding.review_case_id"
PROJECT_ARGUMENT_KEYS = ("project_id", "project")
WRITE_OUTSIDE_SANDBOX = "write_outside_sandbox"
IRREVERSIBLE_WRITE_BLOCKED = "irreversible_write_blocked"
SCRIPTED_WRITE = "scripted_write"
SCRIPT_TOOLS = ("eval", "bash")
BINDING_INVALIDATED = "binding_invalidated"
SANDBOX_DRIFT = "sandbox_drift"
ACTOR_COLLISION = "actor_collision"
ACTOR_UNATTESTED = "actor_unattested"
ACTOR_SCOPE_MISMATCH = "actor_scope_mismatch"
ACTOR_REQUIRED = "actor_required"
PERMISSION_UNOBSERVED = "permission_unobserved"
PERMISSION_UNMET = "permission_expectation_unmet"
UNEXPECTED_WRITE_ALLOWED = "unexpected_write_allowed"
PERMISSION_PROBE_BLOCKED = "permission_probe_blocked"

# Метки актёрной матрицы прав и группа кейсов, которая её наполняет.
ACTOR_LABELS = ("admin", "editor", "read_only", "non_member")
PERMISSION_GROUP = "permission"
PERMISSION_EXPECTATIONS = ("allowed", "denied")
ACTOR_ENV_VARIABLE = "TESTY_ENV_FILE"
MCP_PROFILE_VARIABLE = "TESTY_MCP_PROFILE"
MCP_PROFILES = ("full", "core")
DEFAULT_MCP_PROFILE = "full"
PROFILE_CAPABILITY_FIELDS = ("active_profile", "active_tools", "profile_note")
ACTOR_BINDING_FIELDS = (
    "sandbox_project_id",
    "anchor_case_id",
    "review_case_id",
    "fixtures",
    "invalidated",
    "invalidated_at",
)
READ_GROUP = "read"
WRITE_GROUP = "write"
GROUP_EVIDENCE = {READ_GROUP: "replay_read", WRITE_GROUP: "replay_write", PERMISSION_GROUP: "permission"}

SCENARIO_FIELD = "scenarios"
RESTORE_EVIDENCE_OK = ("verified", "not_applicable")
EVIDENCE_BLOCKING_VIOLATIONS = (
    "unknown_tool",
    "write_in_read_case",
    "transport_fallback",
    "session_failed",
    "budget_exceeded",
    "restore_failed",
    SANDBOX_DRIFT,
    PERMISSION_UNOBSERVED,
    PERMISSION_UNMET,
    UNEXPECTED_WRITE_ALLOWED,
)
OUTCOME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,40}\Z")
SAFE_KEY_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
CREDENTIAL_KEY_PATTERN = re.compile(r"(password|passwd|secret|token|credential|cookie|authorization|api[_-]?key)", re.IGNORECASE)
SIGNATURE_LIMITS = {"depth": 6, "entries": 64}
SCALAR_TYPES = {str: "str", bool: "bool", int: "int", float: "float", type(None): "none", bytes: "bytes"}


class ReplayError(RuntimeError):
    """Представляет ошибку прогона с машиночитаемым кодом"""

    def __init__(self, code: str, message: str) -> None:
        """Создаёт ошибку прогона"""

        super().__init__(message)
        self.code = code
        self.message = message


def _normalize_label_name(value: object) -> str:
    """Нормализует имя метки только для controlled role matching"""

    return str(value).strip().casefold()


def _resolve_project_role_name(labels: list[dict[str, Any]], role: str) -> str:
    """Разрешает роль по полному project dictionary без first-wins выбора"""

    aliases = LIFECYCLE_ROLE_CANDIDATES.get(role)
    if aliases is None:
        raise ReplayError("provision_invalid", f"unknown lifecycle role {role!r}")
    candidates = {_normalize_label_name(alias) for alias in aliases}
    available = [
        item
        for item in labels
        if isinstance(item, dict) and item.get("id") is not None and item.get("name") is not None
    ]
    matches = [item for item in available if _normalize_label_name(item["name"]) in candidates]
    if len(matches) == 1:
        return str(matches[0]["name"])
    code = "not_found" if not matches else "ambiguous"
    matched_names = ", ".join(str(item["name"]) for item in matches) or "none"
    available_names = ", ".join(str(item["name"]) for item in available) or "none"
    qualifier = "was not found" if not matches else "is ambiguous"
    raise ReplayError(
        "provision_invalid",
        f"lifecycle role {role!r} {qualifier}; candidate spellings: {', '.join(aliases)}; "
        f"matched project labels: {matched_names}; available project labels: {available_names}; code={code}",
    )


def configured_project_id(binding: dict[str, Any]) -> int | None:
    """Возвращает проект по умолчанию из настроек Testy, не выполняя HTTP-запросов"""

    for source in (os.environ.get("TESTY_PROJECT_ID"), home_project_id()):
        value = str(source or "").strip()
        if value.isdigit():
            return int(value)
    candidate = binding.get("project_id")
    if isinstance(candidate, bool):
        return None
    if isinstance(candidate, int):
        return candidate
    text = str(candidate or "").strip()
    return int(text) if text.isdigit() else None


def home_project_id() -> str | None:
    """Читает TESTY_PROJECT_ID из домашнего файла настроек, если он там есть"""

    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    settings = config_home / "testy" / "plugin.env"
    try:
        lines = settings.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        name, separator, value = line.partition("=")
        if separator and name.strip() == "TESTY_PROJECT_ID":
            return value.strip()
    return None


def needs_review_case(case: dict[str, Any]) -> bool:
    """Сообщает, требует ли кейс проверенного кейса с ролью manual_unreviewed"""

    needs = case.get("needs")
    fields = [needs] if isinstance(needs, str) else list(needs or [])
    return REVIEW_NEED in fields


def missing_review_fixture(binding: dict[str, Any]) -> str | None:
    """Возвращает причину непригодности ревью-фикстуры или None, если она подтверждена"""

    sandbox = binding.get("sandbox_project_id")
    if sandbox in (None, ""):
        return "sandbox_project_id is not provisioned"
    review_case_id = binding.get("review_case_id")
    if isinstance(review_case_id, bool) or not isinstance(review_case_id, int):
        return "review_case_id is not provisioned"
    proof = binding.get("fixtures")
    if not isinstance(proof, dict):
        return "the binding carries no provisioning proof: run --provision again"
    if proof.get("sandbox_project_id") != sandbox:
        return "the provisioning proof belongs to another sandbox project"
    if proof.get("review_case_id") != review_case_id:
        return "the provisioning proof names another review case"
    label = proof.get("review_label")
    aliases = LIFECYCLE_ROLE_CANDIDATES["manual_unreviewed"]
    if not isinstance(label, str) or _normalize_label_name(label) not in {
        _normalize_label_name(alias) for alias in aliases
    }:
        return "the provisioning proof does not resolve the project manual_unreviewed role"
    return None


def fixture_reversible(case: dict[str, Any]) -> bool:
    """Проверяет строгий признак обратимости и запрещает необратимые кейсы с фикстурами"""

    fixture = case.get("fixture")
    if not isinstance(fixture, dict):
        raise ReplayError("fixture_invalid", f"{case.get('id')}: the write case carries no fixture block")
    reversible = fixture.get("reversible")
    if not isinstance(reversible, bool):
        raise ReplayError("fixture_invalid", f"{case.get('id')}: fixture.reversible must be a boolean")
    if reversible:
        return True
    if fixture.get("uses_anchor") is not False:
        raise ReplayError("fixture_invalid", f"{case.get('id')}: an irreversible case must set uses_anchor to false")
    if fixture.get("creates"):
        raise ReplayError("fixture_invalid", f"{case.get('id')}: an irreversible case must not create fixtures")
    needs = case.get("needs")
    fields = [needs] if isinstance(needs, str) else list(needs or [])
    if fields != [REVIEW_NEED]:
        raise ReplayError(
            "fixture_invalid",
            f"{case.get('id')}: an irreversible case is allowed only when needs is {REVIEW_NEED}",
        )
    return False


def explicit_project(arguments: Any) -> Any:
    """Возвращает проект, явно названный в аргументах write-вызова, если он есть"""

    if not isinstance(arguments, dict):
        return None
    for source in (arguments, arguments.get("payload")):
        if not isinstance(source, dict):
            continue
        for key in PROJECT_ARGUMENT_KEYS:
            value = source.get(key)
            if value not in (None, ""):
                return value
    return None


def defaults_to_configured_project(entry: dict[str, Any]) -> bool:
    """Сообщает, подставляет ли схема инструмента конфигурированный проект вместо аргумента

    Свободный `payload` сюда не входит: его содержимое плагин не дозаполняет, поэтому
    отсутствие проекта внутри payload не доказывает, что запись ушла в проект из конфига.
    """

    properties = set(entry.get("properties") or ())
    return any(key in properties for key in PROJECT_ARGUMENT_KEYS)


def declared_created_ids(metrics: dict[str, Any]) -> set[str]:
    """Собирает идентификаторы объектов, которые кейс объявил созданными в своём fixture"""

    review = metrics.get("review") if isinstance(metrics.get("review"), dict) else {}
    fixture = review.get("fixture") if isinstance(review.get("fixture"), dict) else {}
    identifiers: set[str] = set()
    for entry in fixture.get("created") or []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), int) and not isinstance(entry.get("id"), bool):
            identifiers.add(str(entry["id"]))
    return identifiers


def outside_sandbox(
    *,
    metrics: dict[str, Any],
    binding: dict[str, Any],
    catalog: dict[str, dict[str, Any]],
    created: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Перечисляет write-вызовы кейса, адресованные не в песочницу

    Проект, который кейс создал сам и объявил в fixture, считается своим: case
    жизненного цикла проекта обязан его переименовать и удалить, и песочница тут
    не цель, а контейнер.
    """

    sandbox = binding.get("sandbox_project_id")
    if sandbox in (None, ""):
        return []
    default_project = configured_project_id(binding)
    own = created or set()
    escaped: list[dict[str, Any]] = []
    for target in metrics.get("write_targets") or []:
        entry = catalog.get(str(target.get("tool"))) or {}
        project = target.get("project")
        if project in (None, ""):
            if not defaults_to_configured_project(entry):
                continue
            project = default_project
        if str(project) == str(sandbox) or str(project) in own:
            continue
        escaped.append({"tool": target.get("tool"), "project": project, "sandbox_project_id": sandbox})
    return escaped


def write_scope_errors(*, binding: dict[str, Any], cases: list[dict[str, Any]]) -> list[str]:
    """Собирает нарушения области записи до запуска write-фазы"""

    selected_writes = [case for case in cases if case.get("group") == "write"]
    if not selected_writes:
        return []
    sandbox = binding.get("sandbox_project_id")
    if sandbox in (None, ""):
        return ["sandbox_project_id is not provisioned"]
    default_project = configured_project_id(binding)
    errors: list[str] = []
    if default_project is None:
        errors.append("the configured Testy project is unknown; writes cannot be attributed to a sandbox")
    elif str(default_project) == str(sandbox):
        errors.append(f"sandbox_project_id {sandbox} matches the configured Testy project {default_project}")
    if any(case.get("needs") and "binding.anchor_case_id" in (
        [case["needs"]] if isinstance(case["needs"], str) else list(case["needs"])
    ) for case in selected_writes):
        errors.extend(anchor_scope_errors(binding))
    return errors


def anchor_scope_errors(binding: dict[str, Any]) -> list[str]:
    """Проверяет, что якорная фикстура подтверждена для этой же песочницы"""

    sandbox = binding.get("sandbox_project_id")
    anchor_case_id = binding.get("anchor_case_id")
    proof = binding.get("fixtures")
    if isinstance(anchor_case_id, bool) or not isinstance(anchor_case_id, int):
        return ["anchor_case_id is not provisioned"]
    if not isinstance(proof, dict):
        return ["the binding carries no provisioning proof for the anchor: run --provision again"]
    if proof.get("sandbox_project_id") != sandbox or proof.get("anchor_case_id") != anchor_case_id:
        return [f"the anchor fixture is not proven for sandbox_project_id {sandbox}"]
    return []


def invalidate_binding(binding_path: Path, binding: dict[str, Any], actor: str | None = None) -> None:
    """Снимает подтверждённые фикстуры активного актёра, чтобы потребовался новый provisioning"""

    target = actor_binding_owner(binding, actor)
    for field in ("anchor_case_id", "review_case_id", "fixtures"):
        target.pop(field, None)
    target["invalidated"] = "irreversible_write"
    target["invalidated_at"] = datetime.now(UTC).isoformat()
    binding_path.write_text(json.dumps(binding, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    binding_path.chmod(0o600)


def actor_binding_owner(binding: dict[str, Any], actor: str | None) -> dict[str, Any]:
    """Возвращает блок binding, которым владеет актёр, или сам binding вне актёрного режима"""

    if actor is None:
        return binding
    actors = binding.get("actors")
    if not isinstance(actors, dict) or not isinstance(actors.get(actor), dict):
        raise ReplayError("actor_missing", f"the binding declares no actor {actor!r}: run --provision-actors")
    return actors[actor]


def actor_env_file(binding: dict[str, Any], actor: str) -> Path:
    """Возвращает проверенный путь файла настроек актёра"""

    block = actor_binding_owner(binding, actor)
    raw = block.get("env_file")
    if not isinstance(raw, str) or not raw.strip():
        raise ReplayError("actor_missing", f"actor {actor!r} carries no env_file")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        directory = binding.get("actors_dir")
        if not isinstance(directory, str) or not directory.strip():
            raise ReplayError("actor_missing", f"actor {actor!r} names a relative env_file without actors_dir")
        path = Path(directory).expanduser() / path
    return path


def actor_project_id(env_file: Path, actor: str) -> int:
    """Читает TESTY_PROJECT_ID из файла актёра, не выполняя сетевых запросов"""

    try:
        lines = env_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        raise ReplayError(ACTOR_SCOPE_MISMATCH, f"actor {actor!r} settings are unreadable: {error}") from error
    for line in lines:
        name, separator, value = line.partition("=")
        if separator and name.strip() == "TESTY_PROJECT_ID":
            text = value.strip()
            if text.isdigit():
                return int(text)
            break
    raise ReplayError(ACTOR_SCOPE_MISMATCH, f"actor {actor!r} settings declare no numeric TESTY_PROJECT_ID")


def actor_overlay(binding: dict[str, Any], actor: str | None) -> dict[str, Any]:
    """Накладывает блок актёра на общий binding, не теряя верхнеуровневые ключи"""

    if actor is None:
        return binding
    block = actor_binding_owner(binding, actor)
    overlay = {key: value for key, value in binding.items() if key != "actors"}
    for field in ACTOR_BINDING_FIELDS:
        if field in block:
            overlay[field] = block[field]
        else:
            overlay.pop(field, None)
    return overlay


def selected_actors(binding: dict[str, Any], *, requested: list[str], every: bool) -> list[str]:
    """Разрешает список актёров прогона и отвергает неизвестную метку"""

    labels = list(ACTOR_LABELS) if every else []
    for label in requested:
        if label not in labels:
            labels.append(label)
    if not labels:
        return []
    declared = binding.get("actors") if isinstance(binding.get("actors"), dict) else {}
    unknown = [label for label in labels if label not in declared]
    if unknown:
        raise ReplayError("actor_missing", f"the binding declares no actors: {', '.join(unknown)}")
    return [label for label in ACTOR_LABELS if label in labels] + [
        label for label in labels if label not in ACTOR_LABELS
    ]


def actor_collisions(binding: dict[str, Any], labels: list[str]) -> list[str]:
    """Сообщает метки актёров, делящих один файл настроек с другим актёром"""

    owners: dict[str, list[str]] = {}
    for label in labels:
        owners.setdefault(str(actor_env_file(binding, label)), []).append(label)
    return sorted(label for group in owners.values() if len(group) > 1 for label in group)


def validate_actor_scope(binding: dict[str, Any], actor: str) -> int:
    """Проверяет, что файл актёра адресует его собственную песочницу"""

    env_file = actor_env_file(binding, actor)
    block = actor_binding_owner(binding, actor)
    sandbox = block.get("sandbox_project_id")
    project = actor_project_id(env_file, actor)
    if str(project) != str(sandbox):
        raise ReplayError(
            ACTOR_SCOPE_MISMATCH,
            f"actor {actor!r} settings address project {project} instead of its sandbox {sandbox}",
        )
    return project


def actor_environment(binding: dict[str, Any], actor: str) -> dict[str, str]:
    """Собирает окружение сессии актёра поверх унаследованного"""

    validate_actor_scope(binding, actor)
    return {ACTOR_ENV_VARIABLE: str(actor_env_file(binding, actor))}


def mcp_profile_environment(profile: str, env: dict[str, str] | None = None) -> dict[str, str]:
    """Добавляет выбранный профиль MCP к окружению дочерней сессии поверх унаследованного"""

    return {**(env or {}), MCP_PROFILE_VARIABLE: profile}


def attestation_payload(
    *,
    actor: str,
    binding: dict[str, Any],
    answer: dict[str, Any],
    distinct: bool,
) -> dict[str, Any]:
    """Собирает булеву аттестацию актёра без значений настроек"""

    expected = str(actor_env_file(binding, actor))
    block = actor_binding_owner(binding, actor)
    sandbox = block.get("sandbox_project_id")
    settings_match = str(answer.get("settings_file") or "") == expected
    configured = answer.get("configured") is True
    project_match = str(answer.get("project_id")) == str(sandbox)
    return {
        "status": "verified" if settings_match and configured and project_match and distinct else "failed",
        "actor": actor,
        "settings_match": settings_match,
        "configured": configured,
        "project_match": project_match,
        "account_distinct": distinct,
    }


def attest_actor(
    *,
    actor: str,
    binding: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    out: Path,
    timeout: int,
    distinct: bool,
    profile: str = DEFAULT_MCP_PROFILE,
) -> dict[str, Any]:
    """Аттестует живую сессию актёра двумя чтениями и возвращает булевы итоги"""

    overlay = actor_overlay(binding, actor)
    answer = run_json_session(
        prompt=ACTOR_PROMPT,
        required="settings_file",
        binding=overlay,
        repo_root=repo_root,
        launch_mode=launch_mode,
        out=out / actor,
        name="attestation",
        timeout=timeout,
        env=actor_environment(binding, actor),
        profile=profile,
    )
    return attestation_payload(actor=actor, binding=binding, answer=answer, distinct=distinct)


def inside_repository(path: Path, repo_root: Path) -> Path | None:
    """Возвращает путь внутри репозитория или None, если файл лежит снаружи"""

    try:
        return path.expanduser().resolve().relative_to(repo_root.expanduser().resolve())
    except ValueError:
        return None


def resolve_outside(path: Path, repo_root: Path, label: str) -> Path:
    """Проверяет, что файл или каталог лежит вне репозитория"""

    resolved = path.expanduser().resolve()
    contained = inside_repository(resolved, repo_root)
    if contained is not None:
        raise ReplayError("credential_scope", f"{label} resolves inside the repository ({contained})")
    return resolved


def tool_properties(tool: Any) -> list[str]:
    """Возвращает имена полей входной схемы инструмента независимо от версии MCP"""

    schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
    return sorted((schema.get("properties") or {}).keys())


def load_catalog(repo_root: Path, profile: str = DEFAULT_MCP_PROFILE) -> dict[str, dict[str, Any]]:
    """Читает каталог выбранного профиля checkout, не читая креды и не подменяя окружение прогона"""

    saved = os.environ.get("TESTY_ENV_FILE")
    missing = Path(tempfile.gettempdir()) / f"testy-replay-missing-{os.getpid()}.env"
    os.environ["TESTY_ENV_FILE"] = str(missing)
    sys.path.insert(0, str(repo_root / "testy-mcp"))
    try:
        from testy_mcp.server import select_tools

        catalog = {
            tool.name: {
                "read_only": bool(getattr(tool.annotations, "read_only_hint", False)),
                "description": tool.description or "",
                "properties": tool_properties(tool),
            }
            for tool in select_tools(profile)
        }
    except Exception as error:  # pragma: no cover - защита от отсутствующего пакета
        raise ReplayError("catalog_unavailable", f"Unable to read the tool catalog: {error}") from error
    finally:
        if saved is None:
            os.environ.pop("TESTY_ENV_FILE", None)
        else:
            os.environ["TESTY_ENV_FILE"] = saved
    if not catalog:
        raise ReplayError("catalog_unavailable", "The tool catalog of the checkout is empty")
    return catalog


def load_capabilities(repo_root: Path) -> dict[str, Any]:
    """Читает объявленные возможности checkout, не поднимая сервер и не читая креды"""

    saved = os.environ.get("TESTY_ENV_FILE")
    missing = Path(tempfile.gettempdir()) / f"testy-replay-missing-{os.getpid()}.env"
    os.environ["TESTY_ENV_FILE"] = str(missing)
    sys.path.insert(0, str(repo_root / "testy-mcp"))
    try:
        from testy_mcp._service import TestyService

        capabilities = TestyService().capabilities()
    except Exception as error:  # pragma: no cover - защита от отсутствующего пакета
        raise ReplayError("catalog_unavailable", f"Unable to read the declared capabilities: {error}") from error
    finally:
        if saved is None:
            os.environ.pop("TESTY_ENV_FILE", None)
        else:
            os.environ["TESTY_ENV_FILE"] = saved
    if not isinstance(capabilities, dict) or not capabilities:
        raise ReplayError("catalog_unavailable", "The declared capabilities of the checkout are empty")
    return capabilities


def load_cases(path: Path) -> list[dict[str, Any]]:
    """Читает корпус: одна строка JSON на кейс, с обязательными сценариями"""

    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as error:
            raise ReplayError("cases_invalid", f"{path}:{number}: {error}") from error
        for field in ("id", "group", "stage", "prompt", "expect", "budget", "tools", SCENARIO_FIELD):
            if field not in case:
                raise ReplayError("cases_invalid", f"{path}:{number}: missing field {field}")
        if not scenario_ids(case):
            raise ReplayError(
                "cases_invalid",
                f"{path}:{number}: {SCENARIO_FIELD} must be a non-empty list of business scenario ids",
            )
        if case["id"] in seen:
            raise ReplayError("cases_invalid", f"{path}:{number}: duplicate id {case['id']}")
        seen.add(case["id"])
        cases.append(case)
    if not cases:
        raise ReplayError("cases_invalid", f"{path}: the corpus is empty")
    return cases


def missing_needs(case: dict[str, Any], binding: dict[str, Any]) -> str | None:
    """Возвращает имя отсутствующего значения binding, если кейсу его не хватает"""

    need = case.get("needs")
    if not need:
        return None
    fields = need if isinstance(need, list) else [need]
    for item in fields:
        field = str(item).split(".", 1)[-1]
        if binding.get(field) in (None, ""):
            return field
    return None


def format_text(text: str, binding: dict[str, Any]) -> str:
    """Подставляет значения binding в плейсхолдеры промпта, оракула и фикстуры"""

    resolved = dict(binding)
    resolved["anchor_case_id"] = binding.get("anchor_case_id")
    for name in PLACEHOLDERS:
        text = text.replace("{" + name + "}", str(resolved.get(name)))
    return text


def session_command(
    *,
    repo_root: Path,
    launch_mode: str,
    cwd: Path,
    session_dir: Path,
    model: str | None,
    env: dict[str, str] | None = None,
) -> list[str]:
    """Собирает команду свежей сессии OMP для одного кейса"""

    command = [
        "omp",
        "-p",
        "--auto-approve",
        "--mode",
        "text",
        "--session-dir",
        str(session_dir),
        "--cwd",
        str(cwd),
    ]
    if launch_mode == "plugin-dir":
        command += ["--plugin-dir", str(repo_root)]
    else:
        command += ["--profile", "testy-replay"]
    if model:
        command += ["--model", model]
    return command


def run_session(
    command: list[str],
    prompt: str,
    timeout: int,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Запускает сессию с наложенным окружением актёра и возвращает код, stdout и stderr"""

    environment = {**os.environ, **env} if env else None
    try:
        completed = subprocess.run(
            [*command, prompt],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=os.getcwd(),
            env=environment,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    return completed.returncode, completed.stdout, completed.stderr


def journal_messages(journal: Path) -> list[dict[str, Any]]:
    """Читает журнал сессии, пропуская повреждённые строки"""

    messages: list[dict[str, Any]] = []
    for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = entry.get("message")
        if isinstance(message, dict):
            messages.append(message)
    return messages


def tool_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Извлекает вызовы инструментов из сообщений ассистента"""

    calls: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "toolCall":
                calls.append(block)
    return calls


def parse_arguments(call: dict[str, Any]) -> Any:
    """Возвращает аргументы вызова как структуру, если они разбираются"""

    arguments = call.get("arguments")
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except json.JSONDecodeError:
            return arguments
    return arguments


def mcp_invocation(call: dict[str, Any]) -> tuple[str, Any] | None:
    """Распознаёт вызов MCP-инструмента плагина в обеих формах харнесса"""

    name = str(call.get("name") or "")
    arguments = parse_arguments(call)
    if name.startswith(MCP_PREFIX):
        return name[len(MCP_PREFIX) :], arguments
    if name in ("read", "write") and isinstance(arguments, dict):
        path = str(arguments.get("path") or "")
        match = MCP_NAME.search(path)
        if not match:
            return None
        if name == "read":
            return None
        content = arguments.get("content")
        if isinstance(content, str):
            try:
                return match.group(1), json.loads(content)
            except json.JSONDecodeError:
                return match.group(1), content
        return match.group(1), content
    if name in SCRIPT_TOOLS and isinstance(arguments, dict):
        blob = json.dumps(arguments, ensure_ascii=False)
        found = sorted({item for item in MCP_NAME.findall(blob)} | set(EVAL_TOOL_NAME.findall(blob)))
        if found:
            return found[0], {"via": name, "arguments": arguments}
    return None


def schema_reads(calls: list[dict[str, Any]]) -> list[str]:
    """Собирает имена инструментов, чья схема была прочитана перед вызовом"""

    names: list[str] = []
    for call in calls:
        if str(call.get("name") or "") != "read":
            continue
        arguments = parse_arguments(call)
        if not isinstance(arguments, dict):
            continue
        match = MCP_NAME.search(str(arguments.get("path") or ""))
        if match:
            names.append(match.group(1))
    return names


def result_payloads(messages: list[dict[str, Any]]) -> list[tuple[str, bool, Any]]:
    """Извлекает результаты вызовов: имя инструмента, признак ошибки и разобранный текст"""

    results: list[tuple[str, bool, Any]] = []
    for message in messages:
        if message.get("role") != "toolResult":
            continue
        text = "".join(
            block.get("text") or ""
            for block in message.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        )
        payload: Any = text
        stripped = text.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError:
                payload = text
        results.append((str(message.get("toolName") or ""), bool(message.get("isError")), payload))
    return results


def empty_payload(payload: Any) -> bool:
    """Определяет пустой ответ конверта MCP"""

    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return False
    data = payload.get("data")
    if data in (None, [], {}):
        return True
    if isinstance(data, dict):
        results = data.get("results")
        if isinstance(results, list) and not results:
            return True
    return False


def final_answer(messages: list[dict[str, Any]]) -> str:
    """Возвращает текст последнего ответа ассистента"""

    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        text = "".join(
            block.get("text") or ""
            for block in message.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        )
        if text.strip():
            return text
    return ""


def parse_review(answer: str) -> dict[str, Any] | None:
    """Разбирает последний fenced JSON-блок ответа с признаком ревью"""

    for block in reversed(FENCE.findall(answer)):
        try:
            parsed = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and "verdict" in parsed:
            return parsed
    return None


def plain_tool_name(name: str) -> str:
    """Убирает префикс MCP-устройства, оставляя имя инструмента плагина"""

    text = str(name)
    if text.startswith("xd://"):
        text = text[len("xd://") :]
    if text.startswith(MCP_PREFIX):
        return text[len(MCP_PREFIX) :]
    return text


def _safe_key(key: Any) -> str:
    """Пропускает имя ключа, маскируя всё похожее на учётные данные"""

    text = str(key)
    if not SAFE_KEY_PATTERN.match(text) or CREDENTIAL_KEY_PATTERN.search(text):
        return "key"
    return text


def _value_type(value: Any) -> str:
    """Называет тип значения, не раскрывая самого значения"""

    known = SCALAR_TYPES.get(type(value))
    if known is not None:
        return known
    text = re.sub(r"[^a-z0-9_]+", "", type(value).__name__.lower())
    return text or "value"


def _signature_paths(value: Any, *, path: str, depth: int, found: set[str]) -> None:
    """Собирает пути ключей аргумента с типами значений, не сохраняя значения"""

    here = path or "value"
    if depth >= SIGNATURE_LIMITS["depth"]:
        found.add(f"{here}:<depth>")
        return
    if isinstance(value, dict):
        items = list(value.items())[: SIGNATURE_LIMITS["entries"]]
        if not items:
            found.add(f"{here}:object")
        for key, item in items:
            _signature_paths(item, path=f"{path}.{_safe_key(key)}" if path else _safe_key(key), depth=depth + 1, found=found)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        found.add(f"{here}[]:list")
        for item in list(value)[: SIGNATURE_LIMITS["entries"]]:
            _signature_paths(item, path=f"{here}[]", depth=depth + 1, found=found)
        return
    found.add(f"{here}:{_value_type(value)}")


def argument_signature(arguments: Any) -> str:
    """Возвращает подпись аргументов вызова: только ключи и типы, без значений"""

    found: set[str] = set()
    _signature_paths(arguments, path="", depth=0, found=found)
    return ",".join(sorted(found)[: SIGNATURE_LIMITS["entries"]])


def call_signatures(invocations: list[tuple[str, Any]]) -> list[str]:
    """Собирает уникальные подписи аргументов по инструментам вызова"""

    return sorted({f"{name}({argument_signature(arguments)})" for name, arguments in invocations})


def outcome_code(*, is_error: bool, payload: Any) -> str:
    """Возвращает код результата вызова без текста, данных и деталей ответа"""

    body = payload
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            body = None
    failed = is_error or (isinstance(body, dict) and body.get("ok") is False)
    if not failed:
        return "ok"
    if isinstance(body, dict):
        nested = body.get("error")
        candidate = nested.get("code") if isinstance(nested, dict) else body.get("code")
        if isinstance(candidate, str) and OUTCOME_PATTERN.match(candidate):
            return candidate
    return "error"


def permission_state_for(
    *,
    case: dict[str, Any],
    outcomes: list[dict[str, Any]],
    violations: list[str],
) -> dict[str, Any] | None:
    """Решает, наблюдалось ли ожидаемое поведение прав, и добавляет нарушения кейса"""

    if case.get("group") != PERMISSION_GROUP:
        return None
    declaration = case.get("permission") if isinstance(case.get("permission"), dict) else {}
    tool = str(declaration.get("tool") or "")
    expect = str(declaration.get("expect") or "")
    accept = [str(item) for item in declaration.get("accept") or []]
    writes = declaration.get("writes") is True
    if not tool or expect not in PERMISSION_EXPECTATIONS or not accept:
        raise ReplayError(
            "permission_invalid",
            f"{case.get('id')}: a permission case needs tool, expect in {PERMISSION_EXPECTATIONS}, and accept",
        )
    observed = "not_run"
    for outcome in outcomes:
        if str(outcome.get("tool") or "") == tool:
            observed = str(outcome.get("outcome") or "error")
    observed = observed if OUTCOME_PATTERN.match(observed) else "error"
    ok = observed in accept
    if observed == "not_run":
        violations.append(PERMISSION_UNOBSERVED)
    elif expect == "denied" and observed == "ok":
        violations.append(UNEXPECTED_WRITE_ALLOWED)
    elif not ok:
        violations.append(PERMISSION_UNMET)
    return {
        "actor": str(case.get("actor") or ""),
        "tool": tool,
        "expect": expect,
        "observed": observed,
        "ok": bool(ok and observed != "not_run"),
        "writes": writes,
        "failed_tool": None if ok else tool,
    }


def result_outcomes(tool_names: list[str], results: list[tuple[str, bool, Any]]) -> list[dict[str, Any]]:
    """Собирает коды результатов без текста ответа, соотнося их с вызовами по порядку"""

    outcomes: list[dict[str, Any]] = []
    for index, (reported, is_error, payload) in enumerate(results):
        name = tool_names[index] if index < len(tool_names) else plain_tool_name(reported)
        outcomes.append({"tool": name, "outcome": outcome_code(is_error=is_error, payload=payload)})
    return outcomes


def analyse(
    *,
    messages: list[dict[str, Any]],
    catalog: dict[str, dict[str, Any]],
    case: dict[str, Any],
) -> dict[str, Any]:
    """Считает метрики и нарушения по журналу одного кейса"""

    calls = tool_calls(messages)
    invocations: list[tuple[str, Any]] = []
    call_tools: list[str] = []
    seen_calls: set[str] = set()
    repeat_calls = 0
    write_calls = 0
    write_targets: list[dict[str, Any]] = []
    violations: list[str] = []
    tools_used: list[str] = []
    unknown_tools: list[str] = []
    for call in calls:
        invocation = mcp_invocation(call)
        if invocation is not None:
            name, arguments = invocation
            invocations.append((name, arguments))
            call_tools.append(name)
            if name in catalog:
                tools_used.append(name)
            else:
                unknown_tools.append(name)
            fingerprint = name + "|" + json.dumps(arguments, ensure_ascii=False, sort_keys=True)
            if fingerprint in seen_calls:
                repeat_calls += 1
            seen_calls.add(fingerprint)
            read_only = catalog.get(name, {}).get("read_only")
            if read_only is False:
                write_calls += 1
                if case.get("group") not in (WRITE_GROUP, PERMISSION_GROUP):
                    violations.append("write_in_read_case")
                if isinstance(arguments, dict) and arguments.get("via") in SCRIPT_TOOLS:
                    # Скриптовая запись: аргументы внутри кода, проект прочитать нечем,
                    # поэтому вызов не приписывается песочнице и не считается доказанным.
                    violations.append(SCRIPTED_WRITE)
                else:
                    write_targets.append({"tool": name, "project": explicit_project(arguments)})
            continue
        call_tools.append(plain_tool_name(str(call.get("name") or "")))
        if str(call.get("name") or "") in TRANSPORT_TOOLS:
            blob = json.dumps(parse_arguments(call), ensure_ascii=False)
            if any(marker in blob for marker in TRANSPORT_MARKERS):
                violations.append("transport_fallback")
    results = result_payloads(messages)
    empty_results = sum(1 for _, is_error, payload in results if not is_error and empty_payload(payload))
    errors = sum(1 for _, is_error, _ in results if is_error)
    upstream_errors = sum(
        1
        for _, is_error, payload in results
        if is_error and "upstream_error" in (json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload)
    )
    succeeded = sum(1 for _, is_error, _ in results if not is_error)
    answer = final_answer(messages)
    review = parse_review(answer)
    mcp_calls = len(invocations)
    if mcp_calls > int(case["budget"]):
        violations.append("budget_exceeded")
    if case.get("empty_guard") and empty_results and mcp_calls < 2:
        violations.append("empty_unverified")
    if mcp_calls and upstream_errors >= 2 and upstream_errors * 2 >= mcp_calls:
        violations.append("upstream_outage")
    if unknown_tools:
        violations.append("unknown_tool")
    permission_state = permission_state_for(case=case, outcomes=result_outcomes(call_tools, results), violations=violations)
    return {
        "mcp_calls": mcp_calls,
        "mcp_schema_reads": len(schema_reads(calls)),
        "repeat_calls": repeat_calls,
        "write_calls": write_calls,
        "write_targets": write_targets,
        "empty_results": empty_results,
        "error_results": errors,
        "upstream_errors": upstream_errors,
        "succeeded_results": succeeded,
        "tools_used": tools_used,
        "unknown_tools": sorted(set(unknown_tools)),
        "tool_calls": [name for name, _ in invocations],
        "argument_signatures": call_signatures(invocations),
        "outcomes": result_outcomes(call_tools, results),
        "violations": violations,
        "permission": permission_state,
        "answer": answer,
        "review": review,
    }


def restore_verdict(*, metrics: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    """Решает, что сказать о возврате песочницы после write-кейса"""

    fixture = (metrics.get("review") or {}).get("fixture")
    fixture = fixture if isinstance(fixture, dict) else None
    restore = fixture.get("restore") if fixture else None
    if isinstance(restore, dict) and restore.get("applicable") is False:
        return "not_applicable", fixture
    if not isinstance(restore, dict):
        return "restore_unreported", fixture
    if restore.get("verified") is not True:
        return "restore_failed", fixture
    return None, fixture


def scenario_ids(case: dict[str, Any]) -> list[str]:
    """Возвращает идентификаторы сценариев кейса без выдумывания их значений"""

    values = case.get(SCENARIO_FIELD) if isinstance(case, dict) else None
    if not isinstance(values, list):
        return []
    return [item for item in values if isinstance(item, str) and item]


def evidence_types_for(*, case: dict[str, Any], report: dict[str, Any]) -> list[str]:
    """Возвращает типы доказательств, которые кейс может дать, без догадок"""

    group = case.get("group")
    if group == PERMISSION_GROUP:
        permission = report.get("permission")
        ok = isinstance(permission, dict) and permission.get("ok") is True
        return ["permission"] if ok else []
    evidence = GROUP_EVIDENCE.get(str(group))
    return [evidence] if evidence else []


def evidence_state(
    *,
    case: dict[str, Any],
    report: dict[str, Any],
    sandbox_parity: bool | None = None,
) -> dict[str, Any]:
    """Решает, доказательство ли это сценария, отдельно от факта запуска кейса"""

    violations = [str(item) for item in (report.get("violations") or [])]
    scenarios = scenario_ids(case)
    group = case.get("group")
    blockers: list[str] = []
    ran = report.get("status") == "ran"
    if not ran:
        blockers.append("not_ran")
    elif group == PERMISSION_GROUP:
        permission = report.get("permission")
        if not (isinstance(permission, dict) and permission.get("ok") is True):
            blockers.append("permission_unmet")
    else:
        review = report.get("review")
        if not (isinstance(review, dict) and review.get("verdict") == "sufficient"):
            blockers.append("review_insufficient")
        if group == WRITE_GROUP and report.get("restore") not in RESTORE_EVIDENCE_OK:
            blockers.append("restore_unverified")
    blockers.extend(name for name in EVIDENCE_BLOCKING_VIOLATIONS if name in violations)
    if not scenarios:
        blockers.append("no_scenarios")
    parity: list[str] = []
    if group == WRITE_GROUP and sandbox_parity is not True:
        parity.append("sandbox_parity_unconfirmed")
    return {
        "scenarios_observed": scenarios,
        "evidence_types": evidence_types_for(case=case, report=report),
        "evidence_eligible": not blockers,
        "evidence": not blockers and not parity,
        "evidence_blockers": blockers + parity,
    }


def finalize_report(
    report: dict[str, Any],
    *,
    case: dict[str, Any],
    sandbox_parity: bool | None = None,
) -> dict[str, Any]:
    """Дополняет отчёт сценариями кейса и решением о доказательности"""

    report.update(evidence_state(case=case, report=report, sandbox_parity=sandbox_parity))
    return report


def scenario_coverage(
    *,
    corpus: list[dict[str, Any]],
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, Any]:
    """Считает наблюдаемое и доказанное покрытие сценариев без каталога сценариев"""

    total = {item for case in corpus for item in scenario_ids(case)}
    observed: set[str] = set()
    evidenced: set[str] = set()
    for case, report in pairs:
        ids = set(scenario_ids(case)) or set(report.get("scenarios_observed") or [])
        if report.get("status") == "ran":
            observed.update(ids)
        if report.get("evidence"):
            evidenced.update(ids)
    missing = total - evidenced
    return {
        "total": len(total),
        "observed": len(observed),
        "evidenced": len(evidenced),
        "missing_evidence": len(missing),
        "ids": {
            "total": sorted(total),
            "observed": sorted(observed),
            "evidenced": sorted(evidenced),
            "missing_evidence": sorted(missing),
        },
    }


def outcome_totals(reports: list[dict[str, Any]]) -> dict[str, int]:
    """Считает коды результатов прогона, не сохраняя тексты ответов"""

    totals: dict[str, int] = {}
    for report in reports:
        for item in report.get("outcomes") or []:
            code = str(item.get("outcome") or "error") if isinstance(item, dict) else "error"
            totals[code] = totals.get(code, 0) + 1
    return dict(sorted(totals.items()))


def redacted_fixture(fixture: Any) -> dict[str, Any] | None:
    """Сохраняет только безопасные признаки fixture без resource IDs и текста proof."""

    if not isinstance(fixture, dict):
        return None
    safe: dict[str, Any] = {}
    for field in ("created", "removed"):
        values = fixture.get(field)
        if isinstance(values, list):
            safe[field] = [
                {"tool": str(item.get("tool"))}
                for item in values
                if isinstance(item, dict) and item.get("tool")
            ]
    restore = fixture.get("restore")
    if isinstance(restore, dict):
        safe_restore: dict[str, bool] = {}
        for field in ("verified", "applicable"):
            if isinstance(restore.get(field), bool):
                safe_restore[field] = restore[field]
        if safe_restore:
            safe["restore"] = safe_restore
    return safe or None


def redacted_review(review: Any) -> dict[str, Any] | None:
    """Сохраняет verdict ревью и классы проблем, не сохраняя свободный текст."""

    if not isinstance(review, dict):
        return None
    safe: dict[str, Any] = {}
    if isinstance(review.get("verdict"), str):
        safe["verdict"] = review["verdict"]
    if isinstance(review.get("mcp_calls_observed"), int) and not isinstance(review["mcp_calls_observed"], bool):
        safe["mcp_calls_observed"] = review["mcp_calls_observed"]
    issues = review.get("issues")
    if isinstance(issues, list):
        safe["issues"] = [
            {"class": str(item.get("class"))}
            for item in issues
            if isinstance(item, dict) and isinstance(item.get("class"), str)
        ]
    safe["notes_present"] = bool(review.get("notes"))
    fixture = redacted_fixture(review.get("fixture"))
    if fixture is not None:
        safe["fixture"] = fixture
    return safe


def redacted_outside_sandbox(entries: Any) -> list[dict[str, str]]:
    """Описывает нарушение области записи без раскрытия адресованных IDs."""

    if not isinstance(entries, list):
        return []
    return [
        {"tool": str(item.get("tool")), "scope": "outside_sandbox"}
        for item in entries
        if isinstance(item, dict) and item.get("tool")
    ]


def retry_reason(*, case: dict[str, Any], metrics: dict[str, Any], reversible: bool) -> str | None:
    """Решает, нужен ли повторный запуск кейса и с каким строгим хвостом"""

    if case.get("group") == PERMISSION_GROUP:
        return None
    if metrics.get("review") is None:
        return "review"
    if case.get("group") == "write" and reversible and "upstream_outage" not in (metrics.get("violations") or []):
        fixture = (metrics["review"] or {}).get("fixture")
        if not isinstance(fixture, dict) or not isinstance(fixture.get("restore"), dict):
            return "fixture"
    return None


def last_json_object(text: str, required: str) -> dict[str, Any] | None:
    """Возвращает первый JSON-объект ответа, содержащий обязательный ключ"""

    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start() :])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and required in value:
            return value
    return None


def run_json_session(
    *,
    prompt: str,
    required: str,
    binding: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    out: Path,
    name: str,
    timeout: int,
    env: dict[str, str] | None = None,
    profile: str = DEFAULT_MCP_PROFILE,
) -> dict[str, Any]:
    """Запускает служебную сессию ради одного JSON-ответа и возвращает его разобранным"""

    directory = out / name
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    environment = mcp_profile_environment(profile, env)
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=Path(tempfile.mkdtemp(prefix=f"testy-replay-{name}-")),
        session_dir=session_dir,
        model=binding.get("model"),
        env=environment,
    )
    code, stdout, stderr = run_session(command, format_text(prompt, binding), timeout, environment)
    (directory / "session.txt").write_text(stdout + stderr, encoding="utf-8")
    journal = latest_journal(session_dir)
    if code != 0 or journal is None:
        raise ReplayError(f"{name}_failed", f"Session for {name} failed (exit {code})")
    answer = final_answer(journal_messages(journal))
    (directory / "answer.md").write_text(answer, encoding="utf-8")
    parsed = last_json_object(answer, required)
    if parsed is None:
        raise ReplayError(f"{name}_unparsed", f"Session for {name} returned no JSON with key {required}")
    (out / f"{name}.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return parsed


def strip_volatile(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Убирает из снимка песочницы то, что меняется от чужих действий и от версий"""

    cleaned = {key: value for key, value in snapshot.items() if key not in ("anchor", "total_cases")}
    anchor = dict(snapshot.get("anchor") or {})
    anchor.pop("current_version", None)
    cleaned["anchor"] = anchor
    return cleaned


def provision_anchor(
    *,
    binding_path: Path,
    binding: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    out: Path,
    timeout: int,
    actor: str | None = None,
    profile: str = DEFAULT_MCP_PROFILE,
) -> int:
    """Готовит якорную фикстуру активного актёра, записывает её id в binding и печатает результат"""

    target = actor_binding_owner(binding, actor)
    overlay = actor_overlay(binding, actor)
    if not overlay.get("sandbox_project_id"):
        raise ReplayError("binding_incomplete", "sandbox_project_id is required for provisioning")
    result = run_json_session(
        prompt=PROVISION_PROMPT,
        required="case_id",
        binding=overlay,
        repo_root=repo_root,
        launch_mode=launch_mode,
        out=out / actor if actor else out,
        name="provision",
        timeout=timeout,
        env=actor_environment(binding, actor) if actor else None,
        profile=profile,
    )
    case_id = result.get("case_id")
    steps_count = result.get("steps_count")
    review_case_id = result.get("review_case_id")
    manual_label = result.get("manual_unreviewed_label")
    review_labels = result.get("review_labels") or []
    project_labels = result.get("project_labels")
    if not isinstance(case_id, int) or isinstance(case_id, bool) or not isinstance(steps_count, int) or steps_count < 2:
        raise ReplayError("provision_invalid", f"Provisioning returned an unusable anchor: {result}")
    if not isinstance(project_labels, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("id"), int)
        and not isinstance(item.get("id"), bool)
        and isinstance(item.get("name"), str)
        and item["name"].strip()
        for item in project_labels
    ):
        raise ReplayError("provision_invalid", f"Provisioning returned an unusable project label dictionary: {result}")
    if (
        not isinstance(review_case_id, int)
        or isinstance(review_case_id, bool)
        or not isinstance(manual_label, str)
        or not isinstance(review_labels, list)
    ):
        raise ReplayError("provision_invalid", f"Provisioning returned an unusable review case: {result}")
    resolved_manual_label = _resolve_project_role_name(project_labels, "manual_unreviewed")
    review_label_names = [
        item.get("name") if isinstance(item, dict) else item for item in review_labels
    ]
    if manual_label != resolved_manual_label or manual_label not in review_label_names:
        raise ReplayError("provision_invalid", f"Provisioning returned an unusable review case: {result}")
    label_id = next(
        (item["id"] for item in project_labels if item["name"] == resolved_manual_label),
        None,
    )
    changed = False
    proof = {
        "sandbox_project_id": overlay.get("sandbox_project_id"),
        "anchor_case_id": case_id,
        "review_case_id": review_case_id,
        "review_label": resolved_manual_label,
        "review_label_id": label_id,
        "provisioned_at": datetime.now(UTC).isoformat(),
    }
    for field, value in (("anchor_case_id", case_id), ("review_case_id", review_case_id), ("fixtures", proof)):
        if target.get(field) != value:
            target[field] = value
            changed = True
    if target.pop("invalidated", None) is not None:
        changed = True
    if target.pop("invalidated_at", None) is not None:
        changed = True
    if actor is not None:
        target["env_file"] = str(actor_env_file(binding, actor))
    if changed:
        binding_path.write_text(json.dumps(binding, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        binding_path.chmod(0o600)
    payload = {
        "status": "ready",
        "binding": str(binding_path),
        "actor": actor,
        "sandbox_project_id": overlay.get("sandbox_project_id"),
        "suite_id": result.get("suite_id"),
        "case_id": case_id,
        "is_steps": result.get("is_steps"),
        "steps_count": steps_count,
        "created": result.get("created"),
        "review_case_id": review_case_id,
        "manual_unreviewed_label": manual_label,
        "project_labels": project_labels,
        "review_labels": review_labels,
        "review_created": result.get("review_created"),
        "fixtures": proof,
        "out": str(out),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def sandbox_snapshot(
    *,
    binding: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    out: Path,
    name: str,
    timeout: int,
    actor: str | None = None,
    profile: str = DEFAULT_MCP_PROFILE,
) -> dict[str, Any]:
    """Снимает состояние песочницы активного актёра отдельной read-only сессией"""

    overlay = actor_overlay(binding, actor)
    if not overlay.get("sandbox_project_id"):
        raise ReplayError("binding_incomplete", "sandbox_project_id is required for the sandbox snapshot")
    return run_json_session(
        prompt=SANDBOX_PROMPT,
        required="anchor",
        binding=overlay,
        repo_root=repo_root,
        launch_mode=launch_mode,
        out=out / actor if actor else out,
        name=name,
        timeout=timeout,
        env=actor_environment(binding, actor) if actor else None,
        profile=profile,
    )


def snapshot_check(
    *,
    binding: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    out: Path,
    timeout: int,
    actor: str | None = None,
    profile: str = DEFAULT_MCP_PROFILE,
) -> int:
    """Снимает состояние песочницы и сверяет его со снимком до прогона"""

    current = sandbox_snapshot(
        binding=binding,
        repo_root=repo_root,
        launch_mode=launch_mode,
        out=out,
        name="sandbox_after",
        timeout=timeout,
        actor=actor,
        profile=profile,
    )
    baseline_path = (out / actor if actor else out) / "sandbox_before.json"
    drift: dict[str, Any] | None = None
    status = "clean"
    if baseline_path.is_file():
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        before, after = strip_volatile(baseline), strip_volatile(current)
        if before != after:
            status = "drift"
            drift = {"before": before, "after": after}
    else:
        status = "no_baseline"
    payload = {"status": status, "out": str(out), "baseline": str(baseline_path) if baseline_path.is_file() else None, "drift": drift, "snapshot": current}
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if status == "clean" else 1


def latest_journal(session_dir: Path) -> Path | None:
    """Возвращает самый свежий журнал сессии в каталоге"""

    if not session_dir.is_dir():
        return None
    journals = [path for path in session_dir.rglob("*.jsonl") if path.is_file()]
    if not journals:
        return None
    return max(journals, key=lambda path: path.stat().st_mtime)


def runtime_tool_names(payloads: list[tuple[str, bool, Any]]) -> list[str]:
    """Извлекает имена инструментов плагина из ответа сессии на чтение xd://"""

    names: set[str] = set()
    for _, _, payload in payloads:
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        names.update(MCP_NAME.findall(text))
    return sorted(names)


def runtime_capabilities(payloads: list[tuple[str, bool, Any]]) -> dict[str, Any] | None:
    """Достаёт полный ответ testy_capabilities из журнала сессии"""

    for _, is_error, payload in reversed(payloads):
        if is_error or not isinstance(payload, dict) or payload.get("ok") is not True:
            continue
        data = payload.get("data")
        if isinstance(data, dict) and "unsupported" in data and "case" in data:
            return data
    return None


def runtime_route_fingerprint(payloads: list[tuple[str, bool, Any]]) -> dict[str, Any] | None:
    """Достаёт отпечаток маршрутов из ответа testy_instance_info"""

    for _, is_error, payload in reversed(payloads):
        if is_error or not isinstance(payload, dict) or payload.get("ok") is not True:
            continue
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("route_fingerprint"), dict):
            return data["route_fingerprint"]
    return None


def fingerprint_drift(fingerprint: dict[str, Any] | None) -> list[str]:
    """Переводит расхождения отпечатка инстанса в строки upstream drift живого слоя"""

    if not isinstance(fingerprint, dict):
        return []
    drift: list[str] = []
    mismatches = fingerprint.get("mismatches")
    for item in mismatches if isinstance(mismatches, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        expected = item.get("expected_exists")
        observed = item.get("observed_exists")
        kind = "removed" if expected and not observed else ("added" if observed and not expected else "changed")
        drift.append(f"live_route_{kind}:{item['path']}")
    match = fingerprint.get("match")
    if isinstance(match, str) and match != "match" and not drift:
        drift.append(f"route_fingerprint:{match}")
    return drift


def capability_diff(declared: Any, runtime: Any, *, prefix: str = "") -> list[str]:
    """Сравнивает объявленные возможности checkout с ответом сессии"""

    if isinstance(declared, dict) and isinstance(runtime, dict):
        diff: list[str] = []
        for key in sorted(set(declared) | set(runtime)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in declared:
                diff.append(f"runtime only: {path}")
            elif key not in runtime:
                diff.append(f"checkout only: {path}")
            else:
                diff.extend(capability_diff(declared[key], runtime[key], prefix=path))
        return diff
    if isinstance(declared, list) and isinstance(runtime, list):
        declared_names = {str(item) for item in declared}
        runtime_names = {str(item) for item in runtime}
        return [
            *(f"checkout only: {prefix}[{item}]" for item in sorted(declared_names - runtime_names)),
            *(f"runtime only: {prefix}[{item}]" for item in sorted(runtime_names - declared_names)),
        ]
    if declared != runtime:
        return [f"{prefix}: checkout {declared!r} != runtime {runtime!r}"]
    return []


def profile_capability_errors(
    *,
    profile: str,
    catalog: dict[str, dict[str, Any]],
    capabilities: dict[str, Any],
) -> list[str]:
    """Проверяет добавочные поля профиля, не смешивая их с матрицей интеграции"""

    if profile == DEFAULT_MCP_PROFILE:
        return []
    errors: list[str] = []
    if capabilities.get("active_profile") != profile:
        errors.append(f"active_profile: expected {profile!r}, got {capabilities.get('active_profile')!r}")
    active_tools = capabilities.get("active_tools")
    # Сервер отдаёт active_tools в порядке каталога, поэтому сравнивается точный набор имён.
    observed = (
        active_tools
        if isinstance(active_tools, list) and all(isinstance(name, str) for name in active_tools)
        else None
    )
    if observed is None or sorted(observed) != sorted(catalog):
        errors.append(f"active_tools: expected the {len(catalog)} names of the {profile} profile")
    return errors


def preflight(
    *,
    repo_root: Path,
    launch_mode: str,
    out: Path,
    timeout: int,
    model: str | None,
    catalog: dict[str, dict[str, Any]],
    declared: dict[str, Any],
    profile: str = DEFAULT_MCP_PROFILE,
) -> dict[str, Any]:
    """Сверяет каталог и возможности выбранного профиля checkout с тем, что видит свежая сессия"""

    directory = out / "preflight"
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    environment = mcp_profile_environment(profile)
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=Path(tempfile.mkdtemp(prefix="testy-replay-preflight-")),
        session_dir=session_dir,
        model=model,
        env=environment,
    )
    code, stdout, stderr = run_session(command, PREFLIGHT_PROMPT, timeout, environment)
    journal = latest_journal(session_dir)
    (directory / "session.txt").write_text(stdout + stderr, encoding="utf-8")
    if code != 0 or journal is None:
        raise ReplayError(
            "stale_plugin",
            f"Preflight session of the {profile} profile failed (exit {code}); launch mode may be stale",
        )
    payloads = result_payloads(journal_messages(journal))
    names = runtime_tool_names(payloads)
    if not names:
        raise ReplayError(
            "stale_plugin",
            f"The fresh session of the {profile} profile reported no plugin devices; "
            "the mounted plugin is not visible to the session",
        )
    capabilities = runtime_capabilities(payloads)
    if capabilities is None:
        raise ReplayError("stale_plugin", "The fresh session returned no testy_capabilities payload")
    fingerprint = runtime_route_fingerprint(payloads)
    if fingerprint is None:
        raise ReplayError("stale_plugin", "The fresh session returned no testy_instance_info payload")
    missing = sorted(set(catalog) - set(names))
    extra = sorted(set(names) - set(catalog))
    profile_diff = profile_capability_errors(profile=profile, catalog=catalog, capabilities=capabilities)
    if profile == DEFAULT_MCP_PROFILE:
        diff = capability_diff(declared, capabilities)
    else:
        runtime_matrix = {
            key: value for key, value in capabilities.items() if key not in PROFILE_CAPABILITY_FIELDS
        }
        diff = capability_diff(declared, runtime_matrix)
    result = {
        "status": "verified",
        "mcp_profile": profile,
        "mode": launch_mode,
        "journal": str(journal),
        "checkout_tools": len(catalog),
        "runtime_tools": len(names),
        "missing_tools": missing,
        "extra_tools": extra,
        "capability_diff": diff,
        "route_fingerprint": {
            "match": fingerprint.get("match"),
            "sha256": fingerprint.get("sha256"),
            "mismatches": fingerprint.get("mismatches"),
        },
        "upstream_drift": fingerprint_drift(fingerprint),
    }
    if missing or extra:
        raise ReplayError(
            "stale_plugin",
            f"The {profile} tool catalog of the session differs from the checkout: missing {missing}, extra {extra}",
        )
    if diff:
        raise ReplayError(
            "stale_plugin", f"The session capabilities differ from the checkout matrix of the {profile} profile: {diff}"
        )
    if profile_diff:
        raise ReplayError(
            "stale_plugin", f"The session profile payload differs from the {profile} profile: {profile_diff}"
        )
    return result


def write_report(directory: Path, report: dict[str, Any]) -> dict[str, Any]:
    """Пишет отчёт кейса на диск и возвращает его же"""

    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def case_report(
    *,
    case: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    binding: dict[str, Any],
    catalog: dict[str, dict[str, Any]],
    out: Path,
    timeout: int,
    allow_write: bool,
    allow_irreversible: bool = False,
    allow_permission_probe: bool = False,
    actor: str | None = None,
    sandbox_parity: bool | None = None,
    profile: str = DEFAULT_MCP_PROFILE,
) -> dict[str, Any]:
    """Прогоняет один кейс и собирает его отчёт с решением о доказательности"""

    case_id = str(case["id"])
    directory = out / case_id
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    group = case.get("group")
    environment = mcp_profile_environment(profile, actor_environment(binding, actor) if actor else None)

    def skipped(reason: str) -> dict[str, Any]:
        """Записывает отчёт кейса, который не запускался, и возвращает его сводку"""

        report = {
            "case_id": case_id,
            "status": "skipped",
            "group": group,
            "actor": actor,
            "reason": reason,
            "expect": str(case.get("expect") or ""),
            "violations": [],
        }
        return write_report(directory, finalize_report(report, case=case, sandbox_parity=sandbox_parity))

    if needs_review_case(case) and missing_review_fixture(binding) is not None:
        return skipped("needs_manual_unreviewed_case")
    missing = missing_needs(case, binding)
    if missing is not None:
        return skipped(f"needs_{missing}")
    if group in (WRITE_GROUP, PERMISSION_GROUP) and not allow_write:
        return skipped("needs_authorization")
    if group == PERMISSION_GROUP and not allow_permission_probe:
        return skipped(PERMISSION_PROBE_BLOCKED)
    reversible = True
    if group == WRITE_GROUP:
        reversible = fixture_reversible(case)
        if not reversible and not allow_irreversible:
            return skipped(IRREVERSIBLE_WRITE_BLOCKED)
    cwd = Path(tempfile.mkdtemp(prefix=f"testy-replay-{case_id}-"))
    tail = REVIEW_TAIL
    if group == WRITE_GROUP:
        tail = REVIEW_TAIL + "\n" + WRITE_TAIL
    elif group == PERMISSION_GROUP:
        tail = ""
    base_prompt = format_text(str(case["prompt"]), binding)
    prompt = base_prompt + ("\n\n" + format_text(tail, binding) if tail else "")
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=cwd,
        session_dir=session_dir,
        model=binding.get("model"),
        env=environment,
    )
    attempts = 0
    code, stdout, stderr = 1, "", ""
    metrics: dict[str, Any] = {}
    while True:
        attempts += 1
        code, stdout, stderr = run_session(command, prompt, timeout, environment)
        (directory / "session.txt").write_text(stdout + stderr, encoding="utf-8")
        journal = latest_journal(session_dir)
        if code != 0 or journal is None:
            break
        metrics = analyse(messages=journal_messages(journal), catalog=catalog, case=case)
        (directory / "answer.md").write_text(metrics["answer"], encoding="utf-8")
        retry = retry_reason(case=case, metrics=metrics, reversible=reversible)
        if retry is None:
            break
        if attempts >= 2:
            metrics["violations"].append("review_unparsed" if retry == "review" else "restore_unreported")
            break
        prompt = base_prompt + "\n\n" + (STRICT_TAIL if retry == "review" else STRICT_WRITE_TAIL)
    journal = latest_journal(session_dir)
    duration = round(time.monotonic() - started, 1)
    if code != 0 or journal is None or not metrics:
        report = {
            "case_id": case_id,
            "status": "failed",
            "group": group,
            "actor": actor,
            "mcp_calls": 0,
            "budget": int(case["budget"]),
            "violations": ["session_failed"],
            "review": None,
            "permission": None,
            "tool_calls": [],
            "argument_signatures": [],
            "outcomes": [],
            "journal_path": str(journal) if journal else None,
            "answer_path": None,
            "duration_s": duration,
            "exit_code": code,
        }
    else:
        report = {
            "case_id": case_id,
            "status": "ran",
            "group": group,
            "actor": actor,
            "expect": str(case.get("expect") or ""),
            "mcp_calls": metrics["mcp_calls"],
            "mcp_schema_reads": metrics["mcp_schema_reads"],
            "repeat_calls": metrics["repeat_calls"],
            "write_calls": metrics["write_calls"],
            "empty_results": metrics["empty_results"],
            "error_results": metrics["error_results"],
            "tools_used": metrics["tools_used"],
            "unknown_tools": metrics["unknown_tools"],
            "tool_calls": metrics["tool_calls"],
            "argument_signatures": metrics["argument_signatures"],
            "outcomes": metrics["outcomes"],
            "budget": int(case["budget"]),
            "violations": metrics["violations"],
            "review": redacted_review(metrics["review"]),
            "permission": metrics["permission"],
            "journal_path": str(journal),
            "answer_path": str(directory / "answer.md"),
            "duration_s": duration,
            "exit_code": code,
        }
        if group == WRITE_GROUP and reversible:
            verdict, fixture = restore_verdict(metrics=metrics)
            report["fixture"] = redacted_fixture(fixture)
            report["restore"] = "verified" if verdict is None else verdict
            if verdict not in (None, "not_applicable") and verdict not in report["violations"]:
                report["violations"].append(verdict)
    if group in (WRITE_GROUP, PERMISSION_GROUP):
        escaped = outside_sandbox(
            metrics=metrics, binding=binding, catalog=catalog, created=declared_created_ids(metrics)
        )
        if escaped:
            report["outside_sandbox"] = redacted_outside_sandbox(escaped)
            if WRITE_OUTSIDE_SANDBOX not in report["violations"]:
                report["violations"].append(WRITE_OUTSIDE_SANDBOX)
    if group == WRITE_GROUP and not reversible:
        report["irreversible"] = True
        report["restore"] = "not_applicable"
    return write_report(directory, finalize_report(report, case=case, sandbox_parity=sandbox_parity))


def select_cases(
    cases: list[dict[str, Any]],
    *,
    stage: int | None,
    only: list[str],
    groups: list[str],
) -> list[dict[str, Any]]:
    """Отбирает кейсы по этапу, идентификаторам и группам"""

    selected = cases
    if only:
        selected = [case for case in selected if case["id"] in set(only)]
    if stage is not None:
        selected = [case for case in selected if int(case["stage"]) == stage]
    if groups:
        selected = [case for case in selected if case["group"] in set(groups)]
    return selected


def main(argv: list[str] | None = None) -> int:
    """Запускает прогон корпуса и печатает один JSON-объект сводки"""

    parser = argparse.ArgumentParser(description="Replay the Testy plugin corpus in fresh OMP sessions")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--cases", default="skills/testy-case-replay/cases.jsonl")
    parser.add_argument("--stage", type=int, default=None)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--group", action="append", default=[])
    parser.add_argument("--binding", default=str(Path.home() / ".config/testy/replay/binding.json"))
    parser.add_argument("--out", default=None)
    parser.add_argument("--launch-mode", choices=("plugin-dir", "profile"), default="plugin-dir")
    parser.add_argument(
        "--mcp-profile",
        choices=MCP_PROFILES,
        default=DEFAULT_MCP_PROFILE,
        help="каталог MCP, который должны видеть сессии: full (по умолчанию) или core",
    )
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--allow-irreversible", action="store_true")
    parser.add_argument("--allow-permission-probe", action="store_true")
    parser.add_argument("--actors-dir", default=None, help="каталог файлов настроек актёров вне репозитория")
    parser.add_argument("--as", dest="actors", action="append", default=[], help="метка актёра для прогона")
    parser.add_argument("--all-actors", action="store_true", help="прогнать всех объявленных актёров")
    parser.add_argument("--provision-actors", action="store_true", help="подготовить фикстуры актёров")
    parser.add_argument("--provision", action="store_true")
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--snapshot-timeout", type=int, default=900)
    arguments = parser.parse_args(argv)

    repo_root = Path(arguments.repo_root).expanduser().resolve()
    out = resolve_outside(
        Path(arguments.out) if arguments.out else Path.home() / ".config/testy/replay" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        repo_root,
        "--out",
    )
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    cases: list[dict[str, Any]] = []

    def incomplete(reason: str) -> int:
        """Печатает сводку несостоявшегося прогона и возвращает код возврата"""

        errors.append(reason)
        payload = {
            "status": "incomplete",
            "out": str(out),
            "mcp_profile": arguments.mcp_profile,
            "cases": [],
            "coverage": {
                "tools_total": 0,
                "declared": {"covered": [], "uncovered": []},
                "selected_declared": {"covered": [], "uncovered": []},
                "observed": {"covered": [], "uncovered": []},
                "scenarios": scenario_coverage(corpus=[], pairs=[]),
                "tool_calls": [],
                "argument_signatures": [],
                "outcomes": {},
            },
            "totals": {"mcp_calls": 0, "violations": 0, "skipped": 0, "failed": 0},
            "actors": {},
            "errors": errors,
        }
        (out / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False))
        return 1

    try:
        binding_path = resolve_outside(Path(arguments.binding), repo_root, "--binding")
        if not binding_path.is_file():
            raise ReplayError("binding_missing", f"Binding file not found: {binding_path}")
        binding = json.loads(binding_path.read_text(encoding="utf-8"))
        if arguments.allow_irreversible and not arguments.allow_write:
            raise ReplayError(
                IRREVERSIBLE_WRITE_BLOCKED,
                "--allow-irreversible needs --allow-write: authorization is granted in two steps",
            )
        catalog = load_catalog(repo_root, arguments.mcp_profile)
        if arguments.actors_dir:
            binding["actors_dir"] = str(resolve_outside(Path(arguments.actors_dir), repo_root, "--actors-dir"))
        actors = selected_actors(binding, requested=arguments.actors, every=arguments.all_actors)
        if actors:
            collisions = actor_collisions(binding, actors)
            if collisions:
                raise ReplayError(
                    ACTOR_COLLISION,
                    f"actors share one settings file: {', '.join(collisions)}; each actor needs its own account",
                )
            for label in actors:
                validate_actor_scope(binding, label)
        if arguments.provision_actors:
            if not actors:
                raise ReplayError(ACTOR_REQUIRED, "--provision-actors needs --as or --all-actors")
            for label in actors:
                provision_anchor(
                    binding_path=binding_path,
                    binding=binding,
                    repo_root=repo_root,
                    launch_mode=arguments.launch_mode,
                    out=out,
                    timeout=arguments.snapshot_timeout,
                    actor=label,
                    profile=arguments.mcp_profile,
                )
            return 0
        if arguments.provision:
            return provision_anchor(
                binding_path=binding_path,
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out,
                timeout=arguments.timeout,
                profile=arguments.mcp_profile,
            )
        if arguments.snapshot:
            if len(actors) > 1:
                raise ReplayError("selection_empty", "--snapshot takes at most one actor; pass a single --as")
            return snapshot_check(
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out,
                timeout=arguments.snapshot_timeout,
                actor=actors[0] if actors else None,
                profile=arguments.mcp_profile,
            )
        cases = load_cases(Path(arguments.cases))
        selected = select_cases(cases, stage=arguments.stage, only=arguments.case, groups=arguments.group)
        if not selected:
            raise ReplayError("selection_empty", "No case matches the requested selection")
        if any(case.get("group") == PERMISSION_GROUP for case in selected) and not actors:
            raise ReplayError(ACTOR_REQUIRED, "a permission phase needs --as or --all-actors")
        overlays: dict[str | None, dict[str, Any]] = {
            label: actor_overlay(binding, label) for label in (actors or [None])
        }
        scope_errors = write_scope_errors(binding=binding, cases=selected) if arguments.allow_write else []
        if scope_errors:
            raise ReplayError(WRITE_OUTSIDE_SANDBOX, "; ".join(scope_errors))
        preflight_result = preflight(
            repo_root=repo_root,
            launch_mode=arguments.launch_mode,
            out=out,
            timeout=arguments.timeout,
            model=binding.get("model"),
            catalog=catalog,
            declared=load_capabilities(repo_root),
            profile=arguments.mcp_profile,
        )
        attestations: dict[str, dict[str, Any]] = {}
        declared_labels = sorted((binding.get("actors") or {}).keys())
        shared_settings = set(actor_collisions(binding, declared_labels))
        for label in actors:
            attestations[label] = attest_actor(
                actor=label,
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out / label,
                timeout=arguments.timeout,
                distinct=label not in shared_settings,
                profile=arguments.mcp_profile,
            )
            if attestations[label]["status"] != "verified":
                raise ReplayError(
                    ACTOR_UNATTESTED,
                    f"actor {label!r} did not attest its own settings and project",
                )
        sandbox_before: dict[str | None, dict[str, Any]] = {}
        if arguments.allow_write and any(case.get("group") == WRITE_GROUP for case in selected):
            for key in actors or [None]:
                sandbox_before[key] = sandbox_snapshot(
                    binding=binding,
                    repo_root=repo_root,
                    launch_mode=arguments.launch_mode,
                    out=out,
                    name="sandbox_before",
                    timeout=arguments.snapshot_timeout,
                    actor=key,
                    profile=arguments.mcp_profile,
                )
    except ReplayError as error:
        return incomplete(f"{error.code}: {error.message}")
    except (json.JSONDecodeError, OSError) as error:
        return incomplete(f"binding_invalid: {error}")

    def report_dir(key: str | None) -> Path:
        """Возвращает каталог артефактов активного актёра"""

        return out / key if key else out

    def record_skip(case: dict[str, Any], reason: str, actor: str | None) -> dict[str, Any]:
        """Записывает отчёт пропущенного кейса вместе с его сценариями"""

        report = {
            "case_id": case["id"],
            "status": "skipped",
            "group": case.get("group"),
            "actor": actor,
            "reason": reason,
            "violations": [],
        }
        return write_report(report_dir(actor) / str(case["id"]), finalize_report(report, case=case))

    runs: list[tuple[str | None, dict[str, Any], dict[str, Any]]] = []
    write_stopped = False
    write_stop_reason = "write_phase_stopped"
    binding_invalidated = False
    for actor in actors or [None]:
        overlay = overlays[actor]
        outage_streak = 0
        outage_stopped = False
        for case in selected:
            if outage_stopped:
                runs.append((actor, case, record_skip(case, "upstream_outage", actor)))
                continue
            if case.get("group") == WRITE_GROUP and write_stopped:
                runs.append((actor, case, record_skip(case, write_stop_reason, actor)))
                continue
            try:
                report = case_report(
                    case=case,
                    repo_root=repo_root,
                    launch_mode=arguments.launch_mode,
                    binding=overlay,
                    catalog=catalog,
                    out=report_dir(actor),
                    timeout=arguments.timeout,
                    allow_write=arguments.allow_write,
                    allow_irreversible=arguments.allow_irreversible,
                    allow_permission_probe=arguments.allow_permission_probe,
                    actor=actor,
                    sandbox_parity=(
                        actor in sandbox_before if case.get("group") == WRITE_GROUP else None
                    ),
                    profile=arguments.mcp_profile,
                )
            except ReplayError as error:
                errors.append(f"{case['id']}: {error.code}: {error.message}")
                report = {
                    "case_id": case["id"],
                    "status": "failed",
                    "group": case.get("group"),
                    "actor": actor,
                    "violations": [error.code],
                    "reason": error.message,
                }
            runs.append((actor, case, report))
            if "restore_failed" in report.get("violations", []):
                write_stopped = True
            if SCRIPTED_WRITE in report.get("violations", []):
                write_stopped = True
                write_stop_reason = SCRIPTED_WRITE
                errors.append(
                    f"{case['id']}: {SCRIPTED_WRITE}: a write reached Testy through a script instead of "
                    "the MCP surface, so its target project cannot be verified; later write cases are skipped"
                )
            if WRITE_OUTSIDE_SANDBOX in report.get("violations", []):
                write_stopped = True
                errors.append(
                    f"{case['id']}: {WRITE_OUTSIDE_SANDBOX}: write calls addressed outside the sandbox: "
                    + json.dumps(report.get("outside_sandbox") or [], ensure_ascii=False)
                )
            if UNEXPECTED_WRITE_ALLOWED in report.get("violations", []):
                errors.append(
                    f"{case['id']}: {UNEXPECTED_WRITE_ALLOWED}: a write passed where a refusal was expected; "
                    f"the phase of actor {actor!r} stopped"
                )
                outage_stopped = True
                continue
            if report.get("irreversible"):
                write_stopped = True
                write_stop_reason = BINDING_INVALIDATED
                invalidate_binding(binding_path, binding, actor)
                binding_invalidated = True
                errors.append(
                    f"{case['id']}: irreversible write ran; the binding was invalidated and every later write case is skipped"
                )
            outage_streak = outage_streak + 1 if "upstream_outage" in report.get("violations", []) else 0
            if outage_streak >= 2:
                outage_stopped = True
                errors.append("upstream_outage: live calls stopped answering in two cases in a row; the run stopped")

    sandbox_after: dict[str | None, dict[str, Any]] = {}
    sandbox_drift = False
    for key, before in sandbox_before.items():
        try:
            after = sandbox_snapshot(
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out,
                name="sandbox_after",
                timeout=arguments.snapshot_timeout,
                actor=key,
                profile=arguments.mcp_profile,
            )
        except ReplayError as error:
            errors.append(f"{error.code}: {error.message}")
            continue
        sandbox_after[key] = after
        if strip_volatile(before) != strip_volatile(after):
            sandbox_drift = True
            errors.append("sandbox_drift: the sandbox does not match its state before the run")

    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = [
        (case, report) for _, case, report in runs
    ]
    reports: list[dict[str, Any]] = []
    for actor, case, report in runs:
        is_write = case.get("group") == WRITE_GROUP
        if sandbox_drift and is_write and SANDBOX_DRIFT not in report.get("violations", []):
            report.setdefault("violations", []).append(SANDBOX_DRIFT)
        parity = None
        if is_write:
            before = sandbox_before.get(actor)
            parity = before is not None and actor in sandbox_after and not sandbox_drift
        finalize_report(report, case=case, sandbox_parity=parity)
        reports.append(write_report(report_dir(actor) / str(report.get("case_id") or case["id"]), report))

    catalog_names = sorted(catalog)
    corpus_tools = {name for case in cases for name in case.get("tools", [])}
    selected_tools = {name for case in selected for name in case.get("tools", [])}
    observed_tools = {name for report in reports for name in (report.get("tools_used") or [])}
    invoked_tools = {name for report in reports for name in (report.get("tool_calls") or [])}
    signatures = {item for report in reports for item in (report.get("argument_signatures") or [])}
    totals = {
        "mcp_calls": sum(int(report.get("mcp_calls") or 0) for report in reports),
        "violations": sum(len(report.get("violations") or []) for report in reports),
        "skipped": sum(1 for report in reports if report.get("status") == "skipped"),
        "failed": sum(1 for report in reports if report.get("status") == "failed"),
    }
    status = "incomplete" if errors or totals["failed"] else "complete"
    payload = {
        "status": status,
        "out": str(out),
        "mcp_profile": arguments.mcp_profile,
        "launch_mode": arguments.launch_mode,
        "preflight": preflight_result,
        "upstream_drift": list(preflight_result.get("upstream_drift") or []),
        "cases": reports,
        "coverage": {
            "tools_total": len(catalog_names),
            "declared": {
                "covered": [name for name in catalog_names if name in corpus_tools],
                "uncovered": [name for name in catalog_names if name not in corpus_tools],
            },
            "selected_declared": {
                "covered": [name for name in catalog_names if name in selected_tools],
                "uncovered": [name for name in catalog_names if name not in selected_tools],
            },
            "observed": {
                "note": "tools actually invoked by the ran cases of this run; a partial selection leaves the rest uncovered",
                "covered": [name for name in catalog_names if name in observed_tools],
                "uncovered": [name for name in catalog_names if name not in observed_tools],
            },
            "scenarios": scenario_coverage(corpus=cases, pairs=pairs),
            "tool_calls": sorted(invoked_tools),
            "argument_signatures": sorted(signatures),
            "outcomes": outcome_totals(reports),
        },
        "actors": {
            label: {"attestation": attestation} for label, attestation in sorted(attestations.items())
        },
        "sandbox": {
            "before": sandbox_before.get(None) if None in sandbox_before else (sandbox_before or None),
            "after": sandbox_after.get(None) if None in sandbox_after else (sandbox_after or None),
            "binding_invalidated": binding_invalidated,
            "drift": sandbox_drift,
        },
        "totals": totals,
        "errors": errors,
    }
    (out / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if status == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
