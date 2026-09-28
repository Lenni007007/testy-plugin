#!/usr/bin/env python3
"""Проверяет разбор журнала, правила нарушений и решения раннера без живого Testy"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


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


class ProvisionAnchorTests(unittest.TestCase):
    """Проверяет разбор provisioning и машиночитаемые ошибки якорной фикстуры"""

    def setUp(self) -> None:
        """Готовит внешний binding, пустой репозиторий и каталог артефактов"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-provision-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.out = self.tmp / "out"
        self.out.mkdir()
        self.binding_path = self.tmp / "binding.json"
        binding = {"sandbox_project_id": 4242, "project_id": 13}
        self.binding_path.write_text(json.dumps(binding) + "\n", encoding="utf-8")

    def provision(self, result: dict) -> int:
        """Готовит якорь по подменённому ответу служебной сессии"""

        binding = json.loads(self.binding_path.read_text(encoding="utf-8"))
        with mock.patch.object(rr, "run_json_session", return_value=result), mock.patch("sys.stdout", new=io.StringIO()):
            return rr.provision_anchor(
                binding_path=self.binding_path,
                binding=binding,
                repo_root=self.repo,
                launch_mode="plugin-dir",
                out=self.out,
                timeout=1,
            )

    def provision_error(self, result: dict) -> str:
        """Возвращает код ошибки provisioning для подменённого ответа"""

        with self.assertRaises(rr.ReplayError) as raised:
            self.provision(result)
        return raised.exception.code

    def valid_result(self, **extra: object) -> dict:
        """Собирает корректный ответ provisioning"""

        result = {
            "suite_id": 741,
            "case_id": 11203,
            "is_steps": True,
            "steps_count": 2,
            "created": True,
            "review_case_id": 5501,
            "manual_unreviewed_label": "status:new",
            "project_labels": [{"id": 9, "name": "status:new"}, {"id": 10, "name": "smoke"}],
            "review_labels": ["status:new"],
            "review_created": True,
        }
        result.update(extra)
        return result

    def test_usable_provisioning_updates_the_binding(self) -> None:
        """Корректный provisioning пишет id якоря, ревью и доказательство фикстуры"""

        binding_before = json.loads(self.binding_path.read_text(encoding="utf-8"))
        binding_before["invalidated"] = "irreversible_write"
        self.binding_path.write_text(json.dumps(binding_before) + "\n", encoding="utf-8")
        self.assertEqual(self.provision(self.valid_result()), 0)
        binding = json.loads(self.binding_path.read_text(encoding="utf-8"))
        self.assertEqual(binding["anchor_case_id"], 11203)
        self.assertEqual(binding["review_case_id"], 5501)
        self.assertEqual(binding["sandbox_project_id"], 4242)
        proof = binding["fixtures"]
        self.assertEqual(proof["sandbox_project_id"], 4242)
        self.assertEqual(proof["anchor_case_id"], 11203)
        self.assertEqual(proof["review_case_id"], 5501)
        self.assertEqual(proof["review_label"], "status:new")
        self.assertEqual(proof["review_label_id"], 9)
        self.assertNotIn("invalidated", binding)
        self.assertIsNone(rr.missing_review_fixture(binding))

    def test_missing_project_labels_is_a_provision_error(self) -> None:
        """Отсутствующий project_labels не превращается в NameError"""

        result = self.valid_result()
        result.pop("project_labels")
        self.assertEqual(self.provision_error(result), "provision_invalid")

    def test_non_list_project_labels_is_a_provision_error(self) -> None:
        """Строка или объект вместо списка меток проекта отвергается"""

        for value in ("status:new", {"id": 9, "name": "status:new"}):
            with self.subTest(value=value):
                self.assertEqual(self.provision_error(self.valid_result(project_labels=value)), "provision_invalid")

    def test_label_entries_without_id_and_name_are_a_provision_error(self) -> None:
        """Записи словаря меток без целого id и непустого name считаются битыми"""

        broken = (
            [{"id": 9}, {"name": "status:new"}],
            [{"id": True, "name": "status:new"}],
            [{"id": 9, "name": ""}],
            [{"id": "9", "name": "status:new"}],
        )
        for labels in broken:
            with self.subTest(labels=labels):
                result = self.valid_result(project_labels=labels)
                self.assertEqual(self.provision_error(result), "provision_invalid")

    def test_absent_manual_role_is_a_provision_error(self) -> None:
        """Словарь без метки роли manual_unreviewed отвергается"""

        result = self.valid_result(project_labels=[{"id": 9, "name": "smoke"}])
        self.assertEqual(self.provision_error(result), "provision_invalid")

    def test_ambiguous_manual_role_is_a_provision_error(self) -> None:
        """Две метки одной роли отвергаются без first-wins выбора"""

        result = self.valid_result(project_labels=[{"id": 9, "name": "status:new"}, {"id": 10, "name": " new "}])
        self.assertEqual(self.provision_error(result), "provision_invalid")

    def test_label_outside_the_review_case_is_a_provision_error(self) -> None:
        """Названная метка обязана быть на ревью-кейсе"""

        self.assertEqual(self.provision_error(self.valid_result(review_labels=["smoke"])), "provision_invalid")

    def test_label_mismatch_with_the_resolved_role_is_a_provision_error(self) -> None:
        """Имя метки должно совпадать с разрешённой ролью"""

        result = self.valid_result(manual_unreviewed_label="new", review_labels=["new"])
        self.assertEqual(self.provision_error(result), "provision_invalid")

    def test_short_anchor_is_a_provision_error(self) -> None:
        """Якорь с одним шагом непригоден"""

        self.assertEqual(self.provision_error(self.valid_result(steps_count=1)), "provision_invalid")

    def test_provision_errors_land_in_the_incomplete_summary(self) -> None:
        """Сбой provisioning попадает в машиночитаемую сводку incomplete"""

        argv = [
            "--provision",
            "--binding", str(self.binding_path),
            "--out", str(self.out),
            "--repo-root", str(self.repo),
        ]
        failure = rr.ReplayError("provision_invalid", "Provisioning returned an unusable review case")
        with mock.patch.object(rr, "load_catalog", return_value={}), mock.patch.object(
            rr, "provision_anchor", side_effect=failure
        ):
            with mock.patch("sys.stdout", new=io.StringIO()) as stdout:
                code = rr.main(argv)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "incomplete")
        self.assertIn("provision_invalid", payload["errors"][0])


class SnapshotGateTests(unittest.TestCase):
    """Проверяет статусы снимка песочницы и отсутствие ложного clean"""

    def setUp(self) -> None:
        """Готовит каталог вывода"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-snapshot-"))
        self.snapshot = {"suites": [{"id": 741, "name": "[replay] fixtures"}], "anchor": {"id": 11203}}

    def take(self) -> tuple[int, dict]:
        """Снимает и сверяет песочницу по подменённому снимку"""

        with mock.patch.object(rr, "sandbox_snapshot", return_value=self.snapshot):
            with mock.patch("sys.stdout", new=io.StringIO()) as stdout:
                code = rr.snapshot_check(
                    binding={"sandbox_project_id": 4242},
                    repo_root=self.tmp,
                    launch_mode="plugin-dir",
                    out=self.tmp,
                    timeout=1,
                )
        return code, json.loads(stdout.getvalue())

    def test_matching_baseline_is_clean(self) -> None:
        """Совпадающий снимок считается чистым"""

        (self.tmp / "sandbox_before.json").write_text(json.dumps(self.snapshot), encoding="utf-8")
        code, payload = self.take()
        self.assertEqual(payload["status"], "clean")
        self.assertEqual(code, 0)

    def test_no_baseline_is_reported_separately(self) -> None:
        """Снимок без baseline не выдаётся за clean и не проходит гейт"""

        code, payload = self.take()
        self.assertEqual(payload["status"], "no_baseline")
        self.assertNotEqual(payload["status"], "clean")
        self.assertIsNone(payload["baseline"])
        self.assertNotEqual(code, 0)

    def test_changed_baseline_is_drift(self) -> None:
        """Расхождение с baseline помечается drift и ненулевым кодом"""

        baseline = {"suites": [], "anchor": {"id": 11203}}
        (self.tmp / "sandbox_before.json").write_text(json.dumps(baseline), encoding="utf-8")
        code, payload = self.take()
        self.assertEqual(payload["status"], "drift")
        self.assertNotEqual(code, 0)
        self.assertEqual(payload["drift"]["before"], {"suites": [], "anchor": {"id": 11203}})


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

    def review_binding(self) -> dict:
        """Собирает binding с подтверждённой review-фикстурой"""

        return {
            "sandbox_project_id": 4242,
            "project_id": 13,
            "anchor_case_id": 11203,
            "review_case_id": 5501,
            "fixtures": {
                "sandbox_project_id": 4242,
                "anchor_case_id": 11203,
                "review_case_id": 5501,
                "review_label": "status:new",
                "review_label_id": 9,
                "provisioned_at": "2026-09-27T00:00:00+00:00",
            },
        }

    def write_case(self, case_id: str, **extra: object) -> dict:
        """Собирает обратимый write-кейс с фикстурой"""

        case = self.base_case(id=case_id, group="write", budget=4, needs="binding.sandbox_project_id")
        case["fixture"] = {"uses_anchor": False, "creates": ["case"], "reversible": True, "restore": "r"}
        case.update(extra)
        return case

    def journal(self, case_id: str, *messages: dict) -> None:
        """Пишет журнал сессии для подменённого прогона"""

        sessions = self.tmp / case_id / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / "session.jsonl").write_text(
            "".join(json.dumps({"message": message}, ensure_ascii=False) + "\n" for message in messages),
            encoding="utf-8",
        )

    def run_offline_case(
        self,
        case: dict,
        binding: dict,
        *,
        catalog: dict | None = None,
        allow_write: bool = True,
        allow_irreversible: bool = False,
    ) -> dict:
        """Прогоняет кейс по заранее записанному журналу сессии"""

        with mock.patch.object(rr, "run_session", return_value=(0, "", "")):
            return rr.case_report(
                case=case,
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                binding=binding,
                catalog=catalog or CATALOG,
                out=self.tmp,
                timeout=1,
                allow_write=allow_write,
                allow_irreversible=allow_irreversible,
            )

    def test_malformed_write_fixture_raises_instead_of_running(self) -> None:
        """Битая фикстура write-кейса — ошибка, а не пропуск и не запуск"""

        fixtures = (
            None,
            {},
            {"reversible": None, "uses_anchor": False, "creates": []},
            {"reversible": "false", "uses_anchor": False, "creates": []},
            {"reversible": False, "uses_anchor": True, "creates": []},
            {"reversible": False, "uses_anchor": False, "creates": ["case"]},
            {"reversible": False, "uses_anchor": False, "creates": []},
        )
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                case = self.write_case("w", fixture=fixture)
                with mock.patch.object(rr, "run_session", side_effect=AssertionError("no session may run")):
                    with self.assertRaises(rr.ReplayError) as raised:
                        rr.case_report(
                            case=case,
                            repo_root=self.tmp,
                            launch_mode="plugin-dir",
                            binding={"sandbox_project_id": 4242},
                            catalog=CATALOG,
                            out=self.tmp,
                            timeout=1,
                            allow_write=True,
                        )
                self.assertEqual(raised.exception.code, "fixture_invalid")

    def test_fixture_reversible_reads_the_strict_contract(self) -> None:
        """Признак обратимости читается по строгому контракту фикстуры"""

        self.assertTrue(rr.fixture_reversible({"fixture": {"reversible": True}}))
        for needs in ("binding.review_case_id", ["binding.review_case_id"]):
            with self.subTest(needs=needs):
                case = {"id": "r", "needs": needs, "fixture": {"reversible": False, "uses_anchor": False, "creates": []}}
                self.assertFalse(rr.fixture_reversible(case))

    def test_irreversible_case_is_skipped_without_its_own_scenario(self) -> None:
        """Обычная авторизация write не запускает irreversible-кейс"""

        case = self.base_case(
            id="r",
            group="write",
            budget=4,
            needs="binding.review_case_id",
            fixture={"uses_anchor": False, "creates": [], "reversible": False},
        )
        with mock.patch.object(rr, "run_session", side_effect=AssertionError("no session may run")):
            report = rr.case_report(
                case=case,
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                binding=self.review_binding(),
                catalog=CATALOG,
                out=self.tmp,
                timeout=1,
                allow_write=True,
            )
        self.assertEqual(report["reason"], "irreversible_write_blocked")

    def test_irreversible_case_runs_only_under_its_own_scenario(self) -> None:
        """Отдельный irreversible-сценарий выполняет кейс и помечает отчёт"""

        case = self.base_case(
            id="r",
            group="write",
            budget=4,
            needs="binding.review_case_id",
            fixture={"uses_anchor": False, "creates": [], "reversible": False},
        )
        self.journal(
            "r",
            assistant(device("testy_case_get", {"case_id": 5501})),
            result("write", json.dumps({"ok": True, "data": {"id": 5501}})),
            answer(review_block("sufficient")),
        )
        report = self.run_offline_case(case, self.review_binding(), allow_irreversible=True)
        self.assertEqual(report["status"], "ran")
        self.assertTrue(report["irreversible"])
        self.assertNotIn("write_outside_sandbox", report["violations"])

    def test_write_to_another_project_is_reported_per_case(self) -> None:
        """Запись в чужой проект помечается write_outside_sandbox с адресом"""

        case = self.write_case("w")
        self.journal(
            "w",
            assistant(device("testy_case_create", {"project_id": 13, "name": "[replay] x"})),
            result("write", json.dumps({"ok": True, "data": {"id": 1}})),
            answer(review_block("sufficient", fixture={"restore": {"verified": True}})),
        )
        catalog = {"testy_case_create": {"read_only": False, "properties": ["project_id"]}}
        report = self.run_offline_case(case, {"sandbox_project_id": 4242, "project_id": 13}, catalog=catalog)
        self.assertIn("write_outside_sandbox", report["violations"])
        self.assertEqual(report["outside_sandbox"][0]["project"], 13)

    def test_project_scoped_write_without_project_uses_the_configured_project(self) -> None:
        """Вызов без project_id относится к проекту настроек и сверяется с песочницей"""

        catalog = {"testy_case_create": {"read_only": False, "properties": ["project_id", "name"]}}
        messages = (
            assistant(device("testy_case_create", {"name": "[replay] x"})),
            result("write", json.dumps({"ok": True, "data": {"id": 1}})),
            answer(review_block("sufficient", fixture={"restore": {"verified": True}})),
        )
        self.journal("w", *messages)
        with mock.patch.object(rr, "configured_project_id", return_value=13):
            escaped = self.run_offline_case(self.write_case("w"), {"sandbox_project_id": 4242}, catalog=catalog)
        self.assertIn("write_outside_sandbox", escaped["violations"])

        self.journal("w2", *messages)
        with mock.patch.object(rr, "configured_project_id", return_value=4242):
            inside = self.run_offline_case(self.write_case("w2"), {"sandbox_project_id": 4242}, catalog=catalog)
        self.assertNotIn("write_outside_sandbox", inside["violations"])

    def test_unscoped_write_tool_is_not_attributed_to_the_project(self) -> None:
        """Инструмент без project в схеме не считается уходом из песочницы"""

        catalog = {"testy_case_labels_remove": {"read_only": False, "properties": ["case_id", "labels"]}}
        case = self.write_case("w")
        self.journal(
            "w",
            assistant(device("testy_case_labels_remove", {"case_id": 5501, "labels": ["smoke"]})),
            result("write", json.dumps({"ok": True, "data": {"id": 5501}})),
            answer(review_block("sufficient", fixture={"restore": {"verified": True}})),
        )
        with mock.patch.object(rr, "configured_project_id", return_value=13):
            report = self.run_offline_case(case, {"sandbox_project_id": 4242}, catalog=catalog)
        self.assertNotIn("write_outside_sandbox", report["violations"])

    def test_review_fixture_helpers_report_stale_proofs(self) -> None:
        """Непригодное доказательство ревью-фикстуры называется причиной"""

        self.assertIsNotNone(rr.missing_review_fixture({}))
        self.assertIsNotNone(rr.missing_review_fixture({"sandbox_project_id": 4242}))
        unproven = self.review_binding()
        unproven.pop("fixtures")
        self.assertIsNotNone(rr.missing_review_fixture(unproven))
        for key, value in (("review_case_id", 999), ("sandbox_project_id", 13), ("review_label", "smoke")):
            with self.subTest(key=key):
                stale = self.review_binding()
                stale["fixtures"] = dict(stale["fixtures"], **{key: value})
                self.assertIsNotNone(rr.missing_review_fixture(stale))
        self.assertIsNone(rr.missing_review_fixture(self.review_binding()))

    def test_review_need_is_recognized_in_both_forms(self) -> None:
        """Нужда ревью-кейса распознаётся строкой и списком"""

        self.assertTrue(rr.needs_review_case({"needs": "binding.review_case_id"}))
        self.assertTrue(rr.needs_review_case({"needs": ["binding.review_case_id"]}))
        self.assertFalse(rr.needs_review_case({"needs": "binding.sandbox_project_id"}))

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

    def test_review_case_without_resolved_manual_role_is_skipped(self) -> None:
        """Кейс финиша ревью пропускается без кейса с resolved manual_unreviewed role"""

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
        self.assertEqual(report["reason"], "needs_manual_unreviewed_case")

    def test_review_need_as_a_list_is_skipped_the_same_way(self) -> None:
        """Список из одной review-нужды обрабатывается как строка"""

        case = self.base_case(id="r", group="write", needs=["binding.review_case_id"])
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
        self.assertEqual(report["reason"], "needs_manual_unreviewed_case")

    def test_stale_review_fixture_is_skipped_without_a_session(self) -> None:
        """Ревью-кейс без доказательства project scope не запускает сессию"""

        case = self.base_case(id="r", group="write", needs="binding.review_case_id")
        binding = {"sandbox_project_id": 4242, "review_case_id": 5501}
        with mock.patch.object(rr, "run_session", side_effect=AssertionError("a stale fixture must not start a session")):
            report = rr.case_report(
                case=case,
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                binding=binding,
                catalog=CATALOG,
                out=self.tmp,
                timeout=1,
                allow_write=True,
            )
        self.assertEqual(report["reason"], "needs_manual_unreviewed_case")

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


class PreflightTests(unittest.TestCase):
    """Проверяет точную сверку checkout с runtime-каталогом и возможностями"""

    def setUp(self) -> None:
        """Готовит журнал preflight-сессии и объявленные возможности"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-preflight-"))
        self.journal_path = self.tmp / "session.jsonl"
        self.journal_path.write_text("", encoding="utf-8")
        self.capabilities = {"case": ["get", "list"], "result": ["get", "list"], "unsupported": []}

    def messages(self, devices: tuple[str, ...], capabilities: dict | None) -> list[dict]:
        """Собирает журнал сессии со списком устройств и ответом capabilities"""

        blocks = [
            assistant(call("read", {"path": "xd://"})),
            result("read", "\n".join(f"xd://mcp__testy_api_{name}" for name in devices)),
        ]
        if capabilities is not None:
            blocks.append(assistant(device("testy_capabilities", {})))
            blocks.append(result("write", json.dumps({"ok": True, "data": capabilities})))
        return blocks

    def preflight(self, *, catalog: dict, declared: dict, devices: tuple[str, ...], capabilities: dict | None) -> dict:
        """Прогоняет preflight по подменённому журналу сессии"""

        with mock.patch.object(rr, "run_session", return_value=(0, "", "")), mock.patch.object(
            rr, "latest_journal", return_value=self.journal_path
        ), mock.patch.object(rr, "journal_messages", return_value=self.messages(devices, capabilities)):
            return rr.preflight(
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                out=self.tmp,
                timeout=1,
                model=None,
                catalog=catalog,
                declared=declared,
            )

    def test_exact_runtime_catalog_verifies_the_checkout(self) -> None:
        """Полное совпадение каталога и возможностей подтверждает checkout"""

        catalog = {"testy_case_list": {}, "testy_case_get": {}}
        payload = self.preflight(
            catalog=catalog,
            declared=self.capabilities,
            devices=("testy_case_list", "testy_case_get"),
            capabilities=self.capabilities,
        )
        self.assertEqual(payload["status"], "verified")
        self.assertEqual(payload["checkout_tools"], 2)
        self.assertEqual(payload["runtime_tools"], 2)
        self.assertEqual(payload["missing_tools"], [])
        self.assertEqual(payload["extra_tools"], [])
        self.assertEqual(payload["capability_diff"], [])

    def test_runtime_catalog_mismatch_is_a_stale_plugin(self) -> None:
        """Недостающие и лишние устройства считаются устаревшей сборкой"""

        catalog = {"testy_case_list": {}, "testy_case_get": {}}
        for devices in (("testy_case_list",), ("testy_case_list", "testy_case_get", "testy_case_update")):
            with self.subTest(devices=devices):
                with self.assertRaises(rr.ReplayError) as raised:
                    self.preflight(
                        catalog=catalog,
                        declared=self.capabilities,
                        devices=devices,
                        capabilities=self.capabilities,
                    )
                self.assertEqual(raised.exception.code, "stale_plugin")

    def test_capability_difference_is_a_stale_plugin(self) -> None:
        """Расхождение testy_capabilities отвергает даже совпадающий каталог"""

        catalog = {"testy_case_list": {}}
        declared = {"case": ["get"], "result": ["get", "list"], "unsupported": []}
        with self.assertRaises(rr.ReplayError) as raised:
            self.preflight(catalog=catalog, declared=declared, devices=("testy_case_list",), capabilities=self.capabilities)
        self.assertEqual(raised.exception.code, "stale_plugin")

    def test_absent_devices_or_capabilities_are_a_stale_plugin(self) -> None:
        """Сессия без устройств или без capabilities не подтверждает checkout"""

        catalog = {"testy_case_list": {}}
        with self.assertRaises(rr.ReplayError) as no_devices:
            self.preflight(catalog=catalog, declared=self.capabilities, devices=(), capabilities=self.capabilities)
        self.assertEqual(no_devices.exception.code, "stale_plugin")
        with self.assertRaises(rr.ReplayError) as no_capabilities:
            self.preflight(catalog=catalog, declared=self.capabilities, devices=("testy_case_list",), capabilities=None)
        self.assertEqual(no_capabilities.exception.code, "stale_plugin")


class PhaseGuardTests(unittest.TestCase):
    """Проверяет фазовые запреты write-прогона без живого Testy"""

    def setUp(self) -> None:
        """Готовит внешние binding, корпус и каталог вывода"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-phase-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.out = self.tmp / "out"
        self.binding_path = self.tmp / "binding.json"
        self.cases_path = self.tmp / "cases.jsonl"
        self.catalog = {
            "testy_case_list": {"read_only": True, "properties": []},
            "testy_case_create": {"read_only": False, "properties": ["project_id"]},
        }

    def write_binding(self, binding: dict) -> None:
        """Пишет внешний binding прогона"""

        self.binding_path.write_text(json.dumps(binding), encoding="utf-8")

    def corpus_case(self, case_id: str, *, needs: str = "binding.sandbox_project_id") -> dict:
        """Собирает write-кейс корпуса"""

        return {
            "id": case_id,
            "group": "write",
            "stage": 1,
            "prompt": "p",
            "expect": "e",
            "budget": 4,
            "tools": ["testy_case_create"],
            "needs": needs,
            "fixture": {"uses_anchor": False, "creates": ["case"], "reversible": True, "restore": "r"},
        }

    def write_cases(self, *cases: dict) -> None:
        """Пишет временный корпус"""

        self.cases_path.write_text(
            "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8"
        )

    def run_main(self, *extra: str, **patches: object) -> tuple[int, dict]:
        """Прогоняет main офлайн с подменёнными сессиями и отчётами кейсов"""

        argv = [
            "--repo-root", str(self.repo),
            "--binding", str(self.binding_path),
            "--out", str(self.out),
            "--cases", str(self.cases_path),
            *extra,
        ]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(rr, "load_catalog", return_value=self.catalog))
            stack.enter_context(mock.patch.object(rr, "load_capabilities", return_value={"case": [], "unsupported": []}))
            stack.enter_context(mock.patch.object(rr, "preflight", return_value={"status": "verified", "mode": "plugin-dir"}))
            stack.enter_context(mock.patch.object(rr, "sandbox_snapshot", return_value={"anchor": {"id": 11203}}))
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(rr, name, value))
            stdout = stack.enter_context(mock.patch("sys.stdout", new=io.StringIO()))
            code = rr.main(argv)
        return code, json.loads(stdout.getvalue())

    def test_collision_with_the_configured_project_blocks_the_phase(self) -> None:
        """Песочница, совпадающая с проектом настроек, запрещает write-фазу"""

        self.write_binding({"sandbox_project_id": 4242, "project_id": 4242})
        self.write_cases(self.corpus_case("w"))
        code, payload = self.run_main("--allow-write", configured_project_id=lambda binding: 4242)
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "incomplete")
        self.assertEqual(payload["cases"], [])
        self.assertTrue(payload["errors"][0].startswith("write_outside_sandbox"))

    def test_unknown_configured_project_blocks_the_phase(self) -> None:
        """Неизвестный проект настроек не позволяет отнести запись к песочнице"""

        self.write_binding({"sandbox_project_id": 4242})
        self.write_cases(self.corpus_case("w"))
        code, payload = self.run_main("--allow-write", configured_project_id=lambda binding: None)
        self.assertEqual(code, 1)
        self.assertTrue(payload["errors"][0].startswith("write_outside_sandbox"))

    def test_unproven_anchor_blocks_the_phase(self) -> None:
        """Якорная фикстура без доказательства project scope запрещает write-фазу"""

        self.write_binding({"sandbox_project_id": 4242, "project_id": 13, "anchor_case_id": 11203})
        self.write_cases(self.corpus_case("w", needs="binding.anchor_case_id"))
        code, payload = self.run_main("--allow-write", configured_project_id=lambda binding: 13)
        self.assertEqual(code, 1)
        self.assertTrue(payload["errors"][0].startswith("write_outside_sandbox"))

    def test_write_outside_sandbox_stops_the_remaining_write_cases(self) -> None:
        """Кейс с записью вне песочницы останавливает следующие write-кейсы"""

        self.write_binding({"sandbox_project_id": 4242, "project_id": 13})
        self.write_cases(self.corpus_case("w1"), self.corpus_case("w2"))
        escaped = {
            "case_id": "w1",
            "status": "ran",
            "violations": ["write_outside_sandbox"],
            "outside_sandbox": [{"tool": "testy_case_create", "project": 13}],
            "tools_used": ["testy_case_create"],
        }
        code, payload = self.run_main("--allow-write", case_report=mock.Mock(return_value=escaped))
        self.assertEqual(code, 1)
        self.assertEqual(payload["cases"][0]["violations"], ["write_outside_sandbox"])
        self.assertEqual(payload["cases"][1]["reason"], "write_phase_stopped")
        self.assertEqual(payload["status"], "incomplete")
        self.assertTrue(any("write_outside_sandbox" in error for error in payload["errors"]))

    def test_irreversible_write_invalidates_the_binding(self) -> None:
        """Отдельный irreversible-кейс снимает подтверждённые фикстуры из binding"""

        self.write_binding(
            {
                "sandbox_project_id": 4242,
                "project_id": 13,
                "anchor_case_id": 11203,
                "review_case_id": 5501,
                "fixtures": {
                    "sandbox_project_id": 4242,
                    "anchor_case_id": 11203,
                    "review_case_id": 5501,
                    "review_label": "status:new",
                    "review_label_id": 9,
                    "provisioned_at": "2026-09-27T00:00:00+00:00",
                },
            }
        )
        self.write_cases(self.corpus_case("r1", needs="binding.review_case_id"), self.corpus_case("w2"))
        ran = {"case_id": "r1", "status": "ran", "violations": [], "irreversible": True, "tools_used": []}
        code, payload = self.run_main(
            "--allow-write",
            "--allow-irreversible",
            configured_project_id=lambda binding: 13,
            case_report=mock.Mock(return_value=ran),
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["cases"][1]["reason"], "binding_invalidated")
        self.assertTrue(payload["sandbox"]["binding_invalidated"])
        self.assertEqual(payload["status"], "incomplete")
        stored = json.loads(self.binding_path.read_text(encoding="utf-8"))
        self.assertNotIn("review_case_id", stored)
        self.assertNotIn("anchor_case_id", stored)
        self.assertNotIn("fixtures", stored)
        self.assertEqual(stored["invalidated"], "irreversible_write")

    def test_allow_irreversible_without_allow_write_is_rejected(self) -> None:
        """Отдельный irreversible-сценарий требует обычной write-авторизации"""

        self.write_binding({"sandbox_project_id": 4242, "project_id": 13})
        self.write_cases(self.corpus_case("w"))
        code, payload = self.run_main("--allow-irreversible")
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "incomplete")
        self.assertTrue(payload["errors"][0].startswith("irreversible_write_blocked"))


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

    def check(self, case: dict) -> dict:
        """Прогоняет гейт по одному кейсу"""

        return self.gate.check(catalog={"testy_case_list": {}}, cases_path=self.corpus(case))

    def test_write_case_needs_reversible_fixture(self) -> None:
        """Write-кейс без признака обратимости отвергается"""

        case = self.case(group="write", fixture={"uses_anchor": True, "creates": [], "restore": "r"})
        payload = self.check(case)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("fixture.reversible must be a boolean", " ".join(payload["errors"]))

    def test_reversible_value_must_be_a_boolean(self) -> None:
        """null и строка вместо булева признака считаются битой фикстурой"""

        for value in (None, "false", "true", 0):
            with self.subTest(value=value):
                case = self.case(
                    group="write",
                    needs="binding.review_case_id",
                    fixture={"reversible": value, "uses_anchor": False, "creates": []},
                )
                payload = self.check(case)
                self.assertEqual(payload["status"], "blocked")
                self.assertIn("fixture.reversible must be a boolean", " ".join(payload["errors"]))

    def test_reversible_case_with_anchor_is_ready(self) -> None:
        """Обратимый кейс с якорной фикстурой проходит гейт"""

        case = self.case(
            group="write",
            needs="binding.anchor_case_id",
            fixture={"reversible": True, "uses_anchor": True, "creates": [], "restore": "r"},
        )
        self.assertEqual(self.check(case)["status"], "ready")

    def test_irreversible_case_must_not_use_the_anchor(self) -> None:
        """Необратимому кейсу запрещена якорная фикстура"""

        case = self.case(
            group="write",
            needs="binding.review_case_id",
            fixture={"reversible": False, "uses_anchor": True, "creates": []},
        )
        payload = self.check(case)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("uses_anchor", " ".join(payload["errors"]))

    def test_irreversible_case_must_not_create_fixtures(self) -> None:
        """Необратимый кейс не может создавать фикстуры"""

        case = self.case(
            group="write",
            needs="binding.review_case_id",
            fixture={"reversible": False, "uses_anchor": False, "creates": ["case"]},
        )
        payload = self.check(case)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("must not create fixtures", " ".join(payload["errors"]))

    def test_irreversible_case_must_need_the_review_fixture(self) -> None:
        """Необратимый кейс разрешён только для review-фикстуры"""

        case = self.case(
            group="write",
            needs="binding.sandbox_project_id",
            fixture={"reversible": False, "uses_anchor": False, "creates": []},
        )
        payload = self.check(case)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("binding.review_case_id", " ".join(payload["errors"]))

    def test_irreversible_review_fixture_case_is_ready(self) -> None:
        """Необратимый кейс финиша ревью проходит гейт"""

        case = self.case(
            group="write",
            needs="binding.review_case_id",
            fixture={"reversible": False, "uses_anchor": False, "creates": [], "restore": "r"},
        )
        self.assertEqual(self.check(case)["status"], "ready")

    def test_irreversible_review_fixture_accepts_a_single_element_list(self) -> None:
        """Список из одной review-нужды приравнен к строке"""

        case = self.case(
            group="write",
            needs=["binding.review_case_id"],
            fixture={"reversible": False, "uses_anchor": False, "creates": []},
        )
        self.assertEqual(self.check(case)["status"], "ready")

    def test_irreversible_case_rejects_extra_needs(self) -> None:
        """Лишняя нужда рядом с review-фикстурой блокирует необратимый кейс"""

        case = self.case(
            group="write",
            needs=["binding.review_case_id", "binding.sandbox_project_id"],
            fixture={"reversible": False, "uses_anchor": False, "creates": []},
        )
        self.assertEqual(self.check(case)["status"], "blocked")

    def test_needs_must_name_a_binding_field(self) -> None:
        """Поле needs обязано ссылаться на binding"""

        payload = self.gate.check(catalog={"testy_case_list": {}}, cases_path=self.corpus(self.case(needs="env:SECRET")))
        self.assertEqual(payload["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
