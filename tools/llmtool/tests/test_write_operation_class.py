"""#2793 tests: a named write action maps to its O5 consent operation.

Covers :func:`llmtool.write_operation_class.classify_write_action`: each
named write action maps to its stated operation class, and every operation
returned is a member of
:data:`llmtool.external_write_authorization.ALLOWED_OPERATIONS` imported
from the external write authorization module, not copied. Unlisted action
names -- including read-only actions such as ``fetch``, ``view`` and
``list`` -- and non-string inputs refuse with the fixed code
:data:`llmtool.write_operation_class.REFUSE_UNKNOWN_ACTION`; the refusal
never shows the input. The tested function is pure, and these tests
perform no I/O.
"""

import unittest

from llmtool import external_write_authorization
from llmtool import write_operation_class


_WRITE_ACTIONS = (
    'git_push',
    'pr_create',
    'pr_edit',
    'pr_comment',
    'issue_create',
    'issue_edit',
    'issue_comment',
    'pr_merge',
)


class WriteActionMappingTest(unittest.TestCase):
    def assert_maps(self, action, operation):
        self.assertEqual(write_operation_class.classify_write_action(action),
                         operation, action)

    def test_git_push_maps_to_branch_push(self):
        self.assert_maps('git_push', 'branch_push')

    def test_pr_actions_map_to_pull_request_write(self):
        for action in ('pr_create', 'pr_edit', 'pr_comment'):
            self.assert_maps(action, 'pull_request_write')

    def test_issue_actions_map_to_issue_write(self):
        for action in ('issue_create', 'issue_edit', 'issue_comment'):
            self.assert_maps(action, 'issue_write')

    def test_pr_merge_maps_to_merge(self):
        self.assert_maps('pr_merge', 'merge')

    def test_every_returned_operation_is_in_the_imported_allowed_set(self):
        for action in _WRITE_ACTIONS:
            operation = write_operation_class.classify_write_action(action)
            self.assertIn(operation,
                          external_write_authorization.ALLOWED_OPERATIONS,
                          action)

    def test_the_mapping_covers_exactly_the_allowed_operations(self):
        operations = {write_operation_class.classify_write_action(action)
                      for action in _WRITE_ACTIONS}
        self.assertEqual(operations,
                         set(external_write_authorization.ALLOWED_OPERATIONS))


class WriteActionRefusalTest(unittest.TestCase):
    REFUSE = write_operation_class.REFUSE_UNKNOWN_ACTION

    def assert_refuses(self, value):
        self.assertEqual(write_operation_class.classify_write_action(value),
                         self.REFUSE, repr(value))

    def test_read_only_actions_refuse(self):
        for action in ('fetch', 'view', 'list'):
            self.assert_refuses(action)

    def test_unlisted_action_names_refuse(self):
        for action in ('git_pull', 'clone', 'GIT_PUSH', 'git_push ',
                       'unknown_action', ''):
            self.assert_refuses(action)

    def test_non_strings_refuse(self):
        for value in (None, 123, 4.5, True, b'git_push', [], (), {},
                      ('git_push',)):
            self.assert_refuses(value)

    def test_refusal_is_fixed_and_never_shows_the_input(self):
        self.assertIsInstance(self.REFUSE, str)
        self.assertTrue(self.REFUSE)
        for value in ('fetch', 'view', 'list',
                      'some-entirely-unlisted-action'):
            self.assert_refuses(value)
            self.assertNotIn(value, self.REFUSE, repr(value))
        for value in (None, 123, b'git_push', ['view']):
            self.assert_refuses(value)
            self.assertNotIn(repr(value), self.REFUSE, repr(value))

    def test_refusal_is_not_itself_an_allowed_operation(self):
        self.assertNotIn(self.REFUSE,
                         external_write_authorization.ALLOWED_OPERATIONS)


if __name__ == '__main__':
    unittest.main()
