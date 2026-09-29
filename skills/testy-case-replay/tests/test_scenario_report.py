#!/usr/bin/env python3
"""Проверяет join-отчёт: явный признак permission и матрицу прав четырёх актёров"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import scenario_report as sr  # noqa: E402


SCENARIO_ID = "gap-permission-matrix"
CASE_ID = "perm-readonly-write-denied"
SOURCE_PATH = "backend/tests/test_api/v2/test_permissions.py"


def permission_report(*, actor: str, observed: str, tool: str, writes: bool, ok: bool) -> dict:
    """Собирает per-case отчёт permission-фазы"""

    return {
        "case_id": CASE_ID,
        "status": "ran",
        "group": "permission",
        "actor": actor,
        "evidence_eligible": True,
        "evidence": True,
        "evidence_types": ["permission"] if ok else [],
        "permission": {
            "actor": actor,
            "tool": tool,
            "expect": "denied" if observed == "permission_denied" else "allowed",
            "observed": observed,
            "ok": ok,
            "writes": writes,
            "failed_tool": None if ok else tool,
        },
        "tools_used": [tool],
        "scenarios_observed": [SCENARIO_ID],
        "violations": [],
    }


class PermissionMatrixTests(unittest.TestCase):
    """Собирает отчёт из готовых входов и проверяет матрицу прав и её инвариант"""

    def setUp(self) -> None:
        """Готовит снимок, каталог сценариев и каталог артефактов вне репозитория"""

        self.tmp = Path(tempfile.mkdtemp(prefix="scenario-report-"))
        self.snapshot = self.tmp / "snapshot.json"
        self.scenario_path = self.tmp / "scenarios.jsonl"
        self.gate_path = self.tmp / "gate.json"
        self.smoke_path = self.tmp / "smoke.json"
        self.snapshot.write_text(
            json.dumps(
                {
                    "source": {"commit_short": "00000000", "url": "https://example.invalid/testy"},
                    "files": [{"path": SOURCE_PATH}],
                    "routes": [],
                    "tests": {"files": [], "groups": [], "expectations": []},
                    "docs": {"flows": []},
                    "models": [],
                    "enums": [],
                    "permissions": {"classes": []},
                    "swagger": {"operations": []},
                }
            ),
            encoding="utf-8",
        )
        self.scenario_path.write_text(
            json.dumps(
                {
                    "id": SCENARIO_ID,
                    "title": "Permission matrix",
                    "domain": "permissions",
                    "kind": "gap",
                    "status": "approved",
                    "actors": ["admin", "editor", "read_only", "non_member"],
                    "sources": [{"type": "upstream_test", "path": SOURCE_PATH, "symbol": "TestRolePermissions"}],
                    "tools": ["testy_case_list"],
                    "replay_cases": [CASE_ID],
                    "unit_tests": [],
                    "required_evidence": ["permission"],
                    "approved_by": "owner",
                    "approved_at": "2026-01-01",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.gate_path.write_text(
            json.dumps({"status": "ready", "candidates": {"total": 1, "classified": 1, "unclassified": []}}),
            encoding="utf-8",
        )
        self.smoke_path.write_text(
            json.dumps(
                {
                    "status": "verified",
                    "catalog": {"declared": 76, "listed": 76},
                    "checks": ["handshake", "tools_list", "catalog"],
                }
            ),
            encoding="utf-8",
        )

    def summary(self, *reports: dict, upstream_drift: list[str] | None = None) -> Path:
        """Пишет summary.json актёрской фазы"""

        actors = {}
        for report in reports:
            actor = report.get("actor")
            if actor:
                actors[actor] = {
                    "attestation": {
                        "status": "verified",
                        "actor": actor,
                        "settings_match": True,
                        "configured": True,
                        "project_match": True,
                        "account_distinct": True,
                    }
                }
        path = self.tmp / f"summary-{len(reports)}-{reports[0]['actor']}.json"
        payload = {"status": "complete", "cases": list(reports), "actors": actors, "sandbox": {"drift": False}}
        if upstream_drift is not None:
            payload["upstream_drift"] = list(upstream_drift)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def run_report(
        self,
        *summaries: Path,
        markdown: Path | None = None,
        scope_manifest: Path | None = None,
    ) -> dict:
        """Собирает отчёт по записанным входам"""

        argv = [
            "--repo-root",
            str(self.tmp),
            "--upstream-snapshot",
            str(self.snapshot),
            "--scenario-catalog",
            str(self.scenario_path),
            "--corpus-gate",
            str(self.gate_path),
            "--mcp-smoke",
            str(self.smoke_path),
        ]
        for path in summaries:
            argv += ["--replay-summary", str(path)]
        if scope_manifest is not None:
            argv += ["--scope-manifest", str(scope_manifest)]
        if markdown is not None:
            argv += ["--markdown-output", str(markdown)]
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            sr.main(argv)
        return json.loads(stdout.getvalue())

    def test_matrix_is_filled_from_actor_summaries(self) -> None:
        """Матрица заполняется по ячейке на актёра из permission-кейсов"""

        payload = self.run_report(
            self.summary(
                permission_report(actor="admin", observed="ok", tool="testy_case_update", writes=True, ok=True),
                permission_report(
                    actor="read_only", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
                permission_report(
                    actor="editor", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
                permission_report(
                    actor="non_member", observed="not_found", tool="testy_case_update", writes=True, ok=True
                ),
            )
        )
        matrix = payload["permission_matrix"]
        self.assertTrue(matrix["required"])
        self.assertEqual(matrix["actors"], ["admin", "editor", "read_only", "non_member"])
        self.assertTrue(matrix["complete"])
        row = matrix["rows"][0]
        self.assertEqual(row["tool"], "testy_case_update")
        self.assertTrue(row["writes"])
        self.assertEqual(
            row["cells"],
            {"admin": "ok", "editor": "permission_denied", "read_only": "permission_denied", "non_member": "not_found"},
        )
        self.assertEqual(matrix["violations"], [])
        self.assertNotIn("permission_matrix_incomplete", payload["reasons"])

    def test_missing_actors_leave_the_matrix_incomplete(self) -> None:
        """Неполный набор актёров оставляет матрицу неполной и понижает вердикт"""

        payload = self.run_report(
            self.summary(
                permission_report(actor="admin", observed="ok", tool="testy_case_update", writes=True, ok=True),
                permission_report(
                    actor="read_only", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
            )
        )
        matrix = payload["permission_matrix"]
        self.assertFalse(matrix["complete"])
        self.assertEqual(matrix["missing_actors"], ["editor", "non_member"])
        self.assertIn("permission_matrix_incomplete", payload["reasons"])
        self.assertEqual(payload["status"], "not_proven")

    def test_indistinguishable_roles_block_the_report(self) -> None:
        """Одинаковый отказ у read_only и admin для write-инструмента блокирует отчёт"""

        payload = self.run_report(
            self.summary(
                permission_report(actor="admin", observed="ok", tool="testy_case_update", writes=True, ok=True),
                permission_report(
                    actor="read_only", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
            ),
            self.summary(
                permission_report(
                    actor="admin", observed="permission_denied", tool="testy_case_update", writes=True, ok=False
                ),
                permission_report(
                    actor="editor", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
                permission_report(
                    actor="non_member", observed="not_found", tool="testy_case_update", writes=True, ok=True
                ),
            ),
        )
        self.assertTrue(payload["permission_matrix"]["violations"])
        self.assertEqual(payload["status"], "blocked")
        self.assertTrue(any(sr.ACTOR_COLLISION_CODE in error or "indistinguishable" in error for error in payload["errors"]))

    def test_read_only_refusal_alone_is_not_a_collision(self) -> None:
        """Отказ read_only сам по себе не считается неразличимостью ролей"""

        payload = self.run_report(
            self.summary(
                permission_report(actor="admin", observed="ok", tool="testy_case_update", writes=True, ok=True),
                permission_report(
                    actor="read_only", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
                permission_report(
                    actor="editor", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
                permission_report(
                    actor="non_member", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
            )
        )
        self.assertEqual(payload["permission_matrix"]["violations"], [])
        self.assertNotEqual(payload["status"], "blocked")

    def test_markdown_renders_the_matrix(self) -> None:
        """Markdown-отчёт печатает матрицу прав с четырьмя актёрами"""

        markdown = self.tmp / "report.md"
        self.run_report(
            self.summary(
                permission_report(actor="admin", observed="ok", tool="testy_case_update", writes=True, ok=True),
                permission_report(
                    actor="read_only", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
                permission_report(
                    actor="editor", observed="permission_denied", tool="testy_case_update", writes=True, ok=True
                ),
                permission_report(
                    actor="non_member", observed="not_found", tool="testy_case_update", writes=True, ok=True
                ),
            ),
            markdown=markdown,
        )
        rendered = markdown.read_text(encoding="utf-8")
        self.assertIn("## Матрица прав", rendered)
        self.assertIn("| scenario | tool | admin | editor | read_only | non_member |", rendered)
        self.assertIn("permission_denied", rendered)


if __name__ == "__main__":
    unittest.main()

class LiveFingerprintDriftTests(PermissionMatrixTests):
    """Проверяет, что расхождение отпечатка живого инстанса понижает вердикт отчёта"""

    def test_live_fingerprint_drift_lowers_the_verdict(self) -> None:
        """Строка drit отпечатка из summary становится причиной not_proven"""

        report = permission_report(actor="admin", observed="ok", tool="testy_case_restore", writes=True, ok=True)
        payload = self.run_report(
            self.summary(report, upstream_drift=["live_route_removed:/api/v2/testrun/"])
        )

        self.assertEqual(payload["status"], "not_proven")
        self.assertIn("upstream_drift", payload["reasons"])
        self.assertIn("live_route_removed:/api/v2/testrun/", payload["coverage"]["scenarios"]["upstream_drift"])

    def test_matching_fingerprint_adds_no_drift(self) -> None:
        """Пустой drift оставляет отчёт без причины upstream_drift"""

        report = permission_report(actor="admin", observed="ok", tool="testy_case_restore", writes=True, ok=True)
        payload = self.run_report(self.summary(report, upstream_drift=[]))

        self.assertNotIn("upstream_drift", payload["reasons"])
        self.assertEqual(payload["coverage"]["scenarios"]["upstream_drift"], [])


class OrdinaryUserScopeTests(PermissionMatrixTests):
    """Проверяет внешний allowlist ordinary-user scope и независимые verdicts"""

    def setUp(self) -> None:
        """Готовит полный фиксированный scope-корпус и внешний manifest"""

        super().setUp()
        cases_path = self.tmp / "skills" / "testy-case-replay" / "cases.jsonl"
        cases_path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for group in ("read", "write"):
            for case_id in sorted(sr.ORDINARY_USER_SCOPE_CASES[group]):
                rows.append({"id": case_id, "group": group})
        for case_id in sorted(sr.ORDINARY_USER_SCOPE_EXCLUDED):
            rows.append({"id": case_id, "group": "write"})
        cases_path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        self.scope_dir = Path(tempfile.mkdtemp(prefix="ordinary-user-scope-"))
        self.scope_manifest = self.write_manifest(
            {
                "scope_id": "ordinary-user-content",
                "approved_by": "owner",
                "policy": "case and plan-test content only",
                "include_cases": {
                    "read": sorted(sr.ORDINARY_USER_SCOPE_CASES["read"]),
                    "write": sorted(sr.ORDINARY_USER_SCOPE_CASES["write"]),
                },
                "exclude_cases": sorted(sr.ORDINARY_USER_SCOPE_EXCLUDED),
            },
            "scope.json",
        )

    def write_manifest(self, payload: dict, name: str) -> Path:
        """Пишет тестовый manifest вне repo-root"""

        path = self.scope_dir / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def write_summary(self, name: str, reports: list[dict], *, status: str = "complete", drift: list[str] | None = None) -> Path:
        """Пишет summary с заданным порядком для latest-wins"""

        path = self.scope_dir / name
        path.write_text(
            json.dumps(
                {
                    "status": status,
                    "cases": reports,
                    "actors": {},
                    "sandbox": {"drift": False},
                    "upstream_drift": drift or [],
                }
            ),
            encoding="utf-8",
        )
        return path

    def case_report(
        self,
        case_id: str,
        group: str,
        *,
        evidence: bool,
        restore: str | None = None,
        violations: list[str] | None = None,
    ) -> dict:
        """Собирает минимальный redacted-compatible per-case report"""

        report = {
            "case_id": case_id,
            "status": "ran",
            "group": group,
            "violations": violations or [],
            "review": {
                "verdict": "sufficient" if evidence else "issues",
                "issues": [] if evidence else [{"class": "cost_gap"}],
            },
            "evidence": evidence,
            "evidence_blockers": [] if evidence else ["review_insufficient"],
            "tools_used": ["testy_case_list"],
        }
        if group == "write":
            report["restore"] = restore or "verified"
        return report

    def all_reports(self, *, evidence: bool, restore_failure: str | None = None) -> list[dict]:
        """Создаёт по одному report на каждый включённый case"""

        reports = []
        for group in ("read", "write"):
            for case_id in sorted(sr.ORDINARY_USER_SCOPE_CASES[group]):
                if group == "write" and case_id == restore_failure:
                    reports.append(
                        self.case_report(
                            case_id,
                            group,
                            evidence=evidence,
                            restore="restore_failed",
                            violations=["restore_failed"],
                        )
                    )
                else:
                    reports.append(self.case_report(case_id, group, evidence=evidence))
        return reports

    def test_manifest_accepts_exact_45_cases(self) -> None:
        """Полный manifest проходит allowlist и group-проверку"""

        manifest = sr.load_scope_manifest(self.scope_manifest, self.tmp)
        self.assertEqual(sum(len(values) for values in manifest["include_cases"].values()), 45)
        self.assertEqual(set(manifest["exclude_cases"]), set(sr.ORDINARY_USER_SCOPE_EXCLUDED))

    def test_manifest_rejects_duplicate_and_unknown_case_ids(self) -> None:
        """Повтор и id вне закрытого scope отклоняются до join"""

        duplicate = json.loads(self.scope_manifest.read_text(encoding="utf-8"))
        duplicate["include_cases"]["read"][-1] = duplicate["include_cases"]["read"][0]
        with self.assertRaises(sr.ReportError) as duplicate_error:
            sr.load_scope_manifest(self.write_manifest(duplicate, "duplicate.json"), self.tmp)
        self.assertEqual(duplicate_error.exception.code, "scope_manifest_duplicate")

        unknown = json.loads(self.scope_manifest.read_text(encoding="utf-8"))
        unknown["include_cases"]["read"][-1] = "outside-scope"
        with self.assertRaises(sr.ReportError) as unknown_error:
            sr.load_scope_manifest(self.write_manifest(unknown, "unknown.json"), self.tmp)
        self.assertEqual(unknown_error.exception.code, "scope_manifest_case_not_allowed")

    def test_latest_complete_wins_and_incomplete_is_ignored(self) -> None:
        """Поздний complete заменяет старый, incomplete не заменяет его"""

        target = "case-count-by-archive"
        old = self.write_summary("old.json", [self.case_report(target, "read", evidence=False)])
        incomplete = self.write_summary(
            "incomplete.json",
            [self.case_report(target, "read", evidence=True)],
            status="incomplete",
        )
        latest = self.write_summary("latest.json", [self.case_report(target, "read", evidence=True)])
        payload = self.run_report(old, incomplete, latest, scope_manifest=self.scope_manifest)
        latest_case = next(
            row for row in payload["scope"]["cases"] if (row["latest_artifact_path"] or "").endswith("latest.json")
        )
        self.assertEqual(latest_case["formal_status"], "evidenced")
        self.assertNotIn("case_id", json.dumps(payload["scope"]))

    def test_excluded_case_does_not_enter_scope(self) -> None:
        """Административный кейс вне allowlist не меняет ordinary-user coverage"""

        summary = self.write_summary(
            "excluded.json",
            [self.case_report("write-plan-lifecycle", "write", evidence=True, restore="verified")],
        )
        payload = self.run_report(summary, scope_manifest=self.scope_manifest)
        self.assertEqual(payload["scope"]["functional_covered"]["covered"], 0)
        self.assertEqual(len(payload["scope"]["cases"]), 45)

    def test_functional_success_can_have_formal_blockers(self) -> None:
        """Budget/review blockers не снижают functional scope при успешном действии и restore"""

        payload = self.run_report(
            self.write_summary("functional.json", self.all_reports(evidence=False)),
            scope_manifest=self.scope_manifest,
        )
        scope = payload["scope"]
        self.assertEqual(scope["functional_status"], "complete")
        self.assertEqual(scope["functional_covered"], {"covered": 45, "total": 45})
        self.assertEqual(scope["formal_status"], "not_proven")
        self.assertEqual(scope["formal_evidence"]["evidenced"], 0)
        self.assertTrue(any("review_insufficient" in row["formal_blockers"] for row in scope["cases"]))

    def test_not_applicable_restore_requires_explicit_fixture_contract(self) -> None:
        """Dry-run write-group кейс считается функциональным только при applicable=false"""

        reports = self.all_reports(evidence=True)
        dry_run = next(row for row in reports if row["case_id"] == "write-case-lifecycle")
        dry_run["restore"] = "not_applicable"
        dry_run["write_calls"] = 1
        dry_run["fixture"] = {"restore": {"applicable": False}}
        payload = self.run_report(
            self.write_summary("not-applicable.json", reports),
            scope_manifest=self.scope_manifest,
        )
        self.assertEqual(payload["scope"]["functional_status"], "complete")

        dry_run["fixture"] = {"restore": {"applicable": True}}
        payload = self.run_report(
            self.write_summary("not-applicable-without-contract.json", reports),
            scope_manifest=self.scope_manifest,
        )
        self.assertEqual(payload["scope"]["functional_status"], "not_proven")

    def test_restore_failure_blocks_functional_scope(self) -> None:
        """Неподтверждённый restore write-кейса понижает scope functional status"""

        payload = self.run_report(
            self.write_summary(
                "restore-failure.json",
                self.all_reports(evidence=True, restore_failure="write-case-lifecycle"),
            ),
            scope_manifest=self.scope_manifest,
        )
        scope = payload["scope"]
        self.assertEqual(scope["functional_status"], "not_proven")
        self.assertEqual(scope["functional_covered"]["covered"], 44)
        lifecycle = next(row for row in scope["cases"] if "restore_failed" in row["functional_blockers"])
        self.assertEqual(lifecycle["functional_status"], "blocked")
