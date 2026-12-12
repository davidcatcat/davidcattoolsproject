"""Pins for ``llmtool.treeguard_created.decide`` (task 3989).

``decide`` is given the verdict, code and fields llmtool read from a create
answer and the name that was asked for.  Only the exact shape TreeGuard
promises for a create done with the code CREATED is trusted; everything else
is untrusted and carries no path.  The module is pure: the tests also pin
that its arguments are never changed.

The test data is ordinary strings only: generic worktree names and paths, no
credential-shaped values.
"""

import unittest

import llmtool.treeguard_created as created
from llmtool.treeguard_created import Decision, decide


ASKED = 'task-alpha'
NAME = 'task-alpha'
PATH = '/work/task-alpha'
TRUSTED_FIELDS = {'name': NAME, 'worktree_path': PATH}


def _fields():
    """Return a fresh, unshared copy of the trusted fields."""
    return dict(TRUSTED_FIELDS)


class DecideCreatedTest(unittest.TestCase):
    def test_done_created_matching_name_is_created_with_its_path(self):
        # A done answer with the code CREATED whose name is the name asked
        # for and whose path is a non-empty string: created, and the path is
        # given unchanged.
        fields = _fields()
        self.assertEqual(
            decide(created.DONE, created.CREATED_CODE, fields, ASKED),
            Decision(created.CREATED, worktree_path=PATH))
        self.assertIsInstance(fields['worktree_path'], str)
        self.assertEqual(fields['worktree_path'], PATH)

    def test_a_single_trusted_input_shape_passes(self):
        self.assertEqual(
            decide(created.DONE, created.CREATED_CODE,
                   {'name': NAME, 'worktree_path': PATH}, ASKED),
            Decision(created.CREATED, worktree_path=PATH))


class DecideNotTrustedTest(unittest.TestCase):
    def assertUntrusted(self, verdict, code, fields, asked_name):
        with self.subTest(verdict=verdict, code=code,
                          fields=fields, asked_name=asked_name):
            decision = decide(verdict, code, fields, asked_name)
            self.assertEqual(decision, Decision(created.UNTRUSTED))
            self.assertEqual(decision.outcome, created.UNTRUSTED)
            self.assertIsNone(decision.worktree_path)

    def test_any_other_verdict_is_not_trusted(self):
        self.assertUntrusted('refused', created.CREATED_CODE, _fields(), ASKED)
        self.assertUntrusted('not_trusted', created.CREATED_CODE, _fields(), ASKED)
        self.assertUntrusted(None, created.CREATED_CODE, _fields(), ASKED)
        self.assertUntrusted('', created.CREATED_CODE, _fields(), ASKED)

    def test_any_other_code_is_not_trusted(self):
        self.assertUntrusted(created.DONE, 'CREATED_EXTRA', _fields(), ASKED)
        self.assertUntrusted(created.DONE, 'created', _fields(), ASKED)
        self.assertUntrusted(created.DONE, None, _fields(), ASKED)
        self.assertUntrusted(created.DONE, '', _fields(), ASKED)

    def test_a_name_that_differs_from_the_name_asked_for_is_not_trusted(self):
        self.assertUntrusted(created.DONE, created.CREATED_CODE, _fields(),
                             'task-beta')
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': 'task-beta', 'worktree_path': PATH}, ASKED)
        # Uppercase and padded spellings are a different worktree's name.
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': 'task-alpha ', 'worktree_path': PATH},
                             ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': 'Task-alpha', 'worktree_path': PATH},
                             ASKED)

    def test_a_missing_or_empty_or_non_string_name_is_not_trusted(self):
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'worktree_path': PATH}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': '', 'worktree_path': PATH}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': '  ', 'worktree_path': PATH}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': None, 'worktree_path': PATH}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': 1, 'worktree_path': PATH}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': NAME, 'worktree_path': PATH}, '')

    def test_a_missing_or_empty_or_non_string_path_is_not_trusted(self):
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': NAME}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': NAME, 'worktree_path': ''}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': NAME, 'worktree_path': None}, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': NAME, 'worktree_path': 1}, ASKED)

    def test_any_field_other_than_name_and_worktree_path_is_not_trusted(self):
        fields = _fields()
        fields['branch'] = 'feat/task-alpha'
        self.assertUntrusted(created.DONE, created.CREATED_CODE, fields, ASKED)
        fields = _fields()
        fields['generation'] = 1
        self.assertUntrusted(created.DONE, created.CREATED_CODE, fields, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             {'name': NAME, 'worktree_path': PATH,
                              'worktree_path_again': PATH}, ASKED)

    def test_an_asked_name_that_is_not_a_non_empty_string_is_not_trusted(self):
        self.assertUntrusted(created.DONE, created.CREATED_CODE, _fields(), '')
        self.assertUntrusted(created.DONE, created.CREATED_CODE, _fields(), '  ')
        self.assertUntrusted(created.DONE, created.CREATED_CODE, _fields(), None)
        self.assertUntrusted(created.DONE, created.CREATED_CODE, _fields(), 1)

    def test_fields_that_are_not_a_mapping_is_not_trusted(self):
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             ('name', NAME), ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE, None, ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE, [], ASKED)
        self.assertUntrusted(created.DONE, created.CREATED_CODE,
                             'name=worktree_path', ASKED)


class DecideDoesNotChangeItsArgumentsTest(unittest.TestCase):
    def test_the_input_is_never_changed(self):
        fields = _fields()
        fields_before = dict(fields)
        asked = ASKED
        decision = decide(created.DONE, created.CREATED_CODE, fields, asked)
        self.assertEqual(decision, Decision(created.CREATED,
                                            worktree_path=PATH))
        # The fields mapping is untouched by the call.
        self.assertEqual(fields, fields_before)
        self.assertEqual(list(fields), list(fields_before))
        self.assertIsInstance(fields, dict)
        # The asked name is still what it was, and a second call on the
        # same inputs reaches the same decision (pure, no side effects).
        self.assertEqual(asked, ASKED)
        self.assertIsInstance(asked, str)
        self.assertEqual(
            decision,
            decide(created.DONE, created.CREATED_CODE, fields, asked))

    def test_the_input_is_never_changed_on_an_untrusted_answer(self):
        fields = _fields()
        fields_before = dict(fields)
        fields['branch'] = 'feat/task-alpha'
        decision = decide(created.DONE, created.CREATED_CODE, fields,
                          'task-beta')
        self.assertEqual(decision, Decision(created.UNTRUSTED))
        self.assertIsNone(decision.worktree_path)
        self.assertEqual(fields['name'], fields_before['name'])
        self.assertEqual(fields['worktree_path'], fields_before['worktree_path'])


if __name__ == '__main__':
    unittest.main()
