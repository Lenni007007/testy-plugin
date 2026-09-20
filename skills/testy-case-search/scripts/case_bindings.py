#!/usr/bin/env python3
"""Собирает идентификаторы Testy, привязанные к автотестам проекта"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


CASE_ID_RE = re.compile(r"\b\d+\b")
BARE_CASE_ID_RE = re.compile(r"\A\d+\Z")


def _call_arguments(text: str, opening: int) -> str | None:
    """Возвращает текст аргументов вызова от открывающей скобки до парной закрывающей"""
    depth = 0
    quote: str | None = None
    index = opening
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "#":
            newline = text.find("\n", index)
            index = len(text) if newline == -1 else newline
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[opening + 1 : index]
        index += 1
    return None


def _arguments(block: str) -> list[str]:
    """Разделяет аргументы вызова по запятым верхнего уровня"""
    parts: list[str] = []
    current = ""
    depth = 0
    quote: str | None = None
    index = 0
    while index < len(block):
        char = block[index]
        if quote is not None:
            current += char
            if char == "\\" and index + 1 < len(block):
                current += block[index + 1]
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
            current += char
        elif char in "([{":
            depth += 1
            current += char
        elif char in ")]}":
            depth -= 1
            current += char
        elif char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
        index += 1
    parts.append(current)
    return [part.strip() for part in parts]


def _case_id(block: str) -> int | None:
    """Возвращает идентификатор из последнего позиционного числового аргумента вызова"""
    for argument in reversed(_arguments(block)):
        if BARE_CASE_ID_RE.match(argument):
            return int(argument)
    numbers = CASE_ID_RE.findall(block)
    return int(numbers[-1]) if numbers else None


def decorator_case_ids(text: str, marker: str) -> set[int]:
    """Возвращает идентификатор Testy из последнего числового аргумента каждого вызова декоратора связи"""
    case_ids: set[int] = set()
    name = re.escape(marker.rstrip("("))
    for match in re.finditer(rf"(?<![\w.]){name}\s*\(", text):
        block = _call_arguments(text, match.end() - 1)
        if block is None:
            continue
        case_id = _case_id(block)
        if case_id is not None:
            case_ids.add(case_id)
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
