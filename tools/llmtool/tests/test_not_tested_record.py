"""#2793 H3b: bounded NOT_TESTED record for zero-check projects."""

import re
import unittest

from llmtool.not_tested_record import (
    MAX_REASON_LENGTH,
    MAX_SCOPE_LENGTH,
    STATUS_NOT_TESTED,
    NotTestedRecord,
    NotTestedRecordError,
    build_not_tested_record,
)

_SCOPE = 'single module with no automated checks'
_REASON = 'project configuration explicitly selects zero automated checks'

_REFUSAL_CODE_RE = re.compile(r'\A[A-Z][A-Z0-9_]*\Z')


class ZeroCheckRecordTests(unittest.TestCase):
    def test_empty_collection_builds_a_not_tested_record(self):
        for checks in ((), [], set(), frozenset(), {}):
            with self.subTest(checks=checks):
                record = build_not_tested_record(checks, _SCOPE, _REASON)
                self.assertIsInstance(record, NotTestedRecord)
                self.assertEqual(record.status, STATUS_NOT_TESTED)
                self.assertEqual(record.scope, _SCOPE)
                self.assertEqual(record.reason, _REASON)
                self.assertIs(record.automated_pass, False)
                self.assertNotEqual(record.status, 'PASS')

    def test_record_is_immutable(self):
        record = build_not_tested_record((), _SCOPE, _REASON)
        for attr in ('status', 'scope', 'reason', 'automated_pass'):
            with self.subTest(attr=attr):
                with self.assertRaises(AttributeError):
                    setattr(record, attr, 'changed')

    def test_direct_construction_cannot_claim_pass(self):
        with self.assertRaises(NotTestedRecordError) as caught:
            NotTestedRecord(status='PASS', scope=_SCOPE, reason=_REASON)
        self.assertEqual(str(caught.exception), 'NOT_TESTED_RECORD_INVALID')

    def test_values_are_trimmed_to_their_bounds(self):
        scope = '  ' + 's' * MAX_SCOPE_LENGTH + '  '
        reason = '  ' + 'r' * MAX_REASON_LENGTH + '  '
        record = build_not_tested_record((), scope, reason)
        self.assertEqual(record.scope, 's' * MAX_SCOPE_LENGTH)
        self.assertEqual(record.reason, 'r' * MAX_REASON_LENGTH)


class RequiredCheckRefusalTests(unittest.TestCase):
    def _assert_refused(self, checks, code, marker):
        with self.assertRaises(NotTestedRecordError) as caught:
            build_not_tested_record(checks, _SCOPE, _REASON)
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(str(error), code)
        self.assertRegex(code, _REFUSAL_CODE_RE)
        self.assertNotIn(marker, str(error))

    def test_one_required_check_is_refused(self):
        self._assert_refused(
            ('lint the module',), 'NOT_TESTED_REQUIRED_CHECKS_PRESENT',
            'lint the module')

    def test_several_required_checks_are_refused(self):
        self._assert_refused(
            ('lint the module', 'run the suite'),
            'NOT_TESTED_REQUIRED_CHECKS_PRESENT',
            'lint the module')

    def test_mapping_of_required_checks_is_refused(self):
        self._assert_refused(
            {'lint': 'local'}, 'NOT_TESTED_REQUIRED_CHECKS_PRESENT', 'lint')

    def test_container_subclasses_cannot_hide_a_required_check(self):
        class HidingList(list):
            def __iter__(self):
                return iter(())

            def __len__(self):
                return 0

        class HidingDict(dict):
            def __iter__(self):
                return iter(())

            def __len__(self):
                return 0

        cases = (
            (HidingList(['lint the module']), 'lint the module'),
            (HidingDict({'lint': 'local'}), 'lint'),
        )
        for checks, marker in cases:
            with self.subTest(container=type(checks).__name__):
                self._assert_refused(
                    checks, 'NOT_TESTED_CHECKS_UNKNOWN', marker)

    def test_unknown_check_configuration_is_refused(self):
        for checks in (None, 'lint the module', 0, iter(('lint',))):
            with self.subTest(checks=checks):
                self._assert_refused(
                    checks, 'NOT_TESTED_CHECKS_UNKNOWN', 'lint')


class TextRefusalTests(unittest.TestCase):
    def _assert_refused(self, scope, reason, code, marker):
        with self.assertRaises(NotTestedRecordError) as caught:
            build_not_tested_record((), scope, reason)
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(str(error), code)
        self.assertRegex(code, _REFUSAL_CODE_RE)
        self.assertNotIn(marker, str(error))

    def test_scope_must_be_a_non_empty_bounded_string(self):
        marker = 'unlisted scope text'
        cases = (None, '', '   ', marker + 'x' * (MAX_SCOPE_LENGTH + 1), 5)
        for scope in cases:
            with self.subTest(scope=scope):
                self._assert_refused(
                    scope, _REASON, 'NOT_TESTED_SCOPE_INVALID', marker)

    def test_reason_must_be_a_non_empty_bounded_string(self):
        marker = 'unlisted reason text'
        cases = (None, '', '   ', marker + 'x' * (MAX_REASON_LENGTH + 1), 5)
        for reason in cases:
            with self.subTest(reason=reason):
                self._assert_refused(
                    _SCOPE, reason, 'NOT_TESTED_REASON_INVALID', marker)

    def test_scope_bound_is_inclusive(self):
        record = build_not_tested_record((), 's' * MAX_SCOPE_LENGTH, _REASON)
        self.assertEqual(record.scope, 's' * MAX_SCOPE_LENGTH)

    def test_reason_bound_is_inclusive(self):
        record = build_not_tested_record((), _SCOPE, 'r' * MAX_REASON_LENGTH)
        self.assertEqual(record.reason, 'r' * MAX_REASON_LENGTH)


if __name__ == '__main__':
    unittest.main()
