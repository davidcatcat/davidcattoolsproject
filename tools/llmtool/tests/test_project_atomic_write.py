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

    def test_create_project_directory_uses_exclusive_0700_mkdir(self):
        path = self.root / "project"
        calls = []
        real_mkdir = os.mkdir

        def record_mkdir(target, mode=0o777, *args, **kwargs):
            calls.append((Path(target), mode))
            return real_mkdir(target, mode, *args, **kwargs)

        with mock.patch.object(project_atomic_write.os, "mkdir",
                               side_effect=record_mkdir):
            self.assertEqual(create_project_directory(path), path)

        self.assertEqual(calls, [(path, 0o700)])
        info = path.lstat()
        self.assertTrue(stat.S_ISDIR(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
        self.assertEqual(self._entries(), ["project"])

    def test_create_project_directory_restores_0700_under_restrictive_umask(self):
        path = self.root / "project"
        previous = os.umask(0o777)
        try:
            create_project_directory(path)
        finally:
            os.umask(previous)

        self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o700)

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
        self.assertEqual(self._entries(), ["project"])

    def test_existing_symlink_is_not_followed(self):
        target = self.root / "target"
        target.mkdir(mode=0o700)
        marker = target / "marker"
        marker.write_bytes(b"target content")
        link = self.root / "project"
        link.symlink_to(target, target_is_directory=True)

        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(link)

        self.assertEqual(caught.exception.code, "PROJECT_DIRECTORY_EXISTS")
        self.assertTrue(link.is_symlink())
        self.assertEqual(marker.read_bytes(), b"target content")
        self.assertEqual(self._entries(), ["project", "target"])

    def test_existing_file_is_not_adopted_or_deleted(self):
        path = self.root / "project"
        path.write_bytes(b"existing file")

        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(path)

        self.assertEqual(caught.exception.code, "PROJECT_DIRECTORY_EXISTS")
        self.assertEqual(path.read_bytes(), b"existing file")
        self.assertEqual(self._entries(), ["project"])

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

    def test_write_uses_exclusive_temporary_then_renames_and_syncs(self):
        target = self.root / "trust.json"
        events = []
        opened = []
        real_open = os.open
        real_fsync = os.fsync
        real_replace = os.replace

        def record_open(path, flags, mode=0o777, **kwargs):
            opened.append((Path(path), flags, mode))
            return real_open(path, flags, mode, **kwargs)

        def record_fsync(descriptor):
            info = os.fstat(descriptor)
            if stat.S_ISDIR(info.st_mode):
                events.append("fsync-directory")
            else:
                events.append("fsync-file")
            return real_fsync(descriptor)

        def record_replace(source, destination):
            source = Path(source)
            self.assertEqual(source.parent, target.parent)
            self.assertNotEqual(source, target)
            self.assertEqual(source.read_bytes(), b"new content")
            self.assertEqual(stat.S_IMODE(source.lstat().st_mode), 0o600)
            events.append("replace")
            return real_replace(source, destination)

        with mock.patch.object(project_atomic_write.os, "open",
                               side_effect=record_open), \
             mock.patch.object(project_atomic_write.os, "fsync",
                               side_effect=record_fsync), \
             mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=record_replace):
            write_project_file(target, b"new content")

        temporary = [item for item in opened
                     if item[0].parent == target.parent and item[0] != target]
        self.assertEqual(len(temporary), 1)
        name, flags, mode = temporary[0]
        self.assertTrue(name.name.startswith(".project."))
        self.assertEqual(mode, 0o600)
        for flag in (os.O_WRONLY, os.O_CREAT, os.O_EXCL):
            self.assertTrue(flags & flag)
        if hasattr(os, "O_NOFOLLOW"):
            self.assertTrue(flags & os.O_NOFOLLOW)
        directory_opens = [item for item in opened if item[0] == target.parent]
        self.assertEqual(len(directory_opens), 1)
        if hasattr(os, "O_DIRECTORY"):
            self.assertTrue(directory_opens[0][1] & os.O_DIRECTORY)
        self.assertEqual(events, ["fsync-file", "replace", "fsync-directory"])
        self.assertEqual(target.read_bytes(), b"new content")
        self.assertEqual(self._entries(), ["trust.json"])

    def test_temporary_name_collision_does_not_delete_existing_entry(self):
        target = self.root / "trust.json"
        collision = self.root / (".project." + "0" * 24)
        collision.write_bytes(b"orphan")
        collision.chmod(0o600)

        with mock.patch.object(project_atomic_write.secrets, "token_hex",
                               return_value="0" * 24):
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(target, b"new content")

        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertFalse(target.exists())
        self.assertEqual(collision.read_bytes(), b"orphan")
        self.assertEqual(self._entries(), [collision.name])

    def test_failed_rename_keeps_destination_and_removes_temporary(self):
        target = self.root / "trust.json"
        target.write_bytes(b"old content")
        target.chmod(0o600)
        before = self._entries()

        def fail_replace(source, destination):
            self.assertEqual(Path(destination), target)
            self.assertTrue(Path(source).is_file())
            self.assertEqual(stat.S_IMODE(Path(source).lstat().st_mode), 0o600)
            raise OSError("replace refused")

        with mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=fail_replace):
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(target, b"new content")

        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertEqual(target.read_bytes(), b"old content")
        self.assertEqual(self._entries(), before)

    def test_failed_write_leaves_no_partial_file_or_temporary(self):
        target = self.root / "trust.json"
        real_fdopen = os.fdopen

        class PartialWriter:
            def __init__(self, descriptor, mode, closefd=True):
                self.stream = real_fdopen(descriptor, mode, closefd=closefd)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return self.stream.__exit__(*args)

            def fileno(self):
                return self.stream.fileno()

            def write(self, data):
                self.stream.write(data[:3])
                self.stream.flush()
                raise OSError("simulated mid-write failure")

            def flush(self):
                self.stream.flush()

        with mock.patch.object(project_atomic_write.os, "fdopen",
                               side_effect=PartialWriter):
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(target, b'{"project_id": "example"}\n')

        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertFalse(target.exists())
        self.assertEqual(self._entries(), [])

    def test_directory_sync_failure_is_reported_after_rename(self):
        target = self.root / "trust.json"
        real_fsync = os.fsync
        calls = []

        def fail_directory_sync(descriptor):
            info = os.fstat(descriptor)
            if stat.S_ISDIR(info.st_mode):
                calls.append("directory")
                raise OSError("directory sync refused")
            calls.append("file")
            return real_fsync(descriptor)

        with mock.patch.object(project_atomic_write.os, "fsync",
                               side_effect=fail_directory_sync):
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(target, b"new content")

        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertEqual(calls, ["file", "directory"])
        self.assertEqual(target.read_bytes(), b"new content")
        self.assertEqual(self._entries(), ["trust.json"])

    def test_only_a_failure_after_the_rename_reports_replaced(self):
        target = self.root / "trust.json"
        real_fsync = os.fsync

        def fail_directory_sync(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError("directory sync refused")
            return real_fsync(descriptor)

        with mock.patch.object(project_atomic_write.os, "fsync",
                               side_effect=fail_directory_sync):
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(target, b"new content")
        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertIs(caught.exception.replaced, True)
        self.assertEqual(target.read_bytes(), b"new content")

        def fail_replace(source, destination):
            raise OSError("replace refused")

        with mock.patch.object(project_atomic_write.os, "replace",
                               side_effect=fail_replace):
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(target, b"newer content")
        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertIs(caught.exception.replaced, False)
        self.assertEqual(target.read_bytes(), b"new content")
        self.assertEqual(self._entries(), ["trust.json"])

    def test_directory_errors_and_plain_construction_report_not_replaced(self):
        self.assertIs(ProjectWriteError("PROJECT_WRITE_FAILED").replaced, False)
        existing = self.root / "project"
        existing.mkdir(mode=0o700)
        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(existing)
        self.assertIs(caught.exception.replaced, False)

    def test_missing_destination_directory_is_not_created(self):
        target = self.root / "missing" / "trust.json"

        with self.assertRaises(ProjectWriteError) as caught:
            write_project_file(target, b"new content")

        self.assertEqual(caught.exception.code, "PROJECT_WRITE_FAILED")
        self.assertFalse((self.root / "missing").exists())

    def test_write_replaces_symlink_without_following_it(self):
        target = self.root / "trust.json"
        outside = self.root / "outside.json"
        outside.write_bytes(b"outside content")
        outside.chmod(0o600)
        target.symlink_to(outside)

        write_project_file(target, b"new content")

        self.assertFalse(target.is_symlink())
        self.assertTrue(stat.S_ISREG(target.lstat().st_mode))
        self.assertEqual(target.read_bytes(), b"new content")
        self.assertEqual(outside.read_bytes(), b"outside content")
        self.assertEqual(stat.S_IMODE(target.lstat().st_mode), 0o600)
        self.assertEqual(self._entries(), ["outside.json", "trust.json"])


if __name__ == "__main__":
    unittest.main()
