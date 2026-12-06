"""R0 invariants for treeguard.codes: the single home for outcome codes.

Proven from the module itself, with no network, no real home directory, no
Git repository and no file outside a temporary directory:

* every code is a stable upper-case string and no two codes share a string;
* every code belongs to exactly one outcome kind;
* every outcome kind has exactly one fixed exit status;
* success and refusal kinds cannot share a status;
* the codes R0 requires (one success, a refusal for an unsupported platform,
  a refusal for an unsupported filesystem) are present with fixed strings;
* the lookup from a code to its kind and exit status exists, and an unknown
  code is refused and never answered with a success status.

Run via standard-library unittest discovery of this directory (no package
marker file is used here):

    python -m unittest discover -s tools/treeguard/tests
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]

# Discovery runs against this directory with no package marker file. When the
# discovery process's working directory is not the tool root, make the package
# importable (a pre-existing, installed copy is preferred).
if importlib.util.find_spec("treeguard") is None:
    sys.path.insert(0, str(PACKAGE_ROOT))

import treeguard  # noqa: E402
from treeguard.codes import (  # noqa: E402
    OUTCOMES,
    OutcomeKind,
    UnknownCodeError,
    get_outcome,
)


class OutcomeCodeUniquenessTests(unittest.TestCase):
    def test_codes_are_stable_upper_case_strings(self):
        for code in OUTCOMES:
            self.assertIsInstance(code, str)
            self.assertEqual(code, code.upper(), f"code {code!r} is not upper-case")

    def test_no_two_codes_share_a_string(self):
        self.assertEqual(len(OUTCOMES), len(set(OUTCOMES)))

    def test_the_pin_strings_are_the_stable_strings(self):
        # Re-pinning the R0 strings: a later slice may add codes, never change
        # an existing code string or exit status.
        self.assertEqual(
            sorted(OUTCOMES),
            ["OK", "UNSUPPORTED_FILESYSTEM", "UNSUPPORTED_PLATFORM"],
        )


class OutcomeKindAssignmentTests(unittest.TestCase):
    def test_every_code_belongs_to_exactly_one_kind(self):
        for code, kind in OUTCOMES.items():
            self.assertIsInstance(kind, OutcomeKind)
            owners = [c for c, k in OUTCOMES.items() if k is kind]
            self.assertIn(code, owners)
            self.assertEqual(
                len(owners), len(set(owners)), "kinds map back to unique codes"
            )

    def test_lookup_returns_the_kind_and_its_status(self):
        for code, kind in OUTCOMES.items():
            with self.subTest(code=code):
                got_kind, status = get_outcome(code)
                self.assertIs(got_kind, kind)
                self.assertEqual(status, int(kind.value))

    def test_required_outcomes_for_r0(self):
        self.assertIs(get_outcome("OK")[0], OutcomeKind.SUCCESS)
        self.assertIs(
            get_outcome("UNSUPPORTED_PLATFORM")[0], OutcomeKind.UNSUPPORTED_PLATFORM
        )
        self.assertIs(
            get_outcome("UNSUPPORTED_FILESYSTEM")[0], OutcomeKind.UNSUPPORTED_FILESYSTEM
        )


class ExitStatusTests(unittest.TestCase):
    def test_each_kind_has_exactly_one_fixed_status(self):
        # The status reported for a kind must be identical no matter which
        # code of that kind is asked for: the status is derived from the kind
        # alone, so each kind has exactly one fixed status.
        for kind in OutcomeKind:
            self.assertIsInstance(kind.value, int)
            members = [c for c, k in OUTCOMES.items() if k is kind]
            self.assertTrue(members, f"kind {kind} has no code")
            self.assertEqual({get_outcome(c)[1] for c in members}, {int(kind.value)})

    def test_success_and_refusal_kinds_do_not_share_a_status(self):
        success_status = int(OutcomeKind.SUCCESS.value)
        self.assertEqual(success_status, 0)
        for kind in OutcomeKind:
            if kind is OutcomeKind.SUCCESS:
                continue
            self.assertNotEqual(int(kind.value), success_status)
        refusal_statuses = [
            int(kind.value) for kind in OutcomeKind if kind is not OutcomeKind.SUCCESS
        ]
        self.assertEqual(len(refusal_statuses), len(set(refusal_statuses)))

    def test_refusal_statuses_are_not_zero(self):
        for kind in OutcomeKind:
            if kind is OutcomeKind.SUCCESS:
                continue
            self.assertNotEqual(int(kind.value), 0)


class UnknownCodeTests(unittest.TestCase):
    def test_unknown_code_is_refused(self):
        with self.assertRaises(UnknownCodeError):
            get_outcome("NO_SUCH_CODE")

    def test_unknown_code_is_never_answered_with_a_success_status(self):
        for bad_code in ("OK ", " ok", "NO_SUCH_CODE", "UNSUPPORTED_PLATFORMX"):
            with self.subTest(bad_code=bad_code):
                try:
                    kind, status = get_outcome(bad_code)
                except UnknownCodeError:
                    continue
                # If a lookup ever succeeded for an unknown code, it must not
                # hand back a success status.
                self.assertNotEqual(status, int(OutcomeKind.SUCCESS.value))

    def test_non_string_code_is_refused(self):
        for bad_code in (1, 0, ["OK"], {"OK"}):
            with self.subTest(bad_code=bad_code):
                with self.assertRaises(UnknownCodeError):
                    get_outcome(bad_code)

    def test_error_message_names_the_refused_code(self):
        with self.assertRaises(UnknownCodeError) as caught:
            get_outcome("NO_SUCH_CODE")
        self.assertIn("NO_SUCH_CODE", str(caught.exception))


class ImportPurityTests(unittest.TestCase):
    def test_import_in_a_temporary_dir_touches_no_file(self):
        """Running a fresh interpreter with the current working directory inside
        a temporary directory must import the package successfully and create no
        file there: importing treeguard touches nothing outside the source."""
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            env_source = (
                "import treeguard, sys\n"
                "sys.stdout.write('|'.join(sorted(treeguard.OUTCOMES)))\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", env_source],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
                env={
                    **os.environ,
                    "PYTHONPATH": str(PACKAGE_ROOT),
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout, "OK|UNSUPPORTED_FILESYSTEM|UNSUPPORTED_PLATFORM"
            )
            # The scratch directory stayed empty: nothing was written to it.
            self.assertEqual(list(root.iterdir()), [])

    def test_module_and_package_expose_the_same_lookup(self):
        from treeguard import codes

        self.assertIs(treeguard.OUTCOMES, codes.OUTCOMES)
        self.assertIs(treeguard.get_outcome, codes.get_outcome)
        self.assertIs(treeguard.OutcomeKind, codes.OutcomeKind)
        self.assertIs(treeguard.UnknownCodeError, codes.UnknownCodeError)


if __name__ == "__main__":
    unittest.main()
