"""#2793 A13: execution mode parsing and fail-closed evidence tests."""
import unittest

from llmtool.execution_mode import (
    EXECUTION_MODES,
    EXECUTION_MODE_EVIDENCE_UNAVAILABLE,
    EXECUTION_MODE_INVALID,
    EXECUTION_MODE_MISSING,
    EXECUTION_MODE_MULTIPLE,
    ExecutionModeError,
    parse_execution_mode,
    require_evidence_for_mode,
)


class ParseExecutionModeTests(unittest.TestCase):
    def _assert_refused(self, value, expected_code, leaked_sample=None):
        with self.assertRaises(ExecutionModeError) as caught:
            parse_execution_mode(value)
        err = caught.exception
        self.assertEqual(err.code, expected_code)
        self.assertEqual(str(err), expected_code)
        self.assertEqual(err.code, err.code.upper())
        if leaked_sample is not None:
            self.assertNotIn(leaked_sample, str(err))
            self.assertNotIn(leaked_sample, repr(err))

    def test_valid_modes_exact_case(self):
        self.assertEqual(EXECUTION_MODES, ('local', 'github', 'remote'))
        for mode in EXECUTION_MODES:
            with self.subTest(mode=mode):
                self.assertEqual(parse_execution_mode(mode), mode)

    def test_missing_modes_refused(self):
        for value in (None, '', '   ', '\t\n', (), [], set(), frozenset()):
            with self.subTest(value=value):
                self._assert_refused(value, EXECUTION_MODE_MISSING)

    def test_multiple_modes_refused_without_leaking_value(self):
        for value, sample in (
            (('local', 'remote'), 'local'),
            (['github', 'remote'], 'github'),
            ({'local', 'github'}, 'local'),
            ('local,remote', 'local,remote'),
            ('local remote', 'local remote'),
            ('local|github', 'local|github'),
            ('github/remote', 'github/remote'),
            ('local+github', 'local+github'),
        ):
            with self.subTest(value=value):
                self._assert_refused(
                    value, EXECUTION_MODE_MULTIPLE, leaked_sample=sample)

    def test_wrong_case_and_whitespace_refused(self):
        for value in ('LOCAL', 'Local', 'GitHub', 'GITHUB', 'REMOTE',
                      'Remote', 'local ', ' local', 'github\n'):
            with self.subTest(value=value):
                self._assert_refused(
                    value, EXECUTION_MODE_INVALID, leaked_sample=value.strip())

    def test_runner_kinds_refused_as_modes(self):
        for runner_kind in ('unittest', 'script'):
            with self.subTest(runner_kind=runner_kind):
                self._assert_refused(
                    runner_kind,
                    EXECUTION_MODE_INVALID,
                    leaked_sample=runner_kind)

    def test_inferred_and_unknown_modes_refused(self):
        for value in ('auto', 'default', 'infer', 'inferred', 'fallback',
                      'ec2', 'ci', 'manual', 'none', 'NOT_TESTED'):
            with self.subTest(value=value):
                self._assert_refused(
                    value, EXECUTION_MODE_INVALID, leaked_sample=value)

    def test_non_string_and_permissive_eq_refused(self):
        permissive_obj = type('PermissiveMode', (), {
            '__eq__': lambda self, other: other in EXECUTION_MODES,
        })()

        class PermissiveStr(str):
            def __eq__(self, other):
                return other in EXECUTION_MODES

        for value, sample in (
            (b'local', 'local'),
            (1, None),
            (True, None),
            (['local'], 'local'),
            ({'mode': 'local'}, 'local'),
            (permissive_obj, 'local'),
            (PermissiveStr('synthetic_custom'), 'synthetic_custom'),
        ):
            with self.subTest(value=value):
                self._assert_refused(
                    value, EXECUTION_MODE_INVALID, leaked_sample=sample)


class RequireEvidenceForModeTests(unittest.TestCase):
    def test_valid_mode_with_evidence_succeeds(self):
        for mode in EXECUTION_MODES:
            with self.subTest(mode=mode):
                self.assertEqual(
                    require_evidence_for_mode(mode, True), mode)

    def test_mode_without_evidence_fails_never_skips_or_falls_back(self):
        for mode in EXECUTION_MODES:
            with self.subTest(mode=mode):
                with self.assertRaises(ExecutionModeError) as caught:
                    require_evidence_for_mode(mode, False)
                err = caught.exception
                self.assertEqual(
                    err.code, EXECUTION_MODE_EVIDENCE_UNAVAILABLE)
                self.assertEqual(
                    str(err), EXECUTION_MODE_EVIDENCE_UNAVAILABLE)
                self.assertNotIn(mode, str(err))

    def test_non_bool_evidence_flag_fails_closed(self):
        for flag in (None, 0, 1, 'true', 'yes', ['evidence']):
            with self.subTest(flag=flag):
                with self.assertRaises(ExecutionModeError) as caught:
                    require_evidence_for_mode('local', flag)
                self.assertEqual(
                    caught.exception.code,
                    EXECUTION_MODE_EVIDENCE_UNAVAILABLE)

    def test_invalid_mode_still_refused_even_when_evidence_is_true(self):
        for bad_mode, expected_code in (
            (None, EXECUTION_MODE_MISSING),
            ('unittest', EXECUTION_MODE_INVALID),
            ('auto', EXECUTION_MODE_INVALID),
            (('local', 'remote'), EXECUTION_MODE_MULTIPLE),
        ):
            with self.subTest(bad_mode=bad_mode):
                with self.assertRaises(ExecutionModeError) as caught:
                    require_evidence_for_mode(bad_mode, True)
                self.assertEqual(caught.exception.code, expected_code)


if __name__ == '__main__':
    unittest.main()
