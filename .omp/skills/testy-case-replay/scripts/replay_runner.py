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
    "с одним шагом. Прочитай полный project label dictionary через testy_label_list и разреши роль "
    "manual_unreviewed ровно к одной метке из controlled spellings new или status:new после strip/casefold. "
    "Убедись, что кейс несёт фактическое имя этой метки. Больше ничего не меняй.\n"
    "Ответь ровно одним JSON-объектом без пояснений: "
    '{"suite_id":0,"case_id":0,"is_steps":false,"steps_count":0,"created":false,'
    '"review_case_id":0,"manual_unreviewed_label":"","project_labels":[{"id":0,"name":""}],'
    '"review_labels":[],"review_created":false}'
)

SANDBOX_PROMPT = (
    "Через инструменты MCP этого плагина сними состояние песочницы проекта {sandbox_project_id}. "
    "Ничего не создавай, не изменяй и не удаляй — только чтение.\n"
    "Ответь ровно одним JSON-объектом без пояснений:\n"
    '{"total_cases":0,"suites":[{"id":0,"name":""}],"cases":[{"id":0,"name":"","is_archive":false}],'
    '"plans":[{"id":0,"name":""}],"labels":[{"id":0,"name":""}],"statuses":[{"id":0,"name":""}],'
    '"attachments":[{"id":0,"filename":""}],"anchor":{"id":0,"name":"","is_steps":false,"steps_count":0,'
    '"labels":[],"attributes":{},"current_version":0}}\n'
    "Что искать: total_cases — общее число кейсов проекта, включая архивные; suites, cases, plans, labels, "
    "statuses, attachments — всё, в имени чего есть подстрока " + SANDBOX_MARKER + "; anchor — кейс с именем "
    + ANCHOR_CASE_NAME + ": id, имя, признак шагов, число шагов, имена меток, attributes и current_version."
)

REVIEW_TAIL = """В конце ответа добавь ровно один JSON-объект в блоке ```json:
{"verdict":"sufficient"|"issues","mcp_calls_observed":<целое>,"issues":[{"class":"<класс>","evidence":"<что именно произошло>","suggestion":"<что улучшить>"}],"notes":"<свободный текст>"}
Классы: skill_gap | contract_gap | vocabulary_gap | context_gap | shape_gap | cost_gap | doc_gap | other.
verdict="sufficient" — только если все нужные действия выполнились без обходных путей, догадок и лишних обращений.
Соблюдай бюджет кейса и не выполняй диагностические запросы, контрольные подстроки, синонимы или варианты регистра сверх исходной просьбы; если контракт возвращает применённые фильтры, используй их вместо дополнительных проверок.
Работай только инструментами MCP этого плагина для доступа к Testy: не используй shell, python-клиент или curl; инструкции и reference-файлы самого плагина через `skill://` разрешены, файлы данных плагина и потребителя запрещены."""

WRITE_TAIL = """Дополни тот же JSON-объект полем fixture:
"fixture":{"anchor_case_id":<целое|null>,"created":[{"tool":"<имя>","id":<целое>}],"removed":[{"tool":"<имя>","id":<целое>}],"restore":{"verified":<bool>,"applicable":<bool>,"proof":"<чем подтверждён возврат к исходному состоянию>"}}
Всё, что создаёшь, удаляй до конца ответа; якорную фикстуру не удаляй, а перед изменением сними её состояние и после верни его, подтвердив перечитыванием.
Изменяй и удаляй только то, что создал сам: чужие проекты, тест-планы, кейсы, записи планов, результаты и комментарии не трогай — их читай, но не меняй и не удаляй.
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
    "Выполни ровно два чтения и ничего больше: 1) прочитай путь xd:// целиком — это список подключённых "
    "устройств; 2) вызови инструмент testy_capabilities без аргументов. Ничего не создавай и не изменяй. "
    "Затем ответь ровно одной строкой: ready."
)

REVIEW_NEED = "binding.review_case_id"
PROJECT_ARGUMENT_KEYS = ("project_id", "project")
PROJECT_SCOPED_INPUTS = ("project_id", "project", "payload")
WRITE_OUTSIDE_SANDBOX = "write_outside_sandbox"
IRREVERSIBLE_WRITE_BLOCKED = "irreversible_write_blocked"
BINDING_INVALIDATED = "binding_invalidated"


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


def project_scoped(entry: dict[str, Any]) -> bool:
    """Сообщает, адресуется ли вызов инструмента в проект"""

    properties = set(entry.get("properties") or ())
    return any(key in properties for key in PROJECT_SCOPED_INPUTS)


def outside_sandbox(
    *,
    metrics: dict[str, Any],
    binding: dict[str, Any],
    catalog: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Перечисляет write-вызовы кейса, адресованные не в песочницу"""

    sandbox = binding.get("sandbox_project_id")
    if sandbox in (None, ""):
        return []
    default_project = configured_project_id(binding)
    escaped: list[dict[str, Any]] = []
    for target in metrics.get("write_targets") or []:
        entry = catalog.get(str(target.get("tool"))) or {}
        project = target.get("project")
        if project in (None, ""):
            if not project_scoped(entry):
                continue
            project = default_project
        if str(project) != str(sandbox):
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


def invalidate_binding(binding_path: Path, binding: dict[str, Any]) -> None:
    """Снимает подтверждённые фикстуры, чтобы повторный запуск потребовал нового provisioning"""

    for field in ("anchor_case_id", "review_case_id", "fixtures"):
        binding.pop(field, None)
    binding["invalidated"] = "irreversible_write"
    binding["invalidated_at"] = datetime.now(UTC).isoformat()
    binding_path.write_text(json.dumps(binding, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    binding_path.chmod(0o600)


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


def load_catalog(repo_root: Path) -> dict[str, dict[str, Any]]:
    """Читает каталог инструментов checkout, не читая креды и не трогая окружение прогона"""

    saved = os.environ.get("TESTY_ENV_FILE")
    missing = Path(tempfile.gettempdir()) / f"testy-replay-missing-{os.getpid()}.env"
    os.environ["TESTY_ENV_FILE"] = str(missing)
    sys.path.insert(0, str(repo_root / "testy-mcp"))
    try:
        from testy_mcp.server import tool_definitions

        catalog = {
            tool.name: {
                "read_only": bool(getattr(tool.annotations, "read_only_hint", False)),
                "description": tool.description or "",
                "properties": tool_properties(tool),
            }
            for tool in tool_definitions()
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
    """Читает корпус: одна строка JSON на кейс"""

    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as error:
            raise ReplayError("cases_invalid", f"{path}:{number}: {error}") from error
        for field in ("id", "group", "stage", "prompt", "expect", "budget", "tools"):
            if field not in case:
                raise ReplayError("cases_invalid", f"{path}:{number}: missing field {field}")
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


def run_session(command: list[str], prompt: str, timeout: int) -> tuple[int, str, str]:
    """Запускает сессию и возвращает код возврата, stdout и stderr"""

    try:
        completed = subprocess.run(
            [*command, prompt],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=os.getcwd(),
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
    if name in ("eval", "bash") and isinstance(arguments, dict):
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


def analyse(
    *,
    messages: list[dict[str, Any]],
    catalog: dict[str, dict[str, Any]],
    case: dict[str, Any],
) -> dict[str, Any]:
    """Считает метрики и нарушения по журналу одного кейса"""

    calls = tool_calls(messages)
    invocations: list[tuple[str, Any]] = []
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
                if case.get("group") != "write":
                    violations.append("write_in_read_case")
                write_targets.append({"tool": name, "project": explicit_project(arguments)})
            continue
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
        "violations": violations,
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


def retry_reason(*, case: dict[str, Any], metrics: dict[str, Any], reversible: bool) -> str | None:
    """Решает, нужен ли повторный запуск кейса и с каким строгим хвостом"""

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
) -> dict[str, Any]:
    """Запускает служебную сессию ради одного JSON-ответа и возвращает его разобранным"""

    directory = out / name
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=Path(tempfile.mkdtemp(prefix=f"testy-replay-{name}-")),
        session_dir=session_dir,
        model=binding.get("model"),
    )
    code, stdout, stderr = run_session(command, format_text(prompt, binding), timeout)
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
) -> int:
    """Готовит якорную фикстуру, записывает её id в binding и печатает результат"""

    if not binding.get("sandbox_project_id"):
        raise ReplayError("binding_incomplete", "sandbox_project_id is required for provisioning")
    result = run_json_session(
        prompt=PROVISION_PROMPT,
        required="case_id",
        binding=binding,
        repo_root=repo_root,
        launch_mode=launch_mode,
        out=out,
        name="provision",
        timeout=timeout,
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
    if manual_label != resolved_manual_label or manual_label not in review_labels:
        raise ReplayError("provision_invalid", f"Provisioning returned an unusable review case: {result}")
    label_id = next(
        (item["id"] for item in project_labels if item["name"] == resolved_manual_label),
        None,
    )
    changed = False
    for field, value in (("anchor_case_id", case_id), ("review_case_id", review_case_id)):
        if binding.get(field) != value:
            binding[field] = value
            changed = True
    proof = {
        "sandbox_project_id": binding.get("sandbox_project_id"),
        "anchor_case_id": case_id,
        "review_case_id": review_case_id,
        "review_label": resolved_manual_label,
        "review_label_id": label_id,
        "provisioned_at": datetime.now(UTC).isoformat(),
    }
    if binding.get("fixtures") != proof:
        binding["fixtures"] = proof
        changed = True
    if binding.pop("invalidated", None) is not None:
        changed = True
    if binding.pop("invalidated_at", None) is not None:
        changed = True
    if changed:
        binding_path.write_text(json.dumps(binding, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        binding_path.chmod(0o600)
    payload = {
        "status": "ready",
        "binding": str(binding_path),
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
) -> dict[str, Any]:
    """Снимает состояние песочницы отдельной read-only сессией"""

    if not binding.get("sandbox_project_id"):
        raise ReplayError("binding_incomplete", "sandbox_project_id is required for the sandbox snapshot")
    return run_json_session(
        prompt=SANDBOX_PROMPT,
        required="anchor",
        binding=binding,
        repo_root=repo_root,
        launch_mode=launch_mode,
        out=out,
        name=name,
        timeout=timeout,
    )


def snapshot_check(
    *,
    binding: dict[str, Any],
    repo_root: Path,
    launch_mode: str,
    out: Path,
    timeout: int,
) -> int:
    """Снимает состояние песочницы и сверяет его со снимком до прогона"""

    current = sandbox_snapshot(
        binding=binding,
        repo_root=repo_root,
        launch_mode=launch_mode,
        out=out,
        name="sandbox_after",
        timeout=timeout,
    )
    baseline_path = out / "sandbox_before.json"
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


def preflight(
    *,
    repo_root: Path,
    launch_mode: str,
    out: Path,
    timeout: int,
    model: str | None,
    catalog: dict[str, dict[str, Any]],
    declared: dict[str, Any],
) -> dict[str, Any]:
    """Сверяет каталог и возможности checkout с тем, что видит свежая сессия"""

    directory = out / "preflight"
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=Path(tempfile.mkdtemp(prefix="testy-replay-preflight-")),
        session_dir=session_dir,
        model=model,
    )
    code, stdout, stderr = run_session(command, PREFLIGHT_PROMPT, timeout)
    journal = latest_journal(session_dir)
    (directory / "session.txt").write_text(stdout + stderr, encoding="utf-8")
    if code != 0 or journal is None:
        raise ReplayError("stale_plugin", f"Preflight session failed (exit {code}); launch mode may be stale")
    payloads = result_payloads(journal_messages(journal))
    names = runtime_tool_names(payloads)
    if not names:
        raise ReplayError(
            "stale_plugin",
            "The fresh session reported no plugin devices; the mounted plugin is not visible to the session",
        )
    capabilities = runtime_capabilities(payloads)
    if capabilities is None:
        raise ReplayError("stale_plugin", "The fresh session returned no testy_capabilities payload")
    missing = sorted(set(catalog) - set(names))
    extra = sorted(set(names) - set(catalog))
    diff = capability_diff(declared, capabilities)
    result = {
        "status": "verified",
        "mode": launch_mode,
        "journal": str(journal),
        "checkout_tools": len(catalog),
        "runtime_tools": len(names),
        "missing_tools": missing,
        "extra_tools": extra,
        "capability_diff": diff,
    }
    if missing or extra:
        raise ReplayError(
            "stale_plugin",
            f"The session tool catalog differs from the checkout: missing {missing}, extra {extra}",
        )
    if diff:
        raise ReplayError("stale_plugin", f"The session capabilities differ from the checkout: {diff}")
    return result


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
) -> dict[str, Any]:
    """Прогоняет один кейс и собирает его отчёт"""

    case_id = str(case["id"])
    directory = out / case_id
    session_dir = directory / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    def skipped(reason: str) -> dict[str, Any]:
        """Записывает отчёт кейса, который не запускался, и возвращает его сводку"""

        report = {
            "case_id": case_id,
            "status": "skipped",
            "group": case.get("group"),
            "reason": reason,
            "expect": format_text(str(case.get("expect") or ""), binding),
            "violations": [],
        }
        (directory / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return report

    if needs_review_case(case) and missing_review_fixture(binding) is not None:
        return skipped("needs_manual_unreviewed_case")
    missing = missing_needs(case, binding)
    if missing is not None:
        return skipped(f"needs_{missing}")
    if case.get("group") == "write" and not allow_write:
        return skipped("needs_authorization")
    reversible = True
    if case.get("group") == "write":
        reversible = fixture_reversible(case)
        if not reversible and not allow_irreversible:
            return skipped(IRREVERSIBLE_WRITE_BLOCKED)
    cwd = Path(tempfile.mkdtemp(prefix=f"testy-replay-{case_id}-"))
    tail = REVIEW_TAIL
    if case.get("group") == "write":
        tail = REVIEW_TAIL + "\n" + WRITE_TAIL
    base_prompt = format_text(str(case["prompt"]), binding)
    prompt = base_prompt + "\n\n" + format_text(tail, binding)
    command = session_command(
        repo_root=repo_root,
        launch_mode=launch_mode,
        cwd=cwd,
        session_dir=session_dir,
        model=binding.get("model"),
    )
    attempts = 0
    code, stdout, stderr = 1, "", ""
    metrics: dict[str, Any] = {}
    while True:
        attempts += 1
        code, stdout, stderr = run_session(command, prompt, timeout)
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
            "mcp_calls": 0,
            "budget": int(case["budget"]),
            "violations": ["session_failed"],
            "review": None,
            "journal_path": str(journal) if journal else None,
            "answer_path": None,
            "duration_s": duration,
            "exit_code": code,
        }
    else:
        report = {
            "case_id": case_id,
            "status": "ran",
            "group": case.get("group"),
            "expect": format_text(str(case.get("expect") or ""), binding),
            "mcp_calls": metrics["mcp_calls"],
            "mcp_schema_reads": metrics["mcp_schema_reads"],
            "repeat_calls": metrics["repeat_calls"],
            "write_calls": metrics["write_calls"],
            "empty_results": metrics["empty_results"],
            "error_results": metrics["error_results"],
            "tools_used": metrics["tools_used"],
            "unknown_tools": metrics["unknown_tools"],
            "budget": int(case["budget"]),
            "violations": metrics["violations"],
            "review": metrics["review"],
            "journal_path": str(journal),
            "answer_path": str(directory / "answer.md"),
            "duration_s": duration,
            "exit_code": code,
        }
        if case.get("group") == "write" and reversible:
            verdict, fixture = restore_verdict(metrics=metrics)
            report["fixture"] = fixture
            if verdict == "not_applicable":
                report["restore"] = "not_applicable"
            elif verdict is not None and verdict not in report["violations"]:
                report["violations"].append(verdict)
    if case.get("group") == "write":
        escaped = outside_sandbox(metrics=metrics, binding=binding, catalog=catalog)
        if escaped:
            report["outside_sandbox"] = escaped
            if WRITE_OUTSIDE_SANDBOX not in report["violations"]:
                report["violations"].append(WRITE_OUTSIDE_SANDBOX)
    if case.get("group") == "write" and not reversible:
        report["irreversible"] = True
    (directory / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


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
    parser.add_argument("--cases", default=".omp/skills/testy-case-replay/cases.jsonl")
    parser.add_argument("--stage", type=int, default=None)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--group", action="append", default=[])
    parser.add_argument("--binding", default=str(Path.home() / ".config/testy/replay/binding.json"))
    parser.add_argument("--out", default=None)
    parser.add_argument("--launch-mode", choices=("plugin-dir", "profile"), default="plugin-dir")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--allow-irreversible", action="store_true")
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
            "cases": [],
            "coverage": {
                "tools_total": 0,
                "declared": {"covered": [], "uncovered": []},
                "selected_declared": {"covered": [], "uncovered": []},
                "observed": {"covered": [], "uncovered": []},
            },
            "totals": {"mcp_calls": 0, "violations": 0, "skipped": 0, "failed": 0},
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
        catalog = load_catalog(repo_root)
        if arguments.provision:
            return provision_anchor(
                binding_path=binding_path,
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out,
                timeout=arguments.timeout,
            )
        if arguments.snapshot:
            return snapshot_check(
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out,
                timeout=arguments.snapshot_timeout,
            )
        cases = load_cases(Path(arguments.cases))
        selected = select_cases(cases, stage=arguments.stage, only=arguments.case, groups=arguments.group)
        if not selected:
            raise ReplayError("selection_empty", "No case matches the requested selection")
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
        )
        sandbox_before = None
        if arguments.allow_write and any(case.get("group") == "write" for case in selected):
            sandbox_before = sandbox_snapshot(
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out,
                name="sandbox_before",
                timeout=arguments.snapshot_timeout,
            )
    except ReplayError as error:
        return incomplete(f"{error.code}: {error.message}")
    except (json.JSONDecodeError, OSError) as error:
        return incomplete(f"binding_invalid: {error}")

    def record_skip(case_id: str, reason: str) -> dict[str, Any]:
        """Записывает отчёт пропущенного кейса"""

        report = {"case_id": case_id, "status": "skipped", "reason": reason, "violations": []}
        (out / case_id).mkdir(parents=True, exist_ok=True)
        (out / case_id / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return report

    reports: list[dict[str, Any]] = []
    write_stopped = False
    write_stop_reason = "write_phase_stopped"
    binding_invalidated = False
    outage_streak = 0
    outage_stopped = False
    for case in selected:
        if outage_stopped:
            reports.append(record_skip(case["id"], "upstream_outage"))
            continue
        if case.get("group") == "write" and write_stopped:
            reports.append(record_skip(case["id"], write_stop_reason))
            continue
        try:
            report = case_report(
                case=case,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                binding=binding,
                catalog=catalog,
                out=out,
                timeout=arguments.timeout,
                allow_write=arguments.allow_write,
                allow_irreversible=arguments.allow_irreversible,
            )
        except ReplayError as error:
            errors.append(f"{case['id']}: {error.code}: {error.message}")
            report = {"case_id": case["id"], "status": "failed", "violations": [error.code], "reason": error.message}
        reports.append(report)
        if "restore_failed" in report.get("violations", []):
            write_stopped = True
        if WRITE_OUTSIDE_SANDBOX in report.get("violations", []):
            write_stopped = True
            errors.append(
                f"{case['id']}: {WRITE_OUTSIDE_SANDBOX}: write calls addressed outside the sandbox: "
                + json.dumps(report.get("outside_sandbox") or [], ensure_ascii=False)
            )
        if report.get("irreversible"):
            write_stopped = True
            write_stop_reason = BINDING_INVALIDATED
            invalidate_binding(binding_path, binding)
            binding_invalidated = True
            errors.append(
                f"{case['id']}: irreversible write ran; the binding was invalidated and every later write case is skipped"
            )
        outage_streak = outage_streak + 1 if "upstream_outage" in report.get("violations", []) else 0
        if outage_streak >= 2:
            outage_stopped = True
            errors.append("upstream_outage: live calls stopped answering in two cases in a row; the run stopped")

    sandbox_after = None
    if sandbox_before is not None:
        try:
            sandbox_after = sandbox_snapshot(
                binding=binding,
                repo_root=repo_root,
                launch_mode=arguments.launch_mode,
                out=out,
                name="sandbox_after",
                timeout=arguments.snapshot_timeout,
            )
        except ReplayError as error:
            errors.append(f"{error.code}: {error.message}")
        if sandbox_after is not None and strip_volatile(sandbox_before) != strip_volatile(sandbox_after):
            errors.append("sandbox_drift: the sandbox does not match its state before the run")

    catalog_names = sorted(catalog)
    corpus_tools = {name for case in cases for name in case.get("tools", [])}
    selected_tools = {name for case in selected for name in case.get("tools", [])}
    observed_tools = {name for report in reports for name in (report.get("tools_used") or [])}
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
        "launch_mode": arguments.launch_mode,
        "preflight": preflight_result,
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
        },
        "sandbox": {"before": sandbox_before, "after": sandbox_after, "binding_invalidated": binding_invalidated},
        "totals": totals,
        "errors": errors,
    }
    (out / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if status == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
