"""#4681: D6 create reports one well-formed TreeGuard refusal code."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import d6_worktree_lifecycle as lifecycle  # noqa: E402


ORIGIN = "git@github.com:davidcatcat/davidcattoolsproject.git"
TREEGUARD_SOURCE = Path(__file__).resolve().parents[2] / "treeguard"
REFUSED_STOP = ("STOP: D6 lifecycle rejected (" +
                lifecycle.TREEGUARD_CREATE_REFUSED + ")\n")


def _git(cwd, *args):
    return subprocess.run(["/usr/bin/git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class TreeGuardRefusalFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.top = Path(self.temp.name).resolve()
        self.source = self.top / "repo"
        self.source.mkdir(mode=0o700)
        self.tasks = self.top / "tasks"
        self.tasks.mkdir(mode=0o700)
        _git(self.source, "init", "-b", "main")
        _git(self.source, "config", "user.name", "D6 test")
        _git(self.source, "config", "user.email", "d6@example.invalid")
        _git(self.source, "remote", "add", "origin", ORIGIN)
        (self.source / "README.md").write_text("base\n", encoding="utf-8")
        _git(self.source, "add", "README.md")
        _git(self.source, "commit", "-m", "base")
        self.base = _git(self.source, "rev-parse", "HEAD")
        shutil.copytree(TREEGUARD_SOURCE, self.source / "tools" / "treeguard")
        self.registry = self.source / ".git" / "llmtool-worktrees"
        self.registry.mkdir(mode=0o700)
        self.registry.chmod(0o700)
        self.trust = {
            "canonical_root": str(self.source),
            "workspace_root": str(self.top),
            "tasks_root": str(self.tasks),
            "origins": frozenset((ORIGIN,)),
            "sha256": "a" * 64,
            "binding_sha256": "b" * 64,
        }
        trust_patch = patch.object(lifecycle, "_load_trust",
                                   side_effect=lambda: self.trust)
        trust_patch.start()
        self.addCleanup(trust_patch.stop)

    def _treeguard_runner(self, outcome):
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            if (isinstance(argv, list) and "-m" in argv and
                    "treeguard" in argv):
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome
            return real_run(argv, *args, **kwargs)

        return run

    def _refusal_error(self, task_id, outcome):
        stdout = io.StringIO()
        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle.subprocess, "run",
                             side_effect=self._treeguard_runner(outcome)), \
                contextlib.redirect_stdout(stdout):
            with self.assertRaises(lifecycle.LifecycleError) as raised:
                lifecycle.create_worktree(
                    canonical_root=self.source, workspace_root=self.tasks,
                    task_id=task_id, agent_id="codex-developer-test",
                    session_ref="live test session", lease_ref="live test lease",
                    branch="test/" + task_id, base_sha=self.base)
        return raised.exception

    def _main_stderr(self, task_id, outcome):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}), \
                patch.object(lifecycle.subprocess, "run",
                             side_effect=self._treeguard_runner(outcome)), \
                patch.object(lifecycle, "_bootstrap") as bootstrap, \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            status = lifecycle._main([
                "--task-id", task_id,
                "--agent-id", "codex-developer-test",
                "--session-ref", "live test session",
                "--lease-ref", "live test lease",
                "--branch", "test/" + task_id,
                "--base-sha", self.base,
            ])
        bootstrap.assert_not_called()
        return status, stderr.getvalue()


class D6TreeGuardRefusalCodeTests(TreeGuardRefusalFixture):
    def test_well_formed_refusal_code_sets_detail_and_prints_extra_line(self):
        for index, code in enumerate(("CREATE_REFUSED", "A", "A0_9", "Z" * 64)):
            task_id = "refused-code-" + str(index)
            outcome = subprocess.CompletedProcess(
                [], 1, (json.dumps({"kind": "refused", "code": code}) + "\n").encode("utf-8"),
                b"")
            with self.subTest(code=code):
                error = self._refusal_error(task_id, outcome)
                self.assertEqual(error.code, lifecycle.TREEGUARD_CREATE_REFUSED)
                self.assertEqual(error.detail, code)
                status, stderr = self._main_stderr(task_id, outcome)
                self.assertEqual(status, 1)
                lines = stderr.splitlines()
                self.assertEqual(lines[0], REFUSED_STOP.rstrip("\n"))
                self.assertEqual(len(lines), 2)
                self.assertIn(code, lines[1])

    def test_other_refusal_code_shapes_add_no_detail_or_extra_line(self):
        cases = (
            ("missing", {"kind": "refused"}),
            ("empty", {"kind": "refused", "code": ""}),
            ("lowercase", {"kind": "refused", "code": "create_refused"}),
            ("hyphen", {"kind": "refused", "code": "CREATE-REFUSED"}),
            ("too-long", {"kind": "refused", "code": "A" * 65}),
            ("number", {"kind": "refused", "code": 7}),
            ("newline", {"kind": "refused", "code": "CREATE\nREFUSED"}),
        )
        for index, (label, payload) in enumerate(cases):
            task_id = "refused-bad-" + str(index)
            outcome = subprocess.CompletedProcess(
                [], 1, (json.dumps(payload) + "\n").encode("utf-8"), b"")
            with self.subTest(shape=label):
                error = self._refusal_error(task_id, outcome)
                self.assertEqual(error.code, lifecycle.TREEGUARD_CREATE_REFUSED)
                self.assertIsNone(error.detail)
                status, stderr = self._main_stderr(task_id, outcome)
                self.assertEqual(status, 1)
                self.assertEqual(stderr, REFUSED_STOP)

    def test_untrusted_and_timeout_keep_the_single_stop_line(self):
        cases = (
            ("untrusted", subprocess.CompletedProcess(
                [], 0, b"not an answer\n", b""), lifecycle.TREEGUARD_CREATE_UNTRUSTED),
            ("timeout", subprocess.TimeoutExpired(["treeguard"], 600),
             lifecycle.TREEGUARD_CREATE_TIMEOUT),
        )
        for index, (label, outcome, code) in enumerate(cases):
            task_id = "refused-other-" + str(index)
            with self.subTest(case=label):
                error = self._refusal_error(task_id, outcome)
                self.assertEqual(error.code, code)
                self.assertIsNone(error.detail)
                status, stderr = self._main_stderr(task_id, outcome)
                self.assertEqual(status, 1)
                self.assertEqual(
                    stderr, "STOP: D6 lifecycle rejected (" + code + ")\n")


if __name__ == "__main__":
    unittest.main()
