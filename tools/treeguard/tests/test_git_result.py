"""Issue #2787 G1/R0: tests for treeguard.git_result.

Pure tests: no subprocess is started, nothing is written (not even into a
temporary directory), and no credential-shaped strings appear anywhere.

Run with standard unittest discovery from ``tools/treeguard``::

    python -m unittest discover -s tests
"""

import inspect
import os
import sys
import unittest

try:
    from treeguard.git_result import GitOutcome, classify_git_call
except ImportError:
    # Discovery may start from another directory; make the package parent
    # (``tools/treeguard``) importable without installing anything.
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from treeguard.git_result import GitOutcome, classify_git_call


class OkOutcomeTests(unittest.TestCase):
    def test_started_in_time_zero_exit_within_max_is_ok(self):
        self.assertIs(classify_git_call(False, True, 0, 0, 1024),
                      GitOutcome.OK)

    def test_output_exactly_at_max_is_within_max(self):
        self.assertIs(classify_git_call(False, True, 0, 1024, 1024),
                      GitOutcome.OK)

    def test_output_one_byte_over_max_is_not_ok(self):
        self.assertIs(classify_git_call(False, True, 0, 1025, 1024),
                      GitOutcome.OUTPUT_TOO_LARGE)


class FailureOutcomeTests(unittest.TestCase):
    def test_not_started_has_its_own_reason(self):
        self.assertIs(classify_git_call(True, False, -1, 99, 10),
                      GitOutcome.NOT_STARTED)

    def test_timed_out_has_its_own_reason(self):
        self.assertIs(classify_git_call(True, True, 0, 0, 1024),
                      GitOutcome.TIMED_OUT)

    def test_non_zero_exit_has_its_own_reason(self):
        self.assertIs(classify_git_call(False, True, 1, 0, 1024),
                      GitOutcome.NON_ZERO_EXIT)

    def test_signalled_exit_is_treated_as_non_zero(self):
        self.assertIs(classify_git_call(False, True, -9, 0, 1024),
                      GitOutcome.NON_ZERO_EXIT)

    def test_output_over_max_has_its_own_reason(self):
        self.assertIs(classify_git_call(False, True, 0, 1025, 1024),
                      GitOutcome.OUTPUT_TOO_LARGE)

    def test_documented_order_when_several_facts_apply(self):
        # All four failure facts at once: the documented first reason wins.
        self.assertIs(classify_git_call(True, False, 7, 999, 10),
                      GitOutcome.NOT_STARTED)
        self.assertIs(classify_git_call(True, True, 7, 999, 10),
                      GitOutcome.TIMED_OUT)
        self.assertIs(classify_git_call(False, True, 7, 999, 10),
                      GitOutcome.NON_ZERO_EXIT)
        self.assertIs(classify_git_call(False, True, 0, 999, 10),
                      GitOutcome.OUTPUT_TOO_LARGE)


class InvalidInputTests(unittest.TestCase):
    def test_wrong_type_per_parameter_is_invalid_and_never_raises(self):
        good = (False, True, 0, 10, 100)
        wrong_types = [
            (None, 0, 1, 'no', [False], 1.0, object(), b''),
            (None, 0, 1, 'yes', [True], 1.0, object(), b''),
            (None, '0', 1.5, [0], True, False, object(), b''),
            (None, '10', 1.5, [10], True, False, object(), b''),
            (None, '100', 1.5, [100], True, False, object(), b''),
        ]
        for index, values in enumerate(wrong_types):
            for value in values:
                args = list(good)
                args[index] = value
                with self.subTest(parameter=index,
                                  type=type(value).__name__):
                    self.assertIs(classify_git_call(*args),
                                  GitOutcome.INVALID_INPUT)

    def test_invalid_input_beats_every_other_fact(self):
        self.assertIs(classify_git_call(None, False, 'x', '10', None),
                      GitOutcome.INVALID_INPUT)

    def test_bool_is_not_a_valid_int_fact(self):
        self.assertIs(classify_git_call(False, True, True, 0, 100),
                      GitOutcome.INVALID_INPUT)
        self.assertIs(classify_git_call(False, True, 0, False, 100),
                      GitOutcome.INVALID_INPUT)
        self.assertIs(classify_git_call(False, True, 0, 0, True),
                      GitOutcome.INVALID_INPUT)


class StableCodeTests(unittest.TestCase):
    def test_exact_set_of_upper_case_codes(self):
        self.assertEqual(
            {member.value for member in GitOutcome},
            {'OK', 'NOT_STARTED', 'TIMED_OUT', 'NON_ZERO_EXIT',
             'OUTPUT_TOO_LARGE', 'INVALID_INPUT'},
        )

    def test_every_reason_is_a_fixed_upper_case_code(self):
        for member in GitOutcome:
            self.assertIsInstance(member.value, str)
            self.assertTrue(member.value.isupper())
            self.assertTrue(member.value.isidentifier())

    def test_same_failure_kind_gives_identical_reason_for_any_input(self):
        # Different input values of the same failure kind map to the very
        # same fixed member, so no input value is carried into the reason.
        self.assertIs(classify_git_call(False, True, 1, 0, 1024),
                      classify_git_call(False, True, 99, 0, 1024))
        self.assertIs(classify_git_call(False, True, 0, 1025, 1024),
                      classify_git_call(False, True, 0, 10 ** 9, 1024))

    def test_outcome_is_immutable(self):
        result = classify_git_call(False, True, 0, 0, 10)
        with self.assertRaises(AttributeError):
            result.value = 'CHANGED'

    def test_public_surface_is_one_function_and_one_value_type(self):
        import treeguard.git_result as mod
        self.assertEqual(set(mod.__all__),
                         {'GitOutcome', 'classify_git_call'})
        params = list(inspect.signature(classify_git_call).parameters)
        self.assertEqual(
            params,
            ['time_limit_reached', 'started', 'exit_status', 'output_len',
             'max_output_len'],
        )

    def test_module_opens_no_process_file_network_or_environment_channel(self):
        import treeguard.git_result as mod
        for name in ('subprocess', 'os', 'socket', 'shutil', 'tempfile',
                     'sys', 'pathlib'):
            self.assertNotIn(name, vars(mod))


if __name__ == '__main__':
    unittest.main()
