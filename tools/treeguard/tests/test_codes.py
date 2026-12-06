"""Unit tests for TreeGuard outcome codes, kinds, and exit statuses."""

import re
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) in sys.path:
    sys.path.remove(str(PACKAGE_ROOT))
sys.path.insert(0, str(PACKAGE_ROOT))

import treeguard  # noqa: E402
from treeguard.codes import (  # noqa: E402
    KIND_EXIT_STATUS,
    OK,
    OUTCOME_CODES,
    UNSUPPORTED_PLATFORM_OR_FILESYSTEM,
    OutcomeInfo,
    OutcomeKind,
    UnknownOutcomeCodeError,
    lookup_outcome,
)

_UPPER_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _tree_snapshot(root: Path) -> set:
    if not root.is_dir():
        return set()
    return {p.relative_to(root) for p in root.rglob("*")}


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
        self.assertGreaterEqual(len(OUTCOME_CODES), 2)
        seen_codes = set()
        for key, info in OUTCOME_CODES.items():
            with self.subTest(code=key):
                self.assertIsInstance(key, str)
                self.assertRegex(key, _UPPER_CODE_RE)
                self.assertNotIn(key, seen_codes)
                seen_codes.add(key)

                self.assertIsInstance(info, OutcomeInfo)
                self.assertEqual(info.code, key)
                self.assertIsInstance(info.kind, OutcomeKind)
                self.assertEqual(info.exit_status, KIND_EXIT_STATUS[info.kind])
                self.assertEqual(lookup_outcome(key), info)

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

    def test_no_files_created_in_source_tree_or_home(self):
        before_pkg = _tree_snapshot(PACKAGE_ROOT)
        try:
            home = Path.home()
        except RuntimeError:
            home = None
        before_home = set(home.iterdir()) if home is not None and home.is_dir() else None

        tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(tmp.name)
        try:
            self.assertTrue(tmp_path.is_dir())
            _ = lookup_outcome(OK)
            _ = lookup_outcome(UNSUPPORTED_PLATFORM_OR_FILESYSTEM)
            with self.assertRaises(UnknownOutcomeCodeError):
                lookup_outcome("NONEXISTENT_CODE")
        finally:
            tmp.cleanup()

        self.assertFalse(tmp_path.exists())
        self.assertEqual(_tree_snapshot(PACKAGE_ROOT), before_pkg)
        if before_home is not None and home is not None:
            self.assertEqual(set(home.iterdir()), before_home)


if __name__ == "__main__":
    unittest.main()
