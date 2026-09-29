#!/usr/bin/env python3
"""Проверяет импорт feedback bundle в replay-корпус по подписанному человеком worksheet"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import classify_scenarios as cs  # noqa: E402
import corpus_gate as cg  # noqa: E402
import import_findings as imp  # noqa: E402
import replay_runner as rr  # noqa: E402


HEADER = (
    "| finding_id | class | tool | pattern | domain | decision | prompt | expect | budget "
    "| stage | empty_guard | needs | sign |"
)
SEPARATOR = "|" + " --- |" * 13

CATALOG = {
    "testy_case_list": {"read_only": True},
    "testy_case_get": {"read_only": True},
    "testy_suite_get": {"read_only": True},
    "testy_suite_create": {"read_only": False},
    "testy_attachment_upload": {"read_only": False},
}

SEED_CASES = [
    {
        "id": "seed-read",
        "group": "read",
        "stage": 1,
        "prompt": "Перечисли кейсы проекта {project_id}.",
        "expect": "Список кейсов проекта.",
        "budget": 2,
        "empty_guard": False,
        "tools": ["testy_case_list", "testy_case_get", "testy_suite_get"],
        "scenarios": ["replay-seed-read"],
    },
    {
        "id": "seed-write",
        "group": "write",
        "stage": 1,
        "prompt": "Создай сьют в проекте {sandbox_project_id} и приложи файл.",
        "expect": "Сьют создан, вложение загружено.",
        "budget": 8,
        "empty_guard": False,
        "tools": ["testy_suite_create", "testy_attachment_upload"],
        "fixture": {"uses_anchor": False, "creates": [], "reversible": True},
        "needs": "binding.sandbox_project_id",
        "scenarios": ["replay-seed-write"],
    },
]

SEED_SCENARIOS = [
    {
        "id": "replay-seed-read",
        "title": "Seed read",
        "domain": "case",
        "kind": "operation",
        "status": "unreviewed",
        "actors": ["member"],
        "sources": [{"type": "plugin_path", "path": "skills/testy-case-replay/cases.jsonl", "symbol": "seed-read"}],
        "tools": ["testy_case_list"],
        "replay_cases": ["seed-read"],
        "unit_tests": [],
        "required_evidence": ["replay_read"],
    },
    {
        "id": "replay-seed-write",
        "title": "Seed write",
        "domain": "suite",
        "kind": "operation",
        "status": "unreviewed",
        "actors": ["member"],
        "sources": [{"type": "plugin_path", "path": "skills/testy-case-replay/cases.jsonl", "symbol": "seed-write"}],
        "tools": ["testy_suite_create"],
        "replay_cases": ["seed-write"],
        "unit_tests": [],
        "required_evidence": ["replay_write"],
    },
]


def finding(**overrides: object) -> dict:
    """Собирает finding в закрытой схеме bundle"""

    payload = {
        "finding_id": "testy-case-list-repeat-call",
        "class": "contract_gap",
        "pattern": "repeat_call",
        "tool": "testy_case_list",
        "arg_names": ["page", "page_size"],
        "outcome_codes": {"validation_error": 2, "ok": 1},
        "calls": 3,
        "extra_calls": 2,
        "sessions": 1,
    }
    payload.update(overrides)
    return payload


def bundle(*findings: dict, **overrides: object) -> dict:
    """Собирает bundle самодиагностики расширения"""

    payload = {
        "schema_version": 1,
        "collector": "omp-extension",
        "plugin_version": "0.2.58",
        "runtime": "omp",
        "os": "darwin",
        "arch": "arm64",
        "findings": list(findings) or [finding()],
    }
    payload.update(overrides)
    return payload


class ImportFindingsTests(unittest.TestCase):
    """Импортирует findings в одноразовый checkout и проверяет обе фазы"""

    def setUp(self) -> None:
        """Готовит checkout, корпус, bundle и каталог черновиков вне репозитория"""

        self.tmp = Path(tempfile.mkdtemp(prefix="import-findings-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "repo"
        skill = self.repo / "skills/testy-case-replay"
        skill.mkdir(parents=True)
        (self.repo / "testy-mcp").mkdir()
        self.cases_path = skill / "cases.jsonl"
        self.scenarios_path = skill / "business_scenarios.jsonl"
        self.write_corpus(SEED_CASES, SEED_SCENARIOS)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        self.bundle_path = self.outside / "bundle.json"
        self.worksheet_path = self.outside / "worksheet.md"
        self.decisions_path = self.outside / "decisions.md"
        self.config_home = self.tmp / "config"
        self.config_home.mkdir()
        self.draft_path = self.config_home / "testy/replay/write-imports.jsonl"
        environment = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config_home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.write_bundle(bundle())

    # ------------------------------------------------------------------
    # Вспомогательные средства
    # ------------------------------------------------------------------

    def write_corpus(self, cases: list[dict], scenarios: list[dict]) -> None:
        """Пишет корпус JSONL во временный checkout"""

        self.cases_path.write_text(self.jsonl(cases), encoding="utf-8")
        self.scenarios_path.write_text(self.jsonl(scenarios), encoding="utf-8")

    def jsonl(self, rows: list[dict]) -> str:
        """Рендерит строки JSONL"""

        return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)

    def write_bundle(self, payload: dict, *, path: Path | None = None) -> Path:
        """Пишет bundle самодиагностики"""

        target = path or self.bundle_path
        target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return target

    def decision_row(self, target: dict | None = None, **overrides: str) -> str:
        """Собирает строку worksheet так, как её заполняет человек"""

        item = target or finding()
        cells = {
            "finding_id": str(item["finding_id"]),
            "class": str(item["class"]),
            "tool": str(item["tool"]),
            "pattern": str(item["pattern"]),
            "domain": "case",
            "decision": "accept",
            "prompt": "Перечисли кейсы проекта {project_id} и назови их число.",
            "expect": "Список кейсов проекта.",
            "budget": "2",
            "stage": "1",
            "empty_guard": "false",
            "needs": "",
            "sign": "maintainer",
        }
        cells.update(overrides)
        return "| " + " | ".join(cells[name] for name in imp.WORKSHEET_COLUMNS) + " |"

    def write_decisions(self, *rows: str) -> Path:
        """Пишет подписанный worksheet с точным заголовком и строкой-разделителем"""

        self.decisions_path.write_text("\n".join([HEADER, SEPARATOR, *rows]) + "\n", encoding="utf-8")
        return self.decisions_path

    def run_argv(self, argv: list[str], *, catalog: dict | None = None) -> tuple[int, dict]:
        """Прогоняет CLI с подменённым офлайн-каталогом и собирает JSON-отчёт"""

        stream = io.StringIO()
        with mock.patch.object(rr, "load_catalog", return_value=CATALOG if catalog is None else catalog):
            with mock.patch("sys.stdout", stream):
                code = imp.main(argv)
        return code, json.loads(stream.getvalue())

    def run_cli(self, *extra: object, catalog: dict | None = None) -> tuple[int, dict]:
        """Прогоняет CLI на временном корпусе"""

        argv = [
            "--scenarios",
            str(self.scenarios_path),
            "--cases",
            str(self.cases_path),
            "--bundle",
            str(self.bundle_path),
            *[str(item) for item in extra],
        ]
        return self.run_argv(argv, catalog=catalog)

    def read_jsonl(self, path: Path) -> list[dict]:
        """Читает JSONL с диска"""

        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def snapshot(self) -> tuple[str, str, bool]:
        """Снимает состояние корпуса и черновиков, чтобы доказать отсутствие записи"""

        return (
            self.cases_path.read_text(encoding="utf-8"),
            self.scenarios_path.read_text(encoding="utf-8"),
            self.draft_path.exists(),
        )

    def apply_accepted(self, target: dict | None = None, **overrides: str) -> tuple[int, dict]:
        """Пишет bundle с этим finding, worksheet с одним решением и применяет его"""

        item = target or finding()
        self.write_bundle(bundle(item))
        self.write_decisions(self.decision_row(item, **overrides))
        return self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")

    # ------------------------------------------------------------------
    # Границы файлов и подпись
    # ------------------------------------------------------------------

    def test_bundle_inside_the_repository_is_refused(self) -> None:
        """Bundle внутри checkout отвергается как credential_scope"""

        inside = self.write_bundle(bundle(), path=self.repo / "bundle.json")
        code, payload = self.run_argv(
            [
                "--scenarios", str(self.scenarios_path),
                "--cases", str(self.cases_path),
                "--bundle", str(inside),
                "--emit-worksheet", str(self.worksheet_path),
            ]
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["code"], "credential_scope")

    def test_worksheet_and_decisions_inside_the_repository_are_refused(self) -> None:
        """Worksheet и решения внутри checkout отвергаются до любых записей"""

        code, payload = self.run_cli("--emit-worksheet", self.repo / "worksheet.md")
        self.assertEqual((code, payload["code"]), (1, "credential_scope"))
        self.write_decisions(self.decision_row())
        code, payload = self.run_cli("--decisions", self.repo / "decisions.md", "--approved-by", "maintainer")
        self.assertEqual((code, payload["code"]), (1, "credential_scope"))

    def test_decisions_without_approved_by_is_refused(self) -> None:
        """Решения без имени человека не применяются"""

        self.write_decisions(self.decision_row())
        code, payload = self.run_cli("--decisions", self.decisions_path)
        self.assertEqual((code, payload["code"]), (1, "approval_invalid"))

    def test_script_author_is_not_a_human_signature(self) -> None:
        """Подпись script: отвергается и в worksheet, и в --approved-by"""

        self.write_decisions(self.decision_row(sign="script:auto"))
        code, payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))
        self.write_decisions(self.decision_row())
        code, payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "script:auto")
        self.assertEqual((code, payload["code"]), (1, "approval_invalid"))

    # ------------------------------------------------------------------
    # Закрытая схема bundle
    # ------------------------------------------------------------------

    def test_unknown_bundle_key_is_refused(self) -> None:
        """Неизвестный ключ bundle ломает закрытую схему"""

        self.write_bundle(bundle(session_id="secret-session"))
        code, payload = self.run_cli("--emit-worksheet", self.worksheet_path)
        self.assertEqual((code, payload["code"]), (1, "bundle_invalid"))
        self.assertIn("session_id", payload["message"])

    def test_bundle_schema_is_closed(self) -> None:
        """Пустой список findings, чужой collector и версия схемы отвергаются"""

        cases = {
            "empty findings": bundle(findings=[]),
            "schema version": bundle(schema_version=2),
            "collector": bundle(collector="somewhere-else"),
            "missing runtime": {key: value for key, value in bundle().items() if key != "runtime"},
            "empty plugin version": bundle(plugin_version=" "),
            "package_version": bundle(package_version=7),
        }
        for name, payload in cases.items():
            with self.subTest(name=name):
                self.write_bundle(payload)
                code, report = self.run_cli("--emit-worksheet", self.worksheet_path)
                self.assertEqual((code, report["code"]), (1, "bundle_invalid"))

    def test_finding_schema_is_closed(self) -> None:
        """Типы, перечисления и счётчики finding проверяются по контракту"""

        cases = {
            "unknown key": finding(secret="value"),
            "missing key": {key: value for key, value in finding().items() if key != "sessions"},
            "empty tool": finding(tool=""),
            "unknown class": finding(**{"class": "vocabulary_gap"}),
            "class pattern mismatch": finding(**{"class": "doc_gap"}),
            "unknown pattern": finding(pattern="wild_guess"),
            "arg names not strings": finding(arg_names=[1]),
            "unknown outcome code": finding(outcome_codes={"nope": 1}),
            "negative outcome count": finding(outcome_codes={"ok": -1}),
            "outcome codes not object": finding(outcome_codes=["ok"]),
            "calls below one": finding(calls=0, extra_calls=0),
            "extra calls above calls": finding(calls=3, extra_calls=4),
            "sessions not integer": finding(sessions="1"),
            "finding not object": "finding",
        }
        for name, item in cases.items():
            with self.subTest(name=name):
                self.write_bundle(bundle(item))
                code, report = self.run_cli("--emit-worksheet", self.worksheet_path)
                self.assertEqual((code, report["code"]), (1, "bundle_invalid"))

    def test_tool_outside_the_catalog_is_refused(self) -> None:
        """Инструмент вне офлайн-каталога останавливает импорт без записи"""

        self.write_bundle(bundle(finding(tool="testy_nope_get")))
        before = self.snapshot()
        code, payload = self.run_cli("--emit-worksheet", self.worksheet_path)
        self.assertEqual((code, payload["code"]), (1, "not_in_catalog"))
        self.assertIn("testy_nope_get", payload["message"])
        self.assertEqual(self.snapshot(), before)

    # ------------------------------------------------------------------
    # Worksheet
    # ------------------------------------------------------------------

    def test_worksheet_has_exactly_thirteen_columns(self) -> None:
        """Worksheet печатает точный заголовок и оставляет человеку девять колонок"""

        code, payload = self.run_cli("--emit-worksheet", self.worksheet_path)
        self.assertEqual(code, 0)
        self.assertEqual(payload["pending_write_import"], 0)
        self.assertEqual(payload["findings"], 1)
        lines = [line for line in self.worksheet_path.read_text(encoding="utf-8").splitlines() if line.startswith("|")]
        self.assertEqual(lines[0], HEADER)
        self.assertEqual(lines[1], SEPARATOR)
        cells = [cell.strip() for cell in lines[2].strip("|").split("|")]
        self.assertEqual(len(cells), 13)
        self.assertEqual(
            cells[:4],
            ["testy-case-list-repeat-call", "contract_gap", "testy_case_list", "repeat_call"],
        )
        self.assertEqual(cells[4:], [""] * 9)

    # ------------------------------------------------------------------
    # Read-only finding
    # ------------------------------------------------------------------

    def test_read_only_finding_creates_a_read_pair(self) -> None:
        """Read-only finding даёт ровно один кейс и один сценарий с двусторонней ссылкой"""

        code, payload = self.apply_accepted()
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "applied")
        self.assertEqual(payload["read_cases"], ["finding-testy-case-list-repeat-call"])
        self.assertEqual(payload["write_drafts"], [])
        self.assertEqual(payload["pending_write_import"], 0)
        self.assertFalse(self.draft_path.exists())
        cases = self.read_jsonl(self.cases_path)
        self.assertEqual(len(cases), len(SEED_CASES) + 1)
        self.assertEqual(
            cases[-1],
            {
                "id": "finding-testy-case-list-repeat-call",
                "group": "read",
                "stage": 1,
                "prompt": "Перечисли кейсы проекта {project_id} и назови их число.",
                "expect": "Список кейсов проекта.",
                "budget": 2,
                "empty_guard": False,
                "tools": ["testy_case_list"],
                "scenarios": ["replay-finding-testy-case-list-repeat-call"],
            },
        )
        scenarios = self.read_jsonl(self.scenarios_path)
        self.assertEqual(len(scenarios), len(SEED_SCENARIOS) + 1)
        self.assertEqual(
            scenarios[-1],
            {
                "id": "replay-finding-testy-case-list-repeat-call",
                "title": "Replay: finding-testy-case-list-repeat-call",
                "domain": "case",
                "kind": "operation",
                "status": "unreviewed",
                "actors": ["member"],
                "sources": [
                    {
                        "type": "plugin_path",
                        "path": "skills/testy-case-replay/cases.jsonl",
                        "symbol": "finding-testy-case-list-repeat-call",
                    }
                ],
                "tools": ["testy_case_list"],
                "replay_cases": ["finding-testy-case-list-repeat-call"],
                "unit_tests": [],
                "required_evidence": ["replay_read"],
            },
        )

    def test_needs_are_written_when_the_human_names_several_bindings(self) -> None:
        """Несколько needs пишутся списком, одно — строкой"""

        code, _payload = self.apply_accepted(needs="binding.project_id,binding.sandbox_project_id")
        self.assertEqual(code, 0)
        self.assertEqual(
            self.read_jsonl(self.cases_path)[-1]["needs"],
            ["binding.project_id", "binding.sandbox_project_id"],
        )

    # ------------------------------------------------------------------
    # Мутирующий finding
    # ------------------------------------------------------------------

    def test_write_finding_creates_a_readback_half_and_a_draft(self) -> None:
        """Write-finding даёт read-половину на инструменте чтения и human-owned черновик"""

        target = finding(
            finding_id="testy-suite-create-repeat-call",
            tool="testy_suite_create",
        )
        code, payload = self.apply_accepted(target, domain="suite")
        self.assertEqual(code, 0)
        self.assertEqual(payload["read_cases"], ["finding-testy-suite-create-repeat-call"])
        self.assertEqual(payload["write_drafts"], ["finding-testy-suite-create-repeat-call"])
        self.assertEqual(payload["pending_write_import"], 1)
        cases = self.read_jsonl(self.cases_path)
        self.assertEqual(len(cases), len(SEED_CASES) + 1)
        self.assertEqual(cases[-1]["tools"], ["testy_suite_get"])
        self.assertEqual(cases[-1]["group"], "read")
        scenarios = self.read_jsonl(self.scenarios_path)
        self.assertEqual(scenarios[-1]["tools"], ["testy_suite_get"])
        self.assertEqual(scenarios[-1]["required_evidence"], ["replay_read"])
        added = [case for case in cases if str(case["id"]).startswith("finding-")]
        self.assertEqual([case["tools"] for case in added], [["testy_suite_get"]])
        drafts = self.read_jsonl(self.draft_path)
        self.assertEqual(len(drafts), 1)
        draft = drafts[0]
        self.assertEqual(draft["id"], "finding-testy-suite-create-repeat-call")
        self.assertEqual(draft["group"], "write")
        self.assertEqual(draft["stage"], 1)
        self.assertEqual(draft["budget"], 2)
        self.assertEqual(draft["empty_guard"], False)
        self.assertEqual(draft["tools"], ["testy_suite_create"])
        self.assertEqual(draft["scenarios"], ["replay-finding-testy-suite-create-repeat-call"])
        self.assertEqual(draft["required_evidence"], ["replay_write"])
        self.assertEqual(draft["needs"], ["binding.sandbox_project_id"])
        self.assertGreaterEqual(len(draft["blocking_questions"]), 2)
        self.assertTrue(all(isinstance(question, str) and question for question in draft["blocking_questions"]))
        self.assertIsNone(draft["fixture"])
        self.assertIn("binding.anchor_case_id", " ".join(draft["blocking_questions"]))

    def test_write_finding_without_a_readback_keeps_only_the_draft(self) -> None:
        """Без инструмента чтения того же домена корпус не меняется, черновик остаётся"""

        target = finding(finding_id="testy-attachment-upload-repeat-call", tool="testy_attachment_upload")
        before = self.snapshot()
        code, payload = self.apply_accepted(target, domain="attachment")
        self.assertEqual(code, 0)
        self.assertEqual(payload["read_cases"], [])
        self.assertEqual(payload["write_drafts"], ["finding-testy-attachment-upload-repeat-call"])
        self.assertEqual(payload["pending_write_import"], 1)
        self.assertEqual(self.snapshot()[:2], before[:2])
        self.assertEqual(len(self.read_jsonl(self.draft_path)), 1)

    def test_repeated_apply_is_duplicate_case_id(self) -> None:
        """Повторное применение того же worksheet не пишет второй кейс"""

        self.write_decisions(self.decision_row())
        code, _payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")
        self.assertEqual(code, 0)
        before = self.snapshot()
        code, payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")
        self.assertEqual((code, payload["code"]), (1, "duplicate_case_id"))
        self.assertEqual(self.snapshot(), before)

    # ------------------------------------------------------------------
    # Решения человека
    # ------------------------------------------------------------------

    def test_reject_decision_writes_nothing(self) -> None:
        """Reject печатается и не меняет ни корпус, ни черновики"""

        before = self.snapshot()
        code, payload = self.apply_accepted(decision="reject:not_reproduced")
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["accepted"], 0)
        self.assertEqual(payload["rejected"], 1)
        self.assertEqual(payload["rejects"], [{"finding_id": "testy-case-list-repeat-call", "decision": "reject:not_reproduced"}])
        self.assertEqual(self.snapshot(), before)

    def test_pending_decision_writes_nothing(self) -> None:
        """Пустое решение означает pending и не трогает ни один файл"""

        before = self.snapshot()
        code, payload = self.apply_accepted(decision="")
        self.assertEqual(code, 0)
        self.assertEqual(payload["pending"], 1)
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(self.snapshot(), before)

    def test_unknown_finding_id_is_refused(self) -> None:
        """Решение по finding, которого нет в bundle, отвергается"""

        before = self.snapshot()
        row = self.decision_row()
        self.write_decisions(row.replace("testy-case-list-repeat-call", "ghost-finding"))
        code, payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))
        self.assertEqual(self.snapshot(), before)

    def test_script_owned_columns_must_match_the_bundle(self) -> None:
        """Расхождение первых четырёх колонок с bundle останавливает apply"""

        before = self.snapshot()
        code, payload = self.apply_accepted(domain="case", **{"class": "doc_gap"})
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))
        self.assertEqual(self.snapshot(), before)

    def test_missing_signature_is_refused(self) -> None:
        """Непустое решение без подписи не применяется"""

        code, payload = self.apply_accepted(sign="")
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))

    def test_unknown_decision_is_refused(self) -> None:
        """Неизвестное решение отвергается"""

        code, payload = self.apply_accepted(decision="maybe")
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))

    def test_duplicate_worksheet_row_is_refused(self) -> None:
        """Один и тот же finding дважды в worksheet отвергается"""

        row = self.decision_row()
        self.write_decisions(row, row)
        code, payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))

    def test_reject_duplicate_of_needs_a_scenario_id(self) -> None:
        """reject:duplicate_of без цели отвергается"""

        code, payload = self.apply_accepted(decision="reject:duplicate_of:")
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))

    def test_broken_worksheet_row_is_refused(self) -> None:
        """Строка с неверным числом колонок отвергается вместо догадок"""

        self.write_decisions("| " + " | ".join(["testy-case-list-repeat-call"] * 5) + " |")
        code, payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")
        self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))

    def test_empty_prompt_or_expect_is_prompt_required(self) -> None:
        """Пустые prompt и expect блокируют apply отдельным кодом"""

        for column in ("prompt", "expect"):
            with self.subTest(column=column):
                before = self.snapshot()
                code, payload = self.apply_accepted(**{column: ""})
                self.assertEqual((code, payload["code"]), (1, "prompt_required"))
                self.assertEqual(self.snapshot(), before)

    def test_human_fields_are_validated(self) -> None:
        """Домен, бюджет, этап, empty_guard, needs и плейсхолдеры проверяются до записи"""

        cases = {
            "unknown domain": {"domain": "nowhere"},
            "budget zero": {"budget": "0"},
            "budget not integer": {"budget": "two"},
            "stage four": {"stage": "4"},
            "empty_guard": {"empty_guard": "maybe"},
            "needs form": {"needs": "sandbox_project_id"},
            "needs unknown field": {"needs": "binding.nowhere"},
            "prompt placeholder": {"prompt": "Прочитай {nowhere}."},
            "prompt pipe": {"prompt": "Прочитай \\| кейсы."},
        }
        for name, overrides in cases.items():
            with self.subTest(name=name):
                before = self.snapshot()
                code, payload = self.apply_accepted(**overrides)
                self.assertEqual((code, payload["code"]), (1, "decisions_invalid"))
                self.assertEqual(self.snapshot(), before)

    # ------------------------------------------------------------------
    # Смерженный корпус
    # ------------------------------------------------------------------

    def test_accepted_corpus_shape_and_links_are_green(self) -> None:
        """После accept форма корпуса и двусторонние ссылки проходят штатный гейт"""

        read_target = finding()
        write_target = finding(finding_id="testy-suite-create-repeat-call", tool="testy_suite_create")
        self.write_bundle(bundle(read_target, write_target))
        self.write_decisions(self.decision_row(read_target), self.decision_row(write_target, domain="suite"))
        code, payload = self.run_cli("--decisions", self.decisions_path, "--approved-by", "maintainer")
        self.assertEqual(code, 0)
        self.assertEqual(payload["accepted"], 2)
        self.assertEqual(payload["pending_write_import"], 1)
        cases = cg.load_cases(self.cases_path, require_scenarios=True)
        scenarios = cs.read_rows(self.scenarios_path)
        errors, uncovered, _declared = cg.corpus_errors(cases, CATALOG)
        self.assertEqual(errors, [])
        self.assertEqual(uncovered, [])
        report = cg.scenario_report(
            rows=scenarios,
            catalog=CATALOG,
            cases=cases,
            repo_root=self.repo,
            snapshot=None,
        )
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["dangling"], [])
        self.assertEqual(report["one_way_links"], [])
        self.assertEqual(len(cases), len(SEED_CASES) + 2)
        self.assertEqual(len(scenarios), len(SEED_SCENARIOS) + 2)


    def test_last_report_wrapper_is_accepted(self) -> None:
        """Обёртка last-report.json распаковывает bundle перед worksheet phase"""

        self.write_bundle({"bundle": bundle(), "issue_url": "https://github.com/example/issues/new"})
        code, payload = self.run_cli("--emit-worksheet", self.worksheet_path)
        self.assertEqual(code, 0)
        self.assertEqual(payload["findings"], 1)

    def test_finding_id_must_be_path_safe(self) -> None:
        """Небезопасный finding_id не достигает имени replay case"""

        self.write_bundle(bundle(finding(finding_id="../escape")))
        before = self.snapshot()
        code, payload = self.run_cli("--emit-worksheet", self.worksheet_path)
        self.assertEqual((code, payload["code"]), (1, "bundle_invalid"))
        self.assertEqual(self.snapshot(), before)

    def test_write_draft_repeat_is_duplicate_case_id(self) -> None:
        """Повторное применение write-only finding не дублирует внешний draft"""

        target = finding(finding_id="testy-attachment-upload-repeat-call", tool="testy_attachment_upload")
        self.assertEqual(self.apply_accepted(target, domain="attachment")[0], 0)
        code, payload = self.apply_accepted(target, domain="attachment")
        self.assertEqual((code, payload["code"]), (1, "duplicate_case_id"))

    def test_corpus_paths_must_be_inside_same_repository(self) -> None:
        """Importer не принимает внешний cases.jsonl для signed apply"""

        external_cases = self.outside / "cases.jsonl"
        external_cases.write_text(self.cases_path.read_text(encoding="utf-8"), encoding="utf-8")
        code, payload = self.run_argv(
            [
                "--scenarios",
                str(self.scenarios_path),
                "--cases",
                str(external_cases),
                "--bundle",
                str(self.bundle_path),
                "--emit-worksheet",
                str(self.worksheet_path),
            ]
        )
        self.assertEqual((code, payload["code"]), (1, "corpus_scope"))


if __name__ == "__main__":
    unittest.main()
