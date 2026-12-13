"""#3989: the D6 lifecycle script creates a worktree through TreeGuard."""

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
CREATE_SETTING = ('{"schema_version":1,"operations":["create"]}')


def _git(cwd, *args, check=True):
    return subprocess.run(["/usr/bin/git", *args], cwd=cwd, check=check,
                          capture_output=True, text=True).stdout.strip()


class TreeGuardFixture:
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
        self.setting = self.top / "treeguard-setting.json"
        self.absent_setting = self.top / "absent-treeguard-setting.json"
        # Explicitly select llmtool creation for unmarked worktrees.
        self.local_setting = self.top / "local-worktrees.json"
        self.local_setting.write_text('{"schema_version":1,"operations":[]}', encoding="utf-8")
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

    def _write_setting(self, text):
        self.setting.write_text(text, encoding="utf-8")

    def _create(self, task_id, setting_path, *, branch=None,
                patch_treeguard=False):
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"LLMTOOL_D6_TESTING": "1"}))
            bootstrap = stack.enter_context(patch.object(lifecycle, "_bootstrap"))
            stack.enter_context(contextlib.redirect_stdout(output))
            treeguard_create = (stack.enter_context(
                patch.object(lifecycle, "_treeguard_create"))
                if patch_treeguard else None)
            root = lifecycle.create_worktree(
                canonical_root=self.source, workspace_root=self.tasks,
                task_id=task_id, agent_id="codex-developer-test",
                session_ref="live test session", lease_ref="live test lease",
                branch=branch or ("test/" + task_id), base_sha=self.base,
                treeguard_setting_path=setting_path)
        return root, bootstrap, treeguard_create, output.getvalue()

    def _record(self, task_id):
        return json.loads((self.registry / (task_id + ".json")).read_text())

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


class D6TreeGuardCreateTests(TreeGuardFixture, unittest.TestCase):
    def test_empty_or_non_create_setting_keeps_llmtool_creation(self):
        self._write_setting('{"schema_version":1,"operations":["retire"]}')
        cases = (("none", self.local_setting),
                 ("retire-only", self.setting))
        for label, setting_path in cases:
            with self.subTest(setting=label):
                task_id = "llmtool-" + label
                root, bootstrap, treeguard_create, output = self._create(
                    task_id, setting_path, patch_treeguard=True)
                treeguard_create.assert_not_called()
                bootstrap.assert_called_once_with(root, task_id)
                self.assertIn("D6_WORKTREE_READY task_id=" + task_id, output)
                record = self._record(task_id)
                self.assertNotIn(lifecycle.TREEGUARD_CREATED_FIELD, record)
                self.assertEqual((record["state"], record["lock_state"]),
                                 ("ACTIVE", "LOCKED"))
                self.assertEqual(record["head_sha"], self.base)
                self.assertEqual(_git(root, "branch", "--show-current"),
                                 "test/" + task_id)

    def test_treeguard_refusal_untrusted_and_timeout_stop_creation(self):
        self._write_setting(CREATE_SETTING)
        cases = (
            ("refused", subprocess.CompletedProcess(
                [], 1, b'{"kind":"refused","code":"CREATE_REFUSED"}\n', b""),
             lifecycle.TREEGUARD_CREATE_REFUSED),
            ("untrusted", subprocess.CompletedProcess(
                [], 0, b"not an answer\n", b""),
             lifecycle.TREEGUARD_CREATE_UNTRUSTED),
            ("timeout", subprocess.TimeoutExpired(["treeguard"], 600),
             lifecycle.TREEGUARD_CREATE_TIMEOUT),
        )
        for label, outcome, code in cases:
            with self.subTest(failure=label):
                task_id = "treeguard-" + label
                root = self.tasks / task_id
                with patch.object(lifecycle.subprocess, "run",
                                  side_effect=self._treeguard_runner(outcome)), \
                        patch.object(lifecycle, "_bootstrap") as bootstrap, \
                        contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(lifecycle.LifecycleError) as raised:
                        lifecycle.create_worktree(
                            canonical_root=self.source, workspace_root=self.tasks,
                            task_id=task_id, agent_id="codex-developer-test",
                            session_ref="live test session",
                            lease_ref="live test lease",
                            branch="test/" + task_id, base_sha=self.base,
                            treeguard_setting_path=self.setting)
                self.assertEqual(raised.exception.code, code)
                bootstrap.assert_not_called()
                self.assertFalse(root.exists())
                self.assertFalse((self.registry / (task_id + ".json")).exists())

    def test_invalid_setting_refuses_before_anything_is_made(self):
        for text in (None, '{not json',
                     '{"schema_version":1,"operations":["create","delete"]}'):
            with self.subTest(setting=text):
                # A directory is unreadable as a setting regardless of permissions.
                setting_path = self.top if text is None else self.setting
                if text is not None:
                    self._write_setting(text)
                task_id = "treeguard-invalid"
                root = self.tasks / task_id
                with patch.object(lifecycle, "_treeguard_create") as treeguard_create, \
                        patch.object(lifecycle, "_bootstrap") as bootstrap, \
                        contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(lifecycle.LifecycleError) as raised:
                        lifecycle.create_worktree(
                            canonical_root=self.source, workspace_root=self.tasks,
                            task_id=task_id, agent_id="codex-developer-test",
                            session_ref="live test session",
                            lease_ref="live test lease",
                            branch="test/" + task_id, base_sha=self.base,
                            treeguard_setting_path=setting_path)
                self.assertEqual(raised.exception.code, "TREEGUARD_SETTING_INVALID")
                treeguard_create.assert_not_called()
                bootstrap.assert_not_called()
                self.assertFalse(root.exists())
                self.assertFalse((self.registry / (task_id + ".json")).exists())
                self.assertNotEqual(subprocess.run(
                    ["/usr/bin/git", "show-ref", "--verify", "--quiet",
                     "refs/heads/test/" + task_id],
                    cwd=self.source, check=False, capture_output=True).returncode, 0)

    def test_treeguard_created_record_is_kept_from_retire(self):
        self._write_setting(CREATE_SETTING)
        task_id = "treeguard-retire"
        root, _bootstrap, _none, _output = self._create(task_id, self.setting)
        before = self._record(task_id)

        output = io.StringIO()
        with patch.object(lifecycle, "_live_pids", return_value=[]), \
                contextlib.redirect_stdout(output):
            self.assertFalse(lifecycle.retire_worktrees(
                canonical_root=self.source, task_ids=[task_id],
                workspace_root=self.tasks, treeguard_setting_path=self.setting))
        line = json.loads(output.getvalue())
        self.assertEqual((line["result"], line["reasons"]),
                         ("BLOCKED", [lifecycle.TREEGUARD_RETIRE_UNAVAILABLE]))
        self.assertEqual(self._record(task_id), before)
        self.assertTrue(root.is_dir())

        output = io.StringIO()
        with patch.object(lifecycle, "_live_pids", return_value=[]), \
                contextlib.redirect_stdout(output):
            self.assertFalse(lifecycle.retire_worktrees(
                canonical_root=self.source, task_ids=[task_id], execute=True,
                workspace_root=self.tasks, treeguard_setting_path=self.setting))
        self.assertIn(lifecycle.TREEGUARD_RETIRE_UNAVAILABLE, output.getvalue())
        self.assertEqual(self._record(task_id), before)
        self.assertTrue(root.is_dir())
        self.assertIn("worktree " + str(root), _git(
            self.source, "worktree", "list", "--porcelain"))


if __name__ == "__main__":
    unittest.main()
