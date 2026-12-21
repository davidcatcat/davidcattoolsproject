"""#3989: the D6 lifecycle script creates every worktree through TreeGuard."""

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
# The two setting files the removed setting reader used to read (#3989).
LEFTOVER_SETTINGS = (".config/llmtool/treeguard.json",
                     ".config/llmtool/worktrees.json")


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

    @contextlib.contextmanager
    def leftover_setting(self, text):
        """A home holding both old setting files with ``text``; None is unreadable."""
        home = self.top / "leftover-home"
        for relative in LEFTOVER_SETTINGS:
            path = home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text or '{"schema_version":1,"operations":[]}',
                            encoding="utf-8")
            path.chmod(0o000 if text is None else 0o600)
        try:
            with patch.dict(os.environ, {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home / ".config"),
            }):
                os.environ.pop("XDG_STATE_HOME", None)
                yield
        finally:
            for relative in LEFTOVER_SETTINGS:
                (home / relative).chmod(0o600)

    def _create(self, task_id, *, branch=None, patch_treeguard=False):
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
                branch=branch or ("test/" + task_id), base_sha=self.base)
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
    def test_every_creation_is_by_treeguard_whatever_setting_file_is_left(self):
        # Valid-but-empty, malformed and unreadable leftovers have no effect.
        cases = (("empty-list", '{"schema_version":1,"operations":[]}'),
                 ("malformed", "{not json"),
                 ("unreadable", None))
        for label, text in cases:
            with self.subTest(setting=label), self.leftover_setting(text):
                task_id = "leftover-" + label
                real_create = lifecycle._treeguard_create
                with patch.object(lifecycle, "_treeguard_create",
                                  side_effect=real_create) as treeguard_create:
                    root, bootstrap, _none, output = self._create(task_id)
                treeguard_create.assert_called_once_with(
                    self.source, task_id, root, "test/" + task_id, self.base)
                bootstrap.assert_called_once_with(root, task_id)
                self.assertIn("D6_WORKTREE_READY task_id=" + task_id, output)
                record = self._record(task_id)
                self.assertIs(record[lifecycle.TREEGUARD_CREATED_FIELD], True)
                self.assertEqual((record["state"], record["lock_state"], record["head_sha"]),
                                 ("ACTIVE", "LOCKED", self.base))
                self.assertTrue((self.source / ".git" / "treeguard" /
                                 (task_id + ".json")).is_file())
                self.assertEqual(_git(root, "branch", "--show-current"), "test/" + task_id)

    def test_treeguard_refusal_untrusted_and_timeout_stop_creation(self):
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
                            branch="test/" + task_id, base_sha=self.base)
                self.assertEqual(raised.exception.code, code)
                bootstrap.assert_not_called()
                self.assertFalse(root.exists())
                self.assertFalse((self.registry / (task_id + ".json")).exists())
                # Nothing falls back to a Git worktree or branch of its own.
                self.assertNotIn(str(root), _git(self.source, "worktree", "list"))
                self.assertNotEqual(subprocess.run(
                    ["/usr/bin/git", "show-ref", "--verify", "--quiet",
                     "refs/heads/test/" + task_id],
                    cwd=self.source, check=False, capture_output=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
