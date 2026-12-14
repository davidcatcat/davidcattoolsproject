"""Tests for the owner-only registry.lock helper."""

import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
import unittest
from unittest import mock

from llmtool import project_registry_lock as lock
from llmtool.project_registry_lock import (
    PROJECT_REGISTRY_LOCKED,
    RegistryLockError,
    acquire_registry_lock,
)


def _with_uid(info, uid):
    return os.stat_result((
        info.st_mode,
        info.st_ino,
        info.st_dev,
        info.st_nlink,
        uid,
        info.st_gid,
        info.st_size,
        info.st_atime,
        info.st_mtime,
        info.st_ctime,
    ))


class RegistryLockTest(unittest.TestCase):
    def setUp(self):
        if os.name != "posix" or not hasattr(os, "geteuid"):
            self.skipTest("registry lock requires a POSIX identity")
        if lock.fcntl is None:
            self.skipTest("registry lock requires fcntl")
        base = Path(tempfile.mkdtemp()).resolve()
        base.chmod(0o700)
        self.addCleanup(shutil.rmtree, base)
        self.directory = base / "llmtool"
        self.directory.mkdir(mode=0o700)
        self.directory.chmod(0o700)
        self.path = self.directory / "registry.lock"
        self.uid = os.geteuid()

    def acquire(self, **kwargs):
        handle = acquire_registry_lock(self.directory, **kwargs)
        self.addCleanup(handle.release)
        return handle

    def assert_locked(self, **kwargs):
        with self.assertRaises(RegistryLockError) as caught:
            acquire_registry_lock(self.directory, **kwargs)
        self.assertEqual(caught.exception.code, PROJECT_REGISTRY_LOCKED)

    def test_exclusive_lock_creates_owner_only_regular_file(self):
        self.acquire(timeout=0.1)
        info = os.stat(self.path, follow_symlinks=False)
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(info.st_uid, self.uid)
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_nlink, 1)

    def test_created_lock_file_ignores_restrictive_umask(self):
        previous = os.umask(0o777)
        try:
            self.acquire(timeout=0.1)
        finally:
            os.umask(previous)
        info = os.stat(self.path, follow_symlinks=False)
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)

    def test_shared_lock_succeeds_for_legacy_reader(self):
        self.acquire(shared=True, timeout=0.1)
        self.acquire(shared=True, timeout=0.1)

    def test_writer_lock_excludes_another_writer(self):
        self.acquire(timeout=0.1)
        # Controlled clock: it jumps 1.0 s forward per call, so the first
        # call fixes the deadline (deadline = monotonic() + timeout) and the
        # second call puts remaining <= 0, forcing the timed-out refusal
        # without relying on the machine being fast.
        deadline = time.monotonic()

        def fake_monotonic():
            nonlocal deadline
            deadline += 1.0
            return deadline

        with mock.patch.object(lock.time, "monotonic", side_effect=fake_monotonic):
            self.assert_locked(timeout=0.05)

    def test_writer_lock_excludes_legacy_reader(self):
        self.acquire(timeout=0.1)
        self.assert_locked(shared=True, timeout=0.05)

    def test_legacy_reader_lock_excludes_writer(self):
        self.acquire(shared=True, timeout=0.1)
        self.assert_locked(timeout=0.05)

    def test_release_allows_reacquisition(self):
        held = self.acquire(timeout=0.1)
        held.release()
        held.release()
        self.assertEqual(held.fd, -1)
        self.acquire(timeout=0.1)

    def test_context_manager_releases_on_exit(self):
        with acquire_registry_lock(self.directory, timeout=0.1) as held:
            self.assert_locked(timeout=0.01)
        self.assertEqual(held.fd, -1)
        self.acquire(timeout=0.1)

    def test_lock_file_with_wrong_mode_is_refused(self):
        self.path.write_text("")
        self.path.chmod(0o644)
        self.assert_locked()

    def test_lock_path_that_is_a_directory_is_refused(self):
        self.path.mkdir()
        self.assert_locked()

    def test_symlink_lock_file_is_refused(self):
        target = self.directory / "target"
        target.write_text("")
        target.chmod(0o600)
        self.path.symlink_to(target)
        self.assert_locked()
        self.assertTrue(target.exists())

    def test_hard_linked_lock_file_is_refused(self):
        self.path.write_text("")
        self.path.chmod(0o600)
        os.link(self.path, self.directory / "registry.lock.link")
        self.assert_locked()

    def test_lock_file_with_wrong_owner_is_refused(self):
        self.path.write_text("")
        self.path.chmod(0o600)
        expected = os.stat(self.path, follow_symlinks=False)
        real_fstat = os.fstat

        def fake_fstat(fd):
            info = real_fstat(fd)
            if (info.st_dev, info.st_ino) == (expected.st_dev, expected.st_ino):
                return _with_uid(info, self.uid + 1)
            return info

        with mock.patch.object(lock.os, "fstat", side_effect=fake_fstat):
            self.assert_locked()

    def test_directory_with_wrong_mode_is_refused(self):
        self.directory.chmod(0o755)
        self.addCleanup(self.directory.chmod, 0o700)
        self.assert_locked()

    def test_directory_with_wrong_owner_is_refused(self):
        with mock.patch.object(lock.os, "geteuid", return_value=self.uid + 1):
            self.assert_locked()

    def test_symlinked_directory_is_refused(self):
        link = self.directory.parent / "link"
        link.symlink_to(self.directory)
        self.addCleanup(link.unlink)
        with self.assertRaises(RegistryLockError) as caught:
            acquire_registry_lock(link, timeout=0.1)
        self.assertEqual(caught.exception.code, PROJECT_REGISTRY_LOCKED)

    def test_negative_timeout_is_refused(self):
        with self.assertRaises(RegistryLockError) as caught:
            acquire_registry_lock(self.directory, timeout=-0.1)
        self.assertEqual(caught.exception.code, PROJECT_REGISTRY_LOCKED)


if __name__ == "__main__":
    unittest.main()
