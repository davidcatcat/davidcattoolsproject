"""Unit tests for owner-only atomic TreeGuard registry storage."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from treeguard.registry_io import (
    RegistryIOError,
    prepare_registry_dir,
    read_record,
    write_record,
)


class RegistryIOTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/private/tmp" if sys.platform == "darwin" else None)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        os.chmod(self.base, 0o755)
        self.registry_dir = self.base / "treeguard" / "registry"

    def assertReason(self, expected_reason, func, *args, **kwargs):
        with self.assertRaises(RegistryIOError) as caught:
            func(*args, **kwargs)
        self.assertEqual(caught.exception.reason, expected_reason)
        self.assertEqual(caught.exception.reason, caught.exception.reason.upper())
        return caught.exception

    def test_prepare_creates_nested_dirs_with_mode_0700(self):
        prepared = prepare_registry_dir(self.registry_dir, base_dir=self.base)
        self.assertEqual(prepared, self.registry_dir)
        for path in (self.base / "treeguard", self.registry_dir):
            self.assertTrue(path.is_dir())
            self.assertFalse(path.is_symlink())
            self.assertEqual(stat.S_IMODE(os.lstat(path).st_mode), 0o700)

        # Calling again on a valid existing directory succeeds.
        self.assertEqual(prepare_registry_dir(self.registry_dir, base_dir=self.base), self.registry_dir)

    def test_prepare_refuses_symlink_in_place_of_directory(self):
        (self.base / "treeguard").mkdir(mode=0o700)
        real_target = self.base / "real_target"
        real_target.mkdir(mode=0o700)
        os.symlink(real_target, self.registry_dir)

        self.assertReason("REGISTRY_DIR_SYMLINK", prepare_registry_dir, self.registry_dir, base_dir=self.base)

    def test_prepare_refuses_symlink_in_place_of_component(self):
        real_parent = self.base / "real_parent"
        real_parent.mkdir(mode=0o700)
        os.symlink(real_parent, self.base / "treeguard")

        self.assertReason("REGISTRY_DIR_SYMLINK", prepare_registry_dir, self.registry_dir, base_dir=self.base)

    def test_prepare_refuses_non_directory_component_or_target(self):
        (self.base / "treeguard").write_text("not a dir", encoding="utf-8")
        self.assertReason("REGISTRY_DIR_NOT_DIRECTORY", prepare_registry_dir, self.registry_dir, base_dir=self.base)

    def test_prepare_refuses_group_or_other_permissions(self):
        (self.base / "treeguard").mkdir(mode=0o700)
        self.registry_dir.mkdir(mode=0o700)
        os.chmod(self.registry_dir, 0o740)
        self.assertReason("REGISTRY_DIR_INSECURE_PERMISSIONS", prepare_registry_dir, self.registry_dir, base_dir=self.base)

        os.chmod(self.registry_dir, 0o705)
        self.assertReason("REGISTRY_DIR_INSECURE_PERMISSIONS", prepare_registry_dir, self.registry_dir, base_dir=self.base)

    def test_prepare_refuses_untrusted_owner(self):
        (self.base / "treeguard").mkdir(mode=0o700)
        self.registry_dir.mkdir(mode=0o700)
        real_lstat = os.lstat(self.registry_dir)
        fake_stat = os.stat_result(
            (
                real_lstat.st_mode,
                real_lstat.st_ino,
                real_lstat.st_dev,
                real_lstat.st_nlink,
                os.geteuid() + 1,
                real_lstat.st_gid,
                real_lstat.st_size,
                real_lstat.st_atime,
                real_lstat.st_mtime,
                real_lstat.st_ctime,
            )
        )
        with patch("treeguard.registry_io.os.lstat", side_effect=[os.lstat(self.base), os.lstat(self.base / "treeguard"), fake_stat]):
            self.assertReason("REGISTRY_DIR_UNTRUSTED_OWNER", prepare_registry_dir, self.registry_dir, base_dir=self.base)

    def test_prepare_refuses_path_outside_base(self):
        outside = self.base.parent / "outside_registry"
        self.assertReason("REGISTRY_PATH_OUTSIDE_BASE", prepare_registry_dir, outside, base_dir=self.base)

    def test_write_and_read_record_atomic_and_mode_0600(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        payload = {"schema_version": 1, "record_id": "rec-1", "status": "active"}

        written_path = write_record(self.registry_dir, "entry.json", payload)
        self.assertEqual(written_path, self.registry_dir / "entry.json")
        self.assertEqual(stat.S_IMODE(os.lstat(written_path).st_mode), 0o600)

        loaded = read_record(
            self.registry_dir,
            "entry.json",
            expected_schema_version=1,
            allowed_fields={"record_id", "status"},
        )
        self.assertEqual(loaded, payload)

    def test_interrupted_write_preserves_existing_record(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        original = {"schema_version": 1, "record_id": "rec-1", "status": "old"}
        updated = {"schema_version": 1, "record_id": "rec-1", "status": "new"}
        write_record(self.registry_dir, "entry.json", original)

        with patch("treeguard.registry_io.os.replace", side_effect=RuntimeError("interrupted before rename")):
            with self.assertRaises(RuntimeError):
                write_record(self.registry_dir, "entry.json", updated)

        loaded = read_record(
            self.registry_dir,
            "entry.json",
            expected_schema_version=1,
            allowed_fields={"record_id", "status"},
        )
        self.assertEqual(loaded, original)
        leftover_tmps = [p for p in self.registry_dir.iterdir() if p.name.startswith(".tmp.")]
        self.assertEqual(leftover_tmps, [])

    def test_invalid_filenames_refused(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        record = {"schema_version": 1}
        for bad_name in ("", ".", "..", ".hidden", "sub/file.json", "sub\\file.json", "bad\x00name"):
            with self.subTest(bad_name=bad_name):
                self.assertReason("REGISTRY_INVALID_FILENAME", write_record, self.registry_dir, bad_name, record)
                self.assertReason(
                    "REGISTRY_INVALID_FILENAME",
                    read_record,
                    self.registry_dir,
                    bad_name,
                    expected_schema_version=1,
                    allowed_fields=set(),
                )

    def test_write_refuses_non_object(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        self.assertReason("REGISTRY_RECORD_NOT_OBJECT", write_record, self.registry_dir, "entry.json", ["not", "object"])

    def test_read_refuses_symlink_record(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        real_file = self.base / "real.json"
        real_file.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        os.chmod(real_file, 0o600)
        os.symlink(real_file, self.registry_dir / "link.json")

        self.assertReason(
            "REGISTRY_RECORD_SYMLINK",
            read_record,
            self.registry_dir,
            "link.json",
            expected_schema_version=1,
            allowed_fields=set(),
        )

    def test_read_refuses_non_regular_file(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        (self.registry_dir / "subdir").mkdir(mode=0o700)
        self.assertReason(
            "REGISTRY_RECORD_NOT_REGULAR_FILE",
            read_record,
            self.registry_dir,
            "subdir",
            expected_schema_version=1,
            allowed_fields=set(),
        )

    def test_read_refuses_group_readable_or_world_writable_record(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        record_path = write_record(self.registry_dir, "entry.json", {"schema_version": 1})
        for mode in (0o640, 0o620, 0o604):
            with self.subTest(mode=oct(mode)):
                os.chmod(record_path, mode)
                self.assertReason(
                    "REGISTRY_RECORD_INSECURE_PERMISSIONS",
                    read_record,
                    self.registry_dir,
                    "entry.json",
                    expected_schema_version=1,
                    allowed_fields=set(),
                )

    def test_read_refuses_untrusted_record_owner(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        record_path = write_record(self.registry_dir, "entry.json", {"schema_version": 1})
        real_lstat = os.lstat(record_path)
        fake_stat = os.stat_result(
            (
                real_lstat.st_mode,
                real_lstat.st_ino,
                real_lstat.st_dev,
                real_lstat.st_nlink,
                os.geteuid() + 1,
                real_lstat.st_gid,
                real_lstat.st_size,
                real_lstat.st_atime,
                real_lstat.st_mtime,
                real_lstat.st_ctime,
            )
        )
        with patch("treeguard.registry_io.os.lstat", side_effect=[os.lstat(self.registry_dir), fake_stat]):
            self.assertReason(
                "REGISTRY_RECORD_UNTRUSTED_OWNER",
                read_record,
                self.registry_dir,
                "entry.json",
                expected_schema_version=1,
                allowed_fields=set(),
            )

    def test_read_refuses_invalid_json_and_non_object(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        bad_json = self.registry_dir / "bad.json"
        bad_json.write_text("{not valid json", encoding="utf-8")
        os.chmod(bad_json, 0o600)
        self.assertReason(
            "REGISTRY_RECORD_INVALID_JSON",
            read_record,
            self.registry_dir,
            "bad.json",
            expected_schema_version=1,
            allowed_fields=set(),
        )

        array_json = self.registry_dir / "array.json"
        array_json.write_text("[1, 2, 3]", encoding="utf-8")
        os.chmod(array_json, 0o600)
        self.assertReason(
            "REGISTRY_RECORD_NOT_OBJECT",
            read_record,
            self.registry_dir,
            "array.json",
            expected_schema_version=1,
            allowed_fields=set(),
        )

    def test_read_refuses_missing_or_mismatched_schema_version(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        write_record(self.registry_dir, "missing_ver.json", {"record_id": "rec-1"})
        self.assertReason(
            "REGISTRY_RECORD_MISSING_SCHEMA_VERSION",
            read_record,
            self.registry_dir,
            "missing_ver.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
        )

        write_record(self.registry_dir, "wrong_ver.json", {"schema_version": 2, "record_id": "rec-1"})
        self.assertReason(
            "REGISTRY_RECORD_SCHEMA_VERSION_MISMATCH",
            read_record,
            self.registry_dir,
            "wrong_ver.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
        )

        write_record(self.registry_dir, "bool_ver.json", {"schema_version": True, "record_id": "rec-1"})
        self.assertReason(
            "REGISTRY_RECORD_SCHEMA_VERSION_MISMATCH",
            read_record,
            self.registry_dir,
            "bool_ver.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
        )

    def test_read_refuses_unknown_field(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        write_record(
            self.registry_dir,
            "extra.json",
            {"schema_version": 1, "record_id": "rec-1", "unexpected": "value"},
        )
        self.assertReason(
            "REGISTRY_RECORD_UNKNOWN_FIELD",
            read_record,
            self.registry_dir,
            "extra.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
        )


if __name__ == "__main__":
    unittest.main()
