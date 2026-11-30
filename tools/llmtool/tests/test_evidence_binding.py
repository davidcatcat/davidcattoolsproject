"""#2793 A13.2: evidence is accepted only when all four bindings match."""
import re
import unittest

from llmtool.evidence_binding import (
    EVIDENCE_COMMIT_AMBIGUOUS,
    EVIDENCE_COMMIT_MISMATCH,
    EVIDENCE_MISSING,
    EVIDENCE_MODE_MISMATCH,
    EVIDENCE_OUTCOME_INVALID,
    EVIDENCE_PROJECT_MISMATCH,
    EVIDENCE_SELECTION_AMBIGUOUS,
    EVIDENCE_SELECTION_MISMATCH,
    EVIDENCE_UNVERIFIED,
    evidence_binding_status,
)

PROJECT = 'example/project'
COMMIT = '0123456789abcdef0123456789abcdef01234567'
OTHER_COMMIT = 'fedcba9876543210fedcba9876543210fedcba98'
SELECTION = ('tests/test_alpha.py', 'tests/test_beta.py')
REFUSAL_CODE = re.compile(r'[A-Z][A-Z0-9_]*\Z')


def expected(**overrides):
    value = {
        'project': PROJECT,
        'commit': COMMIT,
        'mode': 'remote',
        'selection': SELECTION,
    }
    value.update(overrides)
    return value


def evidence(**overrides):
    value = {
        'project': PROJECT,
        'commit': COMMIT,
        'mode': 'remote',
        'results': {'tests/test_alpha.py': 'PASS', 'tests/test_beta.py': 'FAIL'},
    }
    value.update(overrides)
    return value


class EvidenceBindingTests(unittest.TestCase):
    def assertRefused(self, item, wanted, expected_value=None):
        accepted, code = evidence_binding_status(
            item, expected=expected_value if expected_value is not None else expected())
        self.assertIs(accepted, False)
        self.assertEqual(code, wanted)
        self.assertRegex(code, REFUSAL_CODE)
        self.assertNotEqual(code, 'NOT_TESTED')

    def test_all_four_bindings_are_accepted(self):
        accepted, code = evidence_binding_status(evidence(), expected=expected())
        self.assertIs(accepted, True)
        self.assertIsNone(code)

    def test_every_missing_binding_is_refused(self):
        for key in ('project', 'commit', 'mode', 'results'):
            with self.subTest(key=key):
                item = evidence()
                item.pop(key)
                self.assertRefused(item, EVIDENCE_MISSING)

    def test_non_mapping_evidence_is_refused(self):
        for item in (None, [], 'evidence', 7):
            with self.subTest(item=item):
                accepted, code = evidence_binding_status(item, expected=expected())
                self.assertIs(accepted, False)
                self.assertRegex(code, REFUSAL_CODE)
                self.assertNotEqual(code, 'NOT_TESTED')

    def test_project_mismatch_is_refused_without_the_value(self):
        self.assertRefused(evidence(project='example/other'),
                           EVIDENCE_PROJECT_MISMATCH)
        accepted, code = evidence_binding_status(
            evidence(project='example/other'), expected=expected())
        self.assertIs(accepted, False)
        self.assertNotIn('example/other', code)

    def test_full_commit_mismatch_is_refused(self):
        self.assertRefused(evidence(commit=OTHER_COMMIT),
                           EVIDENCE_COMMIT_MISMATCH)

    def test_abbreviated_commit_is_ambiguous(self):
        for value in (COMMIT[:7], COMMIT[:39]):
            with self.subTest(value=value):
                self.assertRefused(evidence(commit=value),
                                   EVIDENCE_COMMIT_AMBIGUOUS)
                _accepted, code = evidence_binding_status(
                    evidence(commit=value), expected=expected())
                self.assertNotIn(value, code)

    def test_empty_or_non_string_commit_is_missing(self):
        for value in ('', 123, None):
            with self.subTest(value=value):
                self.assertRefused(evidence(commit=value), EVIDENCE_MISSING)

    def test_commit_not_a_full_object_name_is_unverified(self):
        for value in ('z' * 40, COMMIT + '0'):
            with self.subTest(value=value):
                self.assertRefused(evidence(commit=value), EVIDENCE_UNVERIFIED)

    def test_mode_mismatch_is_refused(self):
        for value in ('local', 'github'):
            with self.subTest(value=value):
                self.assertRefused(evidence(mode=value), EVIDENCE_MODE_MISMATCH)

    def test_unknown_mode_is_unverified(self):
        self.assertRefused(evidence(mode='hosted'), EVIDENCE_UNVERIFIED)

    def test_non_string_evidence_mode_is_refused(self):
        # A truthy non-string mode must not reach set membership (which would
        # raise TypeError) and must never be echoed in the refusal code.
        for value in (['remote'], {'remote': True}, 1, True, None, b'remote'):
            with self.subTest(value=value):
                self.assertRefused(evidence(mode=value), EVIDENCE_UNVERIFIED)
                _accepted, code = evidence_binding_status(
                    evidence(mode=value), expected=expected())
                self.assertNotIn(str(value), code)

    def test_selection_must_match_exactly(self):
        cases = (
            {'tests/test_alpha.py': 'PASS'},
            {'tests/test_alpha.py': 'PASS', 'tests/test_beta.py': 'FAIL',
             'tests/test_gamma.py': 'PASS'},
            {},
        )
        for results in cases:
            with self.subTest(results=results):
                self.assertRefused(evidence(results=results),
                                   EVIDENCE_SELECTION_MISMATCH)

    def test_each_selected_test_needs_a_known_outcome(self):
        for outcome in ('', 'not-a-result', None, 1):
            with self.subTest(outcome=outcome):
                self.assertRefused(
                    evidence(results={'tests/test_alpha.py': 'PASS',
                                      'tests/test_beta.py': outcome}),
                    EVIDENCE_OUTCOME_INVALID)

    def test_ambiguous_expected_selection_is_refused(self):
        self.assertRefused(
            evidence(), EVIDENCE_SELECTION_AMBIGUOUS,
            expected_value=expected(selection=SELECTION + SELECTION[:1]))

    def test_unverifiable_expected_bindings_are_refused(self):
        cases = (
            None,
            {},
            expected(project=''),
            expected(commit=COMMIT[:7]),
            expected(mode='hosted'),
            expected(mode=['remote']),
            expected(mode={'remote': True}),
            expected(selection=()),
            expected(selection='tests/test_alpha.py'),
            expected(selection=('tests/test_alpha.py', 7)),
        )
        for value in cases:
            with self.subTest(value=value):
                accepted, code = evidence_binding_status(evidence(), expected=value)
                self.assertIs(accepted, False)
                self.assertEqual(code, EVIDENCE_UNVERIFIED)
                self.assertRegex(code, REFUSAL_CODE)
                self.assertNotEqual(code, 'NOT_TESTED')

    def test_refusal_is_never_a_substitute_or_manual_acceptance(self):
        refusals = ('NOT_TESTED', 'SUBSTITUTE', 'MANUAL_ACCEPTANCE')
        cases = (
            (evidence(), expected(mode='local')),
            (evidence(project='example/other'), expected()),
            (evidence(commit=COMMIT[:7]), expected()),
            (evidence(results={}), expected()),
        )
        for item, expected_value in cases:
            with self.subTest(item=item, expected=expected_value):
                accepted, code = evidence_binding_status(
                    item, expected=expected_value)
                self.assertIs(accepted, False)
                self.assertNotIn(code, refusals)


if __name__ == '__main__':
    unittest.main()
