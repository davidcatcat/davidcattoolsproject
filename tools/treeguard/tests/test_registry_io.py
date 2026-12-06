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

    def test_prepare_without_base_validates_parent_components(self):
        real_parent = self.base / "real_parent"
        real_parent.mkdir(mode=0o700)
        os.symlink(real_parent, self.base / "treeguard")

        self.assertReason("REGISTRY_DIR_SYMLINK", prepare_registry_dir, self.registry_dir)
        self.assertFalse((real_parent / "registry").exists())

        os.unlink(self.base / "treeguard")
        (self.base / "treeguard").mkdir(mode=0o700)
        prepared = prepare_registry_dir(self.registry_dir)
        self.assertEqual(prepared, self.registry_dir)
        self.assertEqual(stat.S_IMODE(os.lstat(self.registry_dir).st_mode), 0o700)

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

    @staticmethod
    def _stat_with_uid(real_st, uid):
        return os.stat_result(
            (
                real_st.st_mode,
                real_st.st_ino,
                real_st.st_dev,
                real_st.st_nlink,
                uid,
                real_st.st_gid,
                real_st.st_size,
                real_st.st_atime,
                real_st.st_mtime,
                real_st.st_ctime,
            )
        )

    def test_prepare_refuses_untrusted_owner(self):
        (self.base / "treeguard").mkdir(mode=0o700)
        self.registry_dir.mkdir(mode=0o700)
        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if path == "registry":
                return self._stat_with_uid(st, os.geteuid() + 1)
            return st

        with patch("treeguard.registry_io.os.stat", side_effect=fake_stat):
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
        write_record(self.registry_dir, "entry.json", {"schema_version": 1})
        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if path == "entry.json":
                return self._stat_with_uid(st, os.geteuid() + 1)
            return st

        with patch("treeguard.registry_io.os.stat", side_effect=fake_stat):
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

        write_record(self.registry_dir, "float_ver.json", {"schema_version": 1.0, "record_id": "rec-1"})
        self.assertReason(
            "REGISTRY_RECORD_SCHEMA_VERSION_MISMATCH",
            read_record,
            self.registry_dir,
            "float_ver.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
        )

        write_record(self.registry_dir, "str_ver.json", {"schema_version": "1", "record_id": "rec-1"})
        self.assertReason(
            "REGISTRY_RECORD_SCHEMA_VERSION_MISMATCH",
            read_record,
            self.registry_dir,
            "str_ver.json",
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

    def test_read_refuses_nonstandard_json_constants(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        for bad_literal in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(bad_literal=bad_literal):
                bad_file = self.registry_dir / "const.json"
                bad_file.write_text(f'{{"schema_version": 1, "value": {bad_literal}}}', encoding="utf-8")
                os.chmod(bad_file, 0o600)
                self.assertReason(
                    "REGISTRY_RECORD_INVALID_JSON",
                    read_record,
                    self.registry_dir,
                    "const.json",
                    expected_schema_version=1,
                    allowed_fields={"value"},
                )

    def test_write_refuses_existing_directory_at_target_name(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        (self.registry_dir / "subdir").mkdir(mode=0o700)
        self.assertReason(
            "REGISTRY_RECORD_NOT_REGULAR_FILE",
            write_record,
            self.registry_dir,
            "subdir",
            {"schema_version": 1},
        )
        leftover_tmps = [p for p in self.registry_dir.iterdir() if p.name.startswith(".tmp.")]
        self.assertEqual(leftover_tmps, [])

    def test_prepare_anchors_to_verified_dir_fd_against_parent_swap(self):
        parent = self.base / "treeguard"
        parent.mkdir(mode=0o700)
        moved_parent = self.base / "treeguard_moved"
        outside = self.base / "outside_dir"
        outside.mkdir(mode=0o700)

        real_mkdir = os.mkdir
        swapped = False

        def swap_before_mkdir(path, *args, **kwargs):
            nonlocal swapped
            if not swapped and path == "registry":
                swapped = True
                os.rename(parent, moved_parent)
                os.symlink(outside, parent)
            return real_mkdir(path, *args, **kwargs)

        with patch("treeguard.registry_io.os.mkdir", side_effect=swap_before_mkdir):
            prepare_registry_dir(self.registry_dir, base_dir=self.base)

        self.assertTrue(swapped)
        self.assertTrue((moved_parent / "registry").is_dir())
        self.assertFalse((outside / "registry").exists())

    def test_write_and_read_anchor_to_verified_dir_fd_against_parent_swap(self):
        prepare_registry_dir(self.registry_dir, base_dir=self.base)
        moved_dir = self.base / "registry_moved"
        outside = self.base / "outside_registry"
        outside.mkdir(mode=0o700)

        real_replace = os.replace
        write_swapped = False

        def swap_before_replace(src, dst, *args, **kwargs):
            nonlocal write_swapped
            if not write_swapped and dst == "entry.json":
                write_swapped = True
                os.rename(self.registry_dir, moved_dir)
                os.symlink(outside, self.registry_dir)
            return real_replace(src, dst, *args, **kwargs)

        payload = {"schema_version": 1, "record_id": "anchored"}
        with patch("treeguard.registry_io.os.replace", side_effect=swap_before_replace):
            write_record(self.registry_dir, "entry.json", payload)

        self.assertTrue(write_swapped)
        self.assertTrue((moved_dir / "entry.json").is_file())
        self.assertFalse((outside / "entry.json").exists())

        # Reset directory layout for read path-swap test.
        os.unlink(self.registry_dir)
        os.rename(moved_dir, self.registry_dir)
        outside_record = outside / "entry.json"
        outside_record.write_text(json.dumps({"schema_version": 1, "record_id": "redirected"}), encoding="utf-8")
        os.chmod(outside_record, 0o600)

        real_stat = os.stat
        read_swapped = False

        def swap_before_record_stat(path, *args, **kwargs):
            nonlocal read_swapped
            if not read_swapped and path == "entry.json":
                read_swapped = True
                os.rename(self.registry_dir, moved_dir)
                os.symlink(outside, self.registry_dir)
            return real_stat(path, *args, **kwargs)

        with patch("treeguard.registry_io.os.stat", side_effect=swap_before_record_stat):
            loaded = read_record(
                self.registry_dir,
                "entry.json",
                expected_schema_version=1,
                allowed_fields={"record_id"},
            )

        self.assertTrue(read_swapped)
        self.assertEqual(loaded, payload)

    def test_write_and_read_refuse_symlink_in_parent_component(self):
        real_parent = self.base / "real_parent"
        real_parent.mkdir(mode=0o700)
        real_registry = real_parent / "registry"
        real_registry.mkdir(mode=0o700)
        existing_record = real_registry / "entry.json"
        existing_record.write_text(json.dumps({"schema_version": 1, "record_id": "real"}), encoding="utf-8")
        os.chmod(existing_record, 0o600)

        os.symlink(real_parent, self.base / "treeguard")

        self.assertReason(
            "REGISTRY_DIR_SYMLINK",
            write_record,
            self.registry_dir,
            "new.json",
            {"schema_version": 1, "record_id": "new"},
        )
        self.assertFalse((real_registry / "new.json").exists())

        self.assertReason(
            "REGISTRY_DIR_SYMLINK",
            read_record,
            self.registry_dir,
            "entry.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
        )

    def test_write_and_read_refuse_symlink_registry_dir(self):
        (self.base / "treeguard").mkdir(mode=0o700)
        real_registry = self.base / "real_registry"
        real_registry.mkdir(mode=0o700)
        existing_record = real_registry / "entry.json"
        existing_record.write_text(json.dumps({"schema_version": 1, "record_id": "real"}), encoding="utf-8")
        os.chmod(existing_record, 0o600)

        os.symlink(real_registry, self.registry_dir)

        self.assertReason(
            "REGISTRY_DIR_SYMLINK",
            write_record,
            self.registry_dir,
            "new.json",
            {"schema_version": 1, "record_id": "new"},
        )
        self.assertFalse((real_registry / "new.json").exists())

        self.assertReason(
            "REGISTRY_DIR_SYMLINK",
            read_record,
            self.registry_dir,
            "entry.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
        )

    def test_cancelled_symlink_component_refused_for_prepare_write_and_read(self):
        real_dir = self.base / "real_dir"
        real_dir.mkdir(mode=0o700)
        os.symlink(real_dir, self.base / "link")

        abs_cancelled = self.base / "link" / ".." / "registry"
        rel_cancelled = Path("link/../registry")
        real_registry = self.base / "registry"

        old_cwd = os.getcwd()
        os.chdir(self.base)
        self.addCleanup(os.chdir, old_cwd)

        for candidate in (abs_cancelled, rel_cancelled):
            for base_arg in (self.base, None):
                with self.subTest(op="prepare", candidate=str(candidate), base_dir=base_arg):
                    self.assertReason(
                        "REGISTRY_DIR_SYMLINK",
                        prepare_registry_dir,
                        candidate,
                        base_dir=base_arg,
                    )
                    self.assertFalse(real_registry.exists())

        prepare_registry_dir(real_registry, base_dir=self.base)
        original = {"schema_version": 1, "record_id": "seed"}
        record_path = write_record(real_registry, "entry.json", original, base_dir=self.base)
        original_bytes = record_path.read_bytes()

        for candidate in (abs_cancelled, rel_cancelled):
            for base_arg in (self.base, None):
                with self.subTest(op="write", candidate=str(candidate), base_dir=base_arg):
                    self.assertReason(
                        "REGISTRY_DIR_SYMLINK",
                        write_record,
                        candidate,
                        "entry.json",
                        {"schema_version": 1, "record_id": "overwrite"},
                        base_dir=base_arg,
                    )
                    self.assertEqual(record_path.read_bytes(), original_bytes)
                    self.assertEqual(
                        [p for p in real_registry.iterdir() if p.name.startswith(".tmp.")],
                        [],
                    )
                with self.subTest(op="read", candidate=str(candidate), base_dir=base_arg):
                    self.assertReason(
                        "REGISTRY_DIR_SYMLINK",
                        read_record,
                        candidate,
                        "entry.json",
                        expected_schema_version=1,
                        allowed_fields={"record_id"},
                        base_dir=base_arg,
                    )

    def test_genuine_parent_dotdot_and_base_escape_and_base_cancelled_symlink(self):
        real_dir = self.base / "real_dir"
        real_dir.mkdir(mode=0o700)
        os.symlink(real_dir, self.base / "link")

        genuine_cancelled = self.base / "real_dir" / ".." / "registry"
        real_registry = self.base / "registry"

        for base_arg in (self.base, None):
            with self.subTest(base_dir=base_arg):
                prepared = prepare_registry_dir(genuine_cancelled, base_dir=base_arg)
                self.assertEqual(prepared, real_registry)

        payload = {"schema_version": 1, "record_id": "ok"}
        written = write_record(genuine_cancelled, "entry.json", payload, base_dir=self.base)
        self.assertEqual(written, real_registry / "entry.json")
        loaded = read_record(
            genuine_cancelled,
            "entry.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
            base_dir=self.base,
        )
        self.assertEqual(loaded, payload)

        # Escaping base_dir via .. is refused even if it re-enters base_dir.
        for escaped in (
            self.base / "real_dir" / ".." / ".." / "outside",
            self.base / ".." / self.base.name / "registry",
        ):
            with self.subTest(escaped=str(escaped)):
                self.assertReason(
                    "REGISTRY_PATH_OUTSIDE_BASE",
                    prepare_registry_dir,
                    escaped,
                    base_dir=self.base,
                )
                self.assertReason(
                    "REGISTRY_PATH_OUTSIDE_BASE",
                    write_record,
                    escaped,
                    "entry.json",
                    payload,
                    base_dir=self.base,
                )
                self.assertReason(
                    "REGISTRY_PATH_OUTSIDE_BASE",
                    read_record,
                    escaped,
                    "entry.json",
                    expected_schema_version=1,
                    allowed_fields={"record_id"},
                    base_dir=self.base,
                )

        # Cancelled symlink in base_dir itself is also refused.
        real_base = self.base / "real_base"
        real_base.mkdir(mode=0o700)
        cancelled_base = self.base / "link" / ".." / "real_base"
        self.assertReason(
            "REGISTRY_BASE_SYMLINK",
            prepare_registry_dir,
            real_base / "registry",
            base_dir=cancelled_base,
        )
        self.assertReason(
            "REGISTRY_BASE_SYMLINK",
            write_record,
            real_base / "registry",
            "entry.json",
            payload,
            base_dir=cancelled_base,
        )
        self.assertReason(
            "REGISTRY_BASE_SYMLINK",
            read_record,
            real_base / "registry",
            "entry.json",
            expected_schema_version=1,
            allowed_fields={"record_id"},
            base_dir=cancelled_base,
        )


if __name__ == "__main__":
    unittest.main()
