"""Tests for ``project_unregister``: taking one project off the registry.

Every test passes a throwaway home by its resolved path and synthetic Task
records; no test needs Git, the network, a Task store or the process HOME.
"""

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import project_atomic_write, project_files_read
from llmtool.project_registry_lock import acquire_registry_lock
from llmtool.project_unregister import (
    DURABILITY_CONFIRMED,
    DURABILITY_UNKNOWN,
    UnregisterCommit,
    UnregisterError,
    build_unregister_plan,
    commit_unregister_plan,
)


def _snapshot(root):
    return {str(path.relative_to(root)): (
                path.lstat().st_mode,
                path.read_bytes() if path.is_file() else None)
            for path in root.rglob("*")}


def _entry(task_id, ended=True, **fields):
    record = dict(fields, task_id=task_id)
    if ended:
        record["lineage"] = {"state": "DROPPED"}
    return task_id, record, None


class UnregisterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="llmtool-unregister-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.root = self.home / ".config" / "llmtool"
        self.registry = self.root / "registry.json"
        for path in (self.root, self.root / "projects"):
            path.mkdir(parents=True)
            path.chmod(0o700)
        self.other = {"trust_sha256": "b" * 64}
        # The digests do not match the settings files: hand-edited settings
        # do not stand in the way.
        for key in ("demo", "other"):
            folder = self.root / "projects" / key
            folder.mkdir()
            folder.chmod(0o700)
            (folder / "trust.json").write_text("edited by hand")
        self.write_registry({"demo": {"trust_sha256": "a" * 64},
                             "other": self.other})
        # The lock file is part of the starting state.
        acquire_registry_lock(self.root).release()
        self.entries = [_entry("task-1")]
        self.scans = 0

    def write_registry(self, projects, marker=None):
        self.registry.write_text(json.dumps({
            "schema_version": 1, "projects": projects,
            "legacy_migration": marker}))
        self.registry.chmod(0o600)

    def scan(self):
        self.scans += 1
        return self.entries

    def plan(self, key="demo"):
        return build_unregister_plan(key, home=str(self.home),
                                     scan_records=self.scan)

    def commit(self, plan, digest=None, **options):
        return commit_unregister_plan(
            plan, plan.plan_digest if digest is None else digest,
            home=str(self.home), scan_records=self.scan, **options)

    def assert_refused(self, code, call, *args, **options):
        """The call is refused with ``code`` only and nothing is written."""
        before = _snapshot(self.home)
        with self.assertRaises(UnregisterError) as caught:
            call(*args, **options)
        self.assertEqual(caught.exception.args, (code,))
        self.assertEqual(_snapshot(self.home), before)
        return caught.exception.unfinished_tasks

    def assert_only_registry_changed(self, before):
        after = _snapshot(self.home)
        name = str(self.registry.relative_to(self.home))
        self.assertNotEqual(before.pop(name), after.pop(name))
        self.assertEqual(after, before)

    def test_one_of_two_projects_is_taken_off_then_the_last_one(self):
        before = _snapshot(self.home)
        plan = self.plan()
        self.assertEqual(_snapshot(self.home), before)
        self.assertIn("Nothing is deleted", plan.text)
        self.assertIn("The key demo cannot be registered again while the "
                      "folder projects/demo/ is there", plan.text)
        self.assertIn("plan_digest=" + plan.plan_digest, plan.text)

        result = self.commit(plan)

        self.assertIsInstance(result, UnregisterCommit)
        self.assertEqual(result.durability, DURABILITY_CONFIRMED)
        self.assertEqual(self.scans, 2)
        self.assert_only_registry_changed(before)
        read = project_files_read.read_registry(str(self.home))
        self.assertEqual(read.document["projects"], {"other": self.other})
        self.assertEqual(read.sha256, result.registry_sha256)
        self.assert_refused("PROJECT_NOT_REGISTERED", self.plan)
        self.assert_refused("PROJECT_NOT_REGISTERED", self.commit, plan)

        # The last project, its settings file missing.
        (self.root / "projects" / "other" / "trust.json").unlink()
        before = _snapshot(self.home)
        self.commit(self.plan("other"))
        self.assert_only_registry_changed(before)
        read = project_files_read.read_registry(str(self.home))
        self.assertEqual(read.document, {
            "schema_version": 1, "projects": {}, "legacy_migration": None})

    def test_the_migrated_project_is_refused_and_the_marker_stays(self):
        marker = {"project_id": "demo", "legacy_trust_sha256": "c" * 64}
        self.write_registry({"demo": {"trust_sha256": "a" * 64},
                             "other": self.other}, marker)
        self.assert_refused("PROJECT_LEGACY_MIGRATED", self.plan)
        self.commit(self.plan("other"))
        read = project_files_read.read_registry(str(self.home))
        self.assertEqual(read.document["legacy_migration"], marker)
        self.assertEqual(list(read.document["projects"]), ["demo"])

    def test_an_unknown_or_malformed_key_is_refused(self):
        self.assert_refused("PROJECT_NOT_REGISTERED", self.plan, "absent")
        self.assert_refused("PROJECT_KEY_INVALID", self.plan, "../demo")
        self.registry.unlink()
        self.assert_refused("PROJECT_NOT_REGISTERED", self.plan)

    def test_unfinished_and_unreadable_tasks_are_refused_with_their_number(self):
        ended = _entry("task-1")
        unreadable = ("task-2", None, ValueError("synthetic"))
        for entries, number in (
                ([ended, _entry("task-2", ended=False)], 1),
                ([ended, unreadable], 1),
                ([ended, unreadable, _entry("task-3", ended=False)], 2),
                # An ended Task whose continuation is still open.
                ([ended, _entry("task-2", ended=False, continues="task-1")], 2),
                # Entries that cannot be judged.
                ([ended, ("task-2", _entry("task-9")[1], None), None], 2)):
            with self.subTest(entries=entries):
                self.entries = entries
                self.assertEqual(self.assert_refused(
                    "PROJECT_TASKS_UNFINISHED", self.plan), number)

    def test_task_records_that_cannot_be_listed_are_refused(self):
        self.entries = None
        self.assertIsNone(self.assert_refused("PROJECT_TASKS_UNREADABLE",
                                              self.plan))
        with mock.patch.object(self, "scan", side_effect=OSError("synthetic")):
            self.assert_refused("PROJECT_TASKS_UNREADABLE", self.plan)

    def test_a_wrong_digest_or_something_other_than_a_plan_is_refused(self):
        plan = self.plan()
        for digest in ("0" * 64, plan.plan_digest.upper(), ""):
            with self.subTest(digest=digest):
                self.assert_refused("PROJECT_INPUT_REQUIRED", self.commit,
                                    plan, digest)
        self.assert_refused("PROJECT_INPUT_REQUIRED", self.commit, {},
                            plan.plan_digest)

    def test_a_state_changed_after_the_plan_is_refused(self):
        plan = self.plan()
        self.entries = [_entry("task-1"), _entry("task-2")]
        self.assert_refused("TRUST_CHANGED_DURING_RUN", self.commit, plan)
        self.entries = [_entry("task-1", ended=False)]
        self.assertEqual(self.assert_refused(
            "PROJECT_TASKS_UNFINISHED", self.commit, plan), 1)
        self.entries = [_entry("task-1")]
        self.write_registry({"demo": {"trust_sha256": "a" * 64},
                             "other": self.other, "third": self.other})
        self.assert_refused("TRUST_CHANGED_DURING_RUN", self.commit, plan)

    def test_the_records_are_read_again_while_the_writer_lock_is_held(self):
        plan = self.plan()
        held = []

        def scan():
            with self.assertRaises(Exception) as caught:
                acquire_registry_lock(self.root, timeout=0)
            held.append(caught.exception.code)
            return self.entries

        with mock.patch.object(self, "scan", scan):
            self.commit(plan)
        self.assertEqual(held, ["PROJECT_REGISTRY_LOCKED"])
        acquire_registry_lock(self.root, timeout=0).release()

    def test_a_held_writer_lock_is_refused(self):
        plan = self.plan()
        with acquire_registry_lock(self.root):
            self.assert_refused("PROJECT_REGISTRY_LOCKED", self.commit, plan,
                                lock_timeout=0)

    def test_a_failed_replacement_is_refused(self):
        plan = self.plan()
        with mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=OSError("synthetic")):
            self.assert_refused("PROJECT_WRITE_FAILED", self.commit, plan)

    def test_an_unconfirmed_directory_sync_is_a_result(self):
        plan = self.plan()
        real_fsync = os.fsync

        def fail_directory(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError("synthetic")
            return real_fsync(descriptor)

        with mock.patch.object(project_atomic_write.os, "fsync",
                               side_effect=fail_directory):
            result = self.commit(plan)
        self.assertEqual(result.durability, DURABILITY_UNKNOWN)
        read = project_files_read.read_registry(str(self.home))
        self.assertEqual(read.document["projects"], {"other": self.other})
        self.assertEqual(read.sha256, result.registry_sha256)


if __name__ == "__main__":
    unittest.main()
