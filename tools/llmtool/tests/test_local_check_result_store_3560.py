"""#3560 A13.2 tests for llmtool.local_check_result_store using a temporary HOME."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from llmtool import local_check_result_store as store
from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
    StreamDigest,
)

PROJECT = "sample-project"
OTHER_PROJECT = "other-project"
HEAD = "a" * 40
OTHER_HEAD = "b" * 40
CHECK = "unit tests"
OTHER_CHECK = "suite/lint"
MALFORMED_MARKER = "synthetic-malformed-content"


def _digest(letter: str, seen: int, read: int) -> StreamDigest:
    return StreamDigest(
        sha256=letter * 64,
        bytes_seen=seen,
        bytes_read=read,
        bytes_truncated=seen - read,
    )


def _result(
    status: str = STATUS_EXITED,
    exit_code: int | None = 0,
) -> LocalCheckResult:
    return LocalCheckResult(
        status=status,
        exit_code=exit_code,
        duration_seconds=0.25,
        stdout=_digest("a", 12, 10),
        stderr=_digest("b", 5, 5),
        execution_mode=LOCAL_EXECUTION_MODE,
    )


class LocalCheckResultStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="llmtool-result-home-")
        self.addCleanup(self._tmpdir.cleanup)
        self.home = Path(self._tmpdir.name)
        env_patch = patch.dict(os.environ, {"HOME": str(self.home)}, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _assert_refusal(self, expected_code, fn, *args, forbidden=(), **kwargs):
        with self.assertRaises(store.LocalCheckResultStoreError) as caught:
            fn(*args, **kwargs)
        exc = caught.exception
        self.assertEqual(exc.code, expected_code)
        self.assertEqual(str(exc), expected_code)
        self.assertEqual(exc.args, (expected_code,))
        for item in forbidden:
            self.assertNotIn(item, str(exc))
        return exc

    def _save_payload(self):
        target = store.save_local_check_result(
            PROJECT, HEAD, CHECK, _result()
        )
        return target, json.loads(target.read_text(encoding="utf-8"))

    def _write_private_target(self, target: Path, payload: bytes) -> None:
        target.write_bytes(payload)
        target.chmod(0o600)

    def _assert_refusal_without_io(self, expected_code, fn, *args):
        with patch.object(
            store.os, "open", side_effect=AssertionError("file touched")
        ), patch.object(
            store.os, "mkdir", side_effect=AssertionError("directory touched")
        ), patch.object(
            store.os, "listdir", side_effect=AssertionError("directory read")
        ), patch.object(
            store.os, "lstat", side_effect=AssertionError("entry inspected")
        ), patch(
            "builtins.open", side_effect=AssertionError("file touched")
        ):
            self._assert_refusal(expected_code, fn, *args)

    def test_saved_result_reads_back_equal_for_each_runner_status(self):
        cases = (
            (STATUS_EXITED, 0),
            (STATUS_TIMEOUT, None),
        )
        target = None
        for status, exit_code in cases:
            with self.subTest(status=status):
                result = _result(status, exit_code)
                target = store.save_local_check_result(
                    PROJECT, HEAD, CHECK, result
                )
                loaded = store.load_local_check_result(PROJECT, HEAD, CHECK)
                self.assertIs(type(loaded), LocalCheckResult)
                self.assertEqual(loaded, result)

        self.assertEqual(
            target, store.local_check_result_path(PROJECT, HEAD, CHECK)
        )
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        head_dir = target.parent
        for directory in (
            head_dir,
            head_dir.parent,
            head_dir.parent.parent,
            head_dir.parent.parent.parent,
        ):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)

    def test_another_head_check_or_project_has_no_result(self):
        store.save_local_check_result(PROJECT, HEAD, CHECK, _result())

        self.assertIsNone(
            store.load_local_check_result(PROJECT, OTHER_HEAD, CHECK)
        )
        self.assertIsNone(
            store.load_local_check_result(PROJECT, HEAD, OTHER_CHECK)
        )
        self.assertIsNone(
            store.load_local_check_result(OTHER_PROJECT, HEAD, CHECK)
        )

    def test_all_results_are_the_saved_names_and_empty_when_none_was_saved(self):
        self.assertEqual(store.load_local_check_results(PROJECT, HEAD), {})
        self.assertFalse((self.home / ".config").exists())

        first = _result()
        second = _result(STATUS_TIMEOUT, None)
        store.save_local_check_result(PROJECT, HEAD, CHECK, first)
        store.save_local_check_result(PROJECT, HEAD, OTHER_CHECK, second)

        self.assertEqual(
            store.load_local_check_results(PROJECT, HEAD),
            {CHECK: first, OTHER_CHECK: second},
        )
        self.assertEqual(
            store.load_local_check_results(PROJECT, OTHER_HEAD), {}
        )
        self.assertEqual(
            store.load_local_check_results(OTHER_PROJECT, HEAD), {}
        )

    def test_a_second_save_for_the_same_check_keeps_the_later_result(self):
        first = _result()
        later = _result(STATUS_TIMEOUT, None)
        target = store.save_local_check_result(PROJECT, HEAD, CHECK, first)
        store.save_local_check_result(PROJECT, HEAD, CHECK, later)

        self.assertEqual(
            store.load_local_check_result(PROJECT, HEAD, CHECK), later
        )
        self.assertEqual(
            store.load_local_check_results(PROJECT, HEAD), {CHECK: later}
        )
        self.assertEqual(
            [path.name for path in target.parent.iterdir()],
            [target.name],
        )

    def test_mismatched_malformed_and_oversized_records_are_refused(self):
        target, payload = self._save_payload()

        for field, value in (
            ("project", OTHER_PROJECT),
            ("head", OTHER_HEAD),
            ("check", OTHER_CHECK),
        ):
            with self.subTest(mismatch=field):
                changed = dict(payload)
                changed[field] = value
                self._write_private_target(
                    target, json.dumps(changed).encode("utf-8")
                )
                self._assert_refusal(
                    store.LOCAL_CHECK_RESULT_MISMATCHED,
                    store.load_local_check_result,
                    PROJECT,
                    HEAD,
                    CHECK,
                    forbidden=(
                        PROJECT,
                        HEAD,
                        CHECK,
                        OTHER_PROJECT,
                        OTHER_HEAD,
                        OTHER_CHECK,
                        str(self.home),
                    ),
                )

        def changed(**changes):
            value = json.loads(json.dumps(payload))
            for key, replacement in changes.items():
                if replacement is _MISSING:
                    value.pop(key)
                else:
                    value[key] = replacement
            return value

        malformed = (
            b"{not-json",
            b"[]",
            json.dumps(changed(status=_MISSING)).encode("utf-8"),
            json.dumps(changed(extra=1)).encode("utf-8"),
            json.dumps(changed(status="PENDING")).encode("utf-8"),
            json.dumps(changed(exit_code="0")).encode("utf-8"),
            json.dumps(changed(duration_seconds=-1)).encode("utf-8"),
            json.dumps(changed(stdout="not-a-digest")).encode("utf-8"),
            json.dumps(changed(stdout={
                "sha256": "0" * 63,
                "bytes_seen": 0,
                "bytes_read": 0,
                "bytes_truncated": 0,
            })).encode("utf-8"),
            json.dumps(changed(stderr={
                "sha256": "c" * 64,
                "bytes_seen": 5,
                "bytes_read": 4,
                "bytes_truncated": 0,
            })).encode("utf-8"),
        )
        for raw in malformed:
            with self.subTest(payload=raw[:40]):
                self._write_private_target(target, raw)
                self._assert_refusal(
                    store.LOCAL_CHECK_RESULT_MALFORMED,
                    store.load_local_check_result,
                    PROJECT,
                    HEAD,
                    CHECK,
                    forbidden=(PROJECT, HEAD, CHECK),
                )

        self._write_private_target(
            target, b"x" * (store.MAX_RECORD_BYTES + 1)
        )
        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_OVERSIZED,
            store.load_local_check_result,
            PROJECT,
            HEAD,
            CHECK,
            forbidden=(PROJECT, HEAD, CHECK),
        )

    def test_a_record_under_another_check_filename_is_refused_by_both_readers(
        self,
    ):
        target = store.save_local_check_result(PROJECT, HEAD, CHECK, _result())
        other_target = store.local_check_result_path(PROJECT, HEAD, OTHER_CHECK)
        os.replace(target, other_target)

        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_MISMATCHED,
            store.load_local_check_result,
            PROJECT,
            HEAD,
            OTHER_CHECK,
            forbidden=(PROJECT, HEAD, CHECK, OTHER_CHECK, str(other_target)),
        )
        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_MISMATCHED,
            store.load_local_check_results,
            PROJECT,
            HEAD,
            forbidden=(PROJECT, HEAD, CHECK, OTHER_CHECK, str(other_target)),
        )

    def test_symbolic_link_file_or_directory_is_refused(self):
        target, _payload = self._save_payload()
        decoy = self.home / "decoy.json"
        decoy.write_bytes(target.read_bytes())
        decoy.chmod(0o600)
        target.unlink()
        target.symlink_to(decoy)

        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_SYMLINK,
            store.load_local_check_result,
            PROJECT,
            HEAD,
            CHECK,
            forbidden=(PROJECT, HEAD, CHECK, str(target)),
        )

        head_dir = target.parent
        target.unlink()
        head_dir.rmdir()
        real_dir = self.home / "real-head"
        real_dir.mkdir(mode=0o700)
        head_dir.symlink_to(real_dir)
        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_SYMLINK,
            store.load_local_check_result,
            PROJECT,
            HEAD,
            CHECK,
            forbidden=(PROJECT, HEAD, CHECK),
        )

    def test_unsafe_file_or_directory_is_refused(self):
        target, _payload = self._save_payload()
        head_dir = target.parent
        directories = (
            head_dir,
            head_dir.parent,
            head_dir.parent.parent,
            head_dir.parent.parent.parent,
        )

        target.chmod(0o644)
        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_FILE_UNSAFE,
            store.load_local_check_result,
            PROJECT,
            HEAD,
            CHECK,
            forbidden=(PROJECT, HEAD, CHECK, str(target)),
        )
        target.chmod(0o600)

        for directory in directories:
            with self.subTest(directory=directory.name):
                directory.chmod(0o777)
                try:
                    self._assert_refusal(
                        store.LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE,
                        store.load_local_check_result,
                        PROJECT,
                        HEAD,
                        CHECK,
                        forbidden=(PROJECT, HEAD, CHECK, str(directory)),
                    )
                finally:
                    directory.chmod(0o700)

    def test_saving_over_a_file_with_group_or_other_bits_is_refused_unchanged(
        self,
    ):
        target = store.save_local_check_result(PROJECT, HEAD, CHECK, _result())
        original = target.read_bytes()

        for mode in (0o640, 0o604):
            with self.subTest(mode=oct(mode)):
                target.chmod(mode)
                self._assert_refusal(
                    store.LOCAL_CHECK_RESULT_FILE_UNSAFE,
                    store.save_local_check_result,
                    PROJECT,
                    HEAD,
                    CHECK,
                    _result(STATUS_TIMEOUT, None),
                    forbidden=(PROJECT, HEAD, CHECK, str(target)),
                )
                self.assertEqual(target.read_bytes(), original)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)

        target.chmod(0o600)

    def test_invalid_inputs_are_refused_before_any_file_is_touched(self):
        result = _result()
        for bad_project in ("Bad_Project", "../bad", "", None):
            with self.subTest(project=bad_project):
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_PROJECT_INVALID,
                    store.save_local_check_result,
                    bad_project,
                    HEAD,
                    CHECK,
                    result,
                )
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_PROJECT_INVALID,
                    store.load_local_check_result,
                    bad_project,
                    HEAD,
                    CHECK,
                )
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_PROJECT_INVALID,
                    store.load_local_check_results,
                    bad_project,
                    HEAD,
                )

        for bad_head in ("a" * 39, "A" * 40, "g" * 40, "a" * 40 + "\n", None):
            with self.subTest(head=bad_head):
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_HEAD_INVALID,
                    store.save_local_check_result,
                    PROJECT,
                    bad_head,
                    CHECK,
                    result,
                )
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_HEAD_INVALID,
                    store.load_local_check_result,
                    PROJECT,
                    bad_head,
                    CHECK,
                )
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_HEAD_INVALID,
                    store.load_local_check_results,
                    PROJECT,
                    bad_head,
                )

        for bad_check in ("", "   ", "bad\nname", "bad\x7fname", None, 7):
            with self.subTest(check=bad_check):
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_NAME_INVALID,
                    store.save_local_check_result,
                    PROJECT,
                    HEAD,
                    bad_check,
                    result,
                )
                self._assert_refusal_without_io(
                    store.LOCAL_CHECK_RESULT_NAME_INVALID,
                    store.load_local_check_result,
                    PROJECT,
                    HEAD,
                    bad_check,
                )

        self.assertFalse((self.home / ".config").exists())

    def test_refusals_carry_only_the_fixed_code(self):
        target, _payload = self._save_payload()
        self._write_private_target(
            target, MALFORMED_MARKER.encode("utf-8")
        )
        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_MALFORMED,
            store.load_local_check_result,
            PROJECT,
            HEAD,
            CHECK,
            forbidden=(MALFORMED_MARKER, str(self.home), PROJECT, HEAD, CHECK),
        )
        self._assert_refusal(
            store.LOCAL_CHECK_RESULT_PROJECT_INVALID,
            store.load_local_check_result,
            "not_a_project_key",
            HEAD,
            CHECK,
            forbidden=("not_a_project_key", str(self.home), HEAD, CHECK),
        )

    def test_nothing_in_the_package_imports_the_module(self):
        module_path = Path(store.__file__).resolve()
        importers = set()
        for path in sorted(module_path.parent.rglob("*.py")):
            if path.resolve() == module_path:
                continue
            tree = ast.parse(
                path.read_text(encoding="utf-8"), filename=str(path)
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""] + [
                        alias.name for alias in node.names
                    ]
                else:
                    continue
                if any(
                    name.split(".")[-1] == "local_check_result_store"
                    for name in names
                ):
                    importers.add(path.name)
        self.assertEqual(
            importers,
            {"project_head_decision.py", "project_local_checks_run.py"},
        )


_MISSING = object()


if __name__ == "__main__":
    unittest.main()
