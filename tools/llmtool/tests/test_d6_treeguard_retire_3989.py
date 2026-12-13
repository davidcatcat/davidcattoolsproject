"""Exercise D6 retirement with the real TreeGuard CLI in disposable repositories."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_d6_treeguard_create_3989 import TreeGuardFixture, _git, lifecycle  # noqa: E402


class TreeGuardRetireTests(TreeGuardFixture, unittest.TestCase):
    task = "retire-test"

    def prepare(self, squash=False, marked=True):
        self._write_setting('{"schema_version":1,"operations":["create","retire"]}')
        self.root = self._create(self.task, self.setting if marked else self.local_setting)[0]
        (self.root / ".gitignore").write_text("build/\n__pycache__/\n*.log\n")
        _git(self.root, "add", ".gitignore")
        _git(self.root, "commit", "-m", "task changes")
        self.head = _git(self.root, "rev-parse", "HEAD")
        self.evidence = {}
        if squash:
            _git(self.source, "merge", "--squash", "test/" + self.task)
            _git(self.source, "commit", "-m", "merged as one")
            self.evidence[self.task] = (self.head, _git(self.source, "rev-parse", "HEAD"))
        else:
            _git(self.source, "merge", "--ff-only", "test/" + self.task)
        _git(self.source, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.setup_file = self.root / "tools/llmtool/build/setup.txt"
        self.cache = self.root / "__pycache__/module.pyc"
        for path in (self.setup_file, self.cache):
            path.parent.mkdir(parents=True)
            path.write_text("generated")
        self.before = dict(self._record(self.task), state="INTEGRATED", head_sha=self.head)
        (self.registry / (self.task + ".json")).write_text(json.dumps(self.before))
        backups = tempfile.TemporaryDirectory()
        self.addCleanup(backups.cleanup)
        self.backup_root = Path(backups.name)

    def retire(self, execute=True, **kwargs):
        output = io.StringIO()
        with patch.object(lifecycle, "_live_pids", return_value=[]), \
                patch.object(lifecycle, "BACKUP_ROOT", self.backup_root), \
                contextlib.redirect_stdout(output):
            ok = lifecycle.retire_worktrees(
                canonical_root=self.source, task_ids=[self.task], execute=execute,
                treeguard_setting_path=self.setting, squash_evidence=self.evidence, **kwargs)
        result = json.loads(output.getvalue())
        self.assertEqual(ok, result["result"] in ("RETIRE_READY", "REMOVED"))
        return result

    def assert_kept(self):
        self.assertEqual(self._record(self.task), self.before)
        self.assertEqual(self.setup_file.read_text(), "generated")
        self.assertEqual(self.cache.read_text(), "generated")
        self.assertIn("locked", _git(self.source, "worktree", "list", "--porcelain"))

    def assert_removed(self):
        result = self.retire()
        self.assertEqual(result["result"], "REMOVED", result)
        self.assertFalse(self.root.exists())
        self.assertNotIn(str(self.root), _git(self.source, "worktree", "list", "--porcelain"))
        self.assertEqual(self._record(self.task)["state"], "REMOVED")
        return result

    def test_real_plan_then_removal_with_setup_and_cache(self):
        self.prepare()
        result = self.retire(execute=False)
        self.assertEqual(result["result"], "RETIRE_READY", result)
        self.assertEqual(result["treeguard_plan"]["code"], "RETIRE_ALLOWED")
        self.assert_kept()
        self.assertIn("treeguard_backup", self.assert_removed())

    def test_default_retires_marked_worktree_through_treeguard(self):
        self.prepare()
        self.setting = self.absent_setting
        self.assertIn("treeguard_backup", self.assert_removed())

    def test_real_squash_without_remote_task_ref(self):
        self.prepare(squash=True)
        self.assertEqual(_git(self.source, "for-each-ref", "--contains=" + self.head,
                              "refs/remotes/"), "")
        self.assertEqual(self.assert_removed()["publication"], "squash_evidence")
        self.assertEqual(_git(self.source, "rev-parse", "refs/heads/llmtool-retired/" +
                              self.head), self.head)

    def test_plan_failures_never_fall_back(self):
        self.prepare()
        cases = (
            (subprocess.CompletedProcess([], 1, b'{"kind":"refused","code":"RETIRE_REFUSED",'
                                         b'"digest":"plan","reasons":["DIRTY_WORKTREE"]}'),
             "DIRTY_WORKTREE"),
            (subprocess.CompletedProcess([], 0, b'{"kind":"ok","code":"RETIRED"}'),
             lifecycle.TREEGUARD_RETIRE_UNTRUSTED),
            (subprocess.TimeoutExpired(["treeguard"], 600), lifecycle.TREEGUARD_RETIRE_TIMEOUT),
        )
        for reply, reason in cases:
            with self.subTest(reason=reason), patch.object(
                    subprocess, "run", side_effect=self._treeguard_runner(reply)):
                self.assertIn(reason, self.retire()["reasons"])
                self.assert_kept()

    def test_execute_refusal_and_unverified_success_keep_record(self):
        self.prepare()
        plan = subprocess.CompletedProcess([], 0, b'{"kind":"ok","code":"RETIRE_ALLOWED",'
                                            b'"digest":"plan"}')
        refused = subprocess.CompletedProcess([], 1, b'{"kind":"refused","code":"RETIRE_REFUSED",'
                                               b'"reasons":["STALE_PLAN"]}')
        success = subprocess.CompletedProcess([], 0, json.dumps({
            "kind": "ok", "code": "RETIRED", "branch": self.before["branch"],
            "head": self.head, "ignored_removed": 2}).encode())
        for reply, reason in ((refused, "STALE_PLAN"), (success, "D6_RETIRE_REMOVE_UNVERIFIED")):
            def runner(argv, **kwargs):
                response = plan if "retire-plan" in argv else reply
                return real(argv, **kwargs) if "treeguard" not in argv else response

            real = subprocess.run
            with self.subTest(reason=reason), patch.object(subprocess, "run", side_effect=runner):
                self.assertIn(reason, self.retire()["reasons"])
                self.assert_kept()

    def test_dirty_tracked_file_stops_before_treeguard(self):
        self.prepare()
        (self.root / "README.md").write_text("changed")
        with patch.object(lifecycle, "_treeguard_run") as run:
            self.assertIn("D6_RETIRE_DIRTY_TRACKED", self.retire()["reasons"])
            run.assert_not_called()
        self.assert_kept()

    def test_only_exact_evidence_accepts_unknown_ignored_file(self):
        self.prepare()
        extra = self.root / "keep.log"
        extra.write_text("keep")
        dry = self.retire(execute=False)
        self.assertIn("D6_RETIRE_UNKNOWN_LOCAL_STATE", dry["reasons"])
        wrong = self.retire(unknown_evidence={self.task: lifecycle._unknown_digest(["other.log"])})
        self.assertIn("D6_RETIRE_EVIDENCE_MISMATCH", wrong["reasons"])
        self.assertEqual(extra.read_text(), "keep")
        self.assert_kept()
        result = self.retire(unknown_evidence={self.task: dry["unknown_digest"]})
        self.assertEqual(result["result"], "REMOVED", result)
        self.assertFalse(self.root.exists())
        self.assertTrue(result["unknown_accepted"])
        self.assertNotIn("keep.log", result["git_removes_retention_paths"])
        self.assertIn(dry["unknown_digest"], str(self._record(self.task)["evidence_refs"]))

    def test_unmarked_stays_local_with_retire_enabled(self):
        self.prepare(marked=False)
        with patch.object(lifecycle, "_treeguard_run") as run:
            self.assert_removed()
            run.assert_not_called()
