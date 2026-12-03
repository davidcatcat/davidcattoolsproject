"""Multi-pin refusal coverage for parse_execution_mode (issue #3393, #2793 A13).

One distinct test per named case: every separator in ``_MULTI_SEPARATORS``
(iterated from the module, never copied) between two valid modes; a
space-separated, a tab-separated and a newline-separated token pair; a single
unknown token; a wrong-case mode; a padded valid mode; the runner kinds
``unittest`` and ``script``; a ``str`` subclass equal to a valid mode; a
one-item list and a one-item tuple; a multi-item list and a multi-item tuple;
and ``require_evidence_for_mode`` with ``True``, ``False``, ``1`` and ``None``.

The error must never carry the caller value: for every refusal the error text
and every attribute except ``code`` are checked against every piece of the
caller value (the full string for scalar inputs, each element for list and
tuple inputs, and the mode plus flag for the evidence refusals).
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
        # The error never carries the caller value: the error text and every
        # attribute except ``code`` are checked against each caller-value
        # piece in ``samples``.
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

    def _assert_parse_refused(self, value, expected_code, samples):
        with self.assertRaises(ExecutionModeError) as ctx:
            parse_execution_mode(value)
        self._check_error_no_leak(ctx.exception, expected_code, samples)

    def _assert_evidence_refused(self, mode, flag, expected_code):
        with self.assertRaises(ExecutionModeError) as ctx:
            require_evidence_for_mode(mode, flag)
        # Check every supplied caller value: the mode and the flag.
        self._check_error_no_leak(
            ctx.exception, expected_code, [str(mode), str(flag)])

    # ------------------------------------------------------------------
    # Each separator in the module's own separator tuple, iterated (not
    # copied), between two valid modes.
    # ------------------------------------------------------------------
    def test_each_module_separator_between_two_valid_modes_gives_multiple(self):
        # Iterate the module's own separator tuple -- do not copy it.
        separators = getattr(execution_mode, '_MULTI_SEPARATORS')
        self.assertIsInstance(separators, tuple)
        for sep in separators:
            with self.subTest(sep=sep):
                a, b = execution_mode.EXECUTION_MODES[:2]
                value = a + sep + b
                self._assert_parse_refused(
                    value, EXECUTION_MODE_MULTIPLE, [value])

    # ------------------------------------------------------------------
    # Whitespace-separated tokens: space, tab and newline each in own test.
    # ------------------------------------------------------------------
    def test_space_separated_tokens_give_multiple(self):
        self._assert_parse_refused(
            'local remote', EXECUTION_MODE_MULTIPLE, ['local remote'])

    def test_tab_separated_tokens_give_multiple(self):
        self._assert_parse_refused(
            'github\tlocal', EXECUTION_MODE_MULTIPLE, ['github\tlocal'])

    def test_newline_separated_tokens_give_multiple(self):
        self._assert_parse_refused(
            'remote\nlocal', EXECUTION_MODE_MULTIPLE, ['remote\nlocal'])

    # ------------------------------------------------------------------
    # A single unknown token.
    # ------------------------------------------------------------------
    def test_single_unknown_token_gives_invalid(self):
        self._assert_parse_refused('auto', EXECUTION_MODE_INVALID, ['auto'])

    # ------------------------------------------------------------------
    # A wrong-case mode.
    # ------------------------------------------------------------------
    def test_wrong_case_mode_gives_invalid(self):
        self._assert_parse_refused('Local', EXECUTION_MODE_INVALID, ['Local'])

    # ------------------------------------------------------------------
    # A padded valid mode (leading and trailing padding).
    # ------------------------------------------------------------------
    def test_padded_valid_mode_gives_invalid(self):
        self._assert_parse_refused(' local', EXECUTION_MODE_INVALID, [' local'])
        self._assert_parse_refused('local ', EXECUTION_MODE_INVALID, ['local '])

    # ------------------------------------------------------------------
    # The runner kinds, each in its own test.
    # ------------------------------------------------------------------
    def test_runner_kind_unittest_gives_invalid(self):
        self._assert_parse_refused(
            'unittest', EXECUTION_MODE_INVALID, ['unittest'])

    def test_runner_kind_script_gives_invalid(self):
        self._assert_parse_refused(
            'script', EXECUTION_MODE_INVALID, ['script'])

    # ------------------------------------------------------------------
    # A str subclass equal to a valid mode.
    # ------------------------------------------------------------------
    def test_str_subclass_equal_to_valid_mode_gives_invalid(self):
        class _PermissiveStr(str):
            def __eq__(self, other):
                return other in execution_mode.EXECUTION_MODES

        value = _PermissiveStr('local')
        self._assert_parse_refused(value, EXECUTION_MODE_INVALID, ['local'])

    # ------------------------------------------------------------------
    # A one-item list and a one-item tuple, each in its own test.
    # ------------------------------------------------------------------
    def test_one_item_list_gives_invalid(self):
        self._assert_parse_refused(
            ['local'], EXECUTION_MODE_INVALID, ['local'])

    def test_one_item_tuple_gives_invalid(self):
        self._assert_parse_refused(
            ('local',), EXECUTION_MODE_INVALID, ['local'])

    # ------------------------------------------------------------------
    # A multi-item list and a multi-item tuple, each in its own test.  Every
    # supplied element is checked so an attribute or repr carrying only the
    # second element cannot slip through.
    # ------------------------------------------------------------------
    def test_multi_item_list_gives_multiple(self):
        value = ['local', 'remote']
        self._assert_parse_refused(
            value, EXECUTION_MODE_MULTIPLE, ['local', 'remote'])

    def test_multi_item_tuple_gives_multiple(self):
        value = ('github', 'remote')
        self._assert_parse_refused(
            value, EXECUTION_MODE_MULTIPLE, ['github', 'remote'])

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
                self._assert_evidence_refused(
                    mode, False, EXECUTION_MODE_EVIDENCE_UNAVAILABLE)

    def test_require_evidence_for_mode_one(self):
        self._assert_evidence_refused(
            'local', 1, EXECUTION_MODE_EVIDENCE_UNAVAILABLE)

    def test_require_evidence_for_mode_none(self):
        self._assert_evidence_refused(
            'local', None, EXECUTION_MODE_EVIDENCE_UNAVAILABLE)


if __name__ == '__main__':
    unittest.main()
