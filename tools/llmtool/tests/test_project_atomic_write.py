"""Tests for exclusive project directories and atomic project files."""

import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import project_atomic_write
from llmtool.project_atomic_write import (
    ProjectWriteError,
    create_project_directory,
    write_project_file,
)


class ProjectAtomicWriteTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.root.chmod(0o700)

    def _entries(self):
        return sorted(item.name for item in self.root.iterdir())

    def test_create_project_directory_is_exclusive_and_private(self):
        path = self.root / "project"

        self.assertEqual(create_project_directory(path), path)

        info = path.lstat()
        self.assertTrue(stat.S_ISDIR(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)

    def test_existing_directory_is_not_adopted_or_deleted(self):
        path = self.root / "project"
        path.mkdir(mode=0o700)
        marker = path / "orphan"
        marker.write_bytes(b"left by an interrupted run")

        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(path)

        self.assertEqual(caught.exception.code, "PROJECT_DIRECTORY_EXISTS")
        self.assertTrue(marker.is_file())
        self.assertEqual(marker.read_bytes(), b"left by an interrupted run")
        self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o700)

    def test_existing_symlink_is_not_followed(self):
        target = self.root / "target"
        target.mkdir(mode=0o700)
        link = self.root / "project"
        link.symlink_to(target, target_is_directory=True)

        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(link)

        self.assertEqual(caught.exception.code, "PROJECT_DIRECTORY_EXISTS")
        self.assertTrue(link.is_symlink())
        self.assertEqual(self._entries(), ["project", "target"])

    def test_write_project_file_creates_owner_only_file(self):
        target = self.root / "trust.json"
        raw = b'{"project_id": "example"}\n'

        self.assertEqual(write_project_file(target, raw), target)

        info = target.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_nlink, 1)
        self.assertEqual(target.read_bytes(), raw)
        self.assertEqual(self._entries(), ["trust.json"])

    def test_write_project_file_replaces_existing_file(self):
        target = self.root / "trust.json"
        target.write_bytes(b"old content")
        target.chmod(0o600)

        write_project_file(target, b"new content")

        self.assertEqual(target.read_bytes(), b"new content")
        self.assertEqual(stat.S_IMODE(target.lstat().st_mode), 0o600)
        self.assertEqual(self._entries(), ["trust.json"])

    def test_write_uses_temporary_in_destination_then_renames_and_syncs(self):
        target = self.root / "trust.json"
        events = []
        real_fsync = os.fsync
        real_replace = os.replace

        def record_fsync(descriptor):
            events.append("fsync")
            return real_fsync(descriptor)

        def record_replace(source, destination):
            temporary = Path(source)
            self.assertEqual(temporary.parent, target.parent)
            self.assertNotEqual(temporary, target)
            self.assertEqual(stat.S_IMODE(temporary.lstat().st_mode), 0o600)
            events.append("replace")
            return real_replace(source, destination)

        with mock.patch.object(project_atomic_write.os, "fsync",
                               side_effect=record_fsync), \
             mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=record_replace):
            write_project_file(target, b"new content")

        self.assertEqual(events, ["fsync", "replace", "fsync"])

    def test_failed_rename_keeps_destination_and_removes_temporary(self):
        target = self.root / "trust.json"
        target.write_bytes(b"old content")
        target.chmod(0o600)
        before = self._entries()

        def fail_replace(source, destination):
            self.assertEqual(Path(destination), target)
            self.assertTrue(Path(source).is_file())
            raise OSError("replace refused")

        with mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=fail_replace):
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(target, b"new content")

        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertEqual(target.read_bytes(), b"old content")
        self.assertEqual(self._entries(), before)

    def test_missing_destination_directory_is_not_created(self):
        target = self.root / "missing" / "trust.json"

        with self.assertRaises(ProjectWriteError) as caught:
            write_project_file(target, b"new content")

        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertFalse((self.root / "missing").exists())
