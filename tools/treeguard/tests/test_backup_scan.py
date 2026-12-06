"""Standard-library tests for treeguard.backup_scan (Issue #2787 B1)."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

TREEGUARD_ROOT = Path(__file__).resolve().parents[1]
if str(TREEGUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(TREEGUARD_ROOT))

from treeguard import backup_scan  # noqa: E402


def _fake_stat_result(mode_bits: int) -> os.stat_result:
    """Build a minimal os.stat_result with the requested st_mode bits."""
    return os.stat_result((mode_bits | 0o600, 1, 1, 1, 0, 0, 0, 0, 0, 0))


class BackupScanTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_path = Path(tmp.name)
        self.root = self.tmp_path / "worktree"
        self.outside = self.tmp_path / "outside"
        self.root.mkdir()
        self.outside.mkdir()

    def _touch(self, base: Path, rel: str) -> Path:
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
        return target

    def test_regular_files_are_archivable(self) -> None:
        self._touch(self.root, "README.md")
        self._touch(self.root, "src/app.py")

        results = backup_scan.screen_archive_paths(
            self.root, ["README.md", "src/app.py"]
        )
        self.assertEqual(len(results), 2)
        for res in results:
            self.assertTrue(res.archivable)
            self.assertIsNone(res.reason)

    def test_symlinks_refused_without_following(self) -> None:
        real_file = self._touch(self.root, "real.txt")
        (self.root / "link_to_file").symlink_to(real_file)
        (self.root / "broken_link").symlink_to(self.root / "does_not_exist")
        (self.root / "subdir").mkdir()
        (self.root / "link_to_dir").symlink_to(self.root / "subdir")

        results = backup_scan.screen_archive_paths(
            self.root, ["link_to_file", "broken_link", "link_to_dir"]
        )
        for res in results:
            self.assertFalse(res.archivable)
            self.assertEqual(res.reason, backup_scan.REASON_SYMLINK)

    def test_fifo_and_socket_refused(self) -> None:
        fifo_path = self.root / "pipe.fifo"
        os.mkfifo(fifo_path)

        fifo_res = backup_scan.screen_archive_paths(self.root, ["pipe.fifo"])[0]
        self.assertFalse(fifo_res.archivable)
        self.assertEqual(fifo_res.reason, backup_scan.REASON_FIFO_OR_SOCKET)

        self._touch(self.root, "sock.placeholder")
        with mock.patch(
            "os.lstat", return_value=_fake_stat_result(stat.S_IFSOCK)
        ):
            sock_res = backup_scan.screen_archive_paths(
                self.root, ["sock.placeholder"]
            )[0]
        self.assertFalse(sock_res.archivable)
        self.assertEqual(sock_res.reason, backup_scan.REASON_FIFO_OR_SOCKET)

    def test_device_refused(self) -> None:
        self._touch(self.root, "dev.placeholder")
        for mode in (stat.S_IFCHR, stat.S_IFBLK):
            with self.subTest(mode=mode), mock.patch(
                "os.lstat", return_value=_fake_stat_result(mode)
            ):
                res = backup_scan.screen_archive_paths(
                    self.root, ["dev.placeholder"]
                )[0]
                self.assertFalse(res.archivable)
                self.assertEqual(res.reason, backup_scan.REASON_DEVICE)

    def test_other_non_regular_file_refused(self) -> None:
        (self.root / "adir").mkdir()
        results = backup_scan.screen_archive_paths(self.root, ["adir", "."])
        for res in results:
            self.assertFalse(res.archivable)
            self.assertEqual(res.reason, backup_scan.REASON_NON_REGULAR_FILE)

    def test_missing_path_refused(self) -> None:
        results = backup_scan.screen_archive_paths(
            self.root, ["missing.txt", "no_such_dir/file.txt"]
        )
        for res in results:
            self.assertFalse(res.archivable)
            self.assertEqual(res.reason, backup_scan.REASON_MISSING)

    def test_paths_leaving_root_refused(self) -> None:
        outside_file = self._touch(self.outside, "secret.txt")
        (self.root / "escape_dir").symlink_to(self.outside)

        candidates = [
            str(outside_file),
            "../outside/secret.txt",
            "sub/../../outside/secret.txt",
            "escape_dir/secret.txt",
            "escape_dir/missing_outside.txt",
        ]
        results = backup_scan.screen_archive_paths(self.root, candidates)
        for res in results:
            with self.subTest(path=res.path):
                self.assertFalse(res.archivable)
                self.assertEqual(res.reason, backup_scan.REASON_PATH_OUTSIDE_ROOT)

    def test_file_contents_never_read(self) -> None:
        self._touch(self.root, "data.txt")
        with mock.patch("builtins.open", side_effect=AssertionError("must not open")):
            scan = backup_scan.scan_backup_paths(self.root, ["data.txt"])
        self.assertTrue(scan.ok)
        self.assertEqual(scan.archivable, ("data.txt",))

    def test_credential_rule_set_and_examples(self) -> None:
        self.assertIsInstance(backup_scan.CREDENTIAL_PATH_RULES, tuple)
        self.assertGreaterEqual(len(backup_scan.CREDENTIAL_PATH_RULES), 4)

        credential_examples = [
            ".env",
            "nested/.env",
            ".env.local",
            "deploy/.env.production",
            "server.pem",
            "certs/ca.pem",
            "id_rsa",
            "keys/id_ed25519",
        ]
        for path in credential_examples:
            with self.subTest(path=path):
                self.assertTrue(backup_scan.is_credential_path(path))

        non_credentials = [
            "README.md",
            "src/main.py",
            "docs/env.txt",
            "notes/my_id_rsa_doc.txt",
        ]
        for path in non_credentials:
            with self.subTest(path=path):
                self.assertFalse(backup_scan.is_credential_path(path))

    def test_scan_refuses_unexcluded_credential_paths(self) -> None:
        self._touch(self.root, "app.py")
        cred_paths = [
            ".env",
            "sub/.env.local",
            "certs/server.pem",
            "keys/id_rsa",
            "keys/id_ed25519",
        ]
        for rel in cred_paths:
            self._touch(self.root, rel)

        result = backup_scan.scan_backup_paths(
            self.root, ["app.py"] + cred_paths, exclusions=()
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, backup_scan.REASON_CREDENTIAL_PATH)
        self.assertEqual(result.archivable, ("app.py",))
        self.assertEqual(result.excluded, ())
        self.assertEqual([r.path for r in result.refused], cred_paths)
        for refusal in result.refused:
            self.assertEqual(refusal.reason, backup_scan.REASON_CREDENTIAL_PATH)

    def test_scan_explicit_exclusions_reported_and_not_archived(self) -> None:
        self._touch(self.root, "app.py")
        self._touch(self.root, ".env")
        self._touch(self.root, "keys/id_ed25519")

        result = backup_scan.scan_backup_paths(
            self.root,
            ["app.py", ".env", "keys/id_ed25519"],
            exclusions={".env", "keys/id_ed25519"},
        )
        self.assertTrue(result.ok)
        self.assertIsNone(result.reason)
        self.assertEqual(result.archivable, ("app.py",))
        self.assertEqual(result.excluded, (".env", "keys/id_ed25519"))
        self.assertEqual(result.refused, ())

    def test_scan_refuses_symlink_even_if_in_exclusions(self) -> None:
        target = self._touch(self.root, "regular.txt")
        (self.root / ".env").symlink_to(target)

        result = backup_scan.scan_backup_paths(
            self.root, [".env", "regular.txt"], exclusions={".env"}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, backup_scan.REASON_SYMLINK)
        self.assertEqual(result.archivable, ("regular.txt",))
        self.assertEqual(result.excluded, ())
        self.assertEqual(
            result.refused,
            (backup_scan.PathRefusal(path=".env", reason=backup_scan.REASON_SYMLINK),),
        )

    def test_reasons_are_uppercase_and_exception_carries_reason(self) -> None:
        err = backup_scan.BackupScanError(backup_scan.REASON_MISSING, "missing")
        self.assertEqual(err.reason, backup_scan.REASON_MISSING)

        for attr in dir(backup_scan):
            if attr.startswith("REASON_"):
                val = getattr(backup_scan, attr)
                self.assertEqual(val, val.upper())

    @unittest.skipUnless(os.name == "posix", "POSIX backslash filename semantics")
    def test_posix_backslash_filename_preserves_native_semantics(self) -> None:
        regular = self._touch(self.root, "a/b")
        (self.root / "a\\b").symlink_to(regular)

        screened = backup_scan.screen_archive_paths(self.root, ["a\\b"])
        self.assertEqual(len(screened), 1)
        self.assertFalse(screened[0].archivable)
        self.assertEqual(screened[0].reason, backup_scan.REASON_SYMLINK)

        scan = backup_scan.scan_backup_paths(self.root, ["a\\b"])
        self.assertFalse(scan.ok)
        self.assertEqual(scan.reason, backup_scan.REASON_SYMLINK)
        self.assertEqual(scan.archivable, ())
        self.assertEqual(
            scan.refused,
            (backup_scan.PathRefusal(path="a\\b", reason=backup_scan.REASON_SYMLINK),),
        )

    def test_nul_byte_and_empty_path_return_invalid_path(self) -> None:
        bad_paths = ["", "\x00", "bad\x00path", "sub/bad\x00path"]
        screened = backup_scan.screen_archive_paths(self.root, bad_paths)
        self.assertEqual(len(screened), len(bad_paths))
        for res in screened:
            with self.subTest(path=res.path):
                self.assertFalse(res.archivable)
                self.assertEqual(res.reason, backup_scan.REASON_INVALID_PATH)

        scan = backup_scan.scan_backup_paths(self.root, ["bad\x00path"])
        self.assertFalse(scan.ok)
        self.assertEqual(scan.reason, backup_scan.REASON_INVALID_PATH)
        self.assertEqual(scan.archivable, ())
        self.assertEqual(
            scan.refused,
            (
                backup_scan.PathRefusal(
                    path="bad\x00path", reason=backup_scan.REASON_INVALID_PATH
                ),
            ),
        )


if __name__ == "__main__":
    unittest.main()
