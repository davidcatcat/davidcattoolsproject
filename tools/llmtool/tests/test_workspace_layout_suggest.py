"""Tests for tools/llmtool/llmtool/workspace_layout_suggest.py.

One test class around the single function
``suggest_workspace_layout(home, key)``. All home paths are made-up
absolute paths under /synthetic; nothing touches the real file system.
"""

import os
import unittest
from unittest import mock

from llmtool import workspace_layout_suggest as wls

HOME = '/synthetic/fixture-root'
WORKSPACES = '/'.join((HOME, '.local', 'share', 'llmtool-dev-workspaces'))
CODE = 'INVALID_LAYOUT_INPUT'


class SuggestWorkspaceLayoutTest(unittest.TestCase):
    def assert_refused(self, home, key):
        with self.assertRaises(ValueError) as caught:
            wls.suggest_workspace_layout(home, key)
        # The refusal is the fixed code itself, so it can never name a
        # value: the message equals the constant exactly.
        self.assertEqual(caught.exception.args, (CODE,))
        self.assertEqual(str(caught.exception), CODE)

    def test_valid_home_and_key_yield_stated_pair(self):
        home = HOME + '/a/b'
        key = 'proj-42'
        workspace_root, tasks_root = wls.suggest_workspace_layout(home, key)
        self.assertEqual(workspace_root,
                         WORKSPACES + '/' + key)
        self.assertEqual(tasks_root, workspace_root + '/tasks')

    def test_tasks_root_is_a_strict_child_of_the_workspace_root(self):
        workspace_root, tasks_root = wls.suggest_workspace_layout(
            HOME, 'k')
        self.assertTrue(tasks_root.startswith(workspace_root))
        self.assertNotEqual(tasks_root, workspace_root)
        self.assertNotIn(workspace_root, tasks_root[:-len(workspace_root)])

    def test_single_character_and_boundary_length_keys_are_accepted(self):
        for key in ('k', 'a' * 64):
            workspace_root, _ = wls.suggest_workspace_layout(HOME, key)
            self.assertEqual(workspace_root,
                             WORKSPACES + '/' + key)

    def test_invalid_keys_refuse_with_fixed_code(self):
        for key in ('', 'A', 'Proj', 'a' * 65, '-p', 'p-', 'p p',
                    'proj_1', 12, None, b'key'):
            self.assert_refused(HOME, key)

    def test_invalid_home_paths_refuse_with_fixed_code(self):
        for home in ('rel/fixture',
                     'fixture-root',
                     '/synthetic/..',
                     '/synthetic//x',
                     '/synthetic/x/./y',
                     '/synthetic/x/',
                     '/synthetic',
                     '/',
                     '',
                     None,
                     3,
                     ('/synthetic',)):
            self.assert_refused(home, 'k')

    def test_call_uses_no_io(self):
        with (mock.patch('builtins.open', mock.Mock()) as opened,
              mock.patch.object(os, 'stat', mock.Mock()) as stat,
              mock.patch.object(os, 'listdir', mock.Mock()) as listdir,
              mock.patch.object(os, 'makedirs', mock.Mock()) as makedirs,
              mock.patch.object(os, 'mkdir', mock.Mock()) as mkdir):
            pair = wls.suggest_workspace_layout(HOME, 'proj-42')
            self.assert_refused(HOME, '')
        self.assertEqual(opened.call_count, 0)
        self.assertEqual(stat.call_count, 0)
        self.assertEqual(listdir.call_count, 0)
        self.assertEqual(makedirs.call_count, 0)
        self.assertEqual(mkdir.call_count, 0)
        self.assertEqual(pair, (WORKSPACES + '/proj-42',
                                WORKSPACES + '/proj-42/tasks'))

    def test_suggestion_creates_nothing(self):
        workspace_root, tasks_root = wls.suggest_workspace_layout(
            HOME, 'proj-42')
        self.assertFalse(os.path.exists(workspace_root))
        self.assertFalse(os.path.exists(tasks_root))


if __name__ == '__main__':
    unittest.main()
