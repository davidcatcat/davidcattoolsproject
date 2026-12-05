"""#2793 package H4: the registry writer chain keeps each module's contract.

A registry writer takes the owner-only writer lock, computes the new registry
document with the pure update transform, writes it with the atomic write, and
releases the lock.  These checks run that chain on one temporary directory the
test module creates and removes itself, and compare the result with the
relations the three modules' docstrings state.  No production module changes
and no network or home directory is used.  If a module departs from its own
docstring the check reports it instead of being fitted to it.
"""

from __future__ import annotations

import copy
import json
import os
import stat
import tempfile
import time
import unittest

from llmtool.project_atomic_write import (
    ProjectWriteError,
    create_project_directory,
    write_project_file,
)
from llmtool.project_registry_lock import (
    RegistryLockError,
    acquire_registry_lock,
)
from llmtool.project_registry_update import (
    ProjectRegistryUpdateError,
    update_registry,
)

#: A project key and a second key, both plain owner-only-safe names.
PROJECT_KEY = "a13-chain-one"
OTHER_PROJECT_KEY = "a13-chain-two"
TRUST_BYTES = b"synthetic trust fixture one\n"
OTHER_TRUST_BYTES = b"synthetic trust fixture two\n"

REGISTRY_FILE = "registry.json"
LOCK_TIMEOUT = 0.2
TIMEOUT_SLACK = 2.0

# Codes stated by the modules' own docstrings.
DIRECTORY_EXISTS = "PROJECT_DIRECTORY_EXISTS"
WRITE_FAILED = "PROJECT_WRITE_FAILED"
REGISTRY_LOCKED = "PROJECT_REGISTRY_LOCKED"
REGISTRY_MISSING = "PROJECT_REGISTRY_MISSING"


def _serialize(document):
    """Serialize a registry document the way a registry writer would."""
    return json.dumps(document, sort_keys=True).encode("utf-8")


def _snapshot(directory):
    """Describe every entry in *directory* without following symbolic links."""
    snapshot = {}
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            snapshot[name] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            snapshot[name] = ("directory", stat.S_IMODE(info.st_mode))
        else:
            with open(path, "rb") as stream:
                snapshot[name] = (
                    "file", stat.S_IMODE(info.st_mode), stream.read())
    return snapshot


@unittest.skipUnless(
    os.name == "posix" and hasattr(os, "geteuid"),
    "the registry lock needs POSIX advisory locks",
)
class RegistryWriteChainTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name
        # The lock module requires an owner-only directory.
        os.chmod(self.root, 0o700)

    def _registry_path(self):
        return os.path.join(self.root, REGISTRY_FILE)

    def _run_write_chain(self):
        """Compute a registry document and write it with the atomic write."""
        document = update_registry(None, PROJECT_KEY, TRUST_BYTES)
        raw = _serialize(document)
        written = write_project_file(self._registry_path(), raw)
        return document, raw, written

    def _assert_only_code(self, error, expected_code, marker):
        self.assertIsInstance(error.code, str)
        self.assertEqual(error.code, expected_code)
        self.assertEqual(str(error), expected_code)
        self.assertEqual(error.args, (expected_code,))
        self.assertNotIn(marker, str(error))
        self.assertNotIn(marker, repr(error))

    def test_writer_chain_writes_exactly_the_transform_document(self):
        with acquire_registry_lock(self.root, timeout=LOCK_TIMEOUT) as lock:
            self.assertFalse(lock.shared)
            document, raw, written = self._run_write_chain()
            self.assertEqual(os.fspath(written), self._registry_path())
            self.assertEqual(json.loads(raw), document)

        with open(self._registry_path(), "rb") as stream:
            on_disk = stream.read()
        self.assertEqual(on_disk, raw)
        self.assertEqual(json.loads(on_disk), document)
        info = os.stat(self._registry_path())
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)

    def test_transform_is_pure_inside_the_chain(self):
        with acquire_registry_lock(self.root, timeout=LOCK_TIMEOUT):
            before = _snapshot(self.root)
            first = update_registry(None, PROJECT_KEY, TRUST_BYTES)
            self.assertEqual(_snapshot(self.root), before)

            preserved = copy.deepcopy(first)
            second = update_registry(
                first, OTHER_PROJECT_KEY, OTHER_TRUST_BYTES)
            self.assertEqual(first, preserved)
            self.assertEqual(_snapshot(self.root), before)

        self.assertIsNot(second, first)
        self.assertEqual(set(first["projects"]), {PROJECT_KEY})
        self.assertEqual(
            set(second["projects"]), {PROJECT_KEY, OTHER_PROJECT_KEY})

    def test_lock_rules_hold_around_the_chain(self):
        writer = acquire_registry_lock(self.root, timeout=LOCK_TIMEOUT)
        self.addCleanup(writer.release)
        self.assertFalse(writer.shared)
        self._run_write_chain()

        started = time.monotonic()
        with self.assertRaises(RegistryLockError):
            acquire_registry_lock(self.root, timeout=LOCK_TIMEOUT)
        self.assertLess(
            time.monotonic() - started, LOCK_TIMEOUT + TIMEOUT_SLACK)

        started = time.monotonic()
        with self.assertRaises(RegistryLockError):
            acquire_registry_lock(
                self.root, shared=True, timeout=LOCK_TIMEOUT)
        self.assertLess(
            time.monotonic() - started, LOCK_TIMEOUT + TIMEOUT_SLACK)

        writer.release()

        with acquire_registry_lock(self.root, timeout=LOCK_TIMEOUT) as second:
            self.assertFalse(second.shared)
        with acquire_registry_lock(
                self.root, shared=True, timeout=LOCK_TIMEOUT) as reader:
            self.assertTrue(reader.shared)

        with acquire_registry_lock(
                self.root, shared=True, timeout=LOCK_TIMEOUT) as first_reader:
            with acquire_registry_lock(
                    self.root, shared=True,
                    timeout=LOCK_TIMEOUT) as second_reader:
                self.assertTrue(first_reader.shared)
                self.assertTrue(second_reader.shared)

    def test_transform_refusal_leaves_the_registry_unchanged(self):
        with acquire_registry_lock(self.root, timeout=LOCK_TIMEOUT):
            _, raw, _ = self._run_write_chain()
            before = _snapshot(self.root)
            with self.assertRaises(ProjectRegistryUpdateError) as caught:
                update_registry(
                    None, PROJECT_KEY, TRUST_BYTES,
                    entry_names=("a13-existing-entry",))
            self.assertEqual(caught.exception.code, REGISTRY_MISSING)
            self.assertEqual(_snapshot(self.root), before)

        with open(self._registry_path(), "rb") as stream:
            self.assertEqual(stream.read(), raw)

    def test_refused_write_leaves_registry_and_entries_unchanged(self):
        with acquire_registry_lock(self.root, timeout=LOCK_TIMEOUT):
            _, raw, _ = self._run_write_chain()
            before = _snapshot(self.root)
            # The destination's parent is the registry file itself, not a
            # directory, so the atomic write cannot create its temporary file
            # there and refuses without touching the earlier registry.
            blocked = os.path.join(self._registry_path(), "nested.json")
            with self.assertRaises(ProjectWriteError) as caught:
                write_project_file(blocked, b"synthetic replacement\n")
            self.assertEqual(caught.exception.code, WRITE_FAILED)
            self.assertEqual(_snapshot(self.root), before)

        with open(self._registry_path(), "rb") as stream:
            self.assertEqual(stream.read(), raw)

    def test_create_project_directory_is_exclusive(self):
        existing = os.path.join(self.root, "existing-project")
        os.mkdir(existing, 0o700)
        with open(os.path.join(existing, "sentinel"), "wb") as stream:
            stream.write(b"keep\n")
        before = _snapshot(existing)
        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(existing)
        self.assertEqual(caught.exception.code, DIRECTORY_EXISTS)
        self.assertEqual(_snapshot(existing), before)
        self.assertTrue(os.path.isdir(existing))
        self.assertFalse(os.path.islink(existing))

        target = os.path.join(self.root, "symlink-target")
        os.mkdir(target, 0o700)
        with open(os.path.join(target, "sentinel"), "wb") as stream:
            stream.write(b"keep\n")
        link = os.path.join(self.root, "symlink-project")
        os.symlink(target, link)
        target_before = _snapshot(target)
        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(link)
        self.assertEqual(caught.exception.code, DIRECTORY_EXISTS)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), target)
        self.assertEqual(_snapshot(target), target_before)

        created = create_project_directory(
            os.path.join(self.root, "new-project"))
        self.assertTrue(os.path.isdir(created))
        self.assertFalse(os.path.islink(created))
        self.assertEqual(stat.S_IMODE(os.stat(created).st_mode), 0o700)

    def test_refusals_expose_only_their_code(self):
        marker = "input-marker-2793"

        existing = os.path.join(self.root, marker)
        os.mkdir(existing, 0o700)
        with self.assertRaises(ProjectWriteError) as caught:
            create_project_directory(existing)
        self._assert_only_code(
            caught.exception, DIRECTORY_EXISTS, marker)

        lock_root = os.path.join(self.root, "lock-" + marker)
        os.mkdir(lock_root, 0o700)
        os.chmod(lock_root, 0o700)
        with acquire_registry_lock(
                lock_root, timeout=LOCK_TIMEOUT) as held:
            self.assertFalse(held.shared)
            with self.assertRaises(RegistryLockError) as caught:
                acquire_registry_lock(lock_root, timeout=LOCK_TIMEOUT)
        self._assert_only_code(
            caught.exception, REGISTRY_LOCKED, marker)

        with self.assertRaises(ProjectRegistryUpdateError) as caught:
            update_registry(
                None, PROJECT_KEY, TRUST_BYTES, entry_names=(marker,))
        self._assert_only_code(
            caught.exception, REGISTRY_MISSING, marker)


if __name__ == "__main__":
    unittest.main()
