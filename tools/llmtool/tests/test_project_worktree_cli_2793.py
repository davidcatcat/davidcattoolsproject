"""#2793: the ``llmtool project worktree`` command starts the D6 script.

The stand-in tests replace the started process; the last test runs the real
script in process on a made-up local repository, as
``test_d6_project_worktree_create_2793.py`` does.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import cli, project_cli
from test_trust import TrustFixture

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import d6_worktree_lifecycle as lifecycle  # noqa: E402

PROJECT_ORIGIN = "https://github.com/example/alpha.git"
BASE_SHA = "a" * 40
WORKTREE_ARGV = [
    "project", "worktree", "alpha",
    "--name", "wt-one",
    "--route", "opencode",
    "--branch", "task/wt-one",
    "--base-sha", BASE_SHA,
]


def _ready(root="/tmp/worktrees/wt-one"):
    return (
        "D6_PROJECT_WORKTREE_READY task_id=wt-one project=alpha head=" +
        BASE_SHA + " root=" + root + "\n").encode("utf-8")


class ProjectWorktreeStandInTests(unittest.TestCase):
    def run_command(self, completed=None, *, argv=WORKTREE_ARGV, run=None,
                    error=None):
        args = cli.parser_for_cli().parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            if error is not None:
                raise error
            return completed

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = project_cli.run_project_worktree(
                args, run=run if run is not None else fake_run)
        return code, out.getvalue(), err.getvalue(), calls

    def test_exact_call_for_a_registered_project_and_success(self):
        command = [sys.executable, "-B"]
        root = "/tmp/worktrees/wt-one"
        completed = subprocess.CompletedProcess(
            [], 0, _ready(root), b"")
        code, out, err, calls = self.run_command(completed)
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(
            out, "D6_PROJECT_WORKTREE_READY task_id=wt-one project=alpha "
                 "head=" + BASE_SHA + " root=" + root + "\n")
        self.assertEqual(len(calls), 1)
        argv, kwargs = calls[0]
        self.assertEqual(argv[:2], command)
        self.assertEqual(
            argv[2:],
            [str(SCRIPTS / "d6_worktree_lifecycle.py"),
             "--project", "alpha", "--task-id", "wt-one",
             "--agent-id", "opencode", "--session-ref", "wt-one",
             "--lease-ref", "wt-one", "--branch", "task/wt-one",
             "--base-sha", BASE_SHA])
        self.assertNotIn("--repo-root", argv)
        self.assertEqual(kwargs, {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "check": False,
            "shell": False,
            "timeout": project_cli.PROJECT_WORKTREE_TIMEOUT_SECONDS,
        })

    def test_project_key_option_is_accepted(self):
        argv = ["project", "worktree", "--project", "alpha"] + WORKTREE_ARGV[3:]
        completed = subprocess.CompletedProcess([], 0, _ready(), b"")
        code, out, err, calls = self.run_command(completed, argv=argv)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("--project", calls[0][0])
        self.assertIn("D6_PROJECT_WORKTREE_READY", out)

    def test_script_refusal_prints_its_fixed_code_and_fails(self):
        completed = subprocess.CompletedProcess(
            [], 1, b"",
            b"STOP: D6 lifecycle rejected (D6_TASK_INPUT_INVALID)\n")
        code, out, err, _calls = self.run_command(completed)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: D6_TASK_INPUT_INVALID\n")

    def test_missing_base_commit_adds_the_fetch_sentence(self):
        completed = subprocess.CompletedProcess(
            [], 1, b"",
            b"STOP: D6 lifecycle rejected (D6_BASE_UNAVAILABLE)\n")
        code, out, err, _calls = self.run_command(completed)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("llmtool: D6_BASE_UNAVAILABLE\n", err)
        self.assertIn(
            "the main branch of the project has to be fetched first", err)
        self.assertEqual(len(err.splitlines()), 2)

    def test_missing_script_refuses_without_starting_a_process(self):
        with tempfile.TemporaryDirectory() as empty:
            with patch.object(project_cli, "script_candidate_dirs",
                              return_value=(empty,)):
                code, out, err, calls = self.run_command(
                    error=AssertionError("the process must not start"))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "llmtool: PROJECT_WORKTREE_FAILED\n")
        self.assertEqual(calls, [])

    def test_an_answer_without_the_ready_line_is_not_success(self):
        answers = (
            b"something else\n",
            b"D6_PROJECT_WORKTREE_READY task_id=wt-one project=alpha "
            b"head=" + BASE_SHA.encode("ascii") + b" root=relative\n",
            b"D6_PROJECT_WORKTREE_READY task_id=other project=alpha "
            b"head=" + BASE_SHA.encode("ascii") + b" root=/tmp/other\n",
        )
        for stdout in answers:
            with self.subTest(stdout=stdout):
                completed = subprocess.CompletedProcess([], 0, stdout, b"")
                code, out, err, _calls = self.run_command(completed)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(
                    err, "llmtool: PROJECT_WORKTREE_FAILED\n")

    def test_start_failure_and_time_limit_are_not_success(self):
        cases = (
            ("start failure", OSError("cannot start"),
             "llmtool: PROJECT_WORKTREE_FAILED\n"),
            ("time limit",
             subprocess.TimeoutExpired(["d6"], 180),
             "llmtool: PROJECT_WORKTREE_TIMEOUT\n"),
        )
        for label, error, expected in cases:
            with self.subTest(case=label):
                code, out, err, _calls = self.run_command(error=error)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(err, expected)


class ProjectWorktreeRealScriptTests(TrustFixture, unittest.TestCase):
    """The real script creates a worktree of a made-up local repository."""

    def setUp(self):
        super().setUp()
        if self.allow_root:
            self.skipTest("the D6 lifecycle refuses to run as root")
        self.base = self.home.parent
        self.repo = self.base / "alpha"
        self.repo.mkdir(mode=0o700)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "D6 test")
        self.git("config", "user.email", "d6@example.invalid")
        self.git("remote", "add", "origin", PROJECT_ORIGIN)
        (self.repo / "README.md").write_text("project\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "base")
        self.head = self.git("rev-parse", "HEAD")
        work = self.base / "alpha-work"
        work.mkdir(mode=0o700)
        self.project_tasks = work / "tasks"
        self.project_tasks.mkdir(mode=0o700)
        self.register("alpha", self.repo, work, self.project_tasks)
        own = {
            "canonical_root": str(self.canonical),
            "workspace_root": str(self.workspace),
            "tasks_root": str(self.tasks),
            "slug": "example/project",
            "origins": frozenset(self.data["repository"]["allowed_origins"]),
            "sha256": "a" * 64,
            "binding_sha256": "b" * 64,
        }
        self.checkout = self.base / "llmtool-checkout"
        self.checkout.mkdir(mode=0o700)
        for patcher in (
                patch.object(lifecycle, "OWN_CHECKOUT_ROOT", self.checkout),
                patch.object(lifecycle, "_load_trust", side_effect=lambda: own),
                patch.object(lifecycle.pwd, "getpwuid",
                             return_value=SimpleNamespace(pw_dir=str(self.home))),
                patch.object(lifecycle, "_live_pids", return_value=[])):
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME",
                     "LLMTOOL_D6_TESTING", "LLMTOOL_PROJECT"):
            patcher = patch.dict(os.environ, {}, clear=False)
            patcher.start()
            self.addCleanup(patcher.stop)
            os.environ.pop(name, None)

    def git(self, *args, cwd=None):
        if cwd is None:
            cwd = self.repo
        return subprocess.run(
            ["/usr/bin/git", *args], cwd=cwd, check=True,
            capture_output=True, text=True).stdout.strip()

    def register(self, key, repo, workspace, tasks):
        document = dict(
            self.data, project_id=key, canonical_root=str(repo),
            workspace_root=str(workspace), tasks_root=str(tasks),
            repository={
                "slug": "example/alpha",
                "allowed_origins": [PROJECT_ORIGIN],
            },
            repository_identity={"host": "github.com", "repository_id": 12},
            root_identity={name: {"device": 1, "inode": 2}
                           for name in ("canonical_root", "git_dir")},
            target_branch="main",
            github_identity={"login": "example", "user_id": 3},
            permissions={name: False for name in (
                "worktree_write", "branch_push", "pull_request_write",
                "issue_write", "merge")},
            checks=[], ci_trust=None)
        folder = self.trust_dir / "projects" / key
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.trust_dir / "projects").chmod(0o700)
        raw = json.dumps(document).encode("utf-8")
        (folder / "trust.json").write_bytes(raw)
        (folder / "trust.json").chmod(0o600)
        registry = self.trust_dir / "registry.json"
        registry.write_text(json.dumps(dict(
            schema_version=1,
            projects={key: {"trust_sha256": hashlib.sha256(raw).hexdigest()}},
            legacy_migration=None)), encoding="utf-8")
        registry.chmod(0o600)

    def test_real_script_creates_the_project_worktree_from_the_registration(self):
        args = cli.parser_for_cli().parse_args([
            "project", "worktree", "alpha",
            "--name", "cli-real", "--route", "opencode",
            "--branch", "task/cli-real", "--base-sha", self.head,
        ])
        root = self.project_tasks / "cli-real"

        def script_runner(argv, **kwargs):
            self.assertEqual(argv[:2], [sys.executable, "-B"])
            self.assertEqual(
                argv[2], str(SCRIPTS / "d6_worktree_lifecycle.py"))
            self.assertNotIn("--repo-root", argv)
            self.assertEqual(kwargs["shell"], False)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                code = lifecycle._main(argv[3:])
            return subprocess.CompletedProcess(
                argv, code, out.getvalue().encode("utf-8"),
                err.getvalue().encode("utf-8"))

        out, err = io.StringIO(), io.StringIO()
        with patch.object(lifecycle, "_bootstrap") as bootstrap, \
                patch.object(lifecycle, "_trusted_dispatcher_git") as dispatcher, \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = project_cli.run_project_worktree(args, run=script_runner)
        self.assertEqual((code, err.getvalue()), (0, ""), out.getvalue())
        self.assertEqual(
            out.getvalue(),
            "D6_PROJECT_WORKTREE_READY task_id=cli-real project=alpha "
            "head=" + self.head + " root=" + str(root) + "\n")
        bootstrap.assert_not_called()
        dispatcher.assert_not_called()
        self.assertTrue((root / "README.md").is_file())
        record = json.loads((
            self.repo / ".git" / "llmtool-worktrees" / "cli-real.json"
        ).read_text(encoding="utf-8"))
        self.assertEqual(record["project_id"], "alpha")
        self.assertEqual(record["root_realpath"], str(root))


if __name__ == "__main__":
    unittest.main()
