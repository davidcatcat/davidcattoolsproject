"""#3484: Claude route stream cap bounds kept output, not tool-result volume."""

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import task_store
from llmtool import task_submission_cli
from llmtool.developer_routes import AgyRoute, ClaudeRoute, RouteError, run_route
from llmtool.developer_routes.base import MAX_STDOUT_BYTES
from llmtool.errors import LLMToolError


HEAD_SHA = "a" * 40
POLICY_SHA = "b" * 64
SESSION_ID = "12345678-1234-4123-8123-1234567890ab"
MODEL_ID = "claude-sonnet-4-20250514"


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


def _user_tool_result_event(payload_size):
    return json.dumps({
        "type": "user",
        "message": {
            "role": "user",
            "content": [{
                "type": "tool_result",
                "tool_use_id": "toolu_01",
                "content": "x" * payload_size,
            }],
        },
    })


def _assistant_read_event(file_path):
    return json.dumps({
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [{
                "type": "tool_use",
                "id": "toolu_01",
                "name": "Read",
                "input": {"file_path": file_path},
            }],
        },
    })


class ClaudeRouteStreamCap3484Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "worktree"
        self.root.mkdir()
        (self.root / "target.py").write_text("value = 1\n", encoding="utf-8")
        self.script = Path(self.temp.name) / "fake_claude.py"

    def tearDown(self):
        self.temp.cleanup()

    def _write_fake_cli(self, body):
        self.script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
        os.chmod(self.script, 0o755)

    def _claude_route(self):
        return ClaudeRoute({"executable": str(self.script)})

    def _claude_request(self):
        return {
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

    def test_large_tool_result_volume_with_small_kept_result_succeeds(self):
        # Multiple tool_result lines totaling > MAX_STDOUT_BYTES, plus an
        # out-of-scope Read tool_use that must still be observed.
        self._write_fake_cli(
            "import json, sys\n"
            f"print({json.dumps(_assistant_read_event('outside.py'))})\n"
            f"chunk = {json.dumps(_user_tool_result_event(1024 * 1024))}\n"
            "for _ in range(6):\n"
            "    print(chunk)\n"
            f"print({json.dumps(_result_event(result_text='Completed edit.'))})\n"
        )
        with (
            mock.patch("llmtool.developer_routes.base.task_completion.collect_git_snapshot",
                       return_value=_git_snapshot()),
            mock.patch("llmtool.developer_routes.base._git_status_paths", return_value=()),
        ):
            result = run_route(
                self._claude_route(),
                self._claude_request(),
                gate=lambda: True,
                boundary=_FakeBoundary(),
                snapshot=_dir_snapshot,
            )
        self.assertEqual(result.status, "DONE")
        self.assertEqual(result.summary, "Completed edit.")
        self.assertEqual(result.outside_reads, {"count": 1, "targets": ("outside.py",)})

    def test_single_oversized_user_tool_result_line_is_discarded(self):
        # A single user tool_result line larger than MAX_STDOUT_BYTES must not
        # abort the run when the kept result is small.
        oversized_user_line = _user_tool_result_event(MAX_STDOUT_BYTES + 4096)
        self.assertGreater(len(oversized_user_line.encode("utf-8")), MAX_STDOUT_BYTES)
        self._write_fake_cli(
            "import sys\n"
            f"sys.stdout.write({json.dumps(oversized_user_line + chr(10))})\n"
            f"sys.stdout.write({json.dumps(_result_event(result_text='OK') + chr(10))})\n"
            "sys.stdout.flush()\n"
        )
        with (
            mock.patch("llmtool.developer_routes.base.task_completion.collect_git_snapshot",
                       return_value=_git_snapshot()),
            mock.patch("llmtool.developer_routes.base._git_status_paths", return_value=()),
        ):
            result = run_route(
                self._claude_route(),
                self._claude_request(),
                gate=lambda: True,
                boundary=_FakeBoundary(),
                snapshot=_dir_snapshot,
            )
        self.assertEqual(result.status, "DONE")
        self.assertEqual(result.summary, "OK")

    def test_oversized_kept_result_refuses_with_partial_work_false(self):
        oversized_result = _result_event(extra_padding="y" * (MAX_STDOUT_BYTES + 1024))
        self._write_fake_cli(
            "import sys\n"
            f"sys.stdout.write({json.dumps(oversized_result + chr(10))})\n"
            "sys.stdout.flush()\n"
        )
        with (
            mock.patch("llmtool.developer_routes.base.task_completion.collect_git_snapshot",
                       return_value=_git_snapshot()),
            mock.patch("llmtool.developer_routes.base._git_status_paths", return_value=()),
        ):
            with self.assertRaises(RouteError) as caught:
                run_route(
                    self._claude_route(),
                    self._claude_request(),
                    gate=lambda: True,
                    boundary=_FakeBoundary(),
                    snapshot=_dir_snapshot,
                )
        exc = caught.exception
        self.assertEqual(exc.code, "ROUTE_OUTPUT_TOO_LARGE")
        self.assertIs(exc.facts["d6_partial_work"], False)
        self.assertEqual(exc.facts["changed_files"], ())
        self.assertIsNone(exc.blocked_reason)
        self.assertIsNone(exc.progress)
        self.assertIsNotNone(exc.execution_facts)

    def test_oversized_kept_result_refuses_with_partial_work_true(self):
        oversized_result = _result_event(extra_padding="z" * (MAX_STDOUT_BYTES + 1024))
        target_path = str(self.root / "target.py")
        self._write_fake_cli(
            "import sys\n"
            f"open({json.dumps(target_path)}, 'w', encoding='utf-8').write('value = 2\\n')\n"
            f"sys.stdout.write({json.dumps(oversized_result + chr(10))})\n"
            "sys.stdout.flush()\n"
        )
        status_calls = [(), ("target.py",)]
        with (
            mock.patch("llmtool.developer_routes.base.task_completion.collect_git_snapshot",
                       return_value=_git_snapshot()),
            mock.patch("llmtool.developer_routes.base._git_status_paths",
                       side_effect=lambda _root: status_calls.pop(0)),
        ):
            with self.assertRaises(RouteError) as caught:
                run_route(
                    self._claude_route(),
                    self._claude_request(),
                    gate=lambda: True,
                    boundary=_FakeBoundary(),
                    snapshot=_dir_snapshot,
                )
        exc = caught.exception
        self.assertEqual(exc.code, "ROUTE_OUTPUT_TOO_LARGE")
        self.assertIs(exc.facts["d6_partial_work"], True)
        self.assertEqual(exc.facts["changed_files"], ("target.py",))

    def test_other_routes_keep_whole_stream_cap(self):
        agy = AgyRoute({"executable": str(self.script)})
        self.assertIsNone(agy.stdout_collector())
        self._write_fake_cli(
            "import sys\n"
            f"chunk = {json.dumps(_user_tool_result_event(1024 * 1024) + chr(10))}\n"
            "for _ in range(6):\n"
            "    sys.stdout.write(chunk)\n"
            "sys.stdout.flush()\n"
        )
        request = {
            "root": str(self.root),
            "model": "gemini-2.5-pro",
            "effort": "medium",
            "expected_branch": "task-branch",
            "expected_head": HEAD_SHA,
            "read_paths": ["target.py"],
            "write_paths": ["target.py"],
            "executable": str(self.script),
            "prompt": "Update target.py",
            "log_path": "agy.log",
            "timeout": 30,
        }
        with (
            mock.patch("llmtool.developer_routes.base.task_completion.collect_git_snapshot",
                       return_value=_git_snapshot()),
            mock.patch("llmtool.developer_routes.base._git_status_paths", return_value=()),
        ):
            with self.assertRaises(RouteError) as caught:
                run_route(
                    agy,
                    request,
                    gate=lambda: True,
                    boundary=_FakeBoundary(),
                    snapshot=_dir_snapshot,
                )
        self.assertEqual(caught.exception.code, "ROUTE_OUTPUT_TOO_LARGE")
        self.assertIs(caught.exception.facts["d6_partial_work"], False)

    def test_attach_partial_work_and_store_validation(self):
        dev = {}
        task_submission_cli._attach_partial_work(
            dev,
            RouteError("ROUTE_OUTPUT_TOO_LARGE",
                       facts={"d6_partial_work": True, "changed_files": ("target.py",)}),
            "ROUTE_OUTPUT_TOO_LARGE",
        )
        self.assertIs(dev["d6_partial_work"], True)

        dev_clean = {}
        task_submission_cli._attach_partial_work(
            dev_clean,
            RouteError("ROUTE_OUTPUT_TOO_LARGE",
                       facts={"d6_partial_work": False, "changed_files": ()}),
            "ROUTE_OUTPUT_TOO_LARGE",
        )
        self.assertIs(dev_clean["d6_partial_work"], False)

        dev_unknown = {}
        task_submission_cli._attach_partial_work(
            dev_unknown,
            RouteError("ROUTE_OUTPUT_TOO_LARGE"),
            "ROUTE_OUTPUT_TOO_LARGE",
        )
        self.assertEqual(dev_unknown["d6_partial_work"], "UNKNOWN")

        dev_other = {}
        task_submission_cli._attach_partial_work(
            dev_other,
            RouteError("CLAUDE_STATUS_FAILED", facts={"d6_partial_work": True}),
            "CLAUDE_STATUS_FAILED",
        )
        self.assertNotIn("d6_partial_work", dev_other)

        task_id = "1" * 32
        run_id = "2" * 32
        prompt = "Update target.py"
        record = task_submission_cli._record(
            task_id, run_id, "pm-test", "codex", prompt,
            state="PM_RESPONDED", provider_type="openai-compatible",
            model="gpt-5", backend="EPHEMERAL_SINGLE_CALL",
            request_sha=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        )
        record["pm_route_binding"] = {
            "type": "openai-compatible",
            "model": "gpt-5",
            "base_url": None,
        }
        record["response"] = json.dumps({
            "schema_version": 1,
            "summary": "ok",
            "developer_assignment": None,
        })
        record["developer"] = {
            "assignment_id": "3" * 32,
            "selection_source": "PM",
            "state": "BLOCKED",
            "provider_profile": "claude",
            "provider_type": "claude-cli",
            "model": MODEL_ID,
            "backend_session_semantics": "CLI_REPORTED_SESSION_ID",
            "session_id": "dev-" + ("4" * 32),
            "source_sha": HEAD_SHA,
            "source_sha_binding": "D6_REGISTRY_OBSERVED",
            "read_paths": ["target.py"],
            "write_paths": ["target.py"],
            "acceptance": ["Done"],
            "context_sha256": "5" * 64,
            "egress_basis": "test",
            "input_bytes": 100,
            "max_tokens": None,
            "artifact_format": "unified_diff",
            "artifact": None,
            "artifact_sha256": None,
            "usage": None,
            "error_code": "ROUTE_OUTPUT_TOO_LARGE",
            "execution": None,
            "created_at": record["created_at"],
            "owner_assignment_ref": None,
            "executor_task_id": "d6-test",
            "direct_result_callback": {
                "state": "WAITING_EXECUTOR",
                "executor_task_id": "d6-test",
                "evidence": {
                    "task_id": task_id,
                    "run_id": run_id,
                    "contract_digest": record["task_binding"]["contract_digest"],
                    "executor_task_id": "d6-test",
                    "executor_identity": "claude-developer",
                    "executor_session_ref": "sess-1",
                    "executor_native_session_id": None,
                    "executor_native_session": "UNKNOWN",
                    "execution_mode": "DIRECT_D6",
                    "root": str(self.root),
                    "common_dir": str(self.root / ".git"),
                    "branch": "task-branch",
                    "source_sha": HEAD_SHA,
                    "result_head": None,
                    "verification_state": "NOT_STARTED",
                    "test_policy": "LOCAL",
                },
                "missing_gates": [],
                "pm_dispatch": "NOT_STARTED",
                "pm_response": None,
                "pm_recommendation": None,
                "pm_usage": None,
                "pm_error_code": None,
            },
            "d6_partial_work": True,
        }
        for valid_value in (True, False, "UNKNOWN"):
            candidate = json.loads(json.dumps(record))
            candidate["developer"]["d6_partial_work"] = valid_value
            candidate["record_sha256"] = task_store._digest(candidate)
            task_store._validate(candidate)

        for bad_value in (1, "YES", None):
            candidate = json.loads(json.dumps(record))
            candidate["developer"]["d6_partial_work"] = bad_value
            candidate["record_sha256"] = task_store._digest(candidate)
            with self.assertRaises(LLMToolError):
                task_store._validate(candidate)

        wrong_code = json.loads(json.dumps(record))
        wrong_code["developer"]["error_code"] = "CLAUDE_STATUS_FAILED"
        wrong_code["record_sha256"] = task_store._digest(wrong_code)
        with self.assertRaises(LLMToolError):
            task_store._validate(wrong_code)


if __name__ == "__main__":
    unittest.main()
