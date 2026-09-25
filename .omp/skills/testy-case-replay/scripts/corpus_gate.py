#!/usr/bin/env python3
"""Проверяет, что корпус replay покрывает каталог инструментов checkout"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import replay_runner as rr  # noqa: E402


def check(*, catalog: dict, cases_path: Path) -> dict:
    """Собирает отчёт о согласованности корпуса и каталога"""

    cases = rr.load_cases(cases_path)
    errors: list[str] = []
    declared = {tool for case in cases for tool in case.get("tools", [])}
    unknown = sorted(declared - set(catalog))
    uncovered = sorted(set(catalog) - declared)
    if unknown:
        errors.append(f"unknown tools in the corpus: {', '.join(unknown)}")
    if uncovered:
        errors.append(f"catalog tools with no case: {', '.join(uncovered)}")
    for case in cases:
        if int(case["budget"]) < 1:
            errors.append(f"{case['id']}: budget must be at least 1")
        if case.get("group") == "write":
            fixture = case.get("fixture")
            if not isinstance(fixture, dict):
                errors.append(f"{case['id']}: a write case needs a fixture block")
            elif "reversible" not in fixture:
                errors.append(f"{case['id']}: fixture.reversible is required")
        needs = case.get("needs")
        for item in [needs] if isinstance(needs, str) else (needs or []):
            if not str(item).startswith("binding."):
                errors.append(f"{case['id']}: needs must name a binding field")
    return {
        "status": "ready" if not errors else "blocked",
        "cases": len(cases),
        "tools_total": len(catalog),
        "declared": len(declared),
        "uncovered": uncovered,
        "errors": errors,
        "checks": ["cases", "catalog-coverage", "budgets", "fixtures", "needs"],
    }


def main(argv: list[str] | None = None) -> int:
    """Печатает один JSON-отчёт и возвращает код возврата"""

    parser = argparse.ArgumentParser(description="Check the replay corpus against the tool catalog")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--cases", default=".omp/skills/testy-case-replay/cases.jsonl")
    arguments = parser.parse_args(argv)
    try:
        payload = check(
            catalog=rr.load_catalog(Path(arguments.repo_root).expanduser().resolve()),
            cases_path=Path(arguments.cases),
        )
    except rr.ReplayError as error:
        payload = {"status": "blocked", "cases": 0, "tools_total": 0, "declared": 0, "uncovered": [], "errors": [f"{error.code}: {error.message}"], "checks": []}
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if payload["status"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
