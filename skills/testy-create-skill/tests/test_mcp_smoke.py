"""Проверяет автономную проверку MCP-поверхности: разбор кредов, обратимый план и офлайн-контракт"""

from __future__ import annotations

import asyncio
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "skills" / "testy-create-skill" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import mcp_smoke  # noqa: E402


class CredentialSourceTests(unittest.TestCase):
    """Проверяет, откуда проверка берёт креды и что файл в репозитории отклоняется"""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.fallback = self.root / "missing.env"

    def resolve(self, **overrides):
        arguments = {
            "repo_root": self.repo,
            "environ": {},
            "explicit_env_file": None,
            "home_path": self.root / "home" / "plugin.env",
            "fallback_path": self.fallback,
        }
        arguments.update(overrides)
        return mcp_smoke.resolve_credential_source(**arguments)

    def test_explicit_file_outside_the_repository_is_used(self) -> None:
        settings = self.root / "plugin.env"
        settings.write_text("TESTY_URL=https://testy\n", encoding="utf-8")

        path, source = self.resolve(explicit_env_file=str(settings))

        self.assertEqual(path, settings.resolve())
        self.assertEqual(source, "--env-file")

    def test_environment_file_name_is_used_without_an_explicit_file(self) -> None:
        settings = self.root / "plugin.env"
        settings.write_text("TESTY_URL=https://testy\n", encoding="utf-8")

        path, source = self.resolve(environ={"TESTY_ENV_FILE": str(settings)})

        self.assertEqual(path, settings.resolve())
        self.assertEqual(source, "TESTY_ENV_FILE")

    def test_home_file_is_used_without_an_explicit_source(self) -> None:
        home = self.root / "home" / "plugin.env"
        home.parent.mkdir()
        home.write_text("TESTY_URL=https://testy\n", encoding="utf-8")

        path, source = self.resolve(home_path=home)

        self.assertEqual(path, home.resolve())
        self.assertEqual(source, "home settings file")

    def test_absent_sources_fall_back_to_the_environment(self) -> None:
        path, source = self.resolve()

        self.assertEqual(path, self.fallback)
        self.assertEqual(source, "environment")

    def test_the_placeholder_settings_path_does_not_exist(self) -> None:
        first = mcp_smoke.missing_settings_path()

        self.assertFalse(first.exists())
        self.assertFalse(first.is_relative_to(REPO_ROOT))

    def test_a_settings_file_inside_the_repository_is_refused(self) -> None:
        inside = self.repo / ".env"
        inside.write_text("TESTY_URL=https://testy\n", encoding="utf-8")

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.resolve(explicit_env_file=str(inside))

        self.assertEqual(error.exception.code, "credential_scope")
        self.assertIn("keep Testy credentials outside", error.exception.message)

    def test_a_missing_explicit_file_is_reported(self) -> None:
        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.resolve(explicit_env_file=str(self.root / "absent.env"))

        self.assertEqual(error.exception.code, "configuration_error")
        self.assertIn("points at a missing file", error.exception.message)

    def test_a_repo_local_settings_file_read_by_the_server_is_reported(self) -> None:
        self.assertIsNotNone(mcp_smoke.scope_violation(str(self.repo / "testy.env"), self.repo))
        self.assertIsNone(mcp_smoke.scope_violation(str(self.root / "plugin.env"), self.repo))
        self.assertIsNone(mcp_smoke.scope_violation(None, self.repo))


class RestorePlanTests(unittest.TestCase):
    """Проверяет детерминированный возврат меток к состоянию до проверки"""

    def test_restore_plan_returns_the_pre_state_for_legacy_names(self) -> None:
        self.assertEqual(
            mcp_smoke.restore_actions(["smoke", "status:new"], "status:new", "status:rev"),
            ["add status:new", "remove status:rev"],
        )
        self.assertEqual(mcp_smoke.restore_actions(["smoke"], "status:new", "status:rev"), ["remove status:rev"])

    def test_restore_plan_returns_the_pre_state_for_bare_names(self) -> None:
        self.assertEqual(
            mcp_smoke.restore_actions(["smoke", "new"], "new", "rev"), ["add new", "remove rev"]
        )
        self.assertEqual(mcp_smoke.restore_actions(["smoke", "rev"], "new", "rev"), [])
        self.assertEqual(
            mcp_smoke.restore_actions(["smoke", "new", "rev"], "new", "rev"), ["add new"]
        )


class ReviewPreconditionTests(unittest.TestCase):
    """Проверяет, что обратимый переход выполняется только из ожидаемого состояния"""

    def test_the_transition_state_is_required_for_both_dictionary_shapes(self) -> None:
        self.assertIsNone(mcp_smoke.review_precondition(["smoke", "status:new"], "status:new", "status:rev"))
        self.assertIsNone(mcp_smoke.review_precondition(["smoke", "new"], "new", "rev"))
        self.assertIn("must carry status:new", mcp_smoke.review_precondition(["smoke"], "status:new", "status:rev"))
        self.assertIn("must not carry rev", mcp_smoke.review_precondition(["smoke", "new", "rev"], "new", "rev"))

    def test_role_dictionary_is_fail_closed(self) -> None:
        self.assertEqual(
            mcp_smoke.resolve_lifecycle_labels(
                [{"id": 51, "name": "new"}, {"id": 49, "name": "auto"}, {"id": 53, "name": "rev"}]
            ),
            {"manual_unreviewed": "new", "reviewed": "rev"},
        )
        with self.assertRaises(mcp_smoke.SmokeError) as error:
            mcp_smoke.resolve_lifecycle_label(
                [{"id": 51, "name": "new"}, {"id": 54, "name": "status:new"}], "manual_unreviewed"
            )
        self.assertEqual(error.exception.code, "ambiguous")


class StepsPreconditionTests(unittest.TestCase):
    """Проверяет, что шаговый переход выполняется только на кейсе с запасным шагом"""

    def test_a_steps_case_with_two_steps_is_accepted(self) -> None:
        case = {
            "is_steps": True,
            "steps": [{"id": 1, "sort_order": 1}, {"id": 2, "sort_order": 2}],
        }
        self.assertIsNone(mcp_smoke.steps_precondition(case))

    def test_a_case_without_steps_is_refused(self) -> None:
        problem = mcp_smoke.steps_precondition({"is_steps": False, "steps": [{"id": 1, "sort_order": 1}]})

        self.assertIn("must be a steps case", problem)

    def test_a_single_step_case_is_refused(self) -> None:
        problem = mcp_smoke.steps_precondition({"is_steps": True, "steps": [{"id": 1, "sort_order": 1}]})

        self.assertIn("at least two steps", problem)

    def test_a_case_without_a_step_list_is_refused(self) -> None:
        problem = mcp_smoke.steps_precondition({"is_steps": True, "steps": None})

        self.assertIn("at least two steps", problem)


class CatalogComparisonTests(unittest.TestCase):
    """Проверяет сравнение каталога checkout с ответом tools/list"""

    def test_identical_catalogs_pass(self) -> None:
        self.assertEqual(mcp_smoke.catalog_errors(["a", "b"], ["b", "a"]), [])

    def test_missing_extra_and_duplicate_tools_are_reported(self) -> None:
        errors = mcp_smoke.catalog_errors(["a", "b"], ["a", "c", "c"])

        self.assertIn("tools/list is missing: b", errors)
        self.assertIn("tools/list has undeclared tools: c", errors)
        self.assertIn("tools/list repeats: c", errors)


class VersionTokenTests(unittest.TestCase):
    """Проверяет приоритет признака версии, совпадающий с TestyService._version"""

    def test_version_precedence(self) -> None:
        self.assertEqual(mcp_smoke.version_token({"version": 7, "current_version": 8}), 7)
        self.assertEqual(mcp_smoke.version_token({"current_version": 8}), 8)
        self.assertEqual(mcp_smoke.version_token({"modified": "2026-09-20"}), "2026-09-20")
        self.assertIsNone(mcp_smoke.version_token({}))


class OfflineSmokeTests(unittest.TestCase):
    """Проверяет офлайн-контракт: живой STDIO-сервер, каталог совпал, кредов нет — blocked"""

    def test_unconfigured_environment_reports_configuration_error(self) -> None:
        options = mcp_smoke.build_parser().parse_args(["--repo-root", str(REPO_ROOT)])
        options.repo_root = REPO_ROOT
        options.home_config = Path(tempfile.gettempdir()) / "testy-smoke-absent-home" / "plugin.env"
        clean = {name: value for name, value in os.environ.items() if not name.startswith("TESTY_")}

        with mock.patch.dict(os.environ, clean, clear=True):
            result = asyncio.run(mcp_smoke.run_smoke(options))

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["code"], "configuration_error")
        self.assertEqual(result["mcp_smoke"], "blocked")
        self.assertEqual(result["checks"], ["handshake", "tools_list", "catalog", "config"])
        self.assertEqual(result["catalog"]["declared"], result["catalog"]["listed"])
        self.assertGreater(result["catalog"]["declared"], 0)
        self.assertEqual(result["credentials"]["source"], "environment")
        self.assertIsNone(result["credentials"]["settings_file"])
        self.assertEqual(result["server"]["name"], "testy-mcp")
        self.assertIsNotNone(result["server"]["version"])
        self.assertIn("TESTY_URL", result["message"])
        self.assertIn("Never place a settings file inside the repository", result["message"])


class LabelShapeTests(unittest.TestCase):
    """Проверяет чтение меток из кейса и из ответа инструмента"""

    def test_both_shapes_are_normalized(self) -> None:
        self.assertEqual(
            mcp_smoke.label_names({"labels": [{"id": 1, "name": "status:new"}, {"id": 2, "name": "smoke"}]}),
            ["smoke", "status:new"],
        )
        self.assertEqual(mcp_smoke.label_names({"labels": ["status:rev", "smoke"]}), ["smoke", "status:rev"])
        self.assertEqual(mcp_smoke.label_names({}), [])


class StepSnapshotTests(unittest.TestCase):
    """Проверяет снимок шагов: порядок по sort_order и терпимость к пустым данным"""

    def test_steps_are_sorted_by_sort_order(self) -> None:
        steps = [
            {"id": 13, "sort_order": 3},
            {"id": 11, "sort_order": 1},
            {"id": 12, "sort_order": 2},
        ]
        self.assertEqual(mcp_smoke.step_snapshot(steps), [(1, 11), (2, 12), (3, 13)])

    def test_missing_and_malformed_steps_yield_an_empty_snapshot(self) -> None:
        self.assertEqual(mcp_smoke.step_snapshot(None), [])
        self.assertEqual(mcp_smoke.step_snapshot({}), [])
        self.assertEqual(mcp_smoke.step_snapshot(["broken"]), [])


def _tool_result(data):
    """Собирает успешный ответ MCP-инструмента с предметными данными"""

    return SimpleNamespace(is_error=False, structured_content={"ok": True, "data": data})


class StubSession:
    """Отвечает на вызовы инструментов предсказуемыми данными: живой путь проверки без сети"""

    def __init__(self, *, case=None, project_labels=None, configured_project_id=13, drop_rev=False, ignore_remove=False, misreport=False):
        self.case = case if case is not None else {
            "id": 7,
            "project": 13,
            "version": 7,
            "labels": [{"id": 1, "name": "status:new"}, {"id": 2, "name": "smoke"}],
        }
        self.project_id = configured_project_id
        self.project_labels = project_labels or [
            {"id": 1, "name": "status:new"},
            {"id": 2, "name": "smoke"},
            {"id": 3, "name": "status:auto"},
            {"id": 4, "name": "status:rev"},
        ]
        self.drop_rev = drop_rev
        self.ignore_remove = ignore_remove
        self.misreport = misreport
        self.calls: list[tuple[str, dict]] = []
        self.tool_names = [
            "testy_config",
            "testy_case_get",
            "testy_label_list",
            mcp_smoke.READ_TOOL,
            mcp_smoke.REVIEW_TOOL,
            "testy_case_labels_add",
            "testy_case_labels_remove",
        ]

    async def initialize(self):
        return SimpleNamespace(
            server_info=SimpleNamespace(name="testy-mcp", version="0.0.0"),
            protocol_version="2025-11-25",
        )

    async def list_tools(self):
        return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in self.tool_names])

    def names(self) -> list[str]:
        return mcp_smoke.label_names(self.case)

    def role_labels(self) -> tuple[str, str]:
        roles = mcp_smoke.resolve_lifecycle_labels(self.project_labels)
        return roles["manual_unreviewed"], roles["reviewed"]

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == "testy_config":
            return _tool_result(
                {
                    "configured": True,
                    "project_id": self.project_id,
                    "settings_file": None,
                    "settings_template": "/home/user/.config/testy/plugin.env",
                }
            )
        if name == "testy_label_list":
            if str(arguments.get("project_id")) != str(self.project_id):
                return _tool_result({"results": [], "next_page": None})
            return _tool_result({"results": copy.deepcopy(self.project_labels), "next_page": None})
        if name == mcp_smoke.READ_TOOL:
            return _tool_result({"results": [{"id": 1, "name": "Passed"}], "next_page": None})
        if name == "testy_case_get":
            return _tool_result(copy.deepcopy(self.case))
        if name == mcp_smoke.REVIEW_TOOL:
            manual_label, reviewed_label = self.role_labels()
            if arguments.get("dry_run"):
                return _tool_result({"status": "dry_run", "removed": [manual_label], "added": [reviewed_label]})
            if reviewed_label in self.names():
                return _tool_result({"status": "no_change", "version": self.case["version"]})
            self.case["labels"] = [item for item in self.case["labels"] if item["name"] != manual_label]
            if not self.drop_rev:
                definition = next(item for item in self.project_labels if item["name"] == reviewed_label)
                self.case["labels"].append(dict(definition))
            self.case["version"] += 1
            labels = [] if self.misreport else self.names()
            return _tool_result({"status": "verified", "version": self.case["version"], "labels": labels})
        if name == "testy_case_labels_add":
            for label_name in arguments["labels"]:
                if label_name not in self.names():
                    definition = next(item for item in self.project_labels if item["name"] == label_name)
                    self.case["labels"].append(dict(definition))
            self.case["version"] += 1
            return _tool_result({"version": self.case["version"]})
        if name == "testy_case_labels_remove":
            if not self.ignore_remove:
                self.case["labels"] = [
                    item for item in self.case["labels"] if item["name"] not in arguments["labels"]
                ]
            self.case["version"] += 1
            return _tool_result({"version": self.case["version"]})
        raise AssertionError(f"unexpected tool {name}")


class ReviewRoundTripTests(unittest.TestCase):
    """Проверяет обратимый переход меток и его защиту на стабовой MCP-сессии"""

    def probe(self, session, **overrides):
        options = mcp_smoke.build_parser().parse_args(["--repo-root", str(REPO_ROOT)])
        options.repo_root = REPO_ROOT
        options.home_config = Path(tempfile.gettempdir()) / "testy-smoke-absent-home" / "plugin.env"
        options.allow_write = True
        options.case_id = 7
        options.timeout = 5.0
        for name, value in overrides.items():
            setattr(options, name, value)
        result = {"status": "blocked", "checks": [], "catalog": {"declared": 0, "listed": 0},
                  "credentials": {"source": None, "settings_file": None}, "server": None,
                  "read": None, "write": None, "proof": [], "errors": []}
        asyncio.run(mcp_smoke._probe(session, options, result, list(session.tool_names)))
        return result

    def test_the_round_trip_applies_and_restores_the_case(self) -> None:
        session = StubSession()

        result = self.probe(session)

        self.assertEqual(result["write"]["dry_run"], "dry_run")
        self.assertEqual(result["write"]["applied"], "verified")
        self.assertEqual(result["write"]["repeat"], "no_change")
        self.assertTrue(result["write"]["restored"])
        self.assertEqual(result["write"]["labels_before"], ["smoke", "status:new"])
        self.assertEqual(result["write"]["labels_after_restore"], ["smoke", "status:new"])
        self.assertEqual(session.names(), ["smoke", "status:new"])
        self.assertIn("write", result["checks"])
        self.assertEqual(
            [name for name, _ in session.calls if name == mcp_smoke.REVIEW_TOOL],
            [mcp_smoke.REVIEW_TOOL] * 3,
        )
        self.assertIn(mcp_smoke.REVIEW_TOOL, [name for name, _ in session.calls])

    def test_the_round_trip_uses_names_resolved_from_the_current_project(self) -> None:
        session = StubSession(
            case={"id": 7, "project": 9, "version": 7, "labels": [{"id": 51, "name": "new"}, {"id": 52, "name": "smoke"}]},
            project_labels=[
                {"id": 51, "name": "new"},
                {"id": 52, "name": "smoke"},
                {"id": 49, "name": "auto"},
                {"id": 53, "name": "rev"},
            ],
            configured_project_id=9,
        )

        result = self.probe(session)

        self.assertEqual(result["write"]["resolved_roles"], {"manual_unreviewed": "new", "reviewed": "rev"})
        self.assertEqual(result["write"]["labels_before"], ["new", "smoke"])
        label_calls = [arguments for name, arguments in session.calls if name == "testy_label_list"]
        self.assertEqual(label_calls, [{"project_id": 9, "page": 1, "page_size": 200}])
        review_calls = [arguments for name, arguments in session.calls if name == mcp_smoke.REVIEW_TOOL]
        self.assertEqual(review_calls[0]["dry_run"], True)

    def test_a_named_case_without_authorization_blocks_the_write(self) -> None:
        session = StubSession()

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session, allow_write=False)

        self.assertEqual(error.exception.code, "needs_authorization")
        self.assertNotIn(mcp_smoke.REVIEW_TOOL, [name for name, _ in session.calls])

    def test_allow_write_without_a_case_is_a_validation_error(self) -> None:
        session = StubSession()

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session, case_id=None)

        self.assertEqual(error.exception.code, "validation_error")

    def test_a_case_outside_the_transition_state_is_refused(self) -> None:
        session = StubSession(case={"id": 7, "project": 13, "version": 7, "labels": [{"id": 2, "name": "smoke"}]})

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "precondition_failed")
        self.assertNotIn(mcp_smoke.REVIEW_TOOL, [name for name, _ in session.calls])

    def test_a_case_in_another_project_is_refused(self) -> None:
        session = StubSession(case={"id": 7, "project": 99, "version": 7, "labels": [{"id": 1, "name": "status:new"}]})

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "precondition_failed")
        self.assertIn("not the configured 13", error.exception.message)

    def test_a_server_that_does_not_confirm_the_transition_fails(self) -> None:
        session = StubSession(misreport=True)

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "gate_failed")
        self.assertIn("did not verify the transition", error.exception.message)

    def test_a_failed_restore_is_reported_with_the_left_state(self) -> None:
        session = StubSession(ignore_remove=True)

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "restore_failed")
        self.assertIn("restore it manually", error.exception.message)
        self.assertEqual(session.names(), ["smoke", "status:new", "status:rev"])

    def test_an_unconfigured_server_blocks_before_the_write(self) -> None:
        session = StubSession()

        async def unconfigured(_name, _arguments):
            return _tool_result(
                {"configured": False, "project_id": None, "settings_file": None,
                 "settings_template": "/home/user/.config/testy/plugin.env"}
            )

        session.call_tool = unconfigured

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "configuration_error")


class StepsStubSession:
    """Отвечает на шаговые вызовы инструментов предсказуемыми данными: живой путь проверки без сети"""

    def __init__(self, *, case=None, ignore_removal=False, ignore_restore=False, misreport=False):
        self.case = case if case is not None else {
            "id": 8,
            "project": 13,
            "version": None,
            "current_version": 5,
            "is_steps": True,
            "steps": [
                {"id": 11, "name": "one", "scenario": "s1", "expected": "e1", "sort_order": 1},
                {"id": 12, "name": "two", "scenario": "s2", "expected": "e2", "sort_order": 2},
                {"id": 13, "name": "three", "scenario": "s3", "expected": "e3", "sort_order": 3},
            ],
        }
        self.original_steps = copy.deepcopy(self.case.get("steps") or [])
        self.ignore_removal = ignore_removal
        self.ignore_restore = ignore_restore
        self.misreport = misreport
        self.calls: list[tuple[str, dict]] = []
        self.tool_names = [
            "testy_config",
            "testy_case_get",
            mcp_smoke.READ_TOOL,
            mcp_smoke.UPDATE_TOOL,
            mcp_smoke.VERSION_RESTORE_TOOL,
        ]

    async def initialize(self):
        return SimpleNamespace(
            server_info=SimpleNamespace(name="testy-mcp", version="0.0.0"),
            protocol_version="2025-11-25",
        )

    async def list_tools(self):
        return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in self.tool_names])

    def steps(self) -> list[tuple]:
        return mcp_smoke.step_snapshot(self.case.get("steps"))

    def _bump(self) -> int:
        key = "version" if self.case.get("version") is not None else "current_version"
        self.case[key] += 1
        return self.case[key]

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == "testy_config":
            return _tool_result(
                {
                    "configured": True,
                    "project_id": 13,
                    "settings_file": None,
                    "settings_template": "/home/user/.config/testy/plugin.env",
                }
            )
        if name == mcp_smoke.READ_TOOL:
            return _tool_result({"results": [{"id": 1, "name": "Passed"}], "next_page": None})
        if name == "testy_case_get":
            return _tool_result(copy.deepcopy(self.case))
        if name == mcp_smoke.UPDATE_TOOL:
            removed_id = arguments["patch"]["step_patches"][0]["step_id"]
            if arguments.get("dry_run"):
                if self.misreport:
                    return _tool_result({"verification_status": "mismatch", "diff": {}})
                return _tool_result(
                    {
                        "verification_status": "dry_run",
                        "diff": {"steps": {"items": {str(removed_id): {"removed": True}}}},
                    }
                )
            if not self.ignore_removal:
                self.case["steps"] = [step for step in self.case["steps"] if step["id"] != removed_id]
                for index, step in enumerate(self.case["steps"], start=1):
                    step["sort_order"] = index
            return _tool_result({"verification_status": "verified", "version": self._bump()})
        if name == mcp_smoke.VERSION_RESTORE_TOOL:
            if not self.ignore_restore:
                self.case["steps"] = copy.deepcopy(self.original_steps)
            return _tool_result({"verification_status": "verified", "version": self._bump()})
        raise AssertionError(f"unexpected tool {name}")


class StepsRoundTripTests(unittest.TestCase):
    """Проверяет обратимый шаговый переход и его защиту на стабовой MCP-сессии"""

    def probe(self, session, **overrides):
        options = mcp_smoke.build_parser().parse_args(["--repo-root", str(REPO_ROOT)])
        options.repo_root = REPO_ROOT
        options.home_config = Path(tempfile.gettempdir()) / "testy-smoke-absent-home" / "plugin.env"
        options.allow_write = True
        options.case_id = None
        options.steps_case_id = 8
        options.timeout = 5.0
        for name, value in overrides.items():
            setattr(options, name, value)
        result = {"status": "blocked", "checks": [], "catalog": {"declared": 0, "listed": 0},
                  "credentials": {"source": None, "settings_file": None}, "server": None,
                  "read": None, "write": None, "steps_write": None, "proof": [], "errors": []}
        asyncio.run(mcp_smoke._probe(session, options, result, list(session.tool_names)))
        return result

    def test_the_removal_applies_and_restores_the_case(self) -> None:
        session = StepsStubSession()

        result = self.probe(session)

        self.assertEqual(result["steps_write"]["dry_run"], "dry_run")
        self.assertEqual(result["steps_write"]["applied"], "verified")
        self.assertTrue(result["steps_write"]["restored"])
        self.assertEqual(result["steps_write"]["removed_step_id"], 13)
        self.assertEqual(result["steps_write"]["steps_before"], [(1, 11), (2, 12), (3, 13)])
        self.assertEqual(result["steps_write"]["steps_after_removal"], [(1, 11), (2, 12)])
        self.assertEqual(result["steps_write"]["steps_after_restore"], [(1, 11), (2, 12), (3, 13)])
        self.assertEqual(session.steps(), [(1, 11), (2, 12), (3, 13)])
        self.assertIn("steps_write", result["checks"])
        self.assertIn(mcp_smoke.VERSION_RESTORE_TOOL, [name for name, _ in session.calls])
        self.assertEqual(
            [name for name, _ in session.calls if name == mcp_smoke.UPDATE_TOOL],
            [mcp_smoke.UPDATE_TOOL, mcp_smoke.UPDATE_TOOL],
        )
        self.assertNotIn("write", result["checks"])

    def test_a_named_steps_case_without_authorization_blocks_the_write(self) -> None:
        session = StepsStubSession()

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session, allow_write=False)

        self.assertEqual(error.exception.code, "needs_authorization")
        self.assertNotIn(mcp_smoke.UPDATE_TOOL, [name for name, _ in session.calls])

    def test_a_case_without_a_spare_step_is_refused(self) -> None:
        session = StepsStubSession(
            case={
                "id": 8,
                "project": 13,
                "version": 5,
                "is_steps": True,
                "steps": [{"id": 11, "name": "one", "sort_order": 1}],
            }
        )

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "precondition_failed")
        self.assertNotIn(mcp_smoke.UPDATE_TOOL, [name for name, _ in session.calls])

    def test_a_case_in_another_project_is_refused(self) -> None:
        session = StepsStubSession(
            case={
                "id": 8,
                "project": 99,
                "version": 5,
                "is_steps": True,
                "steps": [{"id": 11, "sort_order": 1}, {"id": 12, "sort_order": 2}],
            }
        )

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "precondition_failed")
        self.assertIn("not the configured 13", error.exception.message)

    def test_a_dry_run_that_does_not_preview_the_removal_fails(self) -> None:
        session = StepsStubSession(misreport=True)

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "gate_failed")
        self.assertIn("dry_run answered", error.exception.message)
        self.assertEqual(
            [name for name, _ in session.calls if name == mcp_smoke.UPDATE_TOOL],
            [mcp_smoke.UPDATE_TOOL],
        )

    def test_a_server_that_does_not_remove_the_step_fails(self) -> None:
        session = StepsStubSession(ignore_removal=True)

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "gate_failed")
        self.assertIn("expected [(1, 11), (2, 12)]", error.exception.message)
        self.assertNotIn(mcp_smoke.VERSION_RESTORE_TOOL, [name for name, _ in session.calls])

    def test_a_failed_step_restore_is_reported_with_the_left_state(self) -> None:
        session = StepsStubSession(ignore_restore=True)

        with self.assertRaises(mcp_smoke.SmokeError) as error:
            self.probe(session)

        self.assertEqual(error.exception.code, "restore_failed")
        self.assertIn("restore it manually", error.exception.message)
        self.assertEqual(session.steps(), [(1, 11), (2, 12)])


class SmokeProfileTests(unittest.TestCase):
    """Проверяет, что релизный gate всегда запускает полный профиль MCP"""

    def test_full_profile_is_pinned_for_the_server_environment(self) -> None:
        """Окружение дочернего сервера явно получает full"""

        environment = mcp_smoke.smoke_environment({"TESTY_ENV_FILE": "/tmp/settings.env"})

        self.assertEqual(environment["TESTY_ENV_FILE"], "/tmp/settings.env")
        self.assertEqual(environment["TESTY_MCP_PROFILE"], "full")
        self.assertEqual(mcp_smoke.SMOKE_MCP_PROFILE, "full")

    def test_ambient_core_does_not_change_the_server_environment(self) -> None:
        """Внешний TESTY_MCP_PROFILE=core не меняет окружение сервера gate"""

        with mock.patch.dict(os.environ, {mcp_smoke.MCP_PROFILE_VARIABLE: "core"}):
            environment = mcp_smoke.smoke_environment(dict(os.environ))

        self.assertEqual(environment["TESTY_MCP_PROFILE"], "full")

    def test_run_smoke_starts_the_server_with_the_full_profile(self) -> None:
        """Боевой путь run_smoke передаёт серверу full при внешнем core"""

        captured: dict[str, dict[str, str]] = {}

        def fake_parameters(**kwargs: Any) -> object:
            """Запоминает окружение STDIO-параметров дочернего сервера"""

            captured["env"] = kwargs["env"]
            return object()

        options = SimpleNamespace(repo_root=REPO_ROOT, env_file=None, home_config=None, timeout=1)
        with mock.patch.object(mcp_smoke.skill_gate, "collect_tool_catalog", return_value=[]), mock.patch.object(
            mcp_smoke, "resolve_credential_source", return_value=(Path("/tmp/settings.env"), "environment")
        ), mock.patch.object(mcp_smoke, "StdioServerParameters", side_effect=fake_parameters), mock.patch.object(
            mcp_smoke, "stdio_client", side_effect=mcp_smoke.SmokeError("configuration_error", "stop")
        ), mock.patch.dict(os.environ, {mcp_smoke.MCP_PROFILE_VARIABLE: "core"}):
            result = asyncio.run(mcp_smoke.run_smoke(options))

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(captured["env"]["TESTY_MCP_PROFILE"], "full")
        self.assertEqual(captured["env"]["TESTY_ENV_FILE"], "/tmp/settings.env")


if __name__ == "__main__":
    unittest.main()
