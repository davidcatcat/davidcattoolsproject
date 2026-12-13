"""Retire approved leftovers through D6 and the real TreeGuard registry."""

import hashlib
import json
from pathlib import Path
import sys
import tarfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_d6_treeguard_retire_3989 as fixture  # noqa: E402


class LeftoverRetireTests(fixture.TreeGuardFixture, unittest.TestCase):
    task = "leftover-test"
    prepare = fixture.TreeGuardRetireTests.prepare
    retire = fixture.TreeGuardRetireTests.retire
    assert_kept = fixture.TreeGuardRetireTests.assert_kept

    def setUp(self):
        super().setUp()
        self.prepare()
        self.tracked = self.root / "README.md"
        self.tracked.write_text("changed text\n")
        self.other = self.root / "draft.txt"
        self.other.write_text("draft\n")
        self.options = dict(discard_uncommitted=[self.task])

    def test_approval_backs_up_both_files_and_records_discard(self):
        refused = self.retire()
        self.assertIn("D6_RETIRE_DIRTY_TRACKED", refused["reasons"])
        self.assert_kept()
        result = self.retire(**self.options)
        self.assertEqual(result["result"], "REMOVED", result)
        self.assertFalse(self.root.exists())
        self.assertTrue(result["discarded_uncommitted"])
        record = self._record(self.task)
        self.assertEqual(record["discarded_uncommitted_paths"], ["README.md", "draft.txt"])
        backup = Path(result["treeguard_backup"])
        self.assertIn(b"+changed text", (backup / "tracked.patch").read_bytes())
        with tarfile.open(backup / "untracked.tar") as archive:
            self.assertEqual(archive.extractfile("draft.txt").read(), b"draft\n")

    def after_unlock(self, change):
        execute = fixture.lifecycle._treeguard_execute

        def intercept(plan, canonical_root):
            from treeguard import engine
            run = engine.run_git

            def observe(cwd, args, **kwargs):
                result = run(cwd, args, **kwargs)
                if args[:2] == ["worktree", "unlock"]:
                    change(Path(plan["treeguard_backup"]))
                return result

            with patch.object(engine, "run_git", side_effect=observe):
                return execute(plan, canonical_root)

        with patch.object(fixture.lifecycle, "_treeguard_execute", side_effect=intercept):
            result = self.retire(**self.options)
        self.assertEqual(result["result"], "BLOCKED", result)
        self.assertNotIn("discarded_uncommitted", result)
        self.assertEqual(self.tracked.read_text(), "changed text\n")
        self.assertTrue(self.other.exists())
        self.assert_kept()
        guard = self.source / ".git" / "treeguard" / (self.task + ".json")
        self.assertEqual(json.loads(guard.read_text())["state"], "ACTIVE")
        return result["reasons"]

    def test_edit_at_same_path_stops_before_discard(self):
        self.after_unlock(lambda _: self.other.write_text("revised draft\n"))
        self.assertEqual(self.other.read_text(), "revised draft\n")

    def test_late_ignored_file_is_not_covered_by_evidence(self):
        (self.root / "first.log").write_text("first")
        dry = self.retire(execute=False, **self.options)
        self.options["unknown_evidence"] = {self.task: dry["unknown_digest"]}
        extra = self.root / "second.log"
        self.after_unlock(lambda _: extra.write_text("second"))
        self.assertEqual(extra.read_text(), "second")

    def test_changed_head_stops_before_discard(self):
        reasons = self.after_unlock(
            lambda _: fixture._git(self.root, "commit", "--allow-empty", "-m", "later"))
        self.assertIn("D6_RETIRE_HEAD_CHANGED", reasons)

    def test_changed_backup_stops_before_discard(self):
        reasons = self.after_unlock(lambda backup: (backup / "tracked.patch").write_bytes(b""))
        self.assertIn("BACKUP_NOT_VERIFIED", reasons)

    def owner_bundle(self):
        """An unpublished HEAD and the Owner-approved bundle that backs it up."""
        fixture._git(self.root, "commit", "--allow-empty", "-m", "unpublished")
        bundle = self.backup_root.resolve() / "saved.bundle"
        fixture._git(self.root, "bundle", "create", str(bundle), "HEAD")
        bundle.chmod(0o600)
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
        self.options["owner_discard"] = {self.task: ("approval", str(bundle), digest)}
        return bundle, digest

    def test_unpublished_head_requires_unchanged_owner_bundle(self):
        bundle, _digest = self.owner_bundle()
        reasons = self.after_unlock(lambda _: bundle.write_bytes(b"changed"))
        self.assertIn("D6_DISCARD_BACKUP_DIGEST_MISMATCH", reasons)

    def test_owner_approved_discard_removes_and_records_its_audit_line(self):
        # Moved from test_d6_worktree_retire: the removal of an unpublished
        # HEAD under an Owner approval, with the #1331 audit line.
        bundle, digest = self.owner_bundle()
        head = fixture._git(self.root, "rev-parse", "HEAD")
        result = self.retire(**self.options)
        self.assertEqual((result["result"], result["publication"]),
                         ("REMOVED", "owner_approved_discard"), result)
        self.assertFalse(self.root.exists())
        self.assertTrue(bundle.is_file())
        self.assertEqual(fixture._git(self.source, "rev-parse", "test/" + self.task), head)
        last = self._record(self.task)["evidence_refs"][-1]
        for part in ("task=" + self.task, "head=" + head, "approval=approval",
                     "backup=" + str(bundle), "sha256=" + digest):
            self.assertIn(part, last)
