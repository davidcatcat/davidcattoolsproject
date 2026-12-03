"""Edge-case tests for registry.lock timeout validation and release."""

import math
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from llmtool import project_registry_lock as lock
from llmtool.project_registry_lock import (
    PROJECT_REGISTRY_LOCKED,
    RegistryLockError,
    acquire_registry_lock,
)


class RegistryLockEdgesTest(unittest.TestCase):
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

    def assert_timeout_refused(self, timeout):
        started = time.monotonic()
        with self.assertRaises(RegistryLockError) as caught:
            acquire_registry_lock(self.directory, timeout=timeout)
        self.assertEqual(caught.exception.code, PROJECT_REGISTRY_LOCKED)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_bool_timeout_is_refused(self):
        for value in (True, False):
            self.assert_timeout_refused(value)

    def test_str_timeout_is_refused(self):
        self.assert_timeout_refused("0.1")

    def test_none_timeout_is_refused(self):
        self.assert_timeout_refused(None)

    def test_nan_timeout_is_refused(self):
        self.assert_timeout_refused(float("nan"))

    def test_either_infinity_timeout_is_refused(self):
        self.assert_timeout_refused(math.inf)
        self.assert_timeout_refused(-math.inf)

    def test_int_timeout_too_large_for_float_is_refused(self):
        self.assert_timeout_refused(10 ** 400)

    def test_zero_timeout_is_accepted(self):
        self.acquire(timeout=0)

    def test_small_float_timeout_is_accepted(self):
        self.acquire(timeout=0.01)

    def test_two_shared_locks_coexist(self):
        first = self.acquire(shared=True, timeout=0.01)
        second = self.acquire(shared=True, timeout=0.01)
        self.assertIsNot(first, second)
        first.release()
        second.release()

    def test_release_called_twice_is_safe(self):
        held = self.acquire(timeout=0.01)
        held.release()
        held.release()
        self.assertEqual(held.fd, -1)
        self.acquire(timeout=0.01)

    def test_context_manager_releases_on_exception(self):
        with self.assertRaises(RuntimeError):
            with acquire_registry_lock(self.directory, timeout=0.01) as held:
                raise RuntimeError("test body failed")
        self.assertEqual(held.fd, -1)
        self.acquire(timeout=0.01)

    def test_held_exclusive_lock_fails_second_exclusive_request(self):
        self.acquire(timeout=0.01)
        started = time.monotonic()
        with self.assertRaises(RegistryLockError) as caught:
            acquire_registry_lock(self.directory, timeout=0.02)
        self.assertEqual(caught.exception.code, PROJECT_REGISTRY_LOCKED)
        self.assertLess(time.monotonic() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
