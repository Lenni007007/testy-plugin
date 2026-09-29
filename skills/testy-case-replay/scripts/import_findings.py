#!/usr/bin/env python3
"""Импортирует feedback bundle в replay-корпус по подписанному человеком worksheet.

Скрипт работает в две фазы, как ``classify_scenarios.py``. Первая фаза читает bundle
из issue и офлайн-каталог checkout, отвергает неизвестные ключи и инструменты и печатает
pipe-worksheet вне репозитория. Репозиторий меняется только во второй фазе и только по
подписанному человеком файлу решений:

* bundle описывает наблюдение, но не воспроизведение: ``domain``, ``prompt``, ``expect``,
  ``budget``, ``stage``, ``empty_guard`` и ``needs`` заполняет maintainer;
* read-only finding превращается в read-пару кейс/сценарий;
* мутирующий finding не попадает в ``cases.jsonl`` целиком: read-половина строится на
  инструменте чтения того же домена, а write-половина остаётся human-owned черновиком
  в ``write-imports.jsonl`` с вопросами, на которые машина отвечать не вправе.

Форму и ссылки корпуса не проверяем заново: это делают ``corpus_gate.load_cases``,
``corpus_gate.shape_errors``, ``corpus_gate.corpus_errors`` и ``corpus_gate.scenario_report``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any


SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import classify_scenarios as cs  # noqa: E402
import corpus_gate as cg  # noqa: E402
import replay_runner as rr  # noqa: E402


SCHEMA_VERSION = 1
COLLECTOR = "omp-extension"
BUNDLE_FIELDS = (
    "schema_version",
    "collector",
    "plugin_version",
    "package_version",
    "runtime",
    "os",
    "arch",
    "findings",
)
BUNDLE_REQUIRED = tuple(name for name in BUNDLE_FIELDS if name != "package_version")
FINDING_FIELDS = (
    "finding_id",
    "class",
    "pattern",
    "tool",
    "arg_names",
    "outcome_codes",
    "calls",
    "extra_calls",
    "sessions",
)

# Единственный источник этих наборов — core.ts расширения feedback: класс берётся из
# существующей таксономии replay_standard, коды — из закрытого списка исходов вызова.
PATTERN_CLASS = {
    "repeat_call": "contract_gap",
    "retry_after_error": "contract_gap",
    "validation_loop": "doc_gap",
    "capability_probe_loop": "context_gap",
    "pagination_excess": "cost_gap",
    "fallback_suspected": "skill_gap",
}
FINDING_CLASSES = frozenset(PATTERN_CLASS.values())
OUTCOME_CODES = frozenset(
    {
        "ok",
        "error",
        "tool_error",
        "validation_error",
        "authentication_error",
        "permission_denied",
        "not_found",
        "method_not_allowed",
        "conflict",
        "rate_limited",
        "upstream_error",
        "unsupported",
        "configuration_error",
        "verification_failed",
        "ambiguous",
        "project_change_forbidden",
    }
)

WORKSHEET_COLUMNS = (
    "finding_id",
    "class",
    "tool",
    "pattern",
    "domain",
    "decision",
    "prompt",
    "expect",
    "budget",
    "stage",
    "empty_guard",
    "needs",
    "sign",
)
SCRIPT_OWNED_COLUMNS = WORKSHEET_COLUMNS[:4]
WORKSHEET_HEADER = "| " + " | ".join(WORKSHEET_COLUMNS) + " |"
WORKSHEET_SEPARATOR = "| " + " | ".join("---" for _ in WORKSHEET_COLUMNS) + " |"

DECISION_ACCEPT = "accept"
DECISION_REJECT_NOT_REPRODUCED = "reject:not_reproduced"
DECISION_REJECT_OUTSIDE_SCOPE = "reject:outside_scope"
DECISION_REJECT_DUPLICATE = "reject:duplicate_of:"
REJECT_DECISIONS = (DECISION_REJECT_NOT_REPRODUCED, DECISION_REJECT_OUTSIDE_SCOPE)
SANDBOX_NEED = "binding.sandbox_project_id"
READBACK_SUFFIXES = ("get", "list")
CASES_SOURCE_PATH = "skills/testy-case-replay/cases.jsonl"
SCENARIO_KIND = "operation"
SCENARIO_ACTOR = "member"
FINDING_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,127}$")
PROMPT_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
# Вопросы write-половины: fixture.reversible и fixture.restore — человеческое суждение,
# поэтому черновик не выдаёт себя за закрытый кейс.
BLOCKING_QUESTIONS = (
    "Как подтвердить возврат состояния, если роль песочницы не может удалить созданный объект?",
    "Нужен ли этому кейсу binding.anchor_case_id, или объект создаётся и удаляется автономно?",
    "Какие fixture.reversible и fixture.restore верны для этого инструмента и что доказывает возврат песочницы?",
    "Какую строку write-сценария добавить в business_scenarios.jsonl, чтобы ссылка replay_cases не осталась односторонней?",
)


# ---------------------------------------------------------------------------
# Закрытая схема bundle
# ---------------------------------------------------------------------------


def is_integer(value: Any) -> bool:
    """Отличает целое число от bool, который тоже является int"""

    return isinstance(value, int) and not isinstance(value, bool)


def is_nonempty_string(value: Any) -> bool:
    """Проверяет непустую скалярную строку"""

    return isinstance(value, str) and bool(value.strip())


def validate_finding(finding: Any, index: int) -> None:
    """Проверяет закрытую схему одного finding, не читая значений аргументов"""

    label = f"findings[{index}]"
    if not isinstance(finding, dict):
        raise rr.ReplayError("bundle_invalid", f"{label}: a finding must be a JSON object")
    unknown = sorted(set(finding) - set(FINDING_FIELDS))
    if unknown:
        raise rr.ReplayError("bundle_invalid", f"{label}: unknown finding keys: {', '.join(unknown)}")
    missing = [name for name in FINDING_FIELDS if name not in finding]
    if missing:
        raise rr.ReplayError("bundle_invalid", f"{label}: missing finding keys: {', '.join(missing)}")
    for name in ("finding_id", "tool", "class", "pattern"):
        if not is_nonempty_string(finding[name]):
            raise rr.ReplayError("bundle_invalid", f"{label}: {name} must be a non-empty string")
    if not FINDING_ID_PATTERN.fullmatch(finding["finding_id"]):
        raise rr.ReplayError("bundle_invalid", f"{label}: finding_id is not a safe canonical identifier")
    if finding["class"] not in FINDING_CLASSES:
        raise rr.ReplayError(
            "bundle_invalid",
            f"{label}: class must be one of {', '.join(sorted(FINDING_CLASSES))}",
        )
    if finding["pattern"] not in PATTERN_CLASS:
        raise rr.ReplayError(
            "bundle_invalid",
            f"{label}: pattern must be one of {', '.join(sorted(PATTERN_CLASS))}",
        )
    if finding["class"] != PATTERN_CLASS[finding["pattern"]]:
        raise rr.ReplayError("bundle_invalid", f"{label}: class does not match pattern")
    arg_names = finding["arg_names"]
    if not isinstance(arg_names, list) or not all(is_nonempty_string(item) for item in arg_names):
        raise rr.ReplayError("bundle_invalid", f"{label}: arg_names must be a list of non-empty strings")
    if len(set(arg_names)) != len(arg_names):
        raise rr.ReplayError("bundle_invalid", f"{label}: arg_names must not repeat values")
    outcomes = finding["outcome_codes"]
    if not isinstance(outcomes, dict):
        raise rr.ReplayError("bundle_invalid", f"{label}: outcome_codes must be an object")
    unknown_codes = sorted(name for name in outcomes if name not in OUTCOME_CODES)
    if unknown_codes:
        raise rr.ReplayError("bundle_invalid", f"{label}: unknown outcome codes: {', '.join(unknown_codes)}")
    for name, value in outcomes.items():
        if not is_integer(value) or value < 0:
            raise rr.ReplayError(
                "bundle_invalid",
                f"{label}: outcome_codes[{name}] must be a non-negative integer",
            )
    for name in ("calls", "extra_calls", "sessions"):
        value = finding[name]
        if not is_integer(value) or value < 0:
            raise rr.ReplayError("bundle_invalid", f"{label}: {name} must be a non-negative integer")
    if finding["calls"] < 1:
        raise rr.ReplayError("bundle_invalid", f"{label}: calls must be at least 1")
    if finding["extra_calls"] > finding["calls"]:
        raise rr.ReplayError("bundle_invalid", f"{label}: extra_calls must not exceed calls")


def load_bundle(path: Path) -> dict[str, Any]:
    """Читает bundle и проверяет закрытую схему без единой записи в репозиторий"""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise rr.ReplayError("bundle_invalid", f"{path}: cannot read the feedback bundle: {error}") from error
    if not isinstance(payload, dict):
        raise rr.ReplayError("bundle_invalid", f"{path}: the bundle must be a JSON object")
    if set(payload) == {"bundle", "issue_url"}:
        if not isinstance(payload["bundle"], dict) or not is_nonempty_string(payload["issue_url"]):
            raise rr.ReplayError("bundle_invalid", f"{path}: invalid last-report wrapper")
        payload = payload["bundle"]
    unknown = sorted(set(payload) - set(BUNDLE_FIELDS))
    if unknown:
        raise rr.ReplayError("bundle_invalid", f"{path}: unknown bundle keys: {', '.join(unknown)}")
    missing = [name for name in BUNDLE_REQUIRED if name not in payload]
    if missing:
        raise rr.ReplayError("bundle_invalid", f"{path}: missing bundle keys: {', '.join(missing)}")
    if not is_integer(payload["schema_version"]) or payload["schema_version"] != SCHEMA_VERSION:
        raise rr.ReplayError("bundle_invalid", f"{path}: schema_version must be {SCHEMA_VERSION}")
    if payload["collector"] != COLLECTOR:
        raise rr.ReplayError("bundle_invalid", f"{path}: collector must be {COLLECTOR!r}")
    for name in ("plugin_version", "runtime", "os", "arch"):
        if not is_nonempty_string(payload[name]):
            raise rr.ReplayError("bundle_invalid", f"{path}: {name} must be a non-empty string")
    if "package_version" in payload and not is_nonempty_string(payload["package_version"]):
        raise rr.ReplayError("bundle_invalid", f"{path}: package_version must be a non-empty string")
    findings = payload["findings"]
    if not isinstance(findings, list) or not findings:
        raise rr.ReplayError("bundle_invalid", f"{path}: findings must be a non-empty list")
    seen_ids: set[str] = set()
    for index, finding in enumerate(findings):
        validate_finding(finding, index)
        finding_id = finding["finding_id"]
        if finding_id in seen_ids:
            raise rr.ReplayError("bundle_invalid", f"duplicate finding_id: {finding_id}")
        seen_ids.add(finding_id)
    return payload


# ---------------------------------------------------------------------------
# Worksheet
# ---------------------------------------------------------------------------


def render_worksheet(findings: list[dict[str, Any]]) -> str:
    """Рендерит pipe-worksheet: первые четыре колонки заполняет скрипт, остальные человек"""

    lines = [
        "# Импорт findings из feedback bundle",
        "",
        f"Findings: {len(findings)}. Первые четыре колонки заполнены скриптом и сверяются на `--decisions`.",
        "",
        "Человек заполняет `domain` (ключ классификатора сценариев), `prompt`, `expect`,",
        "`budget` (целое не меньше 1), `stage` (1, 2 или 3), `empty_guard` (`true` или `false`),",
        "`needs` (`binding.<поле>`, несколько значений — через запятую), `decision` и `sign`.",
        "",
        "`decision`: пусто — pending; `accept`; `reject:duplicate_of:<scenario id>`;",
        "`reject:not_reproduced`; `reject:outside_scope`. Непустое решение требует подписи,",
        "а подпись с префиксом `script:` не принимается: решение подписывает человек.",
        "",
        WORKSHEET_HEADER,
        WORKSHEET_SEPARATOR,
    ]
    for finding in findings:
        cells = [str(finding[name]) for name in SCRIPT_OWNED_COLUMNS]
        lines.append("| " + " | ".join(cells + [""] * (len(WORKSHEET_COLUMNS) - len(cells))) + " |")
    lines.append("")
    return "\n".join(lines)


def parse_worksheet(path: Path) -> list[dict[str, str]]:
    """Читает подписанный worksheet, отвергая поломанные строки вместо догадок"""

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise rr.ReplayError("decisions_invalid", f"{path}: cannot read the worksheet: {error}") from error
    rows: list[dict[str, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) != len(WORKSHEET_COLUMNS):
            raise rr.ReplayError(
                "decisions_invalid",
                f"{path}:{number}: a decision row needs exactly {len(WORKSHEET_COLUMNS)} columns",
            )
        if cells[0] == WORKSHEET_COLUMNS[0]:
            if cells != list(WORKSHEET_COLUMNS):
                raise rr.ReplayError("decisions_invalid", f"{path}:{number}: the header must be {WORKSHEET_HEADER}")
            continue
        if all(cell and set(cell) <= {"-"} for cell in cells):
            continue
        rows.append(dict(zip(WORKSHEET_COLUMNS, cells)))
    if not rows:
        raise rr.ReplayError("decisions_invalid", f"{path}: no decision rows found")
    return rows


# ---------------------------------------------------------------------------
# Поля, которые заполняет человек
# ---------------------------------------------------------------------------


def parse_needs(value: str) -> list[str]:
    """Разбирает needs: пусто, одно binding.<поле> или несколько значений через запятую"""

    text = value.strip()
    if not text:
        return []
    names: list[str] = []
    for item in text.split(","):
        name = item.strip()
        if not name:
            raise rr.ReplayError("decisions_invalid", "needs must not contain an empty entry")
        if not name.startswith("binding."):
            raise rr.ReplayError("decisions_invalid", f"needs entry {name!r} must name a binding field")
        if name[len("binding.") :] not in rr.PLACEHOLDERS:
            raise rr.ReplayError("decisions_invalid", f"needs entry {name!r} names an unknown binding field")
        if name not in names:
            names.append(name)
    return names


def parse_budget(value: str) -> int:
    """Читает бюджет кейса как положительное целое"""

    text = value.strip()
    if not text.isdigit() or int(text) < 1:
        raise rr.ReplayError("decisions_invalid", f"budget must be a positive integer, got {value!r}")
    return int(text)


def parse_stage(value: str) -> int:
    """Читает этап прогона из закрытого набора 1, 2, 3"""

    text = value.strip()
    if text not in {"1", "2", "3"}:
        raise rr.ReplayError("decisions_invalid", f"stage must be one of 1, 2, 3, got {value!r}")
    return int(text)


def parse_empty_guard(value: str) -> bool:
    """Читает признак проверки пустого ответа"""

    text = value.strip()
    if text not in {"true", "false"}:
        raise rr.ReplayError("decisions_invalid", f"empty_guard must be true or false, got {value!r}")
    return text == "true"


def is_read_only(entry: Any) -> bool:
    """Читает подсказку каталога: отсутствие read_only означает запись"""

    return bool(isinstance(entry, dict) and entry.get("read_only") is True)


def readback_tool(domain: str, catalog: dict[str, dict[str, Any]]) -> str | None:
    """Ищет инструмент чтения доменного кластера: сначала _get, затем _list"""

    cluster = cs.DOMAIN_TO_CLUSTER.get(domain, domain)
    for suffix in READBACK_SUFFIXES:
        candidate = f"testy_{cluster}_{suffix}"
        if candidate in catalog:
            return candidate
    return None


# ---------------------------------------------------------------------------
# Строки корпуса
# ---------------------------------------------------------------------------


def read_case_row(
    *,
    case_id: str,
    scenario_id: str,
    tool: str,
    stage: int,
    prompt: str,
    expect: str,
    budget: int,
    empty_guard: bool,
    needs: list[str],
) -> dict[str, Any]:
    """Собирает read-кейс принятого finding"""

    case: dict[str, Any] = {
        "id": case_id,
        "group": rr.READ_GROUP,
        "stage": stage,
        "prompt": prompt,
        "expect": expect,
        "budget": budget,
        "empty_guard": empty_guard,
        "tools": [tool],
        "scenarios": [scenario_id],
    }
    if needs:
        case["needs"] = needs[0] if len(needs) == 1 else list(needs)
    return case


def read_scenario_row(*, case_id: str, scenario_id: str, domain: str, tool: str) -> dict[str, Any]:
    """Собирает сценарий read-половины с двусторонней ссылкой на кейс"""

    return {
        "id": scenario_id,
        "title": f"Replay: {case_id}",
        "domain": domain,
        "kind": SCENARIO_KIND,
        "status": "unreviewed",
        "actors": [SCENARIO_ACTOR],
        "sources": [{"type": "plugin_path", "path": CASES_SOURCE_PATH, "symbol": case_id}],
        "tools": [tool],
        "replay_cases": [case_id],
        "unit_tests": [],
        "required_evidence": [rr.GROUP_EVIDENCE[rr.READ_GROUP]],
    }


def write_draft_row(
    *,
    case_id: str,
    scenario_id: str,
    tool: str,
    stage: int,
    prompt: str,
    expect: str,
    budget: int,
    empty_guard: bool,
    needs: list[str],
) -> dict[str, Any]:
    """Собирает human-owned черновик write-половины: fixture человек решает сам"""

    draft_needs = [SANDBOX_NEED] + [name for name in needs if name != SANDBOX_NEED]
    return {
        "id": case_id,
        "group": rr.WRITE_GROUP,
        "stage": stage,
        "prompt": prompt,
        "expect": expect,
        "budget": budget,
        "empty_guard": empty_guard,
        "tools": [tool],
        "scenarios": [scenario_id],
        "required_evidence": [rr.GROUP_EVIDENCE[rr.WRITE_GROUP]],
        "needs": draft_needs,
        "blocking_questions": list(BLOCKING_QUESTIONS),
        "fixture": None,
    }


def accepted_entry(
    *,
    row: dict[str, str],
    finding: dict[str, Any],
    catalog: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Строит read-половину и черновик write-половины для принятого решения"""

    identifier = str(finding["finding_id"])
    prompt = row["prompt"]
    expect = row["expect"]
    if not prompt.strip() or not expect.strip():
        raise rr.ReplayError("prompt_required", f"{identifier}: prompt and expect must be filled in before apply")
    for column, value in (("prompt", prompt), ("expect", expect)):
        if "|" in value or "\n" in value or "\r" in value:
            raise rr.ReplayError(
                "decisions_invalid",
                f"{identifier}: {column} must not contain a pipe or a line break",
            )
    unknown_placeholders = sorted({name for name in PROMPT_PLACEHOLDER.findall(prompt) if name not in rr.PLACEHOLDERS})
    if unknown_placeholders:
        raise rr.ReplayError(
            "decisions_invalid",
            f"{identifier}: unknown prompt placeholders: {', '.join(unknown_placeholders)}",
        )
    domain = row["domain"].strip()
    if domain not in cs.DOMAIN_TO_CLUSTER:
        raise rr.ReplayError("decisions_invalid", f"{identifier}: domain {domain!r} is not a scenario domain")
    stage = parse_stage(row["stage"])
    budget = parse_budget(row["budget"])
    empty_guard = parse_empty_guard(row["empty_guard"])
    needs = parse_needs(row["needs"])
    tool = str(finding["tool"])
    case_id = f"finding-{identifier}"
    scenario_id = f"replay-{case_id}"
    mutating = not is_read_only(catalog.get(tool))
    entry: dict[str, Any] = {
        "case_id": case_id,
        "scenario_id": scenario_id,
        "tool": tool,
        "mutating": mutating,
        "case": None,
        "scenario": None,
        "draft": None,
    }
    read_tool = readback_tool(domain, catalog) if mutating else tool
    if read_tool is not None:
        entry["case"] = read_case_row(
            case_id=case_id,
            scenario_id=scenario_id,
            tool=read_tool,
            stage=stage,
            prompt=prompt,
            expect=expect,
            budget=budget,
            empty_guard=empty_guard,
            needs=needs,
        )
        entry["scenario"] = read_scenario_row(
            case_id=case_id,
            scenario_id=scenario_id,
            domain=domain,
            tool=read_tool,
        )
    if mutating:
        entry["draft"] = write_draft_row(
            case_id=case_id,
            scenario_id=scenario_id,
            tool=tool,
            stage=stage,
            prompt=prompt,
            expect=expect,
            budget=budget,
            empty_guard=empty_guard,
            needs=needs,
        )
    return entry


# ---------------------------------------------------------------------------
# Решения
# ---------------------------------------------------------------------------


def parse_decision(decision: str, identifier: str, scenario_ids: set[str] | None = None) -> str:
    """Разбирает закрытый словарь решений и проверяет duplicate target"""

    if decision == DECISION_ACCEPT:
        return "accept"
    if decision in REJECT_DECISIONS:
        return "reject"
    if decision.startswith(DECISION_REJECT_DUPLICATE):
        target = decision[len(DECISION_REJECT_DUPLICATE) :].strip()
        if not target:
            raise rr.ReplayError("decisions_invalid", f"{identifier}: {DECISION_REJECT_DUPLICATE} needs a scenario id")
        if scenario_ids is not None and target not in scenario_ids:
            raise rr.ReplayError("decisions_invalid", f"{identifier}: duplicate target {target!r} is unknown")
        return "reject"
    raise rr.ReplayError("decisions_invalid", f"{identifier}: unknown decision {decision!r}")


def apply_decisions(
    *,
    worksheet_rows: list[dict[str, str]],
    findings: list[dict[str, Any]],
    catalog: dict[str, dict[str, Any]],
    scenario_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Переводит подписанные решения в строки корпуса, не меняя ни одного файла"""

    by_id = {str(finding["finding_id"]): finding for finding in findings}
    seen: set[str] = set()
    accepted: list[dict[str, Any]] = []
    rejects: list[dict[str, str]] = []
    pending = 0
    for row in worksheet_rows:
        identifier = row["finding_id"]
        if not identifier:
            raise rr.ReplayError("decisions_invalid", "a decision row needs a finding_id")
        if identifier in seen:
            raise rr.ReplayError("decisions_invalid", f"{identifier}: a finding appears twice in the worksheet")
        seen.add(identifier)
        finding = by_id.get(identifier)
        if finding is None:
            raise rr.ReplayError("decisions_invalid", f"unknown finding id {identifier!r}")
        mismatch = [name for name in SCRIPT_OWNED_COLUMNS if row[name] != str(finding[name])]
        if mismatch:
            raise rr.ReplayError(
                "decisions_invalid",
                f"{identifier}: worksheet columns {', '.join(mismatch)} do not match the bundle",
            )
        decision = row["decision"]
        if not decision:
            pending += 1
            continue
        sign = row["sign"]
        if not sign:
            raise rr.ReplayError("decisions_invalid", f"{identifier}: a non-empty decision needs a human signature")
        if sign.startswith(cs.SCRIPT_AUTHOR_PREFIX):
            raise rr.ReplayError("decisions_invalid", f"{identifier}: a script author is not a human signature")
        if parse_decision(decision, identifier, scenario_ids) == "reject":
            rejects.append({"finding_id": identifier, "decision": decision})
            continue
        accepted.append(accepted_entry(row=row, finding=finding, catalog=catalog))
    return {"accepted": accepted, "rejects": rejects, "pending": pending}


# ---------------------------------------------------------------------------
# Смерженный корпус
# ---------------------------------------------------------------------------


def merge_corpus(
    *,
    accepted: list[dict[str, Any]],
    cases_path: Path,
    scenarios_path: Path,
    catalog: dict[str, dict[str, Any]],
    repo_root: Path,
) -> dict[str, Any]:
    """Проверяет смерженные в памяти строки и возвращает их для атомарной записи"""

    cases = cg.load_cases(cases_path, require_scenarios=True)
    scenarios = cs.read_rows(scenarios_path)
    new_cases = [entry["case"] for entry in accepted if entry.get("case")]
    new_scenarios = [entry["scenario"] for entry in accepted if entry.get("scenario")]
    new_ids = [str(entry["case_id"]) for entry in accepted]
    repeated = sorted({identifier for identifier in new_ids if new_ids.count(identifier) > 1})
    if repeated:
        raise rr.ReplayError("duplicate_case_id", f"the worksheet repeats case ids: {', '.join(repeated)}")
    known_cases = {case["id"] for case in cases}
    clashes = sorted(set(new_ids) & known_cases)
    if clashes:
        raise rr.ReplayError("duplicate_case_id", f"cases already exist: {', '.join(clashes)}")
    known_scenarios = {row["id"] for row in scenarios if isinstance(row.get("id"), str)}
    scenario_clashes = sorted({str(entry["scenario_id"]) for entry in accepted} & known_scenarios)
    if scenario_clashes:
        raise rr.ReplayError("duplicate_case_id", f"scenarios already exist: {', '.join(scenario_clashes)}")
    merged_cases = cases + new_cases
    merged_scenarios = scenarios + new_scenarios
    problems: list[str] = []
    for index, row in enumerate(new_scenarios, start=1):
        problems.extend(cg.shape_errors(row, index, known_scenarios))
    corpus_problems, _uncovered, _declared = cg.corpus_errors(merged_cases, catalog)
    problems.extend(corpus_problems)
    report = cg.scenario_report(
        rows=merged_scenarios,
        catalog=catalog,
        cases=merged_cases,
        repo_root=repo_root,
        snapshot=None,
    )
    problems.extend(report["errors"])
    if problems:
        raise rr.ReplayError("corpus_invalid", "; ".join(problems[:5]))
    return {"cases": merged_cases, "scenarios": merged_scenarios}

def write_jsonl_transaction(payloads: list[tuple[Path, list[dict[str, Any]]]]) -> None:
    """Атомарно заменяет все JSONL и восстанавливает каждый исходный файл при сбое."""

    originals = [(path, path.exists(), path.read_bytes() if path.exists() else b"") for path, _rows in payloads]
    temporary_paths: list[Path] = []
    try:
        for path, rows in payloads:
            handle, name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
            temporary_paths.append(Path(name))
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                for row in rows:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        for temporary, (path, _rows) in zip(temporary_paths, payloads):
            os.replace(temporary, path)
        temporary_paths.clear()
    except BaseException:
        for path, existed, content in originals:
            try:
                if existed:
                    path.write_bytes(content)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        for temporary in temporary_paths:
            temporary.unlink(missing_ok=True)


def write_corpus_pair(
    *,
    cases_path: Path,
    cases: list[dict[str, Any]],
    scenarios_path: Path,
    scenarios: list[dict[str, Any]],
) -> None:
    """Заменяет оба корпуса одной транзакцией."""

    write_jsonl_transaction([(cases_path, cases), (scenarios_path, scenarios)])

# ---------------------------------------------------------------------------
# Черновики write-половины
# ---------------------------------------------------------------------------


def write_imports_path(repo_root: Path) -> Path:
    """Возвращает human-owned файл черновиков вне репозитория"""

    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return rr.resolve_outside(
        config_home / "testy" / "replay" / "write-imports.jsonl",
        repo_root,
        "--write-imports",
    )


def merge_write_imports(path: Path, drafts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Добавляет черновики, не затирая прежние строки и ручные правки человека"""

    existing: dict[str, dict[str, Any]] = {}
    if path.is_file():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as error:
                raise rr.ReplayError("write_imports_invalid", f"{path}:{number}: {error}") from error
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                raise rr.ReplayError("write_imports_invalid", f"{path}:{number}: every row needs a string id")
            if row["id"] in existing:
                raise rr.ReplayError("write_imports_invalid", f"{path}:{number}: duplicate id {row['id']!r}")
            existing[row["id"]] = row
    for draft in drafts:
        identifier = str(draft["id"])
        if identifier in existing:
            raise rr.ReplayError("duplicate_case_id", f"write import already exists: {identifier}")
        existing[identifier] = draft
    return [existing[key] for key in sorted(existing)]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="import_findings.py",
        description="Импортирует feedback bundle в replay-корпус по подписанному человеком worksheet",
    )
    parser.add_argument("--scenarios", required=True, help="путь к business_scenarios.jsonl")
    parser.add_argument("--cases", required=True, help="путь к cases.jsonl")
    parser.add_argument("--bundle", required=True, help="feedback bundle вне репозитория")
    parser.add_argument("--emit-worksheet", default=None, help="путь worksheet вне репозитория")
    parser.add_argument("--decisions", default=None, help="подписанный worksheet с решениями человека")
    parser.add_argument("--approved-by", default=None, help="имя человека, подписавшего решения")
    return parser


def _repo_file(path: Path, repo_root: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if rr.inside_repository(resolved, repo_root) is None:
        raise rr.ReplayError("corpus_scope", f"{label} resolves outside the repository")
    return resolved


def main(argv: list[str] | None = None) -> int:
    """Печатает один JSON-объект и меняет репозиторий только по решениям человека"""

    arguments = build_parser().parse_args(argv)
    scenarios_input = Path(arguments.scenarios).expanduser()
    try:
        repo_root = cs.repo_root_of(scenarios_input)
        scenarios_path = _repo_file(scenarios_input, repo_root, "--scenarios")
        cases_path = _repo_file(Path(arguments.cases), repo_root, "--cases")
        bundle_path = rr.resolve_outside(Path(arguments.bundle), repo_root, "--bundle")
        worksheet_path = (
            rr.resolve_outside(Path(arguments.emit_worksheet), repo_root, "--emit-worksheet")
            if arguments.emit_worksheet
            else None
        )
        decisions_path = (
            rr.resolve_outside(Path(arguments.decisions), repo_root, "--decisions")
            if arguments.decisions
            else None
        )
        if worksheet_path in {bundle_path, decisions_path}:
            raise rr.ReplayError("usage_invalid", "worksheet output must differ from input files")
        if decisions_path == bundle_path:
            raise rr.ReplayError("usage_invalid", "--decisions must differ from --bundle")
        if decisions_path is None and worksheet_path is None:
            raise rr.ReplayError("usage_invalid", "--emit-worksheet is required without --decisions")
        approved_by = str(arguments.approved_by or "").strip()
        if decisions_path is not None and not approved_by:
            raise rr.ReplayError("approval_invalid", "--decisions requires --approved-by")
        if approved_by.startswith(cs.SCRIPT_AUTHOR_PREFIX):
            raise rr.ReplayError("approval_invalid", "--approved-by must name a human owner")

        bundle = load_bundle(bundle_path)
        findings = bundle["findings"]
        catalog = rr.load_catalog(repo_root)
        outside = sorted({str(finding["tool"]) for finding in findings if finding["tool"] not in catalog})
        if outside:
            raise rr.ReplayError("not_in_catalog", f"tools outside the checkout catalog: {', '.join(outside)}")

        if worksheet_path is not None and worksheet_path != decisions_path:
            worksheet_path.parent.mkdir(parents=True, exist_ok=True)
            worksheet_path.write_text(render_worksheet(findings), encoding="utf-8")

        if decisions_path is None:
            print(
                json.dumps(
                    {
                        "status": "ready",
                        "phase": "bundle",
                        "bundle": str(bundle_path),
                        "worksheet": str(worksheet_path),
                        "findings": len(findings),
                        "write_findings": sum(
                            1 for finding in findings if not is_read_only(catalog.get(finding["tool"]))
                        ),
                        "pending_write_import": 0,
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        existing_scenarios = cs.read_rows(scenarios_path)
        worksheet_rows = parse_worksheet(decisions_path)
        outcome = apply_decisions(
            worksheet_rows=worksheet_rows,
            findings=findings,
            catalog=catalog,
            scenario_ids={str(row["id"]) for row in existing_scenarios},
        )
        drafts = [entry["draft"] for entry in outcome["accepted"] if entry.get("draft")]
        wrote_corpus = any(entry.get("case") for entry in outcome["accepted"])

        draft_path: Path | None = None
        merged_drafts: list[dict[str, Any]] | None = None
        if drafts:
            draft_path = write_imports_path(repo_root)
            draft_path.parent.mkdir(parents=True, exist_ok=True)
            merged_drafts = merge_write_imports(draft_path, drafts)

        merged: dict[str, Any] | None = None
        if wrote_corpus:
            merged = merge_corpus(
                accepted=outcome["accepted"],
                cases_path=cases_path,
                scenarios_path=scenarios_path,
                catalog=catalog,
                repo_root=repo_root,
            )

        payloads: list[tuple[Path, list[dict[str, Any]]]] = []
        if merged is not None:
            payloads.extend(
                [
                    (cases_path, merged["cases"]),
                    (scenarios_path, merged["scenarios"]),
                ]
            )
        if draft_path is not None and merged_drafts is not None:
            payloads.append((draft_path, merged_drafts))
        if payloads:
            write_jsonl_transaction(payloads)

        imports_path = str(draft_path) if draft_path is not None else None
        imports_total = len(merged_drafts) if merged_drafts is not None else None
        wrote = wrote_corpus or bool(drafts)
        print(
            json.dumps(
                {
                    "status": "applied" if wrote else "ready",
                    "phase": "decisions",
                    "bundle": str(bundle_path),
                    "decisions": str(decisions_path),
                    "approved_by": approved_by,
                    "cases": str(cases_path),
                    "scenarios": str(scenarios_path),
                    "findings": len(findings),
                    "accepted": len(outcome["accepted"]),
                    "rejected": len(outcome["rejects"]),
                    "pending": outcome["pending"],
                    "read_cases": [str(entry["case_id"]) for entry in outcome["accepted"] if entry.get("case")],
                    "write_drafts": [str(entry["case_id"]) for entry in outcome["accepted"] if entry.get("draft")],
                    "pending_write_import": len(drafts),
                    "write_imports_path": imports_path,
                    "write_imports_total": imports_total,
                    "rejects": outcome["rejects"],
                },
                ensure_ascii=False,
            )
        )
        return 0
    except (rr.ReplayError, cs.ClassificationError) as error:
        print(
            json.dumps(
                {"status": "blocked", "code": error.code, "message": error.message},
                ensure_ascii=False,
            )
        )
        return 1
    except Exception as error:  # непредвиденная ошибка тоже не оставляет частичных записей
        print(
            json.dumps(
                {"status": "blocked", "code": "unexpected_error", "message": str(error)[:400]},
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
