"""#2793 O6 tests for llmtool.manual_acceptance_store using a temporary HOME."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from llmtool import manual_acceptance_store as store
from llmtool.merge_gate_decision import HumanAcceptance


PROJECT = "sample-project"
OTHER_PROJECT = "other-project"
HEAD = "a" * 40
OTHER_HEAD = "b" * 40


class ManualAcceptanceStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="llmtool-accept-home-")
        self.addCleanup(self._tmpdir.cleanup)
        self.home = self._tmpdir.name
        env_patch = patch.dict(os.environ, {"HOME": self.home}, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _assert_refusal(self, expected_code, fn, *args, forbidden=(), **kwargs):
        with self.assertRaises(store.ManualAcceptanceStoreError) as caught:
            fn(*args, **kwargs)
        exc = caught.exception
        self.assertEqual(exc.code, expected_code)
        self.assertEqual(str(exc), expected_code)
        for item in forbidden:
            self.assertNotIn(item, str(exc))
        return exc

    def _ensure_private_dir_chain(self, leaf_dir: Path, private_count: int) -> None:
        dirs = []
        current = leaf_dir
        for _ in range(private_count):
            dirs.append(current)
            current = current.parent
        current.mkdir(parents=True, exist_ok=True)
        for directory in reversed(dirs):
            directory.mkdir(exist_ok=True)
            directory.chmod(0o700)

    def _write_private_target(self, target: Path, payload: bytes) -> None:
        self._ensure_private_dir_chain(target.parent, private_count=3)
        target.write_bytes(payload)
        target.chmod(0o600)

    def test_load_and_remove_when_absent_do_not_create_anything(self):
        self.assertIsNone(store.load_manual_acceptance(PROJECT, HEAD))
        store.remove_manual_acceptance(PROJECT, HEAD)
        self.assertFalse((Path(self.home) / ".config").exists())

    def test_save_load_remove_round_trip_and_owner_only_modes(self):
        record = HumanAcceptance(
            accepted=True,
            project=PROJECT,
            head=HEAD,
            authorized=True,
        )
        written_path = store.save_manual_acceptance(record)
        expected_path = (
            Path(self.home)
            / ".config"
            / "llmtool"
            / "acceptances"
            / PROJECT
            / f"{HEAD}.json"
        )
        self.assertEqual(written_path, expected_path)
        self.assertTrue(expected_path.is_file())

        for directory in (
            Path(self.home) / ".config" / "llmtool",
            Path(self.home) / ".config" / "llmtool" / "acceptances",
            Path(self.home) / ".config" / "llmtool" / "acceptances" / PROJECT,
        ):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(expected_path.stat().st_mode), 0o600)

        loaded = store.load_manual_acceptance(PROJECT, HEAD)
        self.assertEqual(loaded, record)

        store.remove_manual_acceptance(PROJECT, HEAD)
        self.assertFalse(expected_path.exists())
        self.assertIsNone(store.load_manual_acceptance(PROJECT, HEAD))
        # Second remove is a no-op.
        store.remove_manual_acceptance(PROJECT, HEAD)

    def test_save_rejects_unaccepted_unauthorized_or_invalid_records(self):
        bad_records = (
            (
                store.MANUAL_ACCEPTANCE_NOT_ACCEPTED,
                HumanAcceptance(
                    accepted=False,
                    project=PROJECT,
                    head=HEAD,
                    authorized=True,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_UNAUTHORIZED,
                HumanAcceptance(
                    accepted=True,
                    project=PROJECT,
                    head=HEAD,
                    authorized=False,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_RECORD_INVALID,
                {
                    "accepted": True,
                    "project": PROJECT,
                    "head": HEAD,
                    "authorized": True,
                },
            ),
            (
                store.MANUAL_ACCEPTANCE_PROJECT_INVALID,
                HumanAcceptance(
                    accepted=True,
                    project="../bad",
                    head=HEAD,
                    authorized=True,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_HEAD_INVALID,
                HumanAcceptance(
                    accepted=True,
                    project=PROJECT,
                    head="A" * 40,
                    authorized=True,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_HEAD_INVALID,
                HumanAcceptance(
                    accepted=True,
                    project=PROJECT,
                    head="a" * 39,
                    authorized=True,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_HEAD_INVALID,
                HumanAcceptance(
                    accepted=True,
                    project=PROJECT,
                    head="a" * 41,
                    authorized=True,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_HEAD_INVALID,
                HumanAcceptance(
                    accepted=True,
                    project=PROJECT,
                    head="a" * 12,
                    authorized=True,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_HEAD_INVALID,
                HumanAcceptance(
                    accepted=True,
                    project=PROJECT,
                    head=HEAD + "\n",
                    authorized=True,
                ),
            ),
            (
                store.MANUAL_ACCEPTANCE_HEAD_INVALID,
                HumanAcceptance(
                    accepted=True,
                    project=PROJECT,
                    head=None,
                    authorized=True,
                ),
            ),
        )
        for code, bad_record in bad_records:
            with self.subTest(code=code, bad_record=bad_record):
                self._assert_refusal(
                    code,
                    store.save_manual_acceptance,
                    bad_record,
                    forbidden=(PROJECT, HEAD, "../bad", "A" * 40),
                )
        self.assertFalse((Path(self.home) / ".config").exists())

    def test_load_refuses_symlinked_file_and_symlinked_directory(self):
        record = HumanAcceptance(
            accepted=True,
            project=PROJECT,
            head=HEAD,
            authorized=True,
        )
        target = store.save_manual_acceptance(record)
        decoy = Path(self.home) / "decoy.json"
        decoy.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
        target.unlink()
        target.symlink_to(decoy)

        self._assert_refusal(
            store.MANUAL_ACCEPTANCE_SYMLINK,
            store.load_manual_acceptance,
            PROJECT,
            HEAD,
            forbidden=(PROJECT, HEAD, str(target)),
        )
        self._assert_refusal(
            store.MANUAL_ACCEPTANCE_SYMLINK,
            store.remove_manual_acceptance,
            PROJECT,
            HEAD,
            forbidden=(PROJECT, HEAD, str(target)),
        )
        # Symlink itself was not deleted by remove.
        self.assertTrue(target.is_symlink())

        # Symlinked project directory is also refused.
        project_dir = target.parent
        target.unlink()
        project_dir.rmdir()
        real_dir = Path(self.home) / "real-dir"
        real_dir.mkdir(mode=0o700)
        (real_dir / f"{HEAD}.json").write_text(
            decoy.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        project_dir.symlink_to(real_dir)
        self._assert_refusal(
            store.MANUAL_ACCEPTANCE_SYMLINK,
            store.load_manual_acceptance,
            PROJECT,
            HEAD,
            forbidden=(PROJECT, HEAD),
        )

    def test_load_refuses_symlinked_directory_on_enotdir_and_regular_file_unsafe(self):
        target = store.acceptance_path(PROJECT, HEAD)
        project_dir = target.parent
        self._ensure_private_dir_chain(project_dir.parent, private_count=2)
        real_dir = Path(self.home) / "real-dir"
        real_dir.mkdir()
        real_dir.chmod(0o700)
        project_dir.symlink_to(real_dir)

        real_open = os.open

        def fake_open(path, flags, *args, **kwargs):
            if Path(path) == project_dir:
                raise OSError(errno.ENOTDIR, "Not a directory")
            return real_open(path, flags, *args, **kwargs)

        with patch("llmtool.manual_acceptance_store.os.open", side_effect=fake_open):
            self._assert_refusal(
                store.MANUAL_ACCEPTANCE_SYMLINK,
                store.load_manual_acceptance,
                PROJECT,
                HEAD,
                forbidden=(PROJECT, HEAD),
            )

        project_dir.unlink()
        project_dir.write_text("not a directory", encoding="utf-8")
        self._assert_refusal(
            store.MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE,
            store.load_manual_acceptance,
            PROJECT,
            HEAD,
            forbidden=(PROJECT, HEAD),
        )

    def test_load_refuses_oversized_file(self):
        target = store.acceptance_path(PROJECT, HEAD)
        oversized = json.dumps(
            {
                "project": PROJECT,
                "head": HEAD,
                "accepted": True,
                "authorized": True,
                "pad": "x" * (store.MAX_RECORD_BYTES + 128),
            }
        )
        self._write_private_target(target, oversized.encode("utf-8"))
        self._assert_refusal(
            store.MANUAL_ACCEPTANCE_OVERSIZED,
            store.load_manual_acceptance,
            PROJECT,
            HEAD,
            forbidden=(PROJECT, HEAD, "pad"),
        )

    def test_load_refuses_malformed_files(self):
        target = store.acceptance_path(PROJECT, HEAD)
        malformed_payloads = (
            b"\xff\xfe\xfd",
            b"{not-json",
            b"[]",
            json.dumps({"project": PROJECT, "head": HEAD, "accepted": True}).encode("utf-8"),
            json.dumps(
                {
                    "project": PROJECT,
                    "head": HEAD,
                    "accepted": True,
                    "authorized": True,
                    "extra": 1,
                }
            ).encode("utf-8"),
            json.dumps(
                {
                    "project": PROJECT,
                    "head": HEAD,
                    "accepted": 1,
                    "authorized": True,
                }
            ).encode("utf-8"),
            json.dumps(
                {
                    "project": PROJECT,
                    "head": HEAD,
                    "accepted": False,
                    "authorized": True,
                }
            ).encode("utf-8"),
            json.dumps(
                {
                    "project": PROJECT,
                    "head": HEAD,
                    "accepted": True,
                    "authorized": False,
                }
            ).encode("utf-8"),
        )
        for payload in malformed_payloads:
            with self.subTest(payload=payload):
                self._write_private_target(target, payload)
                self._assert_refusal(
                    store.MANUAL_ACCEPTANCE_MALFORMED,
                    store.load_manual_acceptance,
                    PROJECT,
                    HEAD,
                    forbidden=(PROJECT, HEAD, "extra"),
                )

    def test_load_refuses_mismatched_project_or_head(self):
        target = store.acceptance_path(PROJECT, HEAD)
        for bad_project, bad_head in (
            (OTHER_PROJECT, HEAD),
            (PROJECT, OTHER_HEAD),
        ):
            with self.subTest(bad_project=bad_project, bad_head=bad_head):
                self._write_private_target(
                    target,
                    json.dumps(
                        {
                            "project": bad_project,
                            "head": bad_head,
                            "accepted": True,
                            "authorized": True,
                        }
                    ).encode("utf-8"),
                )
                self._assert_refusal(
                    store.MANUAL_ACCEPTANCE_MISMATCHED,
                    store.load_manual_acceptance,
                    PROJECT,
                    HEAD,
                    forbidden=(PROJECT, OTHER_PROJECT, HEAD, OTHER_HEAD),
                )

    def test_relative_xdg_config_home_is_refused(self):
        with patch.dict(os.environ, {"HOME": self.home, "XDG_CONFIG_HOME": "relative/dir"}, clear=True):
            self._assert_refusal(
                store.MANUAL_ACCEPTANCE_CONFIG_DIR_INVALID,
                store.load_manual_acceptance,
                PROJECT,
                HEAD,
                forbidden=("relative/dir", PROJECT, HEAD),
            )

    def test_load_and_remove_refuse_non_private_storage_directories(self):
        record = HumanAcceptance(
            accepted=True,
            project=PROJECT,
            head=HEAD,
            authorized=True,
        )
        target = store.save_manual_acceptance(record)
        project_dir = target.parent
        acceptances_dir = project_dir.parent
        config_dir = acceptances_dir.parent

        for directory in (config_dir, acceptances_dir, project_dir):
            with self.subTest(directory=directory.name):
                directory.chmod(0o777)
                try:
                    self._assert_refusal(
                        store.MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE,
                        store.load_manual_acceptance,
                        PROJECT,
                        HEAD,
                        forbidden=(PROJECT, HEAD, str(directory)),
                    )
                    self._assert_refusal(
                        store.MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE,
                        store.remove_manual_acceptance,
                        PROJECT,
                        HEAD,
                        forbidden=(PROJECT, HEAD, str(directory)),
                    )
                    self.assertTrue(target.exists())
                finally:
                    directory.chmod(0o700)

    def test_load_refuses_non_private_or_non_owner_record_file(self):
        record = HumanAcceptance(
            accepted=True,
            project=PROJECT,
            head=HEAD,
            authorized=True,
        )
        target = store.save_manual_acceptance(record)
        target.chmod(0o644)
        self._assert_refusal(
            store.MANUAL_ACCEPTANCE_FILE_UNSAFE,
            store.load_manual_acceptance,
            PROJECT,
            HEAD,
            forbidden=(PROJECT, HEAD, str(target)),
        )

        target.chmod(0o600)
        real_fstat = os.fstat

        def fake_fstat(fd):
            st = real_fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return st
            return os.stat_result(
                (
                    st.st_mode,
                    st.st_ino,
                    st.st_dev,
                    st.st_nlink,
                    st.st_uid + 1,
                    st.st_gid,
                    st.st_size,
                    st.st_atime,
                    st.st_mtime,
                    st.st_ctime,
                )
            )

        with patch("llmtool.manual_acceptance_store.os.fstat", side_effect=fake_fstat):
            self._assert_refusal(
                store.MANUAL_ACCEPTANCE_FILE_UNSAFE,
                store.load_manual_acceptance,
                PROJECT,
                HEAD,
                forbidden=(PROJECT, HEAD, str(target)),
            )

    def test_remove_sanitizes_unlink_oserror(self):
        record = HumanAcceptance(
            accepted=True,
            project=PROJECT,
            head=HEAD,
            authorized=True,
        )
        target = store.save_manual_acceptance(record)
        project_dir = target.parent

        if os.geteuid() != 0:
            project_dir.chmod(0o500)
            self.addCleanup(project_dir.chmod, 0o700)
            self._assert_refusal(
                store.MANUAL_ACCEPTANCE_REMOVE_FAILED,
                store.remove_manual_acceptance,
                PROJECT,
                HEAD,
                forbidden=(PROJECT, HEAD, str(target)),
            )
            project_dir.chmod(0o700)

        with patch(
            "llmtool.manual_acceptance_store.os.unlink",
            side_effect=PermissionError(errno.EACCES, "Permission denied", str(target)),
        ):
            self._assert_refusal(
                store.MANUAL_ACCEPTANCE_REMOVE_FAILED,
                store.remove_manual_acceptance,
                PROJECT,
                HEAD,
                forbidden=(PROJECT, HEAD, str(target)),
            )


if __name__ == "__main__":
    unittest.main()
