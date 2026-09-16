#!/usr/bin/env python3
"""Ищет кейсы Testy по режиму manual или auto"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from testy_mcp import TestyMcpClient, TestyMcpError


NEW_LABEL = "status:new"
REVIEWED_LABEL = "status:rev"
AUTOMATED_LABEL = "status:auto"
CREATED_ACTION = "Created"
PAGE_SIZE = 200
DECORATOR_NAME = "apply_decorator"
CASE_ID_RE = re.compile(r"\b\d+\b")

MODES = {
    "manual": f"только `{NEW_LABEL}`, без `{REVIEWED_LABEL}` и `{AUTOMATED_LABEL}`, создан не текущим пользователем",
    "auto": f"`{REVIEWED_LABEL}` без `{AUTOMATED_LABEL}`",
}
STATUS_LABELS = (NEW_LABEL, REVIEWED_LABEL, AUTOMATED_LABEL)


def label_names(case: dict[str, Any]) -> set[str | None]:
    """Возвращает имена меток кейса"""
    return {label.get("name") for label in case.get("labels") or [] if isinstance(label, dict)}


def auto_name(case: dict[str, Any]) -> Any:
    """Возвращает имя автотеста из корня кейса или из его атрибутов"""
    return case.get("auto_name") or (case.get("attributes") or {}).get("auto_name")


def fetch_cases(client: TestyMcpClient, **filters: Any) -> list[dict[str, Any]]:
    """Читает все страницы кейсов, увеличивая номер страницы, а не переходя по next_page"""
    page, rows = 1, []
    while True:
        result = client.call_tool("testy_case_list", {"page": page, "page_size": PAGE_SIZE, **filters})
        rows.extend(result.get("results") or [])
        if not result.get("next_page"):
            return rows
        page += 1


def resolve_suite_id(client: TestyMcpClient, fragment: str) -> int:
    """Разрешает сьют по подстроке названия, требуя единственный вариант"""
    page, matches = 1, []
    while True:
        result = client.call_tool("testy_suite_list", {"page": page, "page_size": PAGE_SIZE})
        for suite in result.get("results") or []:
            name = str(suite.get("name") or "")
            if fragment.lower() in name.lower():
                matches.append((int(suite["id"]), name))
        if not result.get("next_page"):
            break
        page += 1

    if not matches:
        raise SystemExit(f"Сьют с названием «{fragment}» не найден")
    if len(matches) > 1:
        variants = ", ".join(f"{suite_id} ({name})" for suite_id, name in sorted(matches))
        raise SystemExit(f"Название «{fragment}» неоднозначно: {variants}")
    return matches[0][0]


def decorator_case_ids(text: str, marker: str) -> set[int]:
    """Возвращает идентификатор Testy из последнего аргумента каждого вызова декоратора связи"""
    case_ids: set[int] = set()
    position = text.find(marker)
    while position != -1:
        index, depth, arguments = position + len(marker), 1, ""
        while index < len(text) and depth:
            char = text[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
            arguments += char
            index += 1
        numbers = CASE_ID_RE.findall(arguments)
        if numbers:
            case_ids.add(int(numbers[-1]))
        position = text.find(marker, position + len(marker))
    return case_ids


def repository_case_ids(codebase: Path, marker: str) -> set[int] | None:
    """Собирает идентификаторы Testy из автотестов проекта; None, если каталога tests в нем нет"""
    tests = codebase / "tests"
    if not tests.is_dir():
        return None
    case_ids: set[int] = set()
    for path in sorted(tests.glob("**/*.py")):
        case_ids.update(decorator_case_ids(path.read_text(encoding="utf-8"), marker))
    return case_ids


def case_creator(client: TestyMcpClient, case_id: int) -> str | None:
    """Возвращает логин автора кейса по записи Created в его истории версий"""
    page, oldest = 1, None
    while True:
        result = client.call_tool("testy_case_history", {"case_id": case_id, "page": page, "page_size": PAGE_SIZE})
        entries = result.get("results") or []
        for entry in entries:
            if entry.get("action") == CREATED_ACTION:
                return (entry.get("user") or {}).get("username")
        if entries:
            oldest = (entries[-1].get("user") or {}).get("username") or oldest
        if not result.get("next_page"):
            return oldest
        page += 1


def matches_mode(mode: str, case: dict[str, Any]) -> bool:
    """Проверяет кейс по меткам выбранного режима"""
    labels = label_names(case)
    if case.get("is_archive") or AUTOMATED_LABEL in labels:
        return False
    if mode == "manual":
        return NEW_LABEL in labels and REVIEWED_LABEL not in labels
    return REVIEWED_LABEL in labels


def collect(
    mode: str,
    suite_id: int | None,
    suite_fragment: str | None,
    author: str | None,
    include_mine: bool,
    codebase: Path,
    decorator: str,
) -> dict[str, Any]:
    """Собирает кейсы режима и сопутствующую статистику"""
    probe_label = NEW_LABEL if mode == "manual" else REVIEWED_LABEL
    with TestyMcpClient() as client:
        resolved = suite_id
        if resolved is None and suite_fragment:
            resolved = resolve_suite_id(client, suite_fragment)

        filters: dict[str, Any] = {"suite_id": resolved} if resolved else {}
        read_cases = fetch_cases(client, labels=probe_label, **filters)
        candidates = [case for case in read_cases if matches_mode(mode, case)]

        creators: dict[int, str | None] = {}
        skipped_mine: list[int] = []
        if mode == "manual" and not include_mine:
            kept = []
            for case in candidates:
                case_id = int(case["id"])
                creators[case_id] = creator = case_creator(client, case_id)
                if creator and creator == author:
                    skipped_mine.append(case_id)
                else:
                    kept.append(case)
            candidates = kept

        linked = repository_case_ids(codebase, f"{decorator}(")
        if linked is None:
            cross_check: int | None = None
            matched, label_lag = candidates, []
        else:
            cross_check = len(linked)
            matched = [case for case in candidates if int(case["id"]) not in linked]
            label_lag = [case for case in candidates if int(case["id"]) in linked]

        status_distribution: Counter[str] = Counter()
        if not matched:
            for case in fetch_cases(client, **filters):
                if AUTOMATED_LABEL in label_names(case) or case.get("is_archive"):
                    continue
                present = sorted(name for name in label_names(case) if name in STATUS_LABELS)
                status_distribution[", ".join(present) or "без статусной метки"] += 1

    return {
        "mode": mode,
        "criterion": MODES[mode],
        "project": (read_cases or [{"project": None}])[0]["project"],
        "suite_id": resolved,
        "probe_label": probe_label,
        "read_with_label": len(read_cases),
        "archived_skipped": sum(1 for case in read_cases if case.get("is_archive")),
        "matched": [
            {
                "case_id": int(case["id"]),
                "suite_id": (case.get("suite") or {}).get("id"),
                "suite_name": (case.get("suite") or {}).get("name"),
                "name": case.get("name"),
                "labels": sorted(str(name) for name in label_names(case) if name),
                "creator": creators.get(int(case["id"])),
                "auto_name": bool(auto_name(case)),
            }
            for case in sorted(matched, key=lambda case: ((case.get("suite") or {}).get("id"), int(case["id"])))
        ],
        "label_lag": [int(case["id"]) for case in label_lag],
        "cross_check_bound_case_ids": cross_check,
        "skipped_mine": skipped_mine,
        "status_distribution": dict(status_distribution),
    }


def render_markdown(report: dict[str, Any], limit: int | None) -> str:
    """Формирует человекочитаемый отчет по найденным кейсам"""
    scope = f"сьют {report['suite_id']}" if report["suite_id"] else "весь проект"
    lines = [
        f"Режим `{report['mode']}`: {report['criterion']}",
        f"Проект: {report['project']}; охват: {scope}; "
        f"прочитано с меткой `{report['probe_label']}`: {report['read_with_label']}; "
        f"подходит: {len(report['matched'])}; в архиве отброшено: {report['archived_skipped']}",
    ]

    if report["cross_check_bound_case_ids"] is None:
        lines.append("")
        lines.append(
            "Кросс-проверка с деревом автотестов пропущена: каталог tests не найден в указанном каталоге проекта."
        )

    if not report["matched"]:
        lines.append("")
        lines.append("Подходящих кейсов нет. Статусные метки кейсов без автоматизации:")
        for labels, count in report["status_distribution"].items():
            lines.append(f"- {count}: {labels}")
    else:
        shown = report["matched"][: limit or len(report["matched"])]
        lines.append("")
        for item in shown:
            creator = f" | автор: {item['creator']}" if item["creator"] else ""
            lines.append(
                f"- TC-{item['case_id']} | {item['suite_id']} ({item['suite_name']}) | {item['name']}{creator}"
            )
        if limit and len(report["matched"]) > limit:
            lines.append(f"- … и ещё {len(report['matched']) - limit}")

    if report["skipped_mine"]:
        lines.append("")
        lines.append(
            "Созданы текущим пользователем и отброшены: "
            + ", ".join(f"TC-{case_id}" for case_id in report["skipped_mine"])
        )
    if report["label_lag"]:
        lines.append("")
        lines.append(
            "Уже есть в дереве автотестов, но метка не обновлена (зона синхронизации метаданных): "
            + ", ".join(f"TC-{case_id}" for case_id in report["label_lag"])
        )
    return "\n".join(lines)


def parse_mode(parser: argparse.ArgumentParser, args: argparse.Namespace) -> str:
    """Возвращает режим, требуя ровно одну форму его передачи"""
    if args.mode and args.mode_option:
        parser.error("режим задан дважды: используйте либо позиционный режим, либо --mode")
    mode = args.mode_option or args.mode
    if mode is None:
        parser.error("не задан режим: передайте `manual` или `auto`, либо --mode <mode>")
    return mode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", choices=sorted(MODES), help="Режим поиска кейсов Testy")
    parser.add_argument(
        "--mode",
        dest="mode_option",
        choices=sorted(MODES),
        help="Режим поиска кейсов Testy (альтернатива позиционному)",
    )
    parser.add_argument("--suite-id", type=int, help="Ограничить поиск одним сьютом по идентификатору")
    parser.add_argument("--suite", help="Ограничить поиск сьютом по подстроке названия")
    parser.add_argument("--limit", type=int, help="Ограничить количество выведенных кейсов")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--author", help="Логин текущего пользователя; по умолчанию TESTY_USERNAME")
    parser.add_argument(
        "--include-mine", action="store_true", help="Не отбрасывать кейсы, созданные текущим пользователем"
    )
    parser.add_argument(
        "--codebase", type=Path, default=Path.cwd(), help="Каталог проекта с деревом tests для кросс-проверки"
    )
    parser.add_argument(
        "--decorator", default=DECORATOR_NAME, help="Имя декоратора связи кейса с автотестом для кросс-проверки"
    )
    args = parser.parse_args()
    mode = parse_mode(parser, args)

    if args.suite_id is not None and args.suite:
        parser.error("--suite-id и --suite взаимоисключающие: выберите одну форму ограничения сьюта")
    if mode == "auto" and (args.author or args.include_mine):
        parser.error("--author и --include-mine применимы только к режиму manual")

    load_dotenv(Path.cwd() / ".env")
    author = args.author or os.getenv("TESTY_USERNAME")
    if mode == "manual" and not args.include_mine and not author:
        sys.stderr.write("Не задан TESTY_USERNAME: передайте --author или --include-mine\n")
        return 2

    try:
        report = collect(mode, args.suite_id, args.suite, author, args.include_mine, args.codebase, args.decorator)
    except TestyMcpError as error:
        sys.stderr.write(f"Testy недоступен: {error.code}: {error.message}\n")
        return 1

    if args.format == "json":
        payload = json.dumps(report, ensure_ascii=False, indent=2)
    else:
        payload = render_markdown(report, args.limit)
    sys.stdout.write(payload + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
