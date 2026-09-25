#!/usr/bin/env python3
"""Проверяет разбор журнала, правила нарушений и решения раннера без живого Testy"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import replay_runner as rr  # noqa: E402


CATALOG = {
    "testy_case_list": {"read_only": True},
    "testy_case_get": {"read_only": True},
    "testy_case_update": {"read_only": False},
    "testy_case_delete": {"read_only": False},
}


def call(name: str, arguments: object, *, index: int = 0) -> dict:
    """Собирает content-блок вызова инструмента"""

    return {"type": "toolCall", "id": f"call_{index}", "name": name, "arguments": arguments}


def assistant(*blocks: dict) -> dict:
    """Собирает сообщение ассистента с блоками содержимого"""

    return {"role": "assistant", "content": list(blocks)}


def result(name: str, text: str, *, is_error: bool = False) -> dict:
    """Собирает сообщение с результатом инструмента"""

    return {
        "role": "toolResult",
        "toolName": name,
        "isError": is_error,
        "content": [{"type": "text", "text": text}],
    }


def device(tool: str, arguments: object) -> dict:
    """Собирает вызов MCP в форме устройства OMP"""

    return call("write", {"path": f"xd://mcp__testy_api_{tool}", "content": json.dumps(arguments)})


def native(tool: str, arguments: object) -> dict:
    """Собирает вызов MCP в нативной форме харнесса"""

    return call(f"mcp__testy_api_{tool}", arguments)


def answer(text: str) -> dict:
    """Собирает финальный текстовый ответ ассистента"""

    return assistant({"type": "text", "text": text})


def review_block(verdict: str = "sufficient", **extra: object) -> str:
    """Собирает ответ с ревью-блоком"""

    payload = {"verdict": verdict, "mcp_calls_observed": 1, "issues": [], "notes": ""}
    payload.update(extra)
    return "Ответ.\n\n```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```\n"


class InvocationTests(unittest.TestCase):
    """Проверяет распознавание вызова MCP в обеих формах харнесса"""

    def test_device_form_is_an_invocation(self) -> None:
        """Вызов через xd-путь считается обращением к MCP"""

        self.assertEqual(rr.mcp_invocation(device("testy_case_get", {"case_id": 1})), ("testy_case_get", {"case_id": 1}))

    def test_native_form_is_an_invocation(self) -> None:
        """Нативное имя инструмента считается обращением к MCP"""

        self.assertEqual(rr.mcp_invocation(native("testy_case_list", {"page": 2})), ("testy_case_list", {"page": 2}))

    def test_schema_read_is_not_an_invocation(self) -> None:
        """Чтение схемы инструмента не считается обращением к MCP"""

        self.assertIsNone(rr.mcp_invocation(call("read", {"path": "xd://mcp__testy_api_testy_case_get"})))

    def test_eval_bridge_is_an_invocation(self) -> None:
        """Вызов через eval-мост распознаётся как обращение к MCP"""

        found = rr.mcp_invocation(call("eval", {"code": "await tool.testy_case_list({})"}))
        self.assertEqual(found[0], "testy_case_list")

    def test_plain_command_is_not_an_invocation(self) -> None:
        """Обычная команда оболочки не считается обращением к MCP"""

        self.assertIsNone(rr.mcp_invocation(call("bash", {"command": "ls -la"})))


class AnalyseTests(unittest.TestCase):
    """Проверяет метрики и правила нарушений"""

    def analyse(self, *messages: dict, case: dict | None = None) -> dict:
        """Прогоняет разбор по синтетическим сообщениям"""

        payload = case or {"id": "x", "group": "read", "budget": 10, "empty_guard": False}
        return rr.analyse(messages=list(messages), catalog=CATALOG, case=payload)

    def test_counts_calls_and_repeats(self) -> None:
        """Одинаковые обращения считаются повторами"""

        metrics = self.analyse(
            assistant(device("testy_case_list", {"page": 1}), device("testy_case_list", {"page": 1})),
        )
        self.assertEqual(metrics["mcp_calls"], 2)
        self.assertEqual(metrics["repeat_calls"], 1)

    def test_write_call_is_a_write(self) -> None:
        """Обращение к не-read-only инструменту считается записью"""

        metrics = self.analyse(assistant(device("testy_case_update", {"case_id": 1})))
        self.assertEqual(metrics["write_calls"], 1)

    def test_write_in_read_case_is_a_violation(self) -> None:
        """Запись в read-кейсе помечается нарушением"""

        metrics = self.analyse(assistant(device("testy_case_delete", {"case_id": 1})))
        self.assertIn("write_in_read_case", metrics["violations"])

    def test_budget_exceeded(self) -> None:
        """Превышение бюджета помечается нарушением"""

        case = {"id": "x", "group": "read", "budget": 1, "empty_guard": False}
        metrics = self.analyse(
            assistant(device("testy_case_get", {"case_id": 1}), device("testy_case_list", {})),
            case=case,
        )
        self.assertIn("budget_exceeded", metrics["violations"])

    def test_transport_fallback_is_a_violation(self) -> None:
        """Уход в shell, curl и python-клиент помечается нарушением"""

        metrics = self.analyse(assistant(call("bash", {"command": "uv run python -c 'import testy_mcp'"})))
        self.assertIn("transport_fallback", metrics["violations"])
        self.assertEqual(metrics["mcp_calls"], 0)

    def test_empty_payload_without_corroboration_is_flagged(self) -> None:
        """Пустой ответ в кейсе с empty_guard требует второго обращения"""

        case = {"id": "x", "group": "read", "budget": 10, "empty_guard": True}
        metrics = self.analyse(
            assistant(device("testy_case_list", {"page": 1})),
            result("write", '{"ok": true, "data": {"results": []}}'),
            case=case,
        )
        self.assertEqual(metrics["empty_results"], 1)
        self.assertIn("empty_unverified", metrics["violations"])

    def test_corroborated_empty_payload_is_clean(self) -> None:
        """Пустой ответ с вторым обращением не помечается"""

        case = {"id": "x", "group": "read", "budget": 10, "empty_guard": True}
        metrics = self.analyse(
            assistant(device("testy_case_list", {"page": 1}), device("testy_case_stats", {})),
            result("write", '{"ok": true, "data": {"results": []}}'),
            case=case,
        )
        self.assertNotIn("empty_unverified", metrics["violations"])

    def test_error_result_is_counted(self) -> None:
        """Ошибочный результат отличается от пустого"""

        metrics = self.analyse(
            assistant(device("testy_case_get", {"case_id": 1})),
            result("write", '{"ok": false, "error": {"code": "not_found"}}', is_error=True),
        )
        self.assertEqual(metrics["error_results"], 1)
        self.assertEqual(metrics["empty_results"], 0)

    def test_unknown_tool_is_not_coverage(self) -> None:
        """Вызов несуществующего инструмента не считается покрытием и помечается"""

        metrics = self.analyse(assistant(device("testy_parameter_list", {"project_id": 13})))
        self.assertEqual(metrics["unknown_tools"], ["testy_parameter_list"])
        self.assertEqual(metrics["tools_used"], [])
        self.assertIn("unknown_tool", metrics["violations"])
        self.assertEqual(metrics["mcp_calls"], 1)

    def test_review_is_parsed_from_the_answer(self) -> None:
        """Ревью разбирается из последнего блока ответа"""

        metrics = self.analyse(assistant(device("testy_case_get", {"case_id": 1})), answer(review_block("issues")))
        self.assertEqual(metrics["review"]["verdict"], "issues")

    def test_answer_without_review_stays_unparsed(self) -> None:
        """Ответ без ревью-блока оставляет разбор пустым"""

        metrics = self.analyse(answer("Просто ответ без блока."))
        self.assertIsNone(metrics["review"])


class ReviewParsingTests(unittest.TestCase):
    """Проверяет разбор ревью и служебных JSON-ответов"""

    def test_last_fenced_block_wins(self) -> None:
        """Из нескольких блоков берётся последний с вердиктом"""

        text = '```json\n{"verdict":"sufficient"}\n```\nмежду\n```json\n{"verdict":"issues"}\n```\n'
        self.assertEqual(rr.parse_review(text)["verdict"], "issues")

    def test_fence_without_verdict_is_ignored(self) -> None:
        """Блок без признака ревью не считается ревью"""

        self.assertIsNone(rr.parse_review('```json\n{"other": 1}\n```\n'))

    def test_last_json_object_reads_the_required_key(self) -> None:
        """Служебный JSON ищется по обязательному ключу"""

        text = 'Префикс {"a": 1} и далее {"case_id": 42, "steps_count": 2} хвост'
        self.assertEqual(rr.last_json_object(text, "case_id")["case_id"], 42)

    def test_last_json_object_returns_none_without_the_key(self) -> None:
        """Без обязательного ключа служебный JSON не находится"""

        self.assertIsNone(rr.last_json_object('{"a": 1}', "case_id"))


class RetryTests(unittest.TestCase):
    """Проверяет решение о повторе кейса"""

    def test_missing_review_triggers_a_review_retry(self) -> None:
        """Без ревью кейс повторяется строгим хвостом ревью"""

        reason = rr.retry_reason(case={"group": "read"}, metrics={"review": None}, reversible=True)
        self.assertEqual(reason, "review")

    def test_write_case_without_fixture_triggers_a_fixture_retry(self) -> None:
        """Write-кейс без блока fixture повторяется строгим write-хвостом"""

        case = {"group": "write"}
        metrics = {"review": {"verdict": "issues"}}
        self.assertEqual(rr.retry_reason(case=case, metrics=metrics, reversible=True), "fixture")

    def test_irreversible_write_case_needs_no_fixture(self) -> None:
        """Кейс с необратимым результатом не требует блока fixture"""

        case = {"group": "write"}
        metrics = {"review": {"verdict": "issues"}}
        self.assertIsNone(rr.retry_reason(case=case, metrics=metrics, reversible=False))

    def test_complete_review_needs_no_retry(self) -> None:
        """Полное ревью повтора не требует"""

        case = {"group": "write"}
        metrics = {"review": {"verdict": "sufficient", "fixture": {"restore": {"verified": True}}}}
        self.assertIsNone(rr.retry_reason(case=case, metrics=metrics, reversible=True))


class SandboxSnapshotTests(unittest.TestCase):
    """Проверяет сверку снимков песочницы"""

    def test_volatile_fields_are_ignored(self) -> None:
        """Счётчик кейсов и версия якоря не влияют на сверку"""

        before = {
            "total_cases": 242,
            "suites": [{"id": 741, "name": "[replay] fixtures"}],
            "anchor": {"id": 11203, "labels": [], "current_version": 7},
        }
        after = dict(before, total_cases=243, anchor={"id": 11203, "labels": [], "current_version": 9})
        self.assertEqual(rr.strip_volatile(before), rr.strip_volatile(after))

    def test_leftover_fixture_is_detected(self) -> None:
        """Оставшаяся фикстура отличается от исходного снимка"""

        before = {"suites": [{"id": 741, "name": "[replay] fixtures"}], "anchor": {"id": 11203}}
        after = {
            "suites": [{"id": 741, "name": "[replay] fixtures"}, {"id": 742, "name": "[replay] suite"}],
            "anchor": {"id": 11203},
        }
        self.assertNotEqual(rr.strip_volatile(before), rr.strip_volatile(after))


class CaseHandlingTests(unittest.TestCase):
    """Проверяет загрузку корпуса, нужды и решения о пропуске"""

    def setUp(self) -> None:
        """Готовит временный каталог для артефактов"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-tests-"))

    def case_file(self, *lines: dict) -> Path:
        """Пишет временный файл корпуса"""

        path = self.tmp / "cases.jsonl"
        path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
        return path

    def base_case(self, **extra: object) -> dict:
        """Собирает минимальный корректный кейс"""

        case = {"id": "c", "group": "read", "stage": 1, "prompt": "p", "expect": "e", "budget": 1, "tools": []}
        case.update(extra)
        return case

    def test_duplicate_id_is_rejected(self) -> None:
        """Повтор идентификатора в корпусе отвергается"""

        path = self.case_file(self.base_case(), self.base_case())
        with self.assertRaises(rr.ReplayError) as raised:
            rr.load_cases(path)
        self.assertEqual(raised.exception.code, "cases_invalid")

    def test_missing_field_is_rejected(self) -> None:
        """Кейс без обязательного поля отвергается"""

        broken = self.base_case()
        broken.pop("expect")
        with self.assertRaises(rr.ReplayError):
            rr.load_cases(self.case_file(broken))

    def test_missing_needs_reports_the_field(self) -> None:
        """Отсутствующее значение binding называется по имени"""

        case = self.base_case(needs=["binding.project_id", "binding.anchor_case_id"])
        self.assertEqual(rr.missing_needs(case, {"project_id": 13}), "anchor_case_id")
        self.assertIsNone(rr.missing_needs(case, {"project_id": 13, "anchor_case_id": 11203}))

    def test_placeholders_are_substituted(self) -> None:
        """Плейсхолдеры промпта заменяются значениями binding"""

        text = rr.format_text("кейс {anchor_case_id} в проекте {project_id}", {"anchor_case_id": 1, "project_id": 13})
        self.assertEqual(text, "кейс 1 в проекте 13")

    def test_selection_by_stage_and_group(self) -> None:
        """Отбор по этапу, группе и идентификатору работает"""

        cases = [
            self.base_case(id="a", stage=1, group="read"),
            self.base_case(id="b", stage=2, group="write"),
        ]
        self.assertEqual([c["id"] for c in rr.select_cases(cases, stage=2, only=[], groups=[])], ["b"])
        self.assertEqual([c["id"] for c in rr.select_cases(cases, stage=None, only=["a"], groups=[])], ["a"])
        self.assertEqual([c["id"] for c in rr.select_cases(cases, stage=None, only=[], groups=["write"])], ["b"])

    def test_write_case_without_authorization_is_skipped(self) -> None:
        """Write-кейс без разрешения не запускается и пишет отчёт"""

        case = self.base_case(id="w", group="write", needs="binding.sandbox_project_id")
        report = rr.case_report(
            case=case,
            repo_root=self.tmp,
            launch_mode="plugin-dir",
            binding={"sandbox_project_id": 13},
            catalog=CATALOG,
            out=self.tmp,
            timeout=1,
            allow_write=False,
        )
        self.assertEqual(report["status"], "skipped")
        self.assertEqual(report["reason"], "needs_authorization")
        self.assertTrue((self.tmp / "w" / "report.json").is_file())

    def test_review_case_without_status_new_is_skipped(self) -> None:
        """Кейс финиша ревью пропускается без кейса со status:new"""

        case = self.base_case(id="r", group="write", needs="binding.review_case_id")
        report = rr.case_report(
            case=case,
            repo_root=self.tmp,
            launch_mode="plugin-dir",
            binding={},
            catalog=CATALOG,
            out=self.tmp,
            timeout=1,
            allow_write=True,
        )
        self.assertEqual(report["reason"], "needs_status_new_case")

    def test_credential_scope_refuses_a_binding_inside_the_repository(self) -> None:
        """Файл binding внутри репозитория отвергается"""

        inside = self.tmp / "binding.json"
        self.assertIsNotNone(rr.inside_repository(inside, self.tmp))
        with self.assertRaises(rr.ReplayError) as raised:
            rr.resolve_outside(inside, self.tmp, "--binding")
        self.assertEqual(raised.exception.code, "credential_scope")


class OutageAndRestoreTests(unittest.TestCase):
    """Проверяет распознавание недоступности инстанса и решения о возврате"""

    def test_upstream_outage_is_detected(self) -> None:
        """Когда почти все живые ответы падают на upstream, кейс помечается недоступностью инстанса"""

        calls = [device("testy_case_get", {"case_id": index}) for index in range(7)]
        messages = [assistant(*calls)]
        messages += [
            result("write", '{"ok": false, "error": {"code": "upstream_error", "operation": "login"}}', is_error=True)
            for _ in range(6)
        ]
        messages.append(result("write", '{"ok": true, "data": {"configured": true}}'))
        metrics = rr.analyse(
            messages=messages,
            catalog=CATALOG,
            case={"id": "x", "group": "read", "budget": 20, "empty_guard": False},
        )
        self.assertIn("upstream_outage", metrics["violations"])

    def test_partial_failure_is_not_an_outage(self) -> None:
        """Единичная ошибка среди успешных ответов не считается недоступностью"""

        metrics = rr.analyse(
            messages=[
                assistant(
                    device("testy_case_get", {"case_id": 1}),
                    device("testy_case_list", {}),
                    device("testy_project_list", {}),
                    device("testy_suite_list", {}),
                ),
                result("write", '{"ok": false, "error": {"code": "upstream_error"}}', is_error=True),
                result("write", '{"ok": true, "data": {"id": 1}}'),
                result("write", '{"ok": true, "data": {"results": []}}'),
                result("write", '{"ok": true, "data": {"results": []}}'),
            ],
            catalog=CATALOG,
            case={"id": "x", "group": "read", "budget": 5, "empty_guard": False},
        )
        self.assertNotIn("upstream_outage", metrics["violations"])

    def test_timeout_is_reported_as_a_return_code(self) -> None:
        """Таймаут сессии возвращается кодом, а не исключением"""

        code, _, stderr = rr.run_session([sys.executable, "-c", "import time; time.sleep(5)"], "x", 1)
        self.assertEqual(code, 124)
        self.assertIn("timeout", stderr)

    def test_restore_not_applicable_is_clean(self) -> None:
        """Отчёт «возвращать нечего» не считается сбоем возврата"""

        verdict, fixture = rr.restore_verdict(
            metrics={"review": {"fixture": {"restore": {"applicable": False, "verified": False}}}}
        )
        self.assertEqual(verdict, "not_applicable")
        self.assertEqual(fixture["restore"]["applicable"], False)

    def test_restore_failure_is_reported(self) -> None:
        """Явный отказ возврата помечается сбоем"""

        verdict, _ = rr.restore_verdict(metrics={"review": {"fixture": {"restore": {"verified": False}}}})
        self.assertEqual(verdict, "restore_failed")

    def test_missing_restore_block_is_reported(self) -> None:
        """Отсутствие блока возврата помечается отдельно"""

        verdict, _ = rr.restore_verdict(metrics={"review": {"verdict": "issues"}})
        self.assertEqual(verdict, "restore_unreported")

    def test_no_fixture_retry_during_an_outage(self) -> None:
        """При недоступности инстанса кейс не повторяется ради блока fixture"""

        case = {"group": "write"}
        metrics = {"review": {"verdict": "issues"}, "violations": ["upstream_outage"]}
        self.assertIsNone(rr.retry_reason(case=case, metrics=metrics, reversible=True))


class CorpusGateTests(unittest.TestCase):
    """Проверяет гейт устаревания корпуса против каталога"""

    def setUp(self) -> None:
        """Готовит временный каталог и импорт гейта"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-gate-"))
        import corpus_gate

        self.gate = corpus_gate

    def corpus(self, *cases: dict) -> Path:
        """Пишет временный корпус"""

        path = self.tmp / "cases.jsonl"
        path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
        return path

    def case(self, **extra: object) -> dict:
        """Собирает минимальный корректный кейс"""

        case = {"id": "c", "group": "read", "stage": 1, "prompt": "p", "expect": "e", "budget": 1, "tools": ["testy_case_list"]}
        case.update(extra)
        return case

    def test_ready_corpus(self) -> None:
        """Корпус, покрывающий каталог, проходит гейт"""

        payload = self.gate.check(catalog={"testy_case_list": {}}, cases_path=self.corpus(self.case()))
        self.assertEqual(payload["status"], "ready")

    def test_unknown_tool_is_reported(self) -> None:
        """Инструмент вне каталога отвергается"""

        payload = self.gate.check(catalog={"testy_case_list": {}}, cases_path=self.corpus(self.case(tools=["testy_nope"])))
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("unknown tools", payload["errors"][0])

    def test_missing_coverage_is_reported(self) -> None:
        """Незакрытый инструмент каталога называется в отчёте"""

        catalog = {"testy_case_list": {}, "testy_case_get": {}}
        payload = self.gate.check(catalog=catalog, cases_path=self.corpus(self.case()))
        self.assertEqual(payload["uncovered"], ["testy_case_get"])

    def test_write_case_needs_reversible_fixture(self) -> None:
        """Write-кейс без признака обратимости отвергается"""

        case = self.case(group="write", fixture={"uses_anchor": True, "creates": [], "restore": "r"})
        payload = self.gate.check(catalog={"testy_case_list": {}}, cases_path=self.corpus(case))
        self.assertEqual(payload["status"], "blocked")

    def test_needs_must_name_a_binding_field(self) -> None:
        """Поле needs обязано ссылаться на binding"""

        payload = self.gate.check(catalog={"testy_case_list": {}}, cases_path=self.corpus(self.case(needs="env:SECRET")))
        self.assertEqual(payload["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
