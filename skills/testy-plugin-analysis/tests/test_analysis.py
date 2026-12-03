"""Проверяет локальную нормализацию и подсчёты аналитического скилла"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import normalize_events  # noqa: E402
import summarize_events  # noqa: E402


SAMPLE = [
    {"type": "user", "session_id": "s1", "text": "проверь кейс 42", "time": "2026-11-30T10:00:00Z"},
    {
        "type": "tool_use",
        "session_id": "s1",
        "name": "mcp__testy_api_testy_case_get",
        "arguments": {"case_id": 42, "api_key": "sk-secret"},
        "id": "c1",
        "time": "2026-11-30T10:00:02Z",
    },
    {"type": "tool_result", "session_id": "s1", "tool_use_id": "c1", "content": "{\"id\": 42}", "time": "2026-11-30T10:00:03Z"},
    {
        "type": "tool_use",
        "session_id": "s1",
        "name": "mcp__testy_api_testy_case_get",
        "arguments": {"case_id": 42},
        "id": "c2",
        "time": "2026-11-30T10:00:04Z",
    },
    {
        "type": "tool_result",
        "session_id": "s1",
        "tool_use_id": "c2",
        "is_error": True,
        "content": "validation_error: unknown field",
        "time": "2026-11-30T10:00:05Z",
    },
    {
        "type": "tool_use",
        "session_id": "s1",
        "name": "mcp__testy_api_testy_case_get",
        "arguments": {"case_id": 42},
        "id": "c3",
        "time": "2026-11-30T10:00:06Z",
    },
]


class NormalizeEventsTests(unittest.TestCase):
    def write(self, directory: Path, lines: list[dict]) -> Path:
        path = directory / "session.jsonl"
        path.write_text("\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n", encoding="utf-8")
        return path

    def test_records_become_a_linked_event_stream(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source = self.write(directory, SAMPLE)
            output = directory / "events.jsonl"

            code = normalize_events.main(["--input", str(source), "--source", "host", "--out", str(output)])

            self.assertEqual(code, 0)
            events = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]

        self.assertEqual([event["kind"] for event in events], ["message", "tool_call", "tool_result", "tool_call", "tool_result", "tool_call"])
        self.assertEqual(events[1]["tool"], "testy_case_get")
        self.assertEqual(events[1]["raw_tool"], "mcp__testy_api_testy_case_get")
        self.assertEqual(events[1]["outcome"], "success", "a successful result must attach to its call")
        self.assertEqual(events[3]["outcome"], "error", "an error result must attach to its call")
        self.assertEqual(events[5]["outcome"], "unknown", "a call without a result must stay unknown")

    def test_secrets_are_redacted_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source = self.write(directory, SAMPLE)
            output = directory / "events.jsonl"

            normalize_events.main(["--input", str(source), "--source", "host", "--out", str(output)])
            written = output.read_text(encoding="utf-8")

        self.assertNotIn("sk-secret", written)
        self.assertNotIn("api_key", written)

    def test_unparseable_lines_are_counted_not_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source = directory / "session.jsonl"
            source.write_text('{"type":"user","text":"ok"}\nnot-json\n', encoding="utf-8")
            output = directory / "events.jsonl"

            completed = subprocess.run(
                [sys.executable, str(SCRIPTS / "normalize_events.py"), "--input", str(source), "--source", "host", "--out", str(output)],
                capture_output=True,
                text=True,
                check=True,
            )

            payload = json.loads(completed.stdout)
            events = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]

        self.assertEqual(payload["unparsed"], 1)
        self.assertEqual(len(events), 2)

    def test_omp_session_records_become_linked_calls(self) -> None:
        """Собственный формат сессии OMP разворачивается в вызовы, результаты и id сессии

        Без этого адаптера анализ живой сессии показывал 0 сессий и 0 MCP-вызовов:
        `message` с массивом блоков не даёт родовому разбору ни имени, ни call id.
        """

        omp = [
            {"type": "title", "title": ""},
            {"type": "session", "id": "sess-1", "cwd": "/tmp"},
            {"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": "найди кейс"}]}},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "plan"},
                        {
                            "type": "toolCall",
                            "id": "call_1",
                            "name": "mcp__testy_api_testy_case_get",
                            "arguments": {"case_id": 42},
                        },
                    ],
                },
            },
            {
                "type": "message",
                "message": {
                    "role": "toolResult",
                    "toolCallId": "call_1",
                    "toolName": "mcp__testy_api_testy_case_get",
                    "isError": False,
                    "content": [{"type": "text", "text": '{"ok": true}'}],
                },
            },
            {
                "type": "custom",
                "customType": "tool_execution_start",
                "data": {"toolName": "bash", "args": {"command": "ls"}, "toolCallId": "call_2"},
            },
            {
                "type": "custom",
                "customType": "tool_execution_start",
                "data": {"toolName": "bash", "args": {"command": "pwd"}, "toolCallId": "call_1"},
            },
            {"type": "custom", "customType": "session_exit", "data": {"reason": "dispose"}},
        ]
        with tempfile.TemporaryDirectory() as temporary:
            source = self.write(Path(temporary), omp)

            records, shape, unparsed = normalize_events.read_records(source)

        self.assertEqual(shape, "jsonl:omp-session")
        self.assertEqual(unparsed, 0)
        events = [normalize_events.normalize_record(record, "host", index, f"s:{index}") for index, record in enumerate(records, 1)]
        normalize_events.link_results(events)

        calls = [event for event in events if event["kind"] == "tool_call"]
        self.assertEqual([event["tool"] for event in calls], ["testy_case_get", "bash"])
        self.assertEqual(calls[0]["call_id"], "call_1")
        self.assertEqual(calls[0]["outcome"], "success", "the toolResult must attach to its call")
        self.assertEqual(calls[1]["outcome"], "unknown", "a start event without a result stays unknown")
        self.assertEqual(len(calls), 2, "the duplicate start event of an already recorded call is skipped")
        self.assertEqual({event["session"] for event in events if event["kind"] != "message"}, {"sess-1"})
        self.assertTrue(any(event["kind"] == "message" and event["text"] == "найди кейс" for event in events))

    def test_a_foreign_export_with_message_records_is_not_taken_for_omp(self) -> None:
        """Экспорт другого хоста не разбирается адаптером OMP"""

        foreign = [{"type": "message", "role": "user", "content": "привет"}]

        self.assertFalse(normalize_events.looks_like_omp(foreign))

    def test_host_result_records_stay_results(self) -> None:
        host = [
            {"kind": "call", "tool": "bash", "callId": "c1", "args": {"command": "ls"}, "text": None, "isError": None},
            {"kind": "result", "tool": "bash", "callId": "c1", "args": None, "text": "ok", "isError": False},
            {"kind": "result", "tool": "bash", "callId": "c2", "args": None, "text": "boom", "isError": True},
        ]
        events = [
            normalize_events.normalize_record(record, "host", index, f"session:{index}")
            for index, record in enumerate(host, 1)
        ]
        normalize_events.link_results(events)

        self.assertEqual([event["kind"] for event in events], ["tool_call", "tool_result", "tool_result"])
        self.assertEqual(events[1]["outcome"], "success")
        self.assertEqual(events[1]["result_chars"], 2)
        self.assertEqual(events[2]["outcome"], "error")
        self.assertEqual(events[0]["outcome"], "success", "a successful result must attach to its call")


class SummarizeEventsTests(unittest.TestCase):
    def test_repeats_and_retries_are_counted_per_session(self) -> None:
        events = []
        for index, record in enumerate(SAMPLE, 1):
            event = normalize_events.normalize_record(record, "host", index, f"session:{index}")
            event.pop("_redactions", None)
            events.append(event)
        normalize_events.link_results(events)

        summary = summarize_events.summarize(events)

        self.assertEqual(summary["tools"]["testy_case_get"]["calls"], 3)
        self.assertEqual(summary["tools"]["testy_case_get"]["errors"], 1)
        self.assertEqual(summary["repeats"]["by_session"]["s1"]["testy_case_get"], 1)
        self.assertEqual(summary["retries_after_error"]["by_session"]["s1"]["testy_case_get"], 1)
        self.assertEqual(summary["coverage"]["sessions"], 1)

    def test_mcp_calls_made_through_a_shell_command_are_counted(self) -> None:
        """Вызов MCP командой хоста попадает в счётчик инструментов Testy"""

        record = {
            "type": "tool_use",
            "name": "bash",
            "arguments": {"command": "mcp__testy_api_testy_case_list --page-size 2 | jq ."},
            "id": "c1",
        }
        second = {
            "type": "tool_use",
            "name": "bash",
            "arguments": {"command": "mcp__other_api_other_list && ls"},
            "id": "c2",
        }
        events = [
            normalize_events.normalize_record(item, "host", index, f"s:{index}")
            for index, item in enumerate((record, second), 1)
        ]

        summary = summarize_events.summarize(events)

        self.assertEqual(events[0]["mcp_tools"], ["testy_case_list"])
        self.assertEqual(events[1]["mcp_tools"], [], "a non-Testy MCP tool is not a Testy call")
        self.assertEqual(summary["mcp_tools"], {"testy_case_list": {"calls": 1, "errors": 0}})

    def test_unknown_tools_are_compared_with_the_catalog(self) -> None:
        summary = {
            "tools": {"testy_case_get": {"calls": 1}},
            "catalog": {"checked": False, "unknown_tools": []},
        }
        with tempfile.TemporaryDirectory() as temporary:
            catalog = Path(temporary) / "catalog.json"
            catalog.write_text(json.dumps({"status": "ready", "tools": [{"name": "testy_case_get"}]}), encoding="utf-8")
            summarize_events.compare_catalog(summary, catalog)

        self.assertTrue(summary["catalog"]["checked"])
        self.assertEqual(summary["catalog"]["unknown_tools"], [])
        self.assertEqual(summary["catalog"]["unused_declared"], [])


if __name__ == "__main__":
    unittest.main()
