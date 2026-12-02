"""Tests for the safe A13.1 registry and project trust readers.

Every test uses a temporary home directory only.  No test reads the real
home, uses the network or takes fixture data from a repository file.  The
reader must write nothing and take no lock.
"""

import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import project_files_read as pfr
from llmtool.project_key import check_registry
from llmtool.trust import MAX_TRUST_BYTES

DIGEST = "a" * 64
VALID_REGISTRY = (
    '{"schema_version":1,"projects":{"demo":{"trust_sha256":"%s"}},'
    '"legacy_migration":null}' % DIGEST
).encode("utf-8")


class ProjectFilesReadTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.mkdtemp(prefix="llmtool-project-files-")
        self.addCleanup(shutil.rmtree, self._temp, True)
        # Resolve away the /var -> /private/var symlink on macOS: the reader
        # deliberately refuses every symlink on the ancestor walk.
        self.home = Path(self._temp).resolve()
        self.root = self.home / ".config" / "llmtool"

    def make_root(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.parent.chmod(0o755)
        self.root.chmod(0o700)
        return self.root

    def write_registry(self, payload):
        path = self.make_root() / "registry.json"
        path.write_bytes(payload)
        path.chmod(0o600)
        return path

    def write_project_trust(self, payload, key="demo"):
        self.make_root()
        projects = self.root / "projects"
        project = projects / key
        project.mkdir(parents=True, exist_ok=True)
        projects.chmod(0o700)
        project.chmod(0o700)
        path = project / "trust.json"
        path.write_bytes(payload)
        path.chmod(0o600)
        return path

    def assertRefused(self, code, operation, *content):
        with self.assertRaises(Exception) as caught:
            operation()
        self.assertEqual(getattr(caught.exception, "code", None), code)
        message = str(caught.exception)
        for value in (str(self.home), "registry.json", "trust.json") + content:
            self.assertNotIn(value, message)

    def test_registry_returns_bytes_document_and_digest(self):
        self.write_registry(VALID_REGISTRY)
        result = pfr.read_registry(self.home)
        self.assertEqual(result.raw, VALID_REGISTRY)
        self.assertEqual(result.sha256, hashlib.sha256(VALID_REGISTRY).hexdigest())
        self.assertTrue(check_registry(result.document))
        self.assertEqual(result.document["schema_version"], 1)
        # A tuple result for callers that unpack the three values.
        self.assertEqual(tuple(result), (VALID_REGISTRY, result.document, result.sha256))

    def test_project_trust_returns_bytes_and_digest_without_validating_it(self):
        payload = b"not a trust document; only UTF-8 is checked\n"
        self.write_project_trust(payload)
        result = pfr.read_project_trust(self.home, "demo")
        self.assertEqual(result.raw, payload)
        self.assertEqual(result.sha256, hashlib.sha256(payload).hexdigest())

    def test_absent_files_return_none(self):
        self.assertIsNone(pfr.read_registry(self.home))
        self.assertIsNone(pfr.read_project_trust(self.home, "demo"))
        self.assertFalse(self.root.exists())
        # The directories may exist while the two files do not.
        self.make_root()
        self.assertIsNone(pfr.read_registry(self.home))
        self.assertIsNone(pfr.read_project_trust(self.home, "demo"))

    def test_file_symlink_is_refused(self):
        target = self.home / "elsewhere.json"
        target.write_bytes(VALID_REGISTRY)
        self.make_root()
        (self.root / "registry.json").symlink_to(target)
        self.assertRefused("TRUST_FILE_NOT_PRIVATE",
                           lambda: pfr.read_registry(self.home))

    def test_directory_symlink_is_refused(self):
        real = self.home / "real-llmtool"
        real.mkdir()
        real.chmod(0o700)
        (real / "registry.json").write_bytes(VALID_REGISTRY)
        (self.home / ".config").mkdir()
        (self.home / ".config").chmod(0o755)
        (self.home / ".config" / "llmtool").symlink_to(real, target_is_directory=True)
        self.assertRefused("TRUST_ANCESTOR_INVALID",
                           lambda: pfr.read_registry(self.home))

    def test_non_regular_file_is_refused(self):
        self.make_root()
        (self.root / "registry.json").mkdir()
        self.assertRefused("TRUST_FILE_NOT_PRIVATE",
                           lambda: pfr.read_registry(self.home))

    def test_wrong_owner_is_refused(self):
        self.write_registry(VALID_REGISTRY)
        real_fstat = os.fstat

        def wrong_owner(fd):
            info = real_fstat(fd)
            if stat.S_ISREG(info.st_mode):
                fields = list(info)
                fields[stat.ST_UID] = info.st_uid + 1
                return os.stat_result(fields)
            return info

        with mock.patch.object(pfr.os, "fstat", side_effect=wrong_owner):
            self.assertRefused("TRUST_FILE_NOT_PRIVATE",
                               lambda: pfr.read_registry(self.home))

    def test_group_or_world_writable_file_is_refused(self):
        for mode in (0o620, 0o602, 0o622, 0o666):
            with self.subTest(mode=oct(mode)):
                path = self.write_registry(VALID_REGISTRY)
                path.chmod(mode)
                self.assertRefused("TRUST_FILE_NOT_PRIVATE",
                                   lambda: pfr.read_registry(self.home))

    def test_oversized_file_is_refused(self):
        self.write_registry(b"{" + b" " * MAX_TRUST_BYTES + b"}")
        self.assertRefused("TRUST_TOO_LARGE",
                           lambda: pfr.read_registry(self.home))

    def test_change_during_read_is_refused(self):
        path = self.write_registry(VALID_REGISTRY)
        real_read = os.read

        def changing_read(fd, size):
            data = real_read(fd, size)
            with open(path, "ab") as stream:
                stream.write(b" ")
            return data

        with mock.patch.object(pfr.os, "read", side_effect=changing_read):
            self.assertRefused("TRUST_CHANGED_DURING_READ",
                               lambda: pfr.read_registry(self.home))

    def test_invalid_utf8_is_refused(self):
        self.write_registry(b'{"schema_version":1}\xff')
        self.assertRefused("TRUST_MALFORMED",
                           lambda: pfr.read_registry(self.home))
        self.write_project_trust(b"\xff")
        self.assertRefused("TRUST_MALFORMED",
                           lambda: pfr.read_project_trust(self.home, "demo"))

    def test_duplicate_json_keys_are_refused(self):
        self.write_registry(
            b'{"schema_version":1,"projects":{},"legacy_migration":null,'
            b'"projects":{}}'
        )
        self.assertRefused("TRUST_MALFORMED",
                           lambda: pfr.read_registry(self.home))

    def test_nan_is_refused(self):
        self.write_registry(
            b'{"schema_version":NaN,"projects":{},"legacy_migration":null}'
        )
        self.assertRefused("TRUST_MALFORMED",
                           lambda: pfr.read_registry(self.home))

    def test_invalid_registry_document_is_refused(self):
        cases = {
            "schema version": b'{"schema_version":2,"projects":{},"legacy_migration":null}',
            "extra key": (b'{"schema_version":1,"projects":{},"legacy_migration":null,'
                          b'"extra":1}'),
            "project key": (b'{"schema_version":1,"projects":{"Demo":'
                            b'{"trust_sha256":"' + DIGEST.encode() + b'"}},'
                            b'"legacy_migration":null}'),
            "digest": (b'{"schema_version":1,"projects":{"demo":'
                       b'{"trust_sha256":"not-a-digest"}},"legacy_migration":null}'),
        }
        for label, payload in cases.items():
            with self.subTest(label=label):
                self.write_registry(payload)
                self.assertRefused("PROJECT_REGISTRY_INVALID",
                                   lambda: pfr.read_registry(self.home))

    def test_invalid_project_key_is_refused_before_a_path_is_built(self):
        self.assertRefused("PROJECT_KEY_INVALID",
                           lambda: pfr.read_project_trust(self.home, "../demo"))

    def test_invalid_home_is_refused_before_a_path_is_built(self):
        for home in ("relative/home", str(self.home) + "/.", str(self.home) + "\x00"):
            with self.subTest(home=home):
                self.assertRefused("TRUST_HOME_INVALID",
                                   lambda: pfr.read_registry(home))
                self.assertRefused("TRUST_HOME_INVALID",
                                   lambda: pfr.read_project_trust(home, "demo"))

    def test_readers_write_nothing_and_take_no_lock(self):
        registry = self.write_registry(VALID_REGISTRY)
        trust_file = self.write_project_trust(b'{"project_id":"demo"}')

        def snapshot():
            found = {}
            for path in sorted(self.home.rglob("*")):
                relative = str(path.relative_to(self.home))
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    found[relative] = ("link", os.readlink(path))
                elif stat.S_ISDIR(info.st_mode):
                    found[relative] = ("dir", stat.S_IMODE(info.st_mode))
                else:
                    found[relative] = ("file", stat.S_IMODE(info.st_mode),
                                       path.read_bytes())
            return found

        before = snapshot()
        flags_seen = []
        real_open = os.open

        def recording_open(path, flags, *args, **kwargs):
            flags_seen.append(flags)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(pfr.os, "open", side_effect=recording_open):
            self.assertIsNotNone(pfr.read_registry(self.home))
            self.assertIsNotNone(pfr.read_project_trust(self.home, "demo"))

        self.assertEqual(snapshot(), before)
        self.assertFalse((self.root / "registry.lock").exists())
        self.assertTrue(flags_seen)
        forbidden = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        for flags in flags_seen:
            self.assertEqual(flags & forbidden, 0)
        self.assertTrue(registry.is_file())
        self.assertTrue(trust_file.is_file())

    def make_projects(self):
        projects = self.make_root() / "projects"
        projects.mkdir()
        projects.chmod(0o700)
        return projects

    def test_absent_projects_directory_is_not_an_error(self):
        self.assertFalse(pfr.projects_directory_has_entries(self.home))

    def test_empty_projects_directory_is_not_an_error(self):
        self.make_projects()
        self.assertFalse(pfr.projects_directory_has_entries(self.home))

    def test_projects_directory_with_an_entry_is_non_empty(self):
        projects = self.make_projects()
        (projects / "demo").mkdir()
        (projects / "demo").chmod(0o700)
        self.assertTrue(pfr.projects_directory_has_entries(self.home))

    def test_projects_directory_symlink_is_refused(self):
        self.make_root()
        real = self.home / "real-projects"
        real.mkdir()
        real.chmod(0o700)
        (self.root / "projects").symlink_to(real, target_is_directory=True)
        self.assertRefused(
            "TRUST_ANCESTOR_INVALID",
            lambda: pfr.projects_directory_has_entries(self.home))

    def test_projects_directory_symlink_is_refused_without_o_nofollow(self):
        # Guard the helper's own no-symlink check: a platform that opens the
        # link target despite O_NOFOLLOW must still refuse it.
        self.make_root()
        real = self.home / "real-projects"
        real.mkdir()
        real.chmod(0o700)
        (self.root / "projects").symlink_to(real, target_is_directory=True)
        real_open = os.open
        nofollow = getattr(os, "O_NOFOLLOW", 0)

        def following_open(path, flags, *args, **kwargs):
            return real_open(path, flags & ~nofollow, *args, **kwargs)

        with mock.patch.object(pfr.os, "open", side_effect=following_open):
            self.assertRefused(
                "TRUST_ANCESTOR_INVALID",
                lambda: pfr.projects_directory_has_entries(self.home))

    def test_projects_directory_must_be_owner_only(self):
        projects = self.make_projects()
        projects.chmod(0o755)
        self.assertRefused(
            "TRUST_DIRECTORY_NOT_PRIVATE",
            lambda: pfr.projects_directory_has_entries(self.home))


if __name__ == "__main__":
    unittest.main()
