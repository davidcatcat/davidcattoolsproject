"""#4151: host and Mac stream filters keep command result state on oversized user lines."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from llmtool import claude_run_commands as commands
from llmtool import github_identity
from llmtool import oversized_result_scan as scan
from llmtool import remote_run_process as rrp
from llmtool import task_store
from llmtool.developer_routes.claude import ClaudeRoute, _ClaudeStdoutCollector

from test_no_assembled_module_names_4139 import assembles_module_name
from test_owner_literal_guard import ALLOWLIST, find_violations
from test_remote_run_process_3718 import (
    _STANDIN_SANDBOX_BODY,
    _local_script_transport,
    _make_standin_executable,
)


SESSION_ID = "12345678-1234-4123-8123-1234567890ab"
MODEL_ID = "claude-sonnet-4-20250514"
LOCAL_EXECUTABLE = "/local/claude"
COMMAND_TOOL_ARGS = [
    "--tools", "Read,Edit,Write,Glob,Grep,Bash",
    "--allowedTools", "Bash",
]
SMALL_BOUND = 2048


def _host_script_namespace():
    ns = {}
    exec(compile(rrp._REMOTE_SCRIPT_TEMPLATE, "<host-script>", "exec"), ns)
    return ns


def _bash_event(tool_id, command):
    return json.dumps({
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [{
                "type": "tool_use",
                "id": tool_id,
                "name": "Bash",
                "input": {"command": command, "description": "step"},
            }],
        },
    }, separators=(",", ":"))


def _result_event(*, result_text="Done.", extra_padding=""):
    return json.dumps({
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": SESSION_ID,
        "num_turns": 2,
        "duration_ms": 150,
        "result": result_text + extra_padding,
        "usage": {"input_tokens": 100, "output_tokens": 25},
        "modelUsage": {MODEL_ID: {"outputTokens": 25}},
    }, separators=(",", ":"))


def _oversized_user_line(tool_id, is_error, payload_size=50_000, *, flag_before=False):
    if flag_before:
        block = {"type": "tool_result", "tool_use_id": tool_id}
        if is_error is not None:
            block["is_error"] = is_error
        block["content"] = "x" * payload_size
    else:
        block = {"type": "tool_result", "content": "x" * payload_size, "tool_use_id": tool_id}
        if is_error is not None:
            block["is_error"] = is_error
    return json.dumps({
        "type": "user",
        "message": {"role": "user", "content": [block]},
    }, separators=(",", ":"))


def _lines(parts):
    return ("\n".join(parts) + "\n").encode("utf-8")


def _run_filter(stream_filter, raw, chunk_size=257):
    pieces = []
    for idx in range(0, len(raw), chunk_size):
        pieces.append(stream_filter.feed(raw[idx:idx + chunk_size]))
    pieces.append(stream_filter.finish())
    return b"".join(pieces)


class OversizedCommandResultRemote4151Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._sandbox_dir = tempfile.mkdtemp(prefix="oversized-remote-4151-")
        tool = Path(cls._sandbox_dir) / "bwrap"
        tool.write_text(f"#!{sys.executable} -IS\n{_STANDIN_SANDBOX_BODY}", encoding="utf-8")
        tool.chmod(0o755)
        cls._sandbox_tool = str(tool)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._sandbox_dir, ignore_errors=True)

    def setUp(self):
        self.host = _host_script_namespace()
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name)
        self.remote = self.tmp / "remote"
        self.remote.mkdir()
        self.config = self.tmp / "config"
        self.config.mkdir()

    def test_host_mac_and_local_collector_agree_on_oversized_user_command_results(self):
        raw = _lines([
            _bash_event("toolu_ok", "echo ok"),
            _oversized_user_line("toolu_ok", False, flag_before=True),
            _bash_event("toolu_err", "make build"),
            _oversized_user_line("toolu_err", True, flag_before=False),
            _bash_event("toolu_ended", "ls -la"),
            _oversized_user_line("toolu_ended", None, flag_before=False),
            _result_event(result_text="Completed."),
        ])

        host_filter = self.host["_ClaudeStreamFilter"](SMALL_BOUND, commands=True)
        host_out = _run_filter(host_filter, raw, chunk_size=131)

        mac_filter = rrp._ClaudeStreamFilter(SMALL_BOUND, commands=True)
        mac_out = _run_filter(mac_filter, raw, chunk_size=131)

        local_collector = _ClaudeStdoutCollector(SMALL_BOUND, commands=True)
        for idx in range(0, len(raw), 131):
            local_collector.feed(raw[idx:idx + 131])
        local_out = local_collector.finish()

        self.assertEqual(host_out, local_out)
        self.assertEqual(mac_out, local_out)
        self.assertNotIn(b"x" * 100, host_out)
        self.assertLessEqual(len(host_out), SMALL_BOUND)

        expected = [
            {"command": "echo ok", "end": commands.END_SUCCEEDED},
            {"command": "make build", "end": commands.END_FAILED},
            {"command": "ls -la", "end": commands.END_ENDED},
        ]
        for label, stream in (("host", host_out), ("mac", mac_out)):
            with self.subTest(filter=label):
                route = ClaudeRoute({"executable": LOCAL_EXECUTABLE})
                route._command_tool = True
                parsed = route.parse_output(stream, b"", "")
                self.assertEqual(parsed["status"], "DONE")
                self.assertEqual(route.run_commands(), expected)
                task_store._check_developer_commands(
                    {"provider_profile": "claude", commands.FIELD: route.run_commands()},
                )

    def test_host_end_to_end_via_remote_runner_keeps_oversized_command_results(self):
        raw = _lines([
            _bash_event("toolu_ok", "echo ok"),
            _oversized_user_line("toolu_ok", False, payload_size=20_000, flag_before=True),
            _bash_event("toolu_err", "make build"),
            _oversized_user_line("toolu_err", True, payload_size=20_000, flag_before=False),
            _result_event(result_text="Completed."),
        ])
        body = (
            "import sys\n"
            f"sys.stdout.buffer.write({raw!r})\n"
            "sys.stdout.buffer.flush()\n"
        )
        cli_path = _make_standin_executable(self.tmp, "fake_claude.py", body)
        runner = rrp.build_remote_runner(
            host="host.example",
            user="runner",
            remote_executable=str(cli_path),
            remote_dir=str(self.remote),
            expected_executable=LOCAL_EXECUTABLE,
            config_dir=str(self.config),
            max_stdout_bytes=SMALL_BOUND,
            sandbox_executable=self._sandbox_tool,
            transport=_local_script_transport(),
        )
        code, out, err = runner([LOCAL_EXECUTABLE, *COMMAND_TOOL_ARGS, "--", "prompt"], str(self.remote), {}, 30)
        self.assertEqual(code, 0)
        self.assertEqual(err, b"")
        self.assertLessEqual(len(out), SMALL_BOUND)
        self.assertNotIn(b"x" * 100, out)

        local_collector = _ClaudeStdoutCollector(SMALL_BOUND, commands=True)
        local_collector.feed(raw)
        self.assertEqual(out, local_collector.finish())

        route = ClaudeRoute({"executable": LOCAL_EXECUTABLE})
        route._command_tool = True
        parsed = route.parse_output(out, b"", "")
        self.assertEqual(parsed["status"], "DONE")
        self.assertEqual(
            route.run_commands(),
            [
                {"command": "echo ok", "end": commands.END_SUCCEEDED},
                {"command": "make build", "end": commands.END_FAILED},
            ],
        )

    def test_chunk_splits_wait_for_newline_bound_buffers_and_keep_activity_count(self):
        max_bytes = 1024
        head = (_bash_event("toolu_1", "make test") + "\n").encode("utf-8")
        oversized = _oversized_user_line("toolu_1", True, payload_size=5000).encode("utf-8") + b"\n"
        tail = (_result_event(result_text="OK") + "\n").encode("utf-8")

        for label, filt in (
            ("host", self.host["_ClaudeStreamFilter"](max_bytes, commands=True)),
            ("mac", rrp._ClaudeStreamFilter(max_bytes, commands=True)),
        ):
            with self.subTest(filter=label):
                out_chunks = [filt.feed(head)]
                body = oversized[:-1]
                for idx in range(0, len(body), 17):
                    emitted = filt.feed(body[idx:idx + 17])
                    self.assertEqual(emitted, b"")
                    self.assertLessEqual(len(filt._line_buf), max_bytes + 1)
                    if filt._oversized_scanner is not None:
                        self.assertLessEqual(len(filt._oversized_scanner._token_buf), scan.MAX_SCAN_TOKEN_BYTES)
                        self.assertLessEqual(len(filt._oversized_scanner._stack), scan.MAX_SCAN_DEPTH)
                if label == "host":
                    self.assertEqual(filt.activity.count, 1)
                at_nl = filt.feed(b"\n")
                self.assertTrue(at_nl)
                if label == "host":
                    self.assertEqual(filt.activity.count, 2)
                out_chunks.append(at_nl)
                out_chunks.append(filt.feed(tail))
                out_chunks.append(filt.finish())
                joined = b"".join(out_chunks)
                self.assertNotIn(b"x" * 100, joined)

    def test_commands_off_drops_oversized_user_line_in_both_filters(self):
        raw = _lines([
            _bash_event("toolu_off", "echo ok"),
            _oversized_user_line("toolu_off", True, payload_size=4096),
            _result_event(result_text="OK"),
        ])
        host_filter = self.host["_ClaudeStreamFilter"](512, commands=False)
        mac_filter = rrp._ClaudeStreamFilter(512, commands=False)
        local_collector = _ClaudeStdoutCollector(512, commands=False)
        local_collector.feed(raw)
        expected = local_collector.finish()

        host_out = _run_filter(host_filter, raw, chunk_size=32)
        mac_out = _run_filter(mac_filter, raw, chunk_size=32)
        self.assertEqual(host_out, expected)
        self.assertEqual(mac_out, expected)
        self.assertEqual(host_filter.activity.count, 3)

    def test_oversized_system_line_is_dropped_in_both_filters(self):
        system_line = json.dumps({
            "type": "system",
            "subtype": "init",
            "message": {
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": "toolu_sys",
                    "is_error": False,
                    "content": "s" * 20_000,
                }],
            },
        }, separators=(",", ":"))
        raw = _lines([
            _bash_event("toolu_sys", "echo ok"),
            system_line,
            _result_event(result_text="OK"),
        ])
        for label, filt in (
            ("host", self.host["_ClaudeStreamFilter"](512, commands=True)),
            ("mac", rrp._ClaudeStreamFilter(512, commands=True)),
        ):
            with self.subTest(filter=label):
                out = _run_filter(filt, raw, chunk_size=64)
                route = ClaudeRoute({"executable": LOCAL_EXECUTABLE})
                route._command_tool = True
                parsed = route.parse_output(out, b"", "")
                self.assertEqual(parsed["status"], "DONE")
                self.assertEqual(
                    route.run_commands(),
                    [{"command": "echo ok", "end": commands.END_NO_RESULT}],
                )

    def test_unreadable_oversized_user_lines_yield_nothing_in_both_filters(self):
        bad_lines = (
            # Truncated before root closes (EOF without newline).
            (
                '{"type":"user","message":{"content":[{"type":"tool_result",'
                '"tool_use_id":"toolu_bad","is_error":true,"content":"' + ("x" * 2000)
            ).encode("utf-8"),
            # Invalid JSON constant.
            (
                '{"type":"user","extra":NaN,"message":{"content":[{"type":"tool_result",'
                '"tool_use_id":"toolu_bad","is_error":true,"content":"' + ("x" * 2000) + '"}]}}\n'
            ).encode("utf-8"),
            # Duplicate root "type" key.
            (
                '{"type":"user","type":"user","message":{"content":[{"type":"tool_result",'
                '"tool_use_id":"toolu_bad","is_error":true,"content":"' + ("x" * 2000) + '"}]}}\n'
            ).encode("utf-8"),
        )
        head = (_bash_event("toolu_bad", "echo ok") + "\n").encode("utf-8")
        tail = (_result_event(result_text="OK") + "\n").encode("utf-8")
        for idx, bad in enumerate(bad_lines):
            for label, filt in (
                ("host", self.host["_ClaudeStreamFilter"](512, commands=True)),
                ("mac", rrp._ClaudeStreamFilter(512, commands=True)),
            ):
                with self.subTest(case=idx, filter=label):
                    out = _run_filter(filt, head + bad + (tail if bad.endswith(b"\n") else b""), chunk_size=64)
                    if not bad.endswith(b"\n"):
                        out += tail
                    route = ClaudeRoute({"executable": LOCAL_EXECUTABLE})
                    route._command_tool = True
                    parsed = route.parse_output(out, b"", "")
                    self.assertEqual(parsed["status"], "DONE")
                    self.assertEqual(
                        route.run_commands(),
                        [{"command": "echo ok", "end": commands.END_NO_RESULT}],
                    )

    def test_oversized_result_assistant_and_kept_over_bound_still_refuse(self):
        oversized_result = (_result_event(extra_padding="y" * 5000) + "\n").encode("utf-8")
        oversized_assistant = (json.dumps({
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "tool_use",
                    "id": "toolu_read",
                    "name": "Read",
                    "input": {"file_path": "p" * 5000},
                }],
            },
        }) + "\n").encode("utf-8")
        for name, raw in (("result", oversized_result), ("assistant", oversized_assistant)):
            for label, filt, err_cls in (
                ("host", self.host["_ClaudeStreamFilter"](512, commands=True), self.host["_ClaudeStreamTooLarge"]),
                ("mac", rrp._ClaudeStreamFilter(512, commands=True), rrp._ClaudeStreamTooLarge),
            ):
                with self.subTest(line=name, filter=label):
                    with self.assertRaises(err_cls):
                        _run_filter(filt, raw, chunk_size=128)

        # Kept compact user output exceeding max_bytes raises _ClaudeStreamTooLarge.
        head = _lines([_bash_event(f"toolu_cap_{i}", "echo ok") for i in range(4)])
        oversized = (_oversized_user_line("toolu_cap_0", False, payload_size=2000) + "\n").encode("utf-8")
        for label, filt, err_cls in (
            ("host", self.host["_ClaudeStreamFilter"](550, commands=True), self.host["_ClaudeStreamTooLarge"]),
            ("mac", rrp._ClaudeStreamFilter(550, commands=True), rrp._ClaudeStreamTooLarge),
        ):
            with self.subTest(kept_over_bound=label):
                with self.assertRaises(err_cls):
                    _run_filter(filt, head + oversized, chunk_size=64)

    def test_opencode_stream_filter_unchanged_from_main(self):
        opencode_event = json.dumps({
            "type": "tool_use",
            "sessionID": "ses_1",
            "part": {
                "tool": "bash",
                "callID": "call_1",
                "state": {
                    "status": "completed",
                    "input": {"command": "echo ok"},
                    "metadata": {"exit": 0},
                },
            },
        }, separators=(",", ":"))
        oversized_user = _oversized_user_line("call_1", False, payload_size=5000)
        raw = _lines([opencode_event, oversized_user])

        oc_filter = self.host["_OpenCodeStreamFilter"](512)
        oc_out = _run_filter(oc_filter, raw, chunk_size=64)
        expected = json.dumps({
            "type": "tool_use",
            "sessionID": "ses_1",
            "part": {
                "tool": "bash",
                "state": {
                    "input": {"command": "echo ok"},
                    "status": "completed",
                    "metadata": {"exit": 0},
                },
                "callID": "call_1",
            },
        }, separators=(",", ":")).encode("ascii") + b"\n"
        self.assertEqual(oc_out, expected)

    def test_script_template_and_scanner_module_checks(self):
        compile(rrp._REMOTE_SCRIPT_TEMPLATE, "<host-script>", "exec")
        template_lower = rrp._REMOTE_SCRIPT_TEMPLATE.lower()
        for forbidden in ("sudo", "su ", "root"):
            self.assertNotIn(forbidden, template_lower)

        scanner_path = Path(scan.__file__)
        scanner_text = scanner_path.read_text(encoding="utf-8")
        self.assertNotIn("remote_run_process", scanner_text)
        self.assertFalse(assembles_module_name(scanner_text))

        login = github_identity.ai_login()
        for rel, path in (
            ("tools/llmtool/llmtool/oversized_result_scan.py", scanner_path),
            ("tools/llmtool/llmtool/remote_run_process.py", Path(rrp.__file__)),
        ):
            violations, _ = find_violations(rel, path.read_text(encoding="utf-8"), login, ALLOWLIST)
            self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
