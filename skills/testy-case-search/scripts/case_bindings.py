#!/usr/bin/env python3
"""Собирает идентификаторы Testy, привязанные к автотестам проекта"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


CASE_ID_RE = re.compile(r"\b\d+\b")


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


def codebase_case_ids(codebase: Path, decorator: str) -> set[int] | None:
    """Собирает идентификаторы Testy из дерева tests; None, если каталога нет"""
    tests = codebase / "tests"
    if not tests.is_dir():
        return None
    marker = f"{decorator}("
    case_ids: set[int] = set()
    for path in sorted(tests.glob("**/*.py")):
        case_ids.update(decorator_case_ids(path.read_text(encoding="utf-8"), marker))
    return case_ids


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codebase", type=Path, default=Path.cwd(), help="Корень проекта с деревом tests")
    parser.add_argument("--decorator", default="apply_decorator", help="Имя декоратора связи кейса с автотестом")
    args = parser.parse_args()

    case_ids = codebase_case_ids(args.codebase, args.decorator)
    report = {
        "codebase": str(args.codebase),
        "decorator": args.decorator,
        "tests_dir": case_ids is not None,
        "case_ids": sorted(case_ids or ()),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
