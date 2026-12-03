"""Multi-pin refusal coverage for parse_execution_mode (issue #3393, #2793 A13).

Covers every separator in ``_MULTI_SEPARATORS`` (iterated from the module,
never copied), whitespace-separated tokens, single unknown tokens, wrong-case
and padded modes, the runner kinds, a str subclass equal to a valid mode, and
list/tuple inputs of length one and greater than one.  Also covers
``require_evidence_for_mode`` with ``True``, ``False``, ``1`` and ``None``.

The error must never carry the caller value: the error text and every
attribute except ``code`` are checked.
"""
import unittest

from llmtool import execution_mode
from llmtool.execution_mode import (
    EXECUTION_MODE_EVIDENCE_UNAVAILABLE,
    EXECUTION_MODE_INVALID,
    EXECUTION_MODE_MULTIPLE,
    ExecutionModeError,
    parse_execution_mode,
    require_evidence_for_mode,
)


class ParseExecutionModeMultiPinTests(unittest.TestCase):
    def _check_error_no_leak(self, err, expected_code, samples):
        # The error never carries the caller value: the error text and
        # every attribute except ``code`` are checked.
        self.assertIsInstance(err, ExecutionModeError)
        self.assertEqual(err.code, expected_code)
        self.assertEqual(str(err), expected_code)
        for sample in samples:
            self.assertNotIn(sample, str(err))
            self.assertNotIn(sample, repr(err))
            self.assertNotIn(sample, repr(err.args))
            for attr, attr_val in vars(err).items():
                if attr == 'code':
                    continue
                self.assertNotIn(sample, str(attr_val),
                                 'attribute %r leaks caller value' % attr)

    def _assert_refused_no_leak(self, value, expected_code, sample):
        with self.assertRaises(ExecutionModeError) as ctx:
            parse_execution_mode(value)
        self._check_error_no_leak(ctx.exception, expected_code, [sample])

    def _assert_evidence_refused_no_leak(self, mode, flag, expected_code):
        with self.assertRaises(ExecutionModeError) as ctx:
            require_evidence_for_mode(mode, flag)
        self._check_error_no_leak(
            ctx.exception, expected_code, [str(mode), str(flag)])

    # ------------------------------------------------------------------
    # Separators in the module's own separator tuple, iterated.
    # ------------------------------------------------------------------
    def test_each_module_separator_between_two_valid_modes_gives_multiple(self):
        # Iterate the module's own separator tuple — do not copy it.
        separators = getattr(execution_mode, '_MULTI_SEPARATORS')
        self.assertIsInstance(separators, tuple)
        for sep in separators:
            with self.subTest(sep=sep):
                a, b = execution_mode.EXECUTION_MODES[:2]
                value = a + sep + b
                self._assert_refused_no_leak(
                    value, EXECUTION_MODE_MULTIPLE, value)

    # ------------------------------------------------------------------
    # Whitespace-separated tokens.
    # ------------------------------------------------------------------
    def test_whitespace_separated_tokens_give_multiple(self):
        for token_pair in (
            ('local', 'remote'),
            ('github', 'local'),
            ('remote', 'github'),
        ):
            with self.subTest(token_pair=token_pair):
                for ws in (' ', '\t', '\n'):
                    with self.subTest(ws=ws):
                        value = token_pair[0] + ws + token_pair[1]
                        self._assert_refused_no_leak(
                            value, EXECUTION_MODE_MULTIPLE, value)

    # ------------------------------------------------------------------
    # Single unknown token, wrong-case, padded valid mode, runner kinds.
    # ------------------------------------------------------------------
    def test_single_unknown_token_gives_invalid(self):
        self._assert_refused_no_leak('auto', EXECUTION_MODE_INVALID, 'auto')

    def test_wrong_case_mode_gives_invalid(self):
        self._assert_refused_no_leak('Local', EXECUTION_MODE_INVALID, 'Local')

    def test_padded_valid_mode_gives_invalid(self):
        self._assert_refused_no_leak(' local', EXECUTION_MODE_INVALID, 'local')
        self._assert_refused_no_leak('local ', EXECUTION_MODE_INVALID, 'local')

    def test_runner_kinds_give_invalid(self):
        self._assert_refused_no_leak('unittest', EXECUTION_MODE_INVALID,
                                     'unittest')
        self._assert_refused_no_leak('script', EXECUTION_MODE_INVALID,
                                     'script')

    # ------------------------------------------------------------------
    # str subclass equal to a valid mode.
    # ------------------------------------------------------------------
    def test_str_subclass_equal_to_valid_mode_gives_invalid(self):
        class _PermissiveStr(str):
            def __eq__(self, other):
                return other in execution_mode.EXECUTION_MODES

        value = _PermissiveStr('local')
        self._assert_refused_no_leak(value, EXECUTION_MODE_INVALID, 'local')

    # ------------------------------------------------------------------
    # One-item list/tuple give INVALID; multi-item give MULTIPLE.
    # ------------------------------------------------------------------
    def test_one_item_list_and_tuple_give_invalid(self):
        self._assert_refused_no_leak(['local'], EXECUTION_MODE_INVALID,
                                     'local')
        self._assert_refused_no_leak(('local',), EXECUTION_MODE_INVALID,
                                     'local')

    def test_multi_item_list_and_tuple_give_multiple(self):
        self._assert_refused_no_leak(['local', 'remote'],
                                     EXECUTION_MODE_MULTIPLE, 'local')
        self._assert_refused_no_leak(('github', 'remote'),
                                     EXECUTION_MODE_MULTIPLE, 'github')

    # ------------------------------------------------------------------
    # require_evidence_for_mode with True, False, 1 and None.
    # ------------------------------------------------------------------
    def test_require_evidence_for_mode_true(self):
        for mode in execution_mode.EXECUTION_MODES:
            with self.subTest(mode=mode):
                self.assertEqual(
                    require_evidence_for_mode(mode, True), mode)

    def test_require_evidence_for_mode_false(self):
        for mode in execution_mode.EXECUTION_MODES:
            with self.subTest(mode=mode):
                self._assert_evidence_refused_no_leak(
                    mode, False, EXECUTION_MODE_EVIDENCE_UNAVAILABLE)

    def test_require_evidence_for_mode_one(self):
        self._assert_evidence_refused_no_leak(
            'local', 1, EXECUTION_MODE_EVIDENCE_UNAVAILABLE)

    def test_require_evidence_for_mode_none(self):
        self._assert_evidence_refused_no_leak(
            'local', None, EXECUTION_MODE_EVIDENCE_UNAVAILABLE)


if __name__ == '__main__':
    unittest.main()
