"""#3989: a D6 record without the TreeGuard mark is never retired or rebound.

The record models one written before TreeGuard created every worktree: the
fixture makes its worktree with plain Git (test setup only) and writes a
record without ``treeguard_created``. Retire, in a dry run and on execute,
and rebind, in both modes, refuse it with one fixed code; the record, the
directory and Git stay exactly as they were. Reconcile of such a record is
pinned unchanged by ``test_d6_worktree_lifecycle`` and
``test_d6_treeguard_rebind_reconcile_3989``.
"""

import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_d6_treeguard_create_3989 import TreeGuardFixture, _git, lifecycle  # noqa: E402


class PredatesTreeGuardTests(TreeGuardFixture, unittest.TestCase):
    task = "legacy-test"

    def setUp(self):
        super().setUp()
        self.root = self.tasks / self.task
        branch = "test/" + self.task
        _git(self.source, "worktree", "add", "--lock", "-b", branch, str(self.root),
             self.base)
        self.root.chmod(0o700)
        (self.root / "README.md").write_text("published work\n")
        _git(self.root, "commit", "-am", "task work")
        head = _git(self.root, "rev-parse", "HEAD")
        # Published and clean: every other retire gate would pass.
        _git(self.source, "update-ref", "refs/remotes/origin/main", head)
        info = self.root.lstat()
        self.record_path = self.registry / (self.task + ".json")
        lifecycle._atomic_record(self.record_path, {
            "schema_version": 1, "task_id": self.task, "trusted_agent_id": "test",
            "session_ref": "s", "lease_ref": "l", "root_realpath": str(self.root),
            "physical_identity": {"device": info.st_dev, "inode": info.st_ino,
                                  "uid": info.st_uid, "mode": "0o700"},
            "git_common_dir": str(self.source / ".git"), "branch": branch,
            "base_sha": self.base, "head_sha": head, "state": "ACTIVE",
            "last_verified_at": "2026-10-26T00:00:00Z", "evidence_refs": [],
            "retention_paths": [], "lock_state": "LOCKED",
            "disposition": "ACTIVE_TASK"})

    def snapshot(self):
        """Record bytes, directory content and every Git ref and worktree."""
        files = sorted(str(path.relative_to(self.root))
                       for path in self.root.rglob("*") if ".git" not in path.parts)
        return (self.record_path.read_bytes(), files,
                _git(self.source, "worktree", "list", "--porcelain"),
                _git(self.source, "for-each-ref"))

    def test_retire_refuses_with_one_code_and_changes_nothing(self):
        before = self.snapshot()
        for execute in (False, True):
            with self.subTest(execute=execute):
                output = io.StringIO()
                with patch.object(lifecycle, "_live_pids", return_value=[]), \
                        patch.object(lifecycle, "_treeguard_run") as treeguard, \
                        patch.object(lifecycle, "_task_git",
                                     wraps=lifecycle._task_git) as task_git, \
                        contextlib.redirect_stdout(output):
                    self.assertFalse(lifecycle.retire_worktrees(
                        canonical_root=self.source, task_ids=[self.task],
                        execute=execute, workspace_root=self.tasks))
                line = json.loads(output.getvalue())
                self.assertEqual((line["result"], line["reasons"], line["registry_updated"]),
                                 ("BLOCKED", [lifecycle.TREEGUARD_PREDATES], False))
                treeguard.assert_not_called()
                # No Git call of the retire gates or a removal ran for the tree.
                self.assertFalse([call for call in task_git.call_args_list
                                  if call.args[0] == self.root])
                self.assertEqual(self.snapshot(), before)

    def test_rebind_refuses_with_one_code_and_changes_nothing(self):
        record = json.loads(self.record_path.read_text())
        record["physical_identity"]["device"] += 1
        self.record_path.write_text(json.dumps(record))
        before = self.snapshot()
        for execute in (False, True):
            with self.subTest(execute=execute):
                output = io.StringIO()
                with patch.object(lifecycle, "_treeguard_run") as treeguard, \
                        contextlib.redirect_stdout(output):
                    self.assertFalse(lifecycle.rebind_device_tasks(
                        canonical_root=self.source, task_ids=[self.task],
                        execute=execute, workspace_root=self.tasks))
                line = json.loads(output.getvalue())
                self.assertEqual((line["result"], line["reasons"]),
                                 ("BLOCKED", [lifecycle.TREEGUARD_PREDATES]))
                treeguard.assert_not_called()
                self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
