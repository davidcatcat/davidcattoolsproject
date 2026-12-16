"""#4151: local ClaudeRoute collector keeps command result state on oversized user lines."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import claude_run_commands as commands
from llmtool import task_store
from llmtool.developer_routes import ClaudeRoute, RouteError, run_route
from llmtool.developer_routes.claude import _ClaudeStdoutCollector


HEAD_SHA = "a" * 40
POLICY_SHA = "b" * 64
SESSION_ID = "12345678-1234-4123-8123-1234567890ab"
MODEL_ID = "claude-sonnet-4-20250514"
SMALL_BOUND = 4096


class _FakeBoundary:
    def prepare(self, root, paths, state_dirs=()):
        return (), POLICY_SHA

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {"verified": True, "policy_sha256": POLICY_SHA}


def _git_snapshot():
    return SimpleNamespace(branch="task-branch", head=HEAD_SHA, clean=True)


def _dir_snapshot(root):
    files = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"files": files}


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
    })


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
    })


def _oversized_user_line(tool_id, is_error, payload_size=200_000):
    block = {
        "type": "tool_result",
        "content": "x" * payload_size,
        "tool_use_id": tool_id,
    }
    if is_error is not None:
        block["is_error"] = is_error
    return json.dumps({
        "type": "user",
        "message": {
            "role": "user",
            "content": [block],
        },
    }, separators=(",", ":"))


class OversizedCommandResultLocal4151Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "worktree"
        self.root.mkdir()
        (self.root / "target.py").write_text("value = 1\n", encoding="utf-8")
        self.script = Path(self.temp.name) / "fake_claude.py"

    def tearDown(self):
        self.temp.cleanup()

    def _write_fake_cli(self, lines):
        body = (
            "import sys\n"
            f"for line in {lines!r}:\n"
            "    sys.stdout.write(line + '\\n')\n"
            "sys.stdout.flush()\n"
        )
        self.script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        os.chmod(self.script, 0o755)

    def _claude_route(self):
        return ClaudeRoute({"executable": str(self.script)})

    def _claude_request(self, *, command_tool=True):
        request = {
            "root": str(self.root),
            "model": MODEL_ID,
            "effort": "medium",
            "expected_branch": "task-branch",
            "expected_head": HEAD_SHA,
            "read_paths": ["target.py"],
            "write_paths": ["target.py"],
            "executable": str(self.script),
            "prompt": "Update target.py",
            "timeout": 30,
        }
        if command_tool:
            request[commands.REQUEST_KEY] = True
        return request

    def _run_local(self, route, request, *, max_stdout_bytes=SMALL_BOUND):
        with (
            mock.patch("llmtool.developer_routes.base.task_completion.collect_git_snapshot",
                       return_value=_git_snapshot()),
            mock.patch("llmtool.developer_routes.base._git_status_paths", return_value=()),
        ):
            return run_route(
                route,
                request,
                gate=lambda: True,
                boundary=_FakeBoundary(),
                snapshot=_dir_snapshot,
                max_stdout_bytes=max_stdout_bytes,
            )

    def test_local_run_keeps_oversized_user_command_results_and_error_states(self):
        self._write_fake_cli([
            _bash_event("toolu_ok", "echo ok"),
            _oversized_user_line("toolu_ok", False),
            _bash_event("toolu_err", "make build"),
            _oversized_user_line("toolu_err", True),
            _bash_event("toolu_ended", "ls -la"),
            _oversized_user_line("toolu_ended", None),
            _result_event(result_text="Completed."),
        ])
        route = self._claude_route()
        result = self._run_local(route, self._claude_request(command_tool=True))
        self.assertEqual(result.status, "DONE")
        self.assertEqual(result.summary, "Completed.")
        expected = [
            {"command": "echo ok", "end": commands.END_SUCCEEDED},
            {"command": "make build", "end": commands.END_FAILED},
            {"command": "ls -la", "end": commands.END_ENDED},
        ]
        self.assertEqual(route.run_commands(), expected)
        task_store._check_developer_commands(
            {"provider_profile": "claude", commands.FIELD: route.run_commands()},
        )

    def test_collector_chunk_splits_wait_for_newline_and_bound_line_buffer(self):
        max_bytes = 1024
        collector = _ClaudeStdoutCollector(max_bytes, commands=True)
        oversized = _oversized_user_line("toolu_1", True, payload_size=5000).encode("utf-8") + b"\n"
        head = (_bash_event("toolu_1", "make test") + "\n").encode("utf-8")
        tail = (_result_event(result_text="OK") + "\n").encode("utf-8")

        collector.feed(head)
        kept_before = len(collector._kept)

        # Feed all but the final newline in small chunks; nothing is emitted mid-line.
        body = oversized[:-1]
        for idx in range(0, len(body), 17):
            collector.feed(body[idx:idx + 17])
            self.assertLessEqual(len(collector._line_buf), max_bytes + 1)
            self.assertEqual(len(collector._kept), kept_before)

        # Final newline commits the compact user result line.
        collector.feed(b"\n")
        self.assertGreater(len(collector._kept), kept_before)
        collector.feed(tail)
        out = collector.finish()
        self.assertNotIn(b"x" * 100, out)

        route = self._claude_route()
        route._command_tool = True
        parsed = route.parse_output(out, b"", "")
        self.assertEqual(parsed["status"], "DONE")
        self.assertEqual(
            route.run_commands(),
            [{"command": "make test", "end": commands.END_FAILED}],
        )

    def test_commands_off_drops_oversized_user_line_as_on_main(self):
        self._write_fake_cli([
            _bash_event("toolu_off", "echo ok"),
            _oversized_user_line("toolu_off", True),
            _result_event(result_text="OK"),
        ])
        route = self._claude_route()
        result = self._run_local(route, self._claude_request(command_tool=False))
        self.assertEqual(result.status, "DONE")
        self.assertIsNone(route.run_commands())

        collector = _ClaudeStdoutCollector(512, commands=False)
        raw = (_oversized_user_line("toolu_off", True, payload_size=4096) + "\n").encode("utf-8")
        for idx in range(0, len(raw), 32):
            collector.feed(raw[idx:idx + 32])
        self.assertEqual(collector.finish(), b"")

    def test_oversized_system_line_is_dropped_and_command_has_no_result(self):
        system_line = json.dumps({
            "type": "system",
            "subtype": "init",
            "message": {
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": "toolu_sys",
                    "is_error": False,
                    "content": "s" * 200_000,
                }],
            },
        }, separators=(",", ":"))
        self._write_fake_cli([
            _bash_event("toolu_sys", "echo ok"),
            system_line,
            _result_event(result_text="OK"),
        ])
        route = self._claude_route()
        result = self._run_local(route, self._claude_request(command_tool=True))
        self.assertEqual(result.status, "DONE")
        self.assertEqual(
            route.run_commands(),
            [{"command": "echo ok", "end": commands.END_NO_RESULT}],
        )

    def test_unreadable_oversized_user_lines_yield_nothing(self):
        bad_lines = (
            # Cut off before root closes (no newline).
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
            with self.subTest(case=idx):
                collector = _ClaudeStdoutCollector(512, commands=True)
                for chunk_start in range(0, len(head), 64):
                    collector.feed(head[chunk_start:chunk_start + 64])
                for chunk_start in range(0, len(bad), 64):
                    collector.feed(bad[chunk_start:chunk_start + 64])
                if bad.endswith(b"\n"):
                    collector.feed(tail)
                out = collector.finish()
                if not bad.endswith(b"\n"):
                    out += tail
                route = self._claude_route()
                route._command_tool = True
                parsed = route.parse_output(out, b"", "")
                self.assertEqual(parsed["status"], "DONE")
                self.assertEqual(
                    route.run_commands(),
                    [{"command": "echo ok", "end": commands.END_NO_RESULT}],
                )

    def test_oversized_result_and_assistant_lines_still_refuse(self):
        oversized_assistant = json.dumps({
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "tool_use",
                    "id": "toolu_read",
                    "name": "Read",
                    "input": {"file_path": "p" * 200_000},
                }],
            },
        })
        for name, lines in (
            ("result", [_result_event(extra_padding="y" * 200_000)]),
            ("assistant", [oversized_assistant, _result_event()]),
        ):
            with self.subTest(line=name):
                self._write_fake_cli(lines)
                with self.assertRaises(RouteError) as caught:
                    self._run_local(self._claude_route(), self._claude_request(command_tool=True))
                self.assertEqual(caught.exception.code, "ROUTE_OUTPUT_TOO_LARGE")

    def test_kept_output_over_bound_raises_route_output_too_large(self):
        collector = _ClaudeStdoutCollector(550, commands=True)
        for i in range(4):
            assistant = (_bash_event(f"toolu_cap_{i}", "echo ok") + "\n").encode("utf-8")
            collector.feed(assistant)
        oversized = _oversized_user_line("toolu_cap_0", False, payload_size=1024).encode("utf-8") + b"\n"
        with self.assertRaises(RouteError) as caught:
            for idx in range(0, len(oversized), 64):
                collector.feed(oversized[idx:idx + 64])
            collector.finish()
        self.assertEqual(caught.exception.code, "ROUTE_OUTPUT_TOO_LARGE")

        lines = []
        for i in range(6):
            lines.append(_bash_event(f"toolu_run_{i}", "echo ok"))
            lines.append(_oversized_user_line(f"toolu_run_{i}", False, payload_size=10_000))
        lines.append(_result_event())
        self._write_fake_cli(lines)
        with self.assertRaises(RouteError) as run_caught:
            self._run_local(
                self._claude_route(),
                self._claude_request(command_tool=True),
                max_stdout_bytes=512,
            )
        self.assertEqual(run_caught.exception.code, "ROUTE_OUTPUT_TOO_LARGE")


if __name__ == "__main__":
    unittest.main()
