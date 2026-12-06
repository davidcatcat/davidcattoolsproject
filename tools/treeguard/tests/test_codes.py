"""Tests for treeguard.codes outcome definitions and lookup."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

# F4: prevent writing bytecode files into the repository tree during discovery.
sys.dont_write_bytecode = True

# F3: import this Task's package source, never an already installed copy.
_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_package_root_str = str(_PACKAGE_ROOT)
while _package_root_str in sys.path:
    sys.path.remove(_package_root_str)
sys.path.insert(0, _package_root_str)

from treeguard import codes  # noqa: E402
from treeguard.codes import (  # noqa: E402
    EXIT_STATUS_BY_KIND,
    OK,
    OUTCOME_SPECS,
    UNSUPPORTED_PLATFORM_OR_FILESYSTEM,
    OutcomeKind,
    UnknownOutcomeCodeError,
    lookup_outcome,
)


class OutcomeCodesTests(unittest.TestCase):
    def test_imported_from_task_source_not_installed_copy(self):
        codes_path = Path(codes.__file__).resolve()
        self.assertTrue(
            codes_path.is_relative_to(_PACKAGE_ROOT),
            f"Expected treeguard.codes under {_PACKAGE_ROOT}, got {codes_path}",
        )

    def test_required_codes_and_statuses_pinned(self):
        # F2: pin required R0 codes and statuses without rejecting later additions.
        self.assertIn(OK, OUTCOME_SPECS)
        ok_spec = lookup_outcome(OK)
        self.assertEqual(ok_spec.code, "OK")
        self.assertEqual(ok_spec.kind, OutcomeKind.SUCCESS)
        self.assertEqual(ok_spec.exit_status, 0)

        self.assertIn(UNSUPPORTED_PLATFORM_OR_FILESYSTEM, OUTCOME_SPECS)
        unsupported_spec = lookup_outcome(UNSUPPORTED_PLATFORM_OR_FILESYSTEM)
        self.assertEqual(unsupported_spec.code, "UNSUPPORTED_PLATFORM_OR_FILESYSTEM")
        self.assertEqual(unsupported_spec.kind, OutcomeKind.REFUSAL)
        self.assertEqual(unsupported_spec.exit_status, 2)
        self.assertNotEqual(unsupported_spec.exit_status, ok_spec.exit_status)

    def test_all_codes_are_uppercase_unique_and_map_to_one_kind(self):
        seen_codes = set()
        for definition_code, definition_kind in codes._OUTCOME_DEFINITIONS:
            self.assertIsInstance(definition_code, str)
            self.assertTrue(definition_code)
            self.assertEqual(definition_code, definition_code.upper())
            self.assertNotIn(definition_code, seen_codes)
            seen_codes.add(definition_code)

            spec = lookup_outcome(definition_code)
            self.assertEqual(spec.code, definition_code)
            self.assertIsInstance(spec.kind, OutcomeKind)
            self.assertEqual(spec.kind, definition_kind)
            self.assertEqual(spec.exit_status, EXIT_STATUS_BY_KIND[spec.kind])

        self.assertEqual(set(OUTCOME_SPECS.keys()), seen_codes)

    def test_outcome_kinds_have_fixed_distinct_exit_statuses(self):
        seen_statuses = set()
        for kind in OutcomeKind:
            self.assertIn(kind, EXIT_STATUS_BY_KIND)
            status = EXIT_STATUS_BY_KIND[kind]
            self.assertIs(type(status), int)
            self.assertNotIn(status, seen_statuses)
            seen_statuses.add(status)

        self.assertEqual(EXIT_STATUS_BY_KIND[OutcomeKind.SUCCESS], 0)
        self.assertNotEqual(
            EXIT_STATUS_BY_KIND[OutcomeKind.REFUSAL],
            EXIT_STATUS_BY_KIND[OutcomeKind.SUCCESS],
        )

    def test_unknown_code_is_refused(self):
        for bad_code in ("UNKNOWN_OUTCOME_CODE", "", "ok", None, 123):
            with self.subTest(bad_code=bad_code):
                with self.assertRaises(UnknownOutcomeCodeError):
                    lookup_outcome(bad_code)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
