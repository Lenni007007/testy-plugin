#!/usr/bin/env python3
"""Проверяет разбор журнала, правила нарушений и решения раннера без живого Testy"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import replay_runner as rr  # noqa: E402

from testy_mcp.server import CORE_TOOL_NAMES, select_tools  # noqa: E402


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

    def test_scripted_write_is_not_attributed_to_a_project(self) -> None:
        """Запись через скрипт помечается scripted_write и не приписывается песочнице"""

        metrics = self.analyse(
            assistant(call("eval", {"code": "await tool.testy_case_update({\"case_id\": 1})"})),
            case={"id": "w", "group": "write", "budget": 10, "empty_guard": False},
        )
        self.assertEqual(metrics["write_calls"], 1)
        self.assertIn(rr.SCRIPTED_WRITE, metrics["violations"])
        self.assertEqual(metrics["write_targets"], [])

    def test_scripted_read_is_not_a_write(self) -> None:
        """Скриптовое чтение остаётся чтением и не даёт нарушения области"""

        metrics = self.analyse(
            assistant(call("eval", {"code": "await tool.testy_case_list({})"})),
            case={"id": "w", "group": "write", "budget": 10, "empty_guard": False},
        )
        self.assertEqual(metrics["write_calls"], 0)
        self.assertEqual(metrics["violations"], [])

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


    def test_argument_signature_keeps_keys_and_types_only(self) -> None:
        """Подпись аргументов не раскрывает значения и credential-ключи"""

        signature = rr.argument_signature(
            {"project_id": 13, "name": "customer secret", "api_token": "hunter2", "labels": ["status:new"]},
        )
        self.assertIn("project_id:int", signature)
        self.assertNotIn("customer secret", signature)
        self.assertNotIn("hunter2", signature)
        self.assertNotIn("api_token", signature)

    def test_redacted_review_drops_resource_ids_and_free_text(self) -> None:
        """Report review сохраняет только verdict и безопасные признаки fixture"""

        safe = rr.redacted_review(
            {
                "verdict": "sufficient",
                "notes": "project_id=13 token=hunter2",
                "fixture": {
                    "anchor_case_id": 11203,
                    "created": [{"tool": "testy_case_create", "id": 991}],
                    "restore": {"verified": True, "applicable": True, "proof": "case_id=991"},
                },
            },
        )
        text = json.dumps(safe, ensure_ascii=False)
        self.assertEqual(safe["verdict"], "sufficient")
        self.assertNotIn("11203", text)
        self.assertNotIn("991", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("anchor_case_id", text)
        self.assertEqual(safe["fixture"]["restore"], {"verified": True, "applicable": True})


class EvidenceStateTests(unittest.TestCase):
    """Проверяет строгие условия признания replay evidence"""

    def test_insufficient_review_never_proves_a_scenario(self) -> None:
        """Недостаточный verdict ревью блокирует evidence"""

        state = rr.evidence_state(
            case={"group": "read", "scenarios": ["scenario"]},
            report={"status": "ran", "review": {"verdict": "issues"}, "violations": []},
        )
        self.assertFalse(state["evidence"])
        self.assertIn("review_insufficient", state["evidence_blockers"])

    def test_write_evidence_requires_sandbox_parity(self) -> None:
        """Write evidence нельзя засчитать без совпавших sandbox snapshots"""

        state = rr.evidence_state(
            case={"group": "write", "scenarios": ["scenario"]},
            report={"status": "ran", "review": {"verdict": "sufficient"}, "restore": "verified", "violations": []},
            sandbox_parity=False,
        )
        self.assertFalse(state["evidence"])
        self.assertIn("sandbox_parity_unconfirmed", state["evidence_blockers"])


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

    def test_write_tail_forbids_creating_what_cannot_be_deleted(self) -> None:
        """Стандартный write-хвост требует сначала проверить право на удаление"""

        self.assertIn("удалить", rr.WRITE_TAIL)
        self.assertIn("contract_gap", rr.WRITE_TAIL)

    def test_write_tail_pins_writes_to_the_named_sandbox(self) -> None:
        """Стандартный write-хвост запрещает писать в проект из конфига"""

        self.assertIn("testy_config", rr.WRITE_TAIL)
        self.assertIn("песочница", rr.WRITE_TAIL)

    def test_sandbox_snapshot_covers_parameters(self) -> None:
        """Снимок песочницы собирает параметры, иначе возврат к исходному состоянию не доказан"""

        self.assertIn("parameters", rr.SANDBOX_PROMPT)
        self.assertIn("group_name", rr.SANDBOX_PROMPT)

    def test_provisioning_seeds_a_missing_role_label(self) -> None:
        """Промпт provisioning велит завести метку роли, если словарь проекта пуст"""

        self.assertIn("testy_label_create", rr.PROVISION_PROMPT)

    def test_label_objects_and_names_are_both_accepted(self) -> None:
        """Метки ревью принимаются и объектами, и именами"""

        self.assertEqual(self.provision(self.valid_result(review_labels=[{"id": 9, "name": "status:new"}])), 0)
        binding = json.loads(self.binding_path.read_text(encoding="utf-8"))
        self.assertEqual(binding["review_case_id"], 5501)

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

        case = {"id": "c", "group": "read", "stage": 1, "prompt": "p", "expect": "e", "budget": 1, "tools": [], "scenarios": ["test"]}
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
        """Запись в чужой проект помечается без раскрытия project id"""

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
        self.assertEqual(report["outside_sandbox"][0], {"tool": "testy_case_create", "scope": "outside_sandbox"})

    def test_write_to_a_project_the_case_created_is_in_scope(self) -> None:
        """Проект, созданный самим кейсом и объявленный в fixture, не считается выходом из песочницы"""

        case = self.write_case("w")
        self.journal(
            "w",
            assistant(device("testy_project_create", {"name": "[replay] project"})),
            result("write", json.dumps({"ok": True, "data": {"id": 18, "name": "[replay] project"}})),
            assistant(device("testy_project_update", {"project_id": 18, "patch": {"name": "renamed"}})),
            result("write", json.dumps({"ok": True, "data": {"id": 18}})),
            answer(
                review_block(
                    "sufficient",
                    fixture={"created": [{"tool": "testy_project_create", "id": 18}], "restore": {"verified": True}},
                )
            ),
        )
        catalog = {
            "testy_project_create": {"read_only": False, "properties": ["name"]},
            "testy_project_update": {"read_only": False, "properties": ["project_id", "patch"]},
        }
        report = self.run_offline_case(case, {"sandbox_project_id": 4242, "project_id": 13}, catalog=catalog)
        self.assertNotIn("write_outside_sandbox", report["violations"])

    def test_write_to_a_foreign_project_is_still_reported(self) -> None:
        """Проект, которого кейс не создавал, по-прежнему считается выходом из песочницы"""

        case = self.write_case("w")
        self.journal(
            "w",
            assistant(device("testy_project_update", {"project_id": 18, "patch": {"name": "renamed"}})),
            result("write", json.dumps({"ok": True, "data": {"id": 18}})),
            answer(review_block("sufficient", fixture={"created": [], "restore": {"verified": True}})),
        )
        catalog = {"testy_project_update": {"read_only": False, "properties": ["project_id", "patch"]}}
        report = self.run_offline_case(case, {"sandbox_project_id": 4242, "project_id": 13}, catalog=catalog)
        self.assertIn("write_outside_sandbox", report["violations"])

    def test_payload_driven_write_without_project_is_not_attributed(self) -> None:
        """Пустой payload не доказывает, что запись ушла в проект из конфига"""

        catalog = {"testy_case_bulk_copy": {"read_only": False, "properties": ["payload", "include_suite_tree"]}}
        self.journal(
            "w",
            assistant(device("testy_case_bulk_copy", {"payload": {}})),
            result("write", json.dumps({"ok": False, "error": {"code": "validation_error"}}), is_error=True),
            answer(review_block("sufficient", fixture={"restore": {"verified": True}})),
        )
        report = self.run_offline_case(self.write_case("w"), {"sandbox_project_id": 4242, "project_id": 13}, catalog=catalog)
        self.assertNotIn("write_outside_sandbox", report["violations"])

    def test_payload_project_still_checks_against_the_sandbox(self) -> None:
        """Проект внутри payload по-прежнему сверяется с песочницей"""

        catalog = {"testy_case_bulk_copy": {"read_only": False, "properties": ["payload"]}}
        self.journal(
            "w",
            assistant(device("testy_case_bulk_copy", {"payload": {"project": 13}})),
            result("write", json.dumps({"ok": True, "data": {"copied": 1}})),
            answer(review_block("sufficient", fixture={"restore": {"verified": True}})),
        )
        report = self.run_offline_case(self.write_case("w"), {"sandbox_project_id": 4242, "project_id": 13}, catalog=catalog)
        self.assertIn("write_outside_sandbox", report["violations"])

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
        self.fingerprint = {"match": "match", "sha256": "sha256:test", "mismatches": []}

    def messages(
        self,
        devices: tuple[str, ...],
        capabilities: dict | None,
        fingerprint: dict | None | str = "default",
    ) -> list[dict]:
        """Собирает журнал сессии со списком устройств, ответом capabilities и отпечатком"""

        blocks = [
            assistant(call("read", {"path": "xd://"})),
            result("read", "\n".join(f"xd://mcp__testy_api_{name}" for name in devices)),
        ]
        if capabilities is not None:
            blocks.append(assistant(device("testy_capabilities", {})))
            blocks.append(result("write", json.dumps({"ok": True, "data": capabilities})))
        resolved = self.fingerprint if fingerprint == "default" else fingerprint
        if resolved is not None:
            blocks.append(assistant(device("testy_instance_info", {})))
            blocks.append(result("write", json.dumps({"ok": True, "data": {"route_fingerprint": resolved}})))
        return blocks

    def preflight(
        self,
        *,
        catalog: dict,
        declared: dict,
        devices: tuple[str, ...],
        capabilities: dict | None,
        fingerprint: dict | None | str = "default",
    ) -> dict:
        """Прогоняет preflight по подменённому журналу сессии"""

        with mock.patch.object(rr, "run_session", return_value=(0, "", "")), mock.patch.object(
            rr, "latest_journal", return_value=self.journal_path
        ), mock.patch.object(
            rr, "journal_messages", return_value=self.messages(devices, capabilities, fingerprint)
        ):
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
        with self.assertRaises(rr.ReplayError) as no_fingerprint:
            self.preflight(
                catalog=catalog,
                declared=self.capabilities,
                devices=("testy_case_list",),
                capabilities=self.capabilities,
                fingerprint=None,
            )
        self.assertEqual(no_fingerprint.exception.code, "stale_plugin")

    def test_matching_fingerprint_verifies_without_drift(self) -> None:
        """Совпавший отпечаток подтверждает checkout и не даёт drift"""

        payload = self.preflight(
            catalog={"testy_case_list": {}},
            declared=self.capabilities,
            devices=("testy_case_list",),
            capabilities=self.capabilities,
        )

        self.assertEqual(payload["status"], "verified")
        self.assertEqual(payload["route_fingerprint"]["match"], "match")
        self.assertEqual(payload["upstream_drift"], [])

    def test_removed_live_route_is_reported_as_drift(self) -> None:
        """Маршрут, отсутствующий на живом инстансе, попадает в upstream_drift"""

        payload = self.preflight(
            catalog={"testy_case_list": {}},
            declared=self.capabilities,
            devices=("testy_case_list",),
            capabilities=self.capabilities,
            fingerprint={
                "match": "drift:removed",
                "sha256": "sha256:test",
                "mismatches": [
                    {"path": "/api/v2/testrun/", "expected_exists": True, "observed_exists": False},
                ],
            },
        )

        self.assertEqual(payload["upstream_drift"], ["live_route_removed:/api/v2/testrun/"])
        self.assertEqual(payload["route_fingerprint"]["match"], "drift:removed")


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
            "scenarios": [f"test-{case_id}"],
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

        case = {"id": "c", "group": "read", "stage": 1, "prompt": "p", "expect": "e", "budget": 1, "tools": ["testy_case_list"], "scenarios": ["test"]}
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


SERVICE_SOURCE = '''
class TestyService:
    """Минимальный сервис для разбора capabilities() через AST"""

    def capabilities(self) -> dict:
        """Возвращает объявленные возможности"""

        return {"case": ["list", "get"], "unsupported": ["user_manage"]}
'''


class ScenarioCatalogGateTests(unittest.TestCase):
    """Проверяет двустороннюю трассируемость каталога бизнес-сценариев"""

    def setUp(self) -> None:
        """Готовит временный checkout с MCP-каталогом, unit-тестами и каталогом сценариев"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-scenarios-"))
        self.repo = self.tmp / "repo"
        (self.repo / "testy-mcp/testy_mcp").mkdir(parents=True)
        (self.repo / "testy-mcp/testy_mcp/_service.py").write_text(SERVICE_SOURCE, encoding="utf-8")
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_server.py").write_text(
            "def test_alpha():\n    pass\n\n\nclass TestBeta:\n    def test_gamma(self):\n        pass\n",
            encoding="utf-8",
        )
        self.catalog_dir = self.repo / "skills/testy-case-replay"
        self.catalog_dir.mkdir(parents=True)
        self.catalog_path = self.catalog_dir / "business_scenarios.jsonl"
        self.cases_path = self.repo / "cases.jsonl"
        import corpus_gate

        self.gate = corpus_gate

    def case(self, scenario: str = "scenario", **extra: object) -> dict:
        """Собирает минимальный корректный кейс со ссылкой на сценарий"""

        case = {"id": "c", "group": "read", "stage": 1, "prompt": "p", "expect": "e", "budget": 1, "tools": ["testy_case_list"], "scenarios": [scenario]}
        case.update(extra)
        return case

    def scenario(self, **extra: object) -> dict:
        """Собирает минимальный корректный сценарий"""

        row = {
            "id": "scenario",
            "title": "List cases",
            "domain": "case",
            "kind": "operation",
            "status": "unreviewed",
            "actors": ["member"],
            "sources": [{"type": "plugin_capability", "path": "testy-mcp/testy_mcp/_service.py", "symbol": "TestyService.capabilities.case.list"}],
            "tools": ["testy_case_list"],
            "replay_cases": ["c"],
            "unit_tests": [],
            "required_evidence": ["unit"],
        }
        row.update(extra)
        return row

    def write(self, *rows: dict) -> None:
        """Пишет каталог сценариев"""

        self.catalog_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    def snapshot(self, **extra: object) -> Path:
        """Пишет минимальный upstream-снимок и возвращает путь"""

        payload = {
            "schema_version": 1,
            "generated_at": "2026-01-01T00:00:00.000+00:00",
            "source": {"commit": "0" * 40, "commit_short": "00000000", "url": "https://example.invalid/testy"},
            "files": [{"path": "backend/testy/core/api/v2/urls.py", "digest": "sha256:" + "0" * 64, "bytes": 1}],
            "routes": [],
            "websockets": [],
            "models": [],
            "enums": [],
            "permissions": {"action_groups": [], "base_permissions": [], "classes": [], "codename_symbols": [], "codenames": []},
            "tests": {"expectations": [], "files": [], "groups": [], "negative_error_symbols": []},
            "docs": {"sections": [], "flow_sections": [], "flows": [], "labels": []},
            "swagger": [],
        }
        payload.update(extra)
        path = self.repo / "snapshot.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def corpus(self, *cases: dict) -> Path:
        """Пишет временный корпус кейсов"""

        self.cases_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
        return self.cases_path

    def check(self, *, strict: bool = False, cases: tuple[dict, ...] | None = None, catalog: dict | None = None, snapshot: Path | None = None, **kwargs: object) -> dict:
        """Прогоняет гейт по записанному каталогу сценариев"""

        return self.gate.check(
            catalog=catalog if catalog is not None else {"testy_case_list": {}},
            cases_path=self.corpus(*(cases if cases is not None else (self.case(),))),
            scenario_catalog_path=self.catalog_path,
            upstream_snapshot_path=snapshot,
            require_approved=strict,
            **kwargs,
        )

    def test_unreviewed_catalog_is_provisional_not_blocked(self) -> None:
        """Начальный каталог остаётся ready и перечисляет unreviewed"""

        self.write(self.scenario())
        payload = self.check()
        self.assertEqual(payload["status"], "ready")
        self.assertTrue(payload["provisional"])
        self.assertEqual(payload["unreviewed"], ["scenario"])
        self.assertEqual(payload["missing_evidence"], [])
        self.assertEqual(payload["drift"], [])

    def test_strict_mode_blocks_unreviewed(self) -> None:
        """Строгий режим требует классификации всех сценариев"""

        self.write(self.scenario())
        payload = self.check(strict=True)
        self.assertEqual(payload["status"], "blocked")
        self.assertFalse(payload["provisional"])

    def test_malformed_schema_is_reported(self) -> None:
        """Битая схема сценария названа в отчёте"""

        self.write({"id": "scenario", "kind": "nonsense", "status": "unreviewed"})
        payload = self.check()
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("missing scenario fields", " ".join(payload["errors"]))

    def test_unknown_kind_and_evidence_are_reported(self) -> None:
        """Неизвестные kind, status и тип evidence отвергаются"""

        self.write(self.scenario(kind="nonsense", required_evidence=["magic"]))
        payload = self.check()
        self.assertEqual(payload["status"], "blocked")
        joined = " ".join(payload["errors"])
        self.assertIn("kind must be one of", joined)
        self.assertIn("unknown evidence types", joined)

    def test_unknown_tool_is_reported(self) -> None:
        """Инструмент вне каталога невозможен в сценарии"""

        self.write(self.scenario(tools=["testy_nope"]))
        payload = self.check()
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["unknown_tools"], ["testy_nope"])

    def test_tools_may_be_empty_only_for_gaps(self) -> None:
        """Пустой список инструментов разрешён только gap-сценарию"""

        self.write(self.scenario(tools=[]))
        self.assertIn("tools may be empty only for a gap", " ".join(self.check()["errors"]))
        self.write(self.scenario(kind="gap", tools=[]))
        self.assertEqual(self.check()["status"], "ready")

    def test_dangling_case_reference_is_reported(self) -> None:
        """Ссылка на несуществующий кейс названа dangling"""

        self.write(self.scenario(replay_cases=["missing"]))
        payload = self.check()
        self.assertIn("missing", " ".join(payload["dangling"]))
        self.assertEqual(payload["status"], "blocked")

    def test_dangling_scenario_reference_is_reported(self) -> None:
        """Кейс не может ссылаться на отсутствующий сценарий"""

        self.write(self.scenario(id="other", replay_cases=["c"]))
        payload = self.check()
        self.assertIn("scenario", " ".join(payload["dangling"]) + " ".join(payload["errors"]))
        self.assertEqual(payload["status"], "blocked")

    def test_one_way_link_is_reported(self) -> None:
        """Односторонняя связь сценарий→кейс отвергается"""

        self.write(self.scenario(replay_cases=[]))
        payload = self.check()
        self.assertTrue(payload["one_way_links"])
        self.assertEqual(payload["status"], "blocked")

    def test_case_without_scenarios_needs_them_in_scenario_mode(self) -> None:
        """Каталог сценариев требует поле scenarios у каждого кейса"""

        self.write(self.scenario(replay_cases=[]))
        legacy_case = {"id": "c", "group": "read", "stage": 1, "prompt": "p", "expect": "e", "budget": 1, "tools": ["testy_case_list"]}
        with self.assertRaises(rr.ReplayError):
            self.check(cases=(legacy_case,))
        self.cases_path.write_text(json.dumps(legacy_case, ensure_ascii=False) + "\n", encoding="utf-8")
        legacy = self.gate.check(catalog={"testy_case_list": {}}, cases_path=self.cases_path)
        self.assertEqual(legacy["status"], "ready")

    def test_unit_nodes_are_validated_by_ast(self) -> None:
        """Unit-узлы проверяются разбором AST, включая форму Class::test"""

        self.write(self.scenario(status="approved", unit_tests=["tests/test_server.py::test_alpha"], required_evidence=["unit"]))
        self.assertEqual(self.check()["status"], "ready")
        self.write(self.scenario(status="approved", unit_tests=["tests/test_server.py::TestBeta::test_gamma"], required_evidence=["unit"]))
        self.assertEqual(self.check()["status"], "ready")
        self.write(self.scenario(status="approved", unit_tests=["tests/test_server.py::test_missing"], required_evidence=["unit"]))
        payload = self.check()
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("test_missing", " ".join(payload["errors"]))

    def test_approved_scenario_without_unit_evidence_is_missing_evidence(self) -> None:
        """Approved-сценарий без требуемого unit evidence назван в missing_evidence"""

        self.write(self.scenario(status="approved", unit_tests=[]))
        payload = self.check()
        self.assertEqual(payload["missing_evidence"], ["scenario"])
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(self.check(strict=True)["status"], "blocked")

    def test_approved_scenario_must_declare_evidence(self) -> None:
        """Approved-сценарий обязан объявить требуемое evidence"""

        self.write(self.scenario(status="approved", required_evidence=[]))
        self.assertIn("must declare the evidence", " ".join(self.check()["errors"]))

    def test_excluded_scenario_needs_owner_approval(self) -> None:
        """Исключение без reason/approved_by/approved_at блокируется"""

        self.write(self.scenario(status="excluded", tools=[]))
        payload = self.check()
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("approved_by", " ".join(payload["errors"]))
        self.write(
            self.scenario(
                status="excluded",
                tools=[],
                reason="internal_non_user_facing:GET /api/v2/system/messages/",
                approved_by="owner",
                approved_at="2026-01-01",
            )
        )
        payload = self.check()
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["status_counts"], {"approved": 0, "excluded": 1, "unreviewed": 0})

    def test_excluded_reason_must_use_a_closed_prefix(self) -> None:
        """Причина исключения обязана начинаться с одного из закрытых префиксов"""

        self.write(
            self.scenario(status="excluded", tools=[], reason="не нужно", approved_by="owner", approved_at="2026-01-01")
        )
        self.assertIn("reason must start with one of", " ".join(self.check()["errors"]))

    def test_duplicate_of_must_name_an_existing_scenario(self) -> None:
        """duplicate_of обязан указывать на существующий id сценария"""

        self.write(
            self.scenario(
                status="excluded",
                tools=[],
                reason="duplicate_of:missing-scenario",
                approved_by="owner",
                approved_at="2026-01-01",
            )
        )
        self.assertIn("duplicate_of target missing-scenario does not exist", " ".join(self.check()["errors"]))
        self.write(
            self.scenario(id="first", tools=["testy_case_list"]),
            self.scenario(
                id="second",
                status="excluded",
                tools=[],
                replay_cases=[],
                reason="duplicate_of:first",
                approved_by="owner",
                approved_at="2026-01-01",
            ),
        )
        self.assertEqual(self.check(cases=(self.case("first"),))["status"], "ready")

    def test_source_must_exist_in_the_checkout(self) -> None:
        """Источник сценария обязан существовать в checkout"""

        self.write(self.scenario(sources=[{"type": "plugin_path", "path": "missing/file.md", "symbol": "x"}]))
        payload = self.check()
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("absent from the checkout", " ".join(payload["errors"]))

    def test_capability_source_must_exist_and_link_its_tool(self) -> None:
        """Capability-символ проверяется по checkout и обязан ссылаться на свой инструмент"""

        self.write(self.scenario(sources=[{"type": "plugin_capability", "path": "testy-mcp/testy_mcp/_service.py", "symbol": "TestyService.capabilities.case.missing"}]))
        self.assertIn("absent from the checkout", " ".join(self.check()["errors"]))
        self.write(self.scenario(sources=[{"type": "plugin_capability", "path": "testy-mcp/testy_mcp/_service.py", "symbol": "TestyService.capabilities.case.get"}]))
        catalog = {"testy_case_list": {}, "testy_case_get": {}}
        payload = self.check(catalog=catalog, cases=(self.case(tools=["testy_case_list", "testy_case_get"]),))
        self.assertIn("is not linked", " ".join(payload["errors"]))
        self.write(self.scenario(tools=["testy_case_list"], sources=[{"type": "plugin_capability", "path": "testy-mcp/testy_mcp/_service.py", "symbol": "TestyService.capabilities.case.list"}]))
        self.assertEqual(self.check()["status"], "ready")

    def candidate_ids(self, snapshot: Path) -> set[str]:
        """Пересобирает inventory-кандидатов тем же кодом, что и гейт"""

        import upstream_inventory as ui

        payload = json.loads(snapshot.read_text(encoding="utf-8"))
        built = ui.build_candidates(payload, repo_root=self.repo)
        return {item["id"] for item in built["candidates"]}

    def test_candidate_classification_counts_the_inventory(self) -> None:
        """Кандидат из inventory присутствует и классифицируется по статусу"""

        snapshot = self.snapshot()
        identifiers = sorted(self.candidate_ids(snapshot))
        self.assertEqual(len(identifiers), 2)
        self.write(self.scenario(id=identifiers[0], sources=[{"type": "plugin_capability", "path": "testy-mcp/testy_mcp/_service.py", "symbol": "TestyService.capabilities.case.list"}]))
        payload = self.check(snapshot=snapshot, cases=(self.case(identifiers[0]),))
        self.assertEqual(payload["candidates"]["total"], len(identifiers))
        self.assertEqual(payload["candidates"]["classified"], 0)
        self.assertEqual(payload["candidates"]["missing"], [identifiers[1]])
        self.assertEqual(payload["candidates"]["unclassified"], [identifiers[0]])
        self.assertIn(f"candidate:{identifiers[1]}", payload["drift"])

    def test_scenario_outside_the_inventory_is_unknown(self) -> None:
        """Сценарий без plugin-пути и вне inventory считается необъяснённым"""

        self.write(self.scenario())
        payload = self.check(snapshot=self.snapshot())
        self.assertEqual(payload["candidates"]["unknown"], ["scenario"])

    def test_candidate_count_survives_without_the_snapshot(self) -> None:
        """Без снимка гейт не выдумывает числа кандидатов"""

        self.write(self.scenario())
        payload = self.check()
        self.assertIsNone(payload["candidates"]["total"])

    def test_snapshot_drift_is_reported(self) -> None:
        """Кандидат вне каталога и чужая схема снимка дают drift"""

        snapshot = self.snapshot(schema_version=999, routes=[{"method": "GET", "path": "/api/v2/cases/", "view": "TestCaseViewSet", "name": None, "source": "backend/testy/core/api/v2/urls.py"}])
        self.write(self.scenario())
        payload = self.check(snapshot=snapshot)
        expected = self.candidate_ids(snapshot)
        self.assertEqual(payload["candidates"]["total"], len(expected))
        self.assertTrue(payload["candidates"]["missing"])
        self.assertLessEqual(set(payload["candidates"]["missing"]), expected)
        self.assertTrue(any(entry.startswith("candidate:") for entry in payload["drift"]))
        self.assertIn("snapshot_schema:999", payload["drift"])
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(self.check(strict=True, snapshot=snapshot, cases=(self.case(),))["status"], "blocked")

    def test_snapshot_source_path_is_checked(self) -> None:
        """Источник upstream обязан присутствовать в снимке"""

        self.write(self.scenario(sources=[{"type": "upstream_route", "path": "backend/testy/missing/urls.py", "symbol": "x"}]))
        payload = self.check(snapshot=self.snapshot(), cases=(self.case(),))
        self.assertIn("absent from the upstream snapshot", " ".join(payload["errors"]))
        self.assertIn("source:backend/testy/missing/urls.py", payload["drift"])


PERMISSION_CASE = {
    "id": "perm-readonly-write-denied",
    "group": "permission",
    "stage": 3,
    "actor": "read_only",
    "permission": {"tool": "testy_case_update", "expect": "denied", "accept": ["permission_denied"], "writes": True},
    "budget": 5,
    "empty_guard": False,
    "scenarios": ["gap-permission-matrix"],
}


class PermissionCaseTests(unittest.TestCase):
    """Проверяет группу permission: ожидание по правам вместо ревью"""

    def analyse(self, *messages: dict, case: dict | None = None) -> dict:
        """Прогоняет разбор по синтетическому журналу"""

        payload = dict(case or PERMISSION_CASE)
        return rr.analyse(messages=list(messages), catalog=CATALOG, case=payload)

    def test_denied_expectation_is_met_by_permission_denied(self) -> None:
        """Отказ, ожидаемый от read-only, подтверждается кодом permission_denied"""

        metrics = self.analyse(
            assistant(device("testy_case_update", {"case_id": 1})),
            result("testy_case_update", json.dumps({"ok": False, "error": {"code": "permission_denied"}}), is_error=True),
        )
        self.assertEqual(metrics["permission"]["observed"], "permission_denied")
        self.assertTrue(metrics["permission"]["ok"])
        self.assertIsNone(metrics["permission"]["failed_tool"])
        self.assertEqual(metrics["violations"], [])

    def test_unexpected_write_allowed_is_a_violation(self) -> None:
        """Запись, прошедшая там, где ждали отказ, помечается отдельным нарушением"""

        metrics = self.analyse(
            assistant(device("testy_case_update", {"case_id": 1})),
            result("testy_case_update", json.dumps({"ok": True, "data": {}})),
        )
        self.assertEqual(metrics["permission"]["observed"], "ok")
        self.assertFalse(metrics["permission"]["ok"])
        self.assertIn(rr.UNEXPECTED_WRITE_ALLOWED, metrics["violations"])
        self.assertEqual(metrics["permission"]["failed_tool"], "testy_case_update")

    def test_unmet_expectation_is_reported_without_write_success(self) -> None:
        """Иная ошибка вместо ожидаемого отказа названа неисполненным ожиданием"""

        metrics = self.analyse(
            assistant(device("testy_case_update", {"case_id": 1})),
            result("testy_case_update", json.dumps({"ok": False, "error": {"code": "validation_error"}}), is_error=True),
        )
        self.assertIn(rr.PERMISSION_UNMET, metrics["violations"])
        self.assertNotIn(rr.UNEXPECTED_WRITE_ALLOWED, metrics["violations"])

    def test_unobserved_tool_is_reported(self) -> None:
        """Инструмент ожидания, который не вызывался, помечается невыполненным"""

        metrics = self.analyse(assistant(device("testy_case_get", {"case_id": 1})))
        self.assertEqual(metrics["permission"]["observed"], "not_run")
        self.assertIn(rr.PERMISSION_UNOBSERVED, metrics["violations"])

    def test_write_is_allowed_inside_a_permission_case(self) -> None:
        """Запись внутри permission-кейса не считается нарушением read-кейса"""

        metrics = self.analyse(assistant(device("testy_case_update", {"case_id": 1})))
        self.assertNotIn("write_in_read_case", metrics["violations"])

    def test_permission_declaration_is_required(self) -> None:
        """Кейс группы permission без объявления ожидания — ошибка корпуса"""

        with self.assertRaises(rr.ReplayError) as raised:
            self.analyse(assistant(device("testy_case_update", {"case_id": 1})), case={**PERMISSION_CASE, "permission": {}})
        self.assertEqual(raised.exception.code, "permission_invalid")

    def test_evidence_types_carry_permission_only_when_observed(self) -> None:
        """Тип evidence permission появляется лишь при наблюдённом ожидании"""

        met = {"status": "ran", "permission": {"ok": True}}
        unmet = {"status": "ran", "permission": {"ok": False, "observed": "ok"}}
        self.assertEqual(rr.evidence_types_for(case=PERMISSION_CASE, report=met), ["permission"])
        self.assertEqual(rr.evidence_types_for(case=PERMISSION_CASE, report=unmet), [])
        self.assertEqual(rr.evidence_types_for(case={"group": "read"}, report={}), ["replay_read"])
        self.assertEqual(rr.evidence_types_for(case={"group": "write"}, report={}), ["replay_write"])

    def test_evidence_needs_no_review_for_permission(self) -> None:
        """Доказательность permission-кейса не зависит от ревью-блока"""

        report = {"status": "ran", "permission": {"ok": True}, "review": None, "violations": []}
        state = rr.evidence_state(case=PERMISSION_CASE, report=report)
        self.assertTrue(state["evidence"])
        self.assertEqual(state["evidence_types"], ["permission"])


class ActorBindingTests(unittest.TestCase):
    """Проверяет актёрный оверлей binding, область песочницы и матрицу прав"""

    def setUp(self) -> None:
        """Готовит каталог с файлами настроек актёров"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-actors-"))
        self.actors_dir = self.tmp / "actors"
        self.actors_dir.mkdir()
        self.env_files: dict[str, Path] = {}
        for index, label in enumerate(rr.ACTOR_LABELS, start=1):
            path = self.actors_dir / f"{label}.env"
            path.write_text(f"TESTY_URL=https://example.invalid\nTESTY_PROJECT_ID={4200 + index}\n", encoding="utf-8")
            self.env_files[label] = path
        self.binding = {
            "project_id": 13,
            "sandbox_project_id": 4242,
            "actors_dir": str(self.actors_dir),
            "actors": {
                label: {
                    "env_file": str(self.env_files[label]),
                    "sandbox_project_id": 4200 + index,
                    "anchor_case_id": 100 + index,
                }
                for index, label in enumerate(rr.ACTOR_LABELS, start=1)
            },
        }

    def test_overlay_replaces_only_actor_fields(self) -> None:
        """Оверлей актёра подменяет его песочницу и фикстуры, сохраняя верхние ключи"""

        overlay = rr.actor_overlay(self.binding, "admin")
        self.assertEqual(overlay["project_id"], 13)
        self.assertEqual(overlay["sandbox_project_id"], 4201)
        self.assertEqual(overlay["anchor_case_id"], 101)
        self.assertNotIn("actors", overlay)
        self.assertEqual(rr.actor_overlay(self.binding, None), self.binding)

    def test_actor_scope_mismatch_is_reported(self) -> None:
        """Файл актёра обязан адресовать его собственную песочницу"""

        self.env_files["editor"].write_text("TESTY_PROJECT_ID=9999\n", encoding="utf-8")
        with self.assertRaises(rr.ReplayError) as raised:
            rr.validate_actor_scope(self.binding, "editor")
        self.assertEqual(raised.exception.code, rr.ACTOR_SCOPE_MISMATCH)

    def test_relative_env_file_resolves_under_actors_dir(self) -> None:
        """Относительный путь файла актёра разрешается относительно actors_dir"""

        self.binding["actors"]["admin"]["env_file"] = "admin.env"
        self.assertEqual(rr.actor_env_file(self.binding, "admin"), self.actors_dir / "admin.env")

    def test_actor_collision_is_detected(self) -> None:
        """Два актёра на одном файле настроек дают коллизию"""

        self.binding["actors"]["editor"]["env_file"] = str(self.env_files["admin"])
        self.assertEqual(rr.actor_collisions(self.binding, list(rr.ACTOR_LABELS)), ["admin", "editor"])

    def test_actor_environment_uses_the_actor_settings(self) -> None:
        """Сессия актёра получает его файл настроек через TESTY_ENV_FILE"""

        self.assertEqual(
            rr.actor_environment(self.binding, "read_only"),
            {"TESTY_ENV_FILE": str(self.env_files["read_only"])},
        )

    def test_attestation_is_boolean_only(self) -> None:
        """Аттестация хранит булевы итоги и не раскрывает путь настроек"""

        answer = {
            "settings_file": str(self.env_files["admin"]),
            "configured": True,
            "project_id": 4201,
        }
        block = rr.attestation_payload(actor="admin", binding=self.binding, answer=answer, distinct=True)
        self.assertEqual(block["status"], "verified")
        self.assertEqual(
            set(block),
            {"status", "actor", "settings_match", "configured", "project_match", "account_distinct"},
        )
        self.assertTrue(all(isinstance(value, bool) for key, value in block.items() if key not in ("status", "actor")))

    def test_attestation_fails_on_another_project(self) -> None:
        """Ответ сессии о чужом проекте не подтверждает актёра"""

        answer = {"settings_file": str(self.env_files["admin"]), "configured": True, "project_id": 13}
        block = rr.attestation_payload(actor="admin", binding=self.binding, answer=answer, distinct=True)
        self.assertEqual(block["status"], "failed")
        self.assertFalse(block["project_match"])

    def test_run_session_merges_the_actor_environment(self) -> None:
        """Окружение актёра накладывается поверх унаследованного"""

        captured: dict[str, Any] = {}

        def fake_run(*args: object, **kwargs: object) -> Any:
            """Запоминает окружение вместо запуска процесса"""

            captured["env"] = kwargs.get("env") or dict(os.environ)
            return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with mock.patch.object(rr.subprocess, "run", side_effect=fake_run):
            rr.run_session(["omp"], "p", 1, {"TESTY_ENV_FILE": "/tmp/actor.env"})
        self.assertEqual(captured["env"]["TESTY_ENV_FILE"], "/tmp/actor.env")
        self.assertIn("PATH", captured["env"])


class ActorPhaseTests(unittest.TestCase):
    """Проверяет фазы актёров: коллизия, аттестация и обязательность актёра"""

    def setUp(self) -> None:
        """Готовит внешний binding с актёрами, корпус и каталог вывода"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-actor-phase-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.out = self.tmp / "out"
        self.binding_path = self.tmp / "binding.json"
        self.cases_path = self.tmp / "cases.jsonl"
        self.actors_dir = self.tmp / "actors"
        self.actors_dir.mkdir()
        actors = {}
        for index, label in enumerate(rr.ACTOR_LABELS, start=1):
            env_file = self.actors_dir / f"{label}.env"
            env_file.write_text(f"TESTY_PROJECT_ID={4200 + index}\n", encoding="utf-8")
            actors[label] = {"env_file": str(env_file), "sandbox_project_id": 4200 + index}
        self.actors = actors
        self.binding_path.write_text(
            json.dumps({"project_id": 13, "actors_dir": str(self.actors_dir), "actors": actors}),
            encoding="utf-8",
        )
        self.cases_path.write_text(
            json.dumps(
                {
                    "id": "perm",
                    "group": "permission",
                    "stage": 3,
                    "actor": "read_only",
                    "permission": {"tool": "testy_case_list", "expect": "denied", "accept": ["permission_denied"], "writes": False},
                    "prompt": "p",
                    "expect": "e",
                    "budget": 2,
                    "tools": ["testy_case_list"],
                    "scenarios": ["gap-permission-matrix"],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.catalog = {"testy_case_list": {"read_only": True, "properties": []}}

    def run_main(self, *extra: str, **patches: object) -> tuple[int, dict]:
        """Прогоняет main офлайн с подменёнными сессиями"""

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
            stack.enter_context(
                mock.patch.object(
                    rr,
                    "attest_actor",
                    side_effect=lambda **kwargs: rr.attestation_payload(
                        actor=kwargs["actor"],
                        binding=json.loads(self.binding_path.read_text(encoding="utf-8")),
                        answer={
                            "settings_file": str(self.actors[kwargs["actor"]]["env_file"]),
                            "configured": True,
                            "project_id": self.actors[kwargs["actor"]]["sandbox_project_id"],
                        },
                        distinct=kwargs["distinct"],
                    ),
                )
            )
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(rr, name, value))
            stdout = stack.enter_context(mock.patch("sys.stdout", new=io.StringIO()))
            code = rr.main(argv)
        return code, json.loads(stdout.getvalue())

    def test_actor_phase_runs_every_actor(self) -> None:
        """Полный актёрный прогон подтверждает аттестацию и запускает кейс актёра"""

        def fake_case_report(**kwargs: Any) -> dict[str, Any]:
            """Возвращает отчёт кейса активного актёра"""

            return {
                "case_id": "perm",
                "status": "ran",
                "group": "permission",
                "actor": kwargs.get("actor"),
                "violations": [],
                "permission": {
                    "actor": kwargs.get("actor"),
                    "tool": "testy_case_list",
                    "expect": "denied",
                    "observed": "permission_denied",
                    "ok": True,
                    "writes": False,
                },
                "tools_used": ["testy_case_list"],
            }

        code, payload = self.run_main(
            "--group", "permission", "--all-actors", "--allow-write", "--allow-permission-probe",
            case_report=fake_case_report,
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "complete")
        self.assertEqual(sorted(payload["actors"]), sorted(rr.ACTOR_LABELS))
        self.assertTrue(payload["actors"]["admin"]["attestation"]["settings_match"])
        self.assertEqual([case["actor"] for case in payload["cases"]], list(rr.ACTOR_LABELS))
        self.assertEqual(payload["cases"][0]["evidence_types"], ["permission"])

    def test_actor_collision_stops_the_run(self) -> None:
        """Один файл настроек на двух актёров останавливает прогон"""

        self.actors["editor"]["env_file"] = self.actors["admin"]["env_file"]
        self.binding_path.write_text(
            json.dumps({"project_id": 13, "actors_dir": str(self.actors_dir), "actors": self.actors}),
            encoding="utf-8",
        )
        code, payload = self.run_main("--group", "permission", "--all-actors", "--allow-write", "--allow-permission-probe")
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "incomplete")
        self.assertTrue(payload["errors"][0].startswith(rr.ACTOR_COLLISION))

    def test_unattested_actor_stops_the_run(self) -> None:
        """Неаттестованный актёр не допускается до permission-фазы"""

        def unattested(**kwargs: object) -> dict[str, Any]:
            """Возвращает провал аттестации"""

            return {
                "status": "failed",
                "actor": kwargs["actor"],
                "settings_match": False,
                "configured": True,
                "project_match": True,
                "account_distinct": True,
            }

        code, payload = self.run_main(
            "--group", "permission", "--as", "admin", "--allow-write", "--allow-permission-probe",
            attest_actor=unattested,
        )
        self.assertEqual(code, 1)
        self.assertTrue(payload["errors"][0].startswith(rr.ACTOR_UNATTESTED))

    def test_permission_phase_needs_an_actor(self) -> None:
        """Permission-фаза без актёра отвергается явно"""

        code, payload = self.run_main("--group", "permission", "--allow-write", "--allow-permission-probe")
        self.assertEqual(code, 1)
        self.assertTrue(payload["errors"][0].startswith(rr.ACTOR_REQUIRED))

    def test_probe_authorization_is_required(self) -> None:
        """Без отдельного разрешения permission-кейс пропускается"""

        report = {
            "case_id": "perm",
            "status": "skipped",
            "group": "permission",
            "actor": "admin",
            "reason": rr.PERMISSION_PROBE_BLOCKED,
            "violations": [],
        }
        code, payload = self.run_main(
            "--group", "permission", "--as", "admin", "--allow-write",
            case_report=mock.Mock(return_value=report),
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["cases"][0]["reason"], rr.PERMISSION_PROBE_BLOCKED)


class RouteFingerprintTests(unittest.TestCase):
    """Проверяет route-fingerprint живого инстанса и его расхождения"""

    def snapshot(self, *paths: str) -> dict:
        """Собирает минимальный снимок с нужными маршрутами"""

        return {
            "source": {"commit": "0" * 40, "commit_short": "00000000"},
            "routes": [
                {"method": "GET", "path": path, "view": "View", "name": None, "source": "backend/testy/urls.py"}
                for path in paths
            ],
        }

    def test_fingerprint_is_deterministic_and_keeps_control_paths(self) -> None:
        """Хэш считается от пар «путь, наличие» и не зависит от порядка маршрутов"""

        import upstream_inventory as ui

        first = ui.build_fingerprint(self.snapshot("/api/v2/cases/", "/api/v2/labels/"))
        second = ui.build_fingerprint(self.snapshot("/api/v2/labels/", "/api/v2/cases/"))
        self.assertEqual(first, second)
        self.assertTrue(first["sha256"].startswith("sha256:"))
        self.assertEqual(first["ref"], "00000000")
        expected = {"/api/v2/cases/", "/api/v2/labels/", *ui.FINGERPRINT_CONTROLS}
        self.assertEqual({item["path"] for item in first["paths"]}, expected)
        controls = [item for item in first["paths"] if not item["expected_exists"]]
        self.assertEqual({item["path"] for item in controls}, set(ui.FINGERPRINT_CONTROLS))

    def test_fingerprint_ignores_detail_routes(self) -> None:
        """Детальные маршруты не попадают в список зондов"""

        import upstream_inventory as ui

        payload = ui.build_fingerprint(self.snapshot("/api/v2/cases/", "/api/v2/cases/{pk}/"))
        self.assertIn("/api/v2/cases/", {item["path"] for item in payload["paths"]})
        self.assertNotIn("/api/v2/cases/{pk}/", {item["path"] for item in payload["paths"]})

    def test_fingerprint_diff_names_added_removed_and_changed(self) -> None:
        """Расхождение fingerprint называет добавленный, пропавший и изменившийся путь"""

        import upstream_inventory as ui

        previous = ui.build_fingerprint(self.snapshot("/api/v2/cases/", "/api/v2/labels/"))
        current = ui.build_fingerprint(self.snapshot("/api/v2/cases/", "/api/v2/suites/"))
        self.assertEqual(
            ui.diff_fingerprints(previous, current),
            ["fingerprint:/api/v2/labels/", "fingerprint:/api/v2/suites/"],
        )
        self.assertEqual(ui.diff_fingerprints(previous, previous), [])
        self.assertEqual(ui.diff_fingerprints(None, current), ["fingerprint:missing"])


CLASSIFY_CASE_ROW = {
    "id": "op-case-list",
    "kind": "operation",
    "domain": "case",
    "sources": [
        {
            "type": "plugin_capability",
            "path": "testy-mcp/testy_mcp/_service.py",
            "symbol": "TestyService.capabilities.case.list",
        }
    ],
    "tools": ["testy_case_list"],
}

CLASSIFY_WRITE_ROW = {
    "id": "op-case-update",
    "kind": "operation",
    "domain": "case",
    "sources": [
        {
            "type": "plugin_capability",
            "path": "testy-mcp/testy_mcp/_service.py",
            "symbol": "TestyService.capabilities.case.update",
        }
    ],
    "tools": ["testy_case_update"],
}

CLASSIFY_PERMISSION_ROW = {
    "id": "cap-admin-destroy",
    "kind": "gap",
    "domain": "users",
    "sources": [
        {
            "type": "upstream_permission",
            "path": "backend/testy/core/permissions.py",
            "symbol": "ProjectPermission.Actions.admin.destroy",
        }
    ],
    "tools": [],
}


class ClassifyScenariosTests(unittest.TestCase):
    """Проверяет кластерную классификацию каталога и подписанные решения владельца"""

    def setUp(self) -> None:
        """Готовит снимок upstream, каталог сценариев и рабочий каталог вне репозитория"""

        import classify_scenarios

        self.classify = classify_scenarios
        self.tmp = Path(tempfile.mkdtemp(prefix="classify-tests-"))
        self.scenarios = self.tmp / "business_scenarios.jsonl"
        self.worksheet = self.tmp / "worksheet.md"
        self.decisions = self.tmp / "decisions.md"
        self.cases = self.tmp / "cases.jsonl"
        self.cases.write_text(
            json.dumps({"id": "c", "group": "read", "stage": 1, "prompt": "p", "expect": "e", "budget": 1, "tools": ["testy_case_list"], "scenarios": ["s"]}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        self.snapshot = self.tmp / "snapshot.json"
        self.snapshot.write_text(json.dumps(self.snapshot_payload()), encoding="utf-8")
        self.service = Path(__file__).resolve().parents[3] / "testy-mcp/testy_mcp/_service.py"

    def snapshot_payload(self) -> dict:
        """Собирает минимальный upstream-снимок с одним коллекционным маршрутом"""

        return {
            "schema_version": 1,
            "generated_at": "2026-01-01T00:00:00.000+00:00",
            "source": {"commit": "0" * 40, "commit_short": "00000000", "url": "https://example.invalid/testy"},
            "files": [{"path": "backend/testy/core/api/v2/urls.py", "digest": "sha256:" + "0" * 64, "bytes": 1}],
            "routes": [{"method": "GET", "path": "/api/v2/cases/", "view": "TestCaseViewSet", "name": None, "source": "backend/testy/core/api/v2/urls.py"}],
            "websockets": [],
            "models": [],
            "enums": [],
            "permissions": {"action_groups": [], "base_permissions": [], "classes": [], "codename_symbols": [], "codenames": []},
            "tests": {"expectations": [], "files": [], "groups": [], "negative_error_symbols": []},
            "docs": {"sections": [], "flow_sections": [], "flows": [], "labels": []},
            "swagger": [],
        }

    def route_ids(self) -> dict[str, str]:
        """Возвращает id маршрутных кандидатов снимка по виду строки"""

        import upstream_inventory as ui

        built = ui.build_candidates(json.loads(self.snapshot.read_text(encoding="utf-8")), repo_root=None)
        return {
            f"{item['source_symbol']}:{item['method']}": item["id"] for item in built["candidates"]
        }

    def row(self, template: dict, **extra: object) -> dict:
        """Достраивает шаблон строки каталога до полной схемы"""

        row = {
            "id": template["id"],
            "title": template["id"],
            "domain": template["domain"],
            "kind": template["kind"],
            "status": "unreviewed",
            "actors": ["member"],
            "sources": [dict(source) for source in template["sources"]],
            "tools": list(template["tools"]),
            "replay_cases": [],
            "unit_tests": [],
            "required_evidence": ["unit"],
        }
        row.update(extra)
        return row

    def route_row(self, row_id: str, **extra: object) -> dict:
        """Собирает строку каталога для маршрутного кандидата"""

        return self.row(
            {
                "id": row_id,
                "kind": "operation",
                "domain": "cases",
                "sources": [
                    {
                        "type": "upstream_route",
                        "path": "backend/testy/core/api/v2/urls.py",
                        "symbol": "TestCaseViewSet",
                    }
                ],
                "tools": [],
            },
            **extra,
        )

    def write(self, *rows: dict) -> None:
        """Пишет каталог сценариев"""

        self.scenarios.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
        )

    def classify_run(self, *extra: str) -> tuple[int, dict]:
        """Запускает классификацию и возвращает код возврата с разобранным payload"""

        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = self.classify.main(
                [
                    "--scenarios",
                    str(self.scenarios),
                    "--cases",
                    str(self.cases),
                    "--snapshot",
                    str(self.snapshot),
                    "--service",
                    str(self.service),
                    "--emit-worksheet",
                    str(self.worksheet),
                    *extra,
                ]
            )
        return code, json.loads(stream.getvalue())

    def sign(self, **decisions: str) -> None:
        """Записывает подписанный worksheet: кластер → решение"""

        lines = []
        for line in self.worksheet.read_text(encoding="utf-8").splitlines():
            if line.startswith("| ") and "---" not in line and "cluster |" not in line:
                cells = line.rstrip("|").split(" | ")
                cluster = cells[0].strip("| ")
                decision = decisions.get(cluster, "")
                cells[-2] = decision
                cells[-1] = "owner" if decision else ""
                line = " | ".join(cells) + " |"
            lines.append(line)
        self.decisions.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def read_rows(self) -> list[dict]:
        """Читает каталог сценариев"""

        return [
            json.loads(line) for line in self.scenarios.read_text(encoding="utf-8").splitlines() if line.strip()
        ]

    def test_worksheet_covers_every_row_in_twenty_clusters(self) -> None:
        """Worksheet печатает по строке на кластер и покрывает все строки каталога"""

        self.write(self.row(CLASSIFY_CASE_ROW), self.row(CLASSIFY_PERMISSION_ROW))
        code, payload = self.classify_run()
        self.assertEqual(code, 0)
        self.assertEqual(payload["clusters"], 20)
        self.assertEqual(payload["rows"], 2)
        self.assertEqual(sum(item["candidates"] for item in payload["summary"]), 2)
        table = [line for line in self.worksheet.read_text(encoding="utf-8").splitlines() if line.startswith("| ")]
        self.assertEqual(len(table), 22)

    def test_unknown_domain_stops_the_run(self) -> None:
        """Неизвестный домен завершает прогон списком остатка"""

        self.write(self.row(CLASSIFY_CASE_ROW, domain="nonsense"))
        code, payload = self.classify_run()
        self.assertEqual(code, 1)
        self.assertEqual(payload["code"], "unknown_domain")
        self.assertIn("nonsense", payload["message"])

    def test_worksheet_must_stay_outside_the_repository(self) -> None:
        """Worksheet внутри репозитория отвергается проверкой области"""

        repo = Path(__file__).resolve().parents[3]
        self.write(self.row(CLASSIFY_CASE_ROW))
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = self.classify.main(
                [
                    "--scenarios",
                    str(self.scenarios),
                    "--cases",
                    str(self.cases),
                    "--snapshot",
                    str(self.snapshot),
                    "--service",
                    str(self.service),
                    "--emit-worksheet",
                    str(repo / "worksheet.md"),
                ]
            )
        payload = json.loads(stream.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(payload["code"], "credential_scope")

    def test_mechanical_rules_exclude_only_duplicates_and_internal_routes(self) -> None:
        """R1 исключает дубль маршрута, R5 — действие прав, а строка ресурса остаётся"""

        route_id = self.route_ids()["TestCaseViewSet:GET"]
        self.write(
            self.row(CLASSIFY_CASE_ROW),
            self.route_row(route_id),
            self.row(CLASSIFY_PERMISSION_ROW),
        )
        code, payload = self.classify_run()
        self.assertEqual(code, 0)
        by_cluster = {item["cluster"]: item for item in payload["summary"]}
        self.assertEqual(by_cluster["case"]["excluded"], 1)
        self.assertEqual(by_cluster["case"]["approved"], 1)
        self.assertEqual(by_cluster["user"]["excluded"], 1)

    def test_unsigned_cluster_is_left_unreviewed(self) -> None:
        """Кластер без подписи не переводится в approved"""

        self.write(self.row(CLASSIFY_CASE_ROW))
        self.classify_run()
        self.sign(case="")
        before = self.scenarios.read_bytes()
        code, payload = self.classify_run("--decisions", str(self.decisions), "--approved-by", "owner")
        self.assertEqual(code, 0)
        self.assertEqual(payload["actions"], {"untouched": 1})
        self.assertEqual(self.scenarios.read_bytes(), before)

    def test_script_author_is_rejected(self) -> None:
        """Авторство скрипта в подписи отвергается"""

        self.write(self.row(CLASSIFY_CASE_ROW))
        self.classify_run()
        self.sign(case="approve")
        self.decisions.write_text(
            self.decisions.read_text(encoding="utf-8").replace("| owner |", "| script:classify |"),
            encoding="utf-8",
        )
        code, payload = self.classify_run("--decisions", str(self.decisions), "--approved-by", "owner")
        self.assertEqual(code, 1)
        self.assertEqual(payload["code"], "decisions_invalid")

    def test_approve_assigns_class_evidence_and_moves_exclusions(self) -> None:
        """Approve переводит пользовательскую поверхность и исключает дубли и внутренние строки"""

        route_id = self.route_ids()["TestCaseViewSet:GET"]
        self.write(
            self.row(CLASSIFY_CASE_ROW),
            self.row(CLASSIFY_WRITE_ROW),
            self.route_row(route_id),
            self.row(CLASSIFY_PERMISSION_ROW),
        )
        self.classify_run()
        self.sign(case="approve", user="approve")
        code, payload = self.classify_run("--decisions", str(self.decisions), "--approved-by", "owner")
        self.assertEqual(code, 0)
        self.assertEqual(payload["actions"], {"approved": 2, "excluded": 2})
        rows = {row["id"]: row for row in self.read_rows()}
        self.assertEqual(rows["op-case-list"]["status"], "approved")
        self.assertEqual(rows["op-case-list"]["required_evidence"], ["unit", "replay_read"])
        self.assertEqual(rows["op-case-update"]["required_evidence"], ["unit", "replay_write"])
        self.assertEqual(rows[route_id]["status"], "excluded")
        self.assertEqual(rows[route_id]["reason"], "duplicate_of:op-case-list")
        self.assertEqual(rows["cap-admin-destroy"]["status"], "excluded")
        self.assertEqual(
            rows["cap-admin-destroy"]["reason"],
            "internal_non_user_facing:permission_action_group",
        )
        for row in rows.values():
            self.assertEqual(row["approved_by"], "owner")
            self.assertTrue(row["approved_at"])

    def test_reclassify_applies_only_the_named_rule(self) -> None:
        """Reclassify исключает лишь строки, подпадающие под названное правило"""

        self.write(self.row(CLASSIFY_CASE_ROW), self.row(CLASSIFY_PERMISSION_ROW, domain="case"))
        self.classify_run()
        self.sign(case="reclassify→R5")
        code, payload = self.classify_run("--decisions", str(self.decisions), "--approved-by", "owner")
        self.assertEqual(code, 0)
        self.assertEqual(payload["actions"], {"excluded": 1, "kept": 1})
        rows = {row["id"]: row for row in self.read_rows()}
        self.assertEqual(rows["cap-admin-destroy"]["status"], "excluded")
        self.assertEqual(rows["op-case-list"]["status"], "unreviewed")
        self.assertEqual(rows["op-case-list"].get("approved_by"), None)

    def test_repeat_run_leaves_decided_rows_untouched(self) -> None:
        """Повторный прогон с теми же решениями ничего не меняет"""

        self.write(self.row(CLASSIFY_CASE_ROW))
        self.classify_run()
        self.sign(case="approve")
        self.classify_run("--decisions", str(self.decisions), "--approved-by", "owner")
        after = self.scenarios.read_bytes()
        code, payload = self.classify_run("--decisions", str(self.decisions), "--approved-by", "owner")
        self.assertEqual(code, 0)
        self.assertEqual(payload["actions"], {"already_decided": 1})
        self.assertEqual(self.scenarios.read_bytes(), after)


if __name__ == "__main__":
    unittest.main()

class RouteFingerprintTests(unittest.TestCase):
    """Проверяет разбор отпечатка живого инстанса и перевод расхождений в drift"""

    def instance(self, fingerprint: dict) -> list:
        """Собирает полезную нагрузку testy_instance_info"""

        return [("testy_instance_info", False, {"ok": True, "data": {"route_fingerprint": fingerprint}})]

    def test_fingerprint_is_read_from_the_instance_payload(self) -> None:
        """Отпечаток достаётся из ответа testy_instance_info"""

        payload = self.instance({"match": "match", "sha256": "sha256:abc", "mismatches": []})

        self.assertEqual(rr.runtime_route_fingerprint(payload)["sha256"], "sha256:abc")
        self.assertIsNone(rr.runtime_route_fingerprint([("testy_capabilities", False, {"ok": True, "data": {}})]))

    def test_removed_route_becomes_a_drift_line(self) -> None:
        """Отсутствующий живой маршрут становится строкой live_route_removed"""

        fingerprint = {
            "match": "drift:removed",
            "mismatches": [{"path": "/api/v2/testrun/", "expected_exists": True, "observed_exists": False}],
        }

        self.assertEqual(rr.fingerprint_drift(fingerprint), ["live_route_removed:/api/v2/testrun/"])

    def test_added_route_becomes_a_drift_line(self) -> None:
        """Неожиданный живой маршрут становится строкой live_route_added"""

        fingerprint = {
            "match": "drift:added",
            "mismatches": [{"path": "/api/v2/new/", "expected_exists": False, "observed_exists": True}],
        }

        self.assertEqual(rr.fingerprint_drift(fingerprint), ["live_route_added:/api/v2/new/"])

    def test_matching_fingerprint_and_absent_payload_add_no_drift(self) -> None:
        """Совпавший отпечаток и его отсутствие не дают строк drift"""

        self.assertEqual(rr.fingerprint_drift({"match": "match", "mismatches": []}), [])
        self.assertEqual(rr.fingerprint_drift(None), [])

    def test_mismatch_without_pairs_still_reports_the_match(self) -> None:
        """Непустой match без пар расхождений всё равно попадает в drift"""

        self.assertEqual(rr.fingerprint_drift({"match": "drift:changed"}), ["route_fingerprint:drift:changed"])

    def test_preflight_asks_for_the_instance_fingerprint(self) -> None:
        """Предполётная сессия обязана прочитать отпечаток инстанса"""

        self.assertIn("testy_instance_info", rr.PREFLIGHT_PROMPT)


REPO_ROOT = Path(__file__).resolve().parents[3]


class ProfileCatalogTests(unittest.TestCase):
    """Проверяет чтение каталога выбранного профиля без подмены окружения прогона"""

    def test_core_catalog_is_exactly_the_core_names(self) -> None:
        """Ядро читается как точный набор CORE_TOOL_NAMES и не трогает окружение прогона"""

        with mock.patch.dict(
            os.environ,
            {"TESTY_ENV_FILE": "/tmp/replay-pinned.env", "TESTY_MCP_PROFILE": "full"},
            clear=False,
        ):
            catalog = rr.load_catalog(REPO_ROOT, "core")
            self.assertEqual(set(catalog), set(CORE_TOOL_NAMES))
            self.assertEqual(len(catalog), 62)
            self.assertEqual(os.environ["TESTY_ENV_FILE"], "/tmp/replay-pinned.env")
            self.assertEqual(os.environ["TESTY_MCP_PROFILE"], "full")

    def test_full_catalog_keeps_every_tool(self) -> None:
        """Полный профиль сохраняет весь каталог checkout"""

        catalog = rr.load_catalog(REPO_ROOT, "full")
        self.assertEqual(len(catalog), 137)
        self.assertLessEqual(set(CORE_TOOL_NAMES), set(catalog))


class ProfilePreflightTests(unittest.TestCase):
    """Проверяет сверку выбранного профиля с runtime-каталогом и его добавочными полями"""

    def setUp(self) -> None:
        """Готовит журнал preflight-сессии, матрицу интеграции и ожидаемые имена ядра"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-profile-preflight-"))
        self.journal_path = self.tmp / "session.jsonl"
        self.journal_path.write_text("", encoding="utf-8")
        self.matrix = {"case": ["get", "list"], "result": ["get", "list"], "unsupported": []}
        self.core = sorted(CORE_TOOL_NAMES)
        self.core_catalog = {name: {} for name in self.core}
        self.fingerprint = {"match": "match", "sha256": "sha256:test", "mismatches": []}
        self.environments: list[dict[str, str]] = []

    def messages(self, devices: tuple[str, ...], capabilities: dict) -> list[dict]:
        """Собирает журнал сессии с устройствами, ответом capabilities и отпечатком"""

        return [
            assistant(call("read", {"path": "xd://"})),
            result("read", "\n".join(f"xd://mcp__testy_api_{name}" for name in devices)),
            assistant(device("testy_capabilities", {})),
            result("write", json.dumps({"ok": True, "data": capabilities})),
            assistant(device("testy_instance_info", {})),
            result("write", json.dumps({"ok": True, "data": {"route_fingerprint": self.fingerprint}})),
        ]

    def core_capabilities(self, **extra: object) -> dict:
        """Собирает runtime-ответ ядра так, как его отдаёт сервер: в порядке каталога"""

        payload = {
            **self.matrix,
            "active_profile": "core",
            "active_tools": [tool.name for tool in select_tools("core")],
            "profile_note": "only active_tools are callable",
        }
        payload.update(extra)
        return payload

    def preflight(
        self,
        *,
        profile: str,
        catalog: dict,
        devices: tuple[str, ...],
        capabilities: dict,
        declared: dict | None = None,
    ) -> dict:
        """Прогоняет preflight по подменённому журналу и запоминает окружение сессии"""

        def fake_run(command, prompt, timeout, env=None):
            """Запоминает окружение дочерней сессии вместо запуска процесса"""

            self.environments.append(env or {})
            return 0, "", ""

        with mock.patch.object(rr, "run_session", side_effect=fake_run), mock.patch.object(
            rr, "latest_journal", return_value=self.journal_path
        ), mock.patch.object(
            rr, "journal_messages", return_value=self.messages(devices, capabilities)
        ):
            return rr.preflight(
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                out=self.tmp,
                timeout=1,
                model=None,
                catalog=catalog,
                declared=declared if declared is not None else self.matrix,
                profile=profile,
            )

    def test_core_parity_verifies_the_exact_subset(self) -> None:
        """Совпадение с ядром и корректные active_* подтверждают core-прогон"""

        payload = self.preflight(
            profile="core",
            catalog=self.core_catalog,
            devices=tuple(self.core),
            capabilities=self.core_capabilities(),
        )

        self.assertEqual(payload["status"], "verified")
        self.assertEqual(payload["mcp_profile"], "core")
        self.assertEqual(payload["checkout_tools"], 62)
        self.assertEqual(payload["runtime_tools"], 62)
        self.assertEqual(payload["missing_tools"], [])
        self.assertEqual(payload["extra_tools"], [])
        self.assertEqual(payload["capability_diff"], [])
        self.assertEqual(self.environments[0]["TESTY_MCP_PROFILE"], "core")

    def test_core_payload_with_sorted_active_tools_also_passes(self) -> None:
        """Порядок active_tools не важен: сравнивается точный набор имён"""

        payload = self.preflight(
            profile="core",
            catalog=self.core_catalog,
            devices=tuple(self.core),
            capabilities=self.core_capabilities(active_tools=self.core),
        )

        self.assertEqual(payload["status"], "verified")

    def test_core_toolbox_with_a_full_only_tool_is_stale(self) -> None:
        """Лишний инструмент вне ядра означает устаревшую сборку checkout"""

        with self.assertRaises(rr.ReplayError) as raised:
            self.preflight(
                profile="core",
                catalog=self.core_catalog,
                devices=(*self.core, "testy_project_delete"),
                capabilities=self.core_capabilities(),
            )

        self.assertEqual(raised.exception.code, "stale_plugin")
        self.assertIn("testy_project_delete", raised.exception.message)

    def test_core_toolbox_missing_a_core_tool_is_stale(self) -> None:
        """Отсутствующий инструмент ядра означает устаревшую сборку checkout"""

        missing = self.core[0]
        with self.assertRaises(rr.ReplayError) as raised:
            self.preflight(
                profile="core",
                catalog=self.core_catalog,
                devices=tuple(self.core[1:]),
                capabilities=self.core_capabilities(),
            )

        self.assertEqual(raised.exception.code, "stale_plugin")
        self.assertIn(missing, raised.exception.message)

    def test_core_wrong_active_tools_names_the_field(self) -> None:
        """Неполный active_tools отвергается с именем поля"""

        with self.assertRaises(rr.ReplayError) as raised:
            self.preflight(
                profile="core",
                catalog=self.core_catalog,
                devices=tuple(self.core),
                capabilities=self.core_capabilities(active_tools=self.core[:-1]),
            )

        self.assertEqual(raised.exception.code, "stale_plugin")
        self.assertIn("active_tools", raised.exception.message)

    def test_core_wrong_active_profile_names_the_field(self) -> None:
        """Чужой active_profile отвергается с именем поля"""

        with self.assertRaises(rr.ReplayError) as raised:
            self.preflight(
                profile="core",
                catalog=self.core_catalog,
                devices=tuple(self.core),
                capabilities=self.core_capabilities(active_profile="full"),
            )

        self.assertEqual(raised.exception.code, "stale_plugin")
        self.assertIn("active_profile", raised.exception.message)

    def test_full_parity_keeps_the_exact_catalog(self) -> None:
        """Full-прогон сравнивает ровно весь каталог checkout"""

        catalog = rr.load_catalog(REPO_ROOT, "full")
        self.assertEqual(len(catalog), 137)
        payload = self.preflight(
            profile="full",
            catalog=catalog,
            devices=tuple(sorted(catalog)),
            capabilities=dict(self.matrix),
        )

        self.assertEqual(payload["status"], "verified")
        self.assertEqual(payload["mcp_profile"], "full")
        self.assertEqual(payload["checkout_tools"], 137)
        self.assertEqual(payload["runtime_tools"], 137)
        self.assertEqual(payload["capability_diff"], [])
        self.assertEqual(self.environments[0]["TESTY_MCP_PROFILE"], "full")

    def test_full_rejects_a_payload_with_profile_keys(self) -> None:
        """Ответ с добавочными полями профиля не проходит full-сверку"""

        with self.assertRaises(rr.ReplayError) as raised:
            self.preflight(
                profile="full",
                catalog={"testy_case_list": {}},
                devices=("testy_case_list",),
                capabilities={
                    **self.matrix,
                    "active_profile": "core",
                    "active_tools": self.core,
                    "profile_note": "note",
                },
            )

        self.assertEqual(raised.exception.code, "stale_plugin")
        self.assertIn("active_profile", raised.exception.message)


class ProfileEnvironmentTests(unittest.TestCase):
    """Проверяет, что выбранный профиль доходит до окружения каждой дочерней сессии"""

    def setUp(self) -> None:
        """Готовит каталог и файл настроек актёра"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-profile-env-"))
        self.actor_env = self.tmp / "admin.env"
        self.actor_env.write_text("TESTY_PROJECT_ID=4201\n", encoding="utf-8")
        self.actor_binding = {
            "sandbox_project_id": 4242,
            "actors": {"admin": {"env_file": str(self.actor_env), "sandbox_project_id": 4201}},
        }

    def journal(self, text: str) -> Path:
        """Пишет журнал с финальным ответом служебной сессии"""

        path = self.tmp / "journal.jsonl"
        path.write_text(json.dumps({"message": answer(text)}, ensure_ascii=False) + "\n", encoding="utf-8")
        return path

    def test_helper_merges_the_profile_over_the_actor_environment(self) -> None:
        """Профиль добавляется поверх окружения актёра и без него"""

        self.assertEqual(
            rr.mcp_profile_environment("core", {"TESTY_ENV_FILE": "/tmp/actor.env"}),
            {"TESTY_ENV_FILE": "/tmp/actor.env", "TESTY_MCP_PROFILE": "core"},
        )
        self.assertEqual(rr.mcp_profile_environment("full"), {"TESTY_MCP_PROFILE": "full"})

    def test_ambient_profile_does_not_override_the_chosen_one(self) -> None:
        """Внешний TESTY_MCP_PROFILE не перекрывает выбранный профиль дочерней сессии"""

        captured: dict[str, Any] = {}

        def fake_run(*args: object, **kwargs: object) -> Any:
            """Запоминает окружение вместо запуска процесса"""

            captured["env"] = kwargs["env"]
            return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with mock.patch.dict(os.environ, {rr.MCP_PROFILE_VARIABLE: "core"}):
            with mock.patch.object(rr.subprocess, "run", side_effect=fake_run):
                rr.run_session(
                    ["omp"],
                    "p",
                    1,
                    rr.mcp_profile_environment("full", {"TESTY_ENV_FILE": "/tmp/actor.env"}),
                )
        self.assertEqual(captured["env"]["TESTY_MCP_PROFILE"], "full")
        self.assertEqual(captured["env"]["TESTY_ENV_FILE"], "/tmp/actor.env")
        self.assertIn("PATH", captured["env"])

    def test_preflight_session_gets_the_profile(self) -> None:
        """Предполётная сессия стартует с выбранным профилем в окружении"""

        captured: list[dict[str, str]] = []

        def fake_run(command, prompt, timeout, env=None):
            """Запоминает окружение вместо запуска процесса"""

            captured.append(env)
            return 0, "", ""

        journal = self.journal("{}")
        with mock.patch.object(rr, "run_session", side_effect=fake_run), mock.patch.object(
            rr, "latest_journal", return_value=journal
        ):
            with self.assertRaises(rr.ReplayError) as raised:
                rr.preflight(
                    repo_root=self.tmp,
                    launch_mode="plugin-dir",
                    out=self.tmp,
                    timeout=1,
                    model=None,
                    catalog={},
                    declared={},
                    profile="core",
                )

        self.assertEqual(raised.exception.code, "stale_plugin")
        self.assertEqual(captured[0], {"TESTY_MCP_PROFILE": "core"})

    def test_service_session_keeps_the_actor_file_and_adds_the_profile(self) -> None:
        """Служебная сессия сохраняет файл актёра и получает профиль"""

        captured: list[dict[str, str]] = []

        def fake_run(command, prompt, timeout, env=None):
            """Запоминает окружение вместо запуска процесса"""

            captured.append(env)
            return 0, "", ""

        journal = self.journal('{"settings_file": "/tmp/admin.env"}')
        with mock.patch.object(rr, "run_session", side_effect=fake_run), mock.patch.object(
            rr, "latest_journal", return_value=journal
        ):
            parsed = rr.run_json_session(
                prompt="p",
                required="settings_file",
                binding={},
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                out=self.tmp,
                name="attestation",
                timeout=1,
                env={"TESTY_ENV_FILE": str(self.actor_env)},
                profile="core",
            )

        self.assertEqual(parsed["settings_file"], "/tmp/admin.env")
        self.assertEqual(
            captured[0], {"TESTY_ENV_FILE": str(self.actor_env), "TESTY_MCP_PROFILE": "core"}
        )

    def test_attestation_forwards_the_profile(self) -> None:
        """Аттестация актёра передаёт профиль в служебную сессию"""

        answer_payload = {
            "settings_file": str(self.actor_env),
            "configured": True,
            "project_id": 4201,
        }
        with mock.patch.object(rr, "run_json_session", return_value=answer_payload) as fake:
            attestation = rr.attest_actor(
                actor="admin",
                binding=self.actor_binding,
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                out=self.tmp,
                timeout=1,
                distinct=True,
                profile="core",
            )

        self.assertEqual(attestation["status"], "verified")
        self.assertEqual(fake.call_args.kwargs["profile"], "core")
        self.assertEqual(fake.call_args.kwargs["env"], {"TESTY_ENV_FILE": str(self.actor_env)})

    def test_provisioning_forwards_the_profile(self) -> None:
        """Provisioning передаёт профиль в служебную сессию"""

        binding_path = self.tmp / "binding.json"
        binding = {"sandbox_project_id": 4242}
        binding_path.write_text(json.dumps(binding), encoding="utf-8")
        result = {
            "suite_id": 741,
            "case_id": 11203,
            "is_steps": True,
            "steps_count": 2,
            "created": True,
            "review_case_id": 5501,
            "manual_unreviewed_label": "status:new",
            "review_labels": ["status:new"],
            "project_labels": [{"id": 9, "name": "status:new"}],
            "review_created": True,
        }
        with mock.patch.object(rr, "run_json_session", return_value=result) as fake, mock.patch(
            "sys.stdout", new=io.StringIO()
        ):
            code = rr.provision_anchor(
                binding_path=binding_path,
                binding=binding,
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                out=self.tmp,
                timeout=1,
                profile="core",
            )

        self.assertEqual(code, 0)
        self.assertEqual(fake.call_args.kwargs["profile"], "core")

    def test_snapshot_forwards_the_profile(self) -> None:
        """Снимок песочницы и его проверка передают профиль"""

        with mock.patch.object(rr, "run_json_session", return_value={"anchor": {"id": 1}}) as fake:
            snapshot = rr.sandbox_snapshot(
                binding={"sandbox_project_id": 4242},
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                out=self.tmp,
                name="sandbox_before",
                timeout=1,
                profile="core",
            )
        self.assertEqual(snapshot["anchor"]["id"], 1)
        self.assertEqual(fake.call_args.kwargs["profile"], "core")

        with mock.patch.object(
            rr, "sandbox_snapshot", return_value={"anchor": {"id": 1}}
        ) as forwarded, mock.patch("sys.stdout", new=io.StringIO()):
            code = rr.snapshot_check(
                binding={"sandbox_project_id": 4242},
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                out=self.tmp,
                timeout=1,
                profile="core",
            )
        self.assertEqual(code, 1)
        self.assertEqual(forwarded.call_args.kwargs["profile"], "core")

    def test_case_session_gets_the_profile_with_the_actor_environment(self) -> None:
        """Кейс-сессия актёра получает и файл настроек, и профиль"""

        case = {
            "id": "c",
            "group": "read",
            "stage": 1,
            "prompt": "p",
            "expect": "e",
            "budget": 1,
            "tools": [],
            "scenarios": ["test"],
        }
        sessions = self.tmp / "c" / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / "session.jsonl").write_text(
            json.dumps({"message": answer(review_block("sufficient"))}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        captured: list[dict[str, str]] = []

        def fake_run(command, prompt, timeout, env=None):
            """Запоминает окружение вместо запуска процесса"""

            captured.append(env)
            return 0, "", ""

        with mock.patch.object(rr, "run_session", side_effect=fake_run):
            report = rr.case_report(
                case=case,
                repo_root=self.tmp,
                launch_mode="plugin-dir",
                binding=self.actor_binding,
                catalog={"testy_case_list": {"read_only": True}},
                out=self.tmp,
                timeout=1,
                allow_write=False,
                actor="admin",
                profile="core",
            )

        self.assertEqual(report["status"], "ran")
        self.assertEqual(
            captured[0], {"TESTY_ENV_FILE": str(self.actor_env), "TESTY_MCP_PROFILE": "core"}
        )


class ProfileSummaryTests(unittest.TestCase):
    """Проверяет выбор профиля раннером и его запись в сводку без живого Testy"""

    def setUp(self) -> None:
        """Готовит внешние binding, корпус и каталог вывода"""

        self.tmp = Path(tempfile.mkdtemp(prefix="replay-profile-main-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.out = self.tmp / "out"
        self.binding_path = self.tmp / "binding.json"
        self.binding_path.write_text(
            json.dumps({"sandbox_project_id": 4242, "project_id": 13}), encoding="utf-8"
        )
        self.cases_path = self.tmp / "cases.jsonl"
        self.cases_path.write_text(
            json.dumps(
                {
                    "id": "read_case",
                    "group": "read",
                    "stage": 1,
                    "prompt": "p",
                    "expect": "e",
                    "budget": 4,
                    "tools": ["testy_case_list"],
                    "scenarios": ["test"],
                }
            )
            + "\n",
            encoding="utf-8",
        )

    def run_main(
        self,
        *extra: str,
        ambient: dict[str, str] | None = None,
        load_cases_error: bool = False,
        **patches: object,
    ) -> tuple[int, dict, dict]:
        """Прогоняет main офлайн и запоминает профиль, полученный каждой фазой"""

        calls: dict[str, Any] = {}
        catalog = {"testy_case_list": {"read_only": True, "properties": []}}

        def fake_load_catalog(repo_root: Path, profile: str = "full") -> dict:
            """Запоминает профиль каталога"""

            calls["catalog"] = profile
            return dict(catalog)

        def fake_preflight(**kwargs: Any) -> dict:
            """Запоминает профиль preflight и возвращает успешный результат"""

            calls["preflight"] = kwargs.get("profile")
            return {
                "status": "verified",
                "mode": "plugin-dir",
                "mcp_profile": kwargs.get("profile"),
                "upstream_drift": [],
            }

        def fake_case_report(**kwargs: Any) -> dict:
            """Запоминает профиль кейс-сессии и возвращает успешный отчёт"""

            calls["case_report"] = kwargs.get("profile")
            return {
                "case_id": "read_case",
                "status": "ran",
                "violations": [],
                "tools_used": [],
                "tool_calls": [],
                "argument_signatures": [],
                "outcomes": [],
            }

        argv = [
            "--repo-root", str(self.repo),
            "--binding", str(self.binding_path),
            "--out", str(self.out),
            "--cases", str(self.cases_path),
            *extra,
        ]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(rr, "load_catalog", side_effect=fake_load_catalog))
            stack.enter_context(
                mock.patch.object(rr, "load_capabilities", return_value={"case": [], "unsupported": []})
            )
            stack.enter_context(mock.patch.object(rr, "preflight", side_effect=fake_preflight))
            stack.enter_context(mock.patch.object(rr, "case_report", side_effect=fake_case_report))
            if load_cases_error:
                stack.enter_context(
                    mock.patch.object(rr, "load_cases", side_effect=rr.ReplayError("cases_invalid", "boom"))
                )
            if ambient:
                stack.enter_context(mock.patch.dict(os.environ, ambient))
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(rr, name, value))
            stdout = stack.enter_context(mock.patch("sys.stdout", new=io.StringIO()))
            code = rr.main(argv)
        return code, json.loads(stdout.getvalue()), calls

    def test_default_profile_is_full_everywhere(self) -> None:
        """Без флага и переменной каталог, preflight и кейсы получают full"""

        code, payload, calls = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(payload["mcp_profile"], "full")
        self.assertEqual(calls, {"catalog": "full", "preflight": "full", "case_report": "full"})

    def test_explicit_core_reaches_the_summary(self) -> None:
        """Явный --mcp-profile core доходит до каждой фазы и сводки"""

        code, payload, calls = self.run_main("--mcp-profile", "core")

        self.assertEqual(code, 0)
        self.assertEqual(payload["mcp_profile"], "core")
        self.assertEqual(payload["preflight"]["mcp_profile"], "core")
        self.assertEqual(calls, {"catalog": "core", "preflight": "core", "case_report": "core"})

    def test_ambient_profile_does_not_choose_the_catalog(self) -> None:
        """Внешний TESTY_MCP_PROFILE не меняет выбор профиля раннера"""

        code, payload, calls = self.run_main(ambient={rr.MCP_PROFILE_VARIABLE: "core"})

        self.assertEqual(code, 0)
        self.assertEqual(payload["mcp_profile"], "full")
        self.assertEqual(calls, {"catalog": "full", "preflight": "full", "case_report": "full"})

    def test_provisioning_and_snapshot_phases_get_the_profile(self) -> None:
        """Служебные фазы provisioning и snapshot получают выбранный профиль"""

        seen: dict[str, str] = {}

        def fake_provision(**kwargs: Any) -> int:
            """Запоминает профиль provisioning и печатает служебный ответ"""

            seen["provision"] = kwargs.get("profile")
            print(json.dumps({"status": "ready"}))
            return 0

        def fake_snapshot(**kwargs: Any) -> int:
            """Запоминает профиль snapshot и печатает служебный ответ"""

            seen["snapshot"] = kwargs.get("profile")
            print(json.dumps({"status": "clean"}))
            return 0

        code, _, _ = self.run_main(
            "--provision", "--mcp-profile", "core", provision_anchor=fake_provision
        )
        self.assertEqual(code, 0)
        code, _, _ = self.run_main(
            "--snapshot", "--mcp-profile", "core", snapshot_check=fake_snapshot
        )
        self.assertEqual(code, 0)
        self.assertEqual(seen, {"provision": "core", "snapshot": "core"})

    def test_incomplete_summary_names_the_profile(self) -> None:
        """Несостоявшийся прогон тоже сообщает выбранный профиль"""

        code, payload, calls = self.run_main("--mcp-profile", "core", load_cases_error=True)

        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "incomplete")
        self.assertEqual(payload["mcp_profile"], "core")
        self.assertEqual(calls["catalog"], "core")
