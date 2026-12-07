"""Unit tests for TreeGuard outcome codes, kinds, and exit statuses."""

import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def _tree_snapshot(root: Path) -> set:
    if not root.is_dir():
        return set()
    return {p.relative_to(root) for p in root.rglob("*")}


_BEFORE_IMPORT_SNAPSHOT = _tree_snapshot(PACKAGE_ROOT)

if str(PACKAGE_ROOT) in sys.path:
    sys.path.remove(str(PACKAGE_ROOT))
sys.path.insert(0, str(PACKAGE_ROOT))

import treeguard  # noqa: E402
from treeguard.codes import (  # noqa: E402
    _CODE_REGISTRATIONS,
    KIND_EXIT_STATUS,
    OK,
    OUTCOME_CODES,
    UNSUPPORTED_PLATFORM_OR_FILESYSTEM,
    OutcomeInfo,
    OutcomeKind,
    UnknownOutcomeCodeError,
    _build_outcome_codes,
    lookup_outcome,
)

_UPPER_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


class OutcomeCodesTests(unittest.TestCase):
    def test_imports_task_package_source(self):
        pkg_file = Path(treeguard.__file__).resolve()
        self.assertIn(PACKAGE_ROOT, pkg_file.parents)

    def test_required_r0_codes_and_statuses_are_pinned(self):
        ok_info = lookup_outcome(OK)
        self.assertEqual(ok_info.code, "OK")
        self.assertEqual(ok_info.kind, OutcomeKind.SUCCESS)
        self.assertEqual(ok_info.exit_status, 0)

        refusal_info = lookup_outcome(UNSUPPORTED_PLATFORM_OR_FILESYSTEM)
        self.assertEqual(refusal_info.code, "UNSUPPORTED_PLATFORM_OR_FILESYSTEM")
        self.assertEqual(refusal_info.kind, OutcomeKind.REFUSAL)
        self.assertEqual(refusal_info.exit_status, KIND_EXIT_STATUS[OutcomeKind.REFUSAL])
        self.assertNotEqual(refusal_info.exit_status, ok_info.exit_status)
        self.assertNotEqual(refusal_info.exit_status, 0)

    def test_every_code_is_unique_uppercase_and_single_kind(self):
        self.assertGreaterEqual(len(_CODE_REGISTRATIONS), 2)
        seen_codes = set()
        for code, kind in _CODE_REGISTRATIONS:
            with self.subTest(code=code):
                self.assertIsInstance(code, str)
                self.assertRegex(code, _UPPER_CODE_RE)
                self.assertNotIn(code, seen_codes)
                seen_codes.add(code)

                self.assertIsInstance(kind, OutcomeKind)
                self.assertIn(code, OUTCOME_CODES)
                info = OUTCOME_CODES[code]
                self.assertIsInstance(info, OutcomeInfo)
                self.assertEqual(info.code, code)
                self.assertEqual(info.kind, kind)
                self.assertEqual(info.exit_status, KIND_EXIT_STATUS[kind])
                self.assertEqual(lookup_outcome(code), info)

        self.assertEqual(len(OUTCOME_CODES), len(_CODE_REGISTRATIONS))
        self.assertEqual(set(OUTCOME_CODES.keys()), seen_codes)

    def test_registry_builder_rejects_duplicate_registrations(self):
        for duplicate_registrations in (
            ((OK, OutcomeKind.SUCCESS), (OK, OutcomeKind.SUCCESS)),
            ((OK, OutcomeKind.SUCCESS), (OK, OutcomeKind.REFUSAL)),
        ):
            with self.subTest(registrations=duplicate_registrations):
                with self.assertRaises(ValueError):
                    _build_outcome_codes(duplicate_registrations)

    def test_every_kind_has_one_fixed_status_and_success_differs_from_refusal(self):
        for kind in OutcomeKind:
            with self.subTest(kind=kind):
                self.assertIn(kind, KIND_EXIT_STATUS)
                status = KIND_EXIT_STATUS[kind]
                self.assertIsInstance(status, int)
                self.assertNotIsInstance(status, bool)

        self.assertEqual(KIND_EXIT_STATUS[OutcomeKind.SUCCESS], 0)
        self.assertNotEqual(
            KIND_EXIT_STATUS[OutcomeKind.SUCCESS],
            KIND_EXIT_STATUS[OutcomeKind.REFUSAL],
        )

    def test_unknown_code_is_refused(self):
        for bad_code in ("UNKNOWN_CODE", "", "ok", "unsupported_platform_or_filesystem", None, 123):
            with self.subTest(bad_code=bad_code):
                with self.assertRaises(UnknownOutcomeCodeError):
                    lookup_outcome(bad_code)  # type: ignore[arg-type]


class TestSliceIsolation(unittest.TestCase):
    def test_slice_tests_create_no_files_in_source_tree_or_home_and_clean_temp(self):
        tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(tmp.name)
        try:
            fake_home = tmp_path / "home"
            temp_root = tmp_path / "tmp"
            fake_home.mkdir()
            temp_root.mkdir()

            env_overrides = {
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "TMPDIR": str(temp_root),
                "TEMP": str(temp_root),
                "TMP": str(temp_root),
            }
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(OutcomeCodesTests)
            stream = io.StringIO()
            with mock.patch.dict(os.environ, env_overrides):
                with mock.patch.object(tempfile, "tempdir", str(temp_root)):
                    result = unittest.TextTestRunner(stream=stream, verbosity=0).run(suite)

            self.assertTrue(result.wasSuccessful(), stream.getvalue())
            self.assertEqual(list(temp_root.iterdir()), [])
            self.assertEqual(list(fake_home.iterdir()), [])
            self.assertEqual(_tree_snapshot(PACKAGE_ROOT), _BEFORE_IMPORT_SNAPSHOT)
        finally:
            tmp.cleanup()

        self.assertFalse(tmp_path.exists())


if __name__ == "__main__":
    unittest.main()
