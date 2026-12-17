"""#2793: hosted exact-head test workflow path and runner label have one definition."""

import ast
from pathlib import Path
import unittest

from llmtool import ci_profile, remote_test, settings_migration, task_store

PACKAGE = Path(__file__).resolve().parents[1] / 'llmtool'
WORKFLOW_PATH = '.github/workflows/llmtool-remote-test.yml'
RUNNER_LABEL = 'ubuntu-24.04'
DISPATCH_PATH = 'actions/workflows/llmtool-remote-test.yml/dispatches'


def _string_constants(path):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    return {
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and type(node.value) is str
    }


class HostedTestWorkflowOneDefinitionTests(unittest.TestCase):
    def test_one_definition_has_main_values(self):
        self.assertEqual(ci_profile.HOSTED_TEST_WORKFLOW_PATH, WORKFLOW_PATH)
        self.assertEqual(ci_profile.HOSTED_TEST_RUNNER_LABEL, RUNNER_LABEL)

    def test_three_modules_agree_with_one_definition(self):
        path = ci_profile.HOSTED_TEST_WORKFLOW_PATH
        label = ci_profile.HOSTED_TEST_RUNNER_LABEL
        self.assertEqual(remote_test._HOSTED_WORKFLOW_PATH, path)
        self.assertEqual(remote_test._HOSTED_LABELS, (label,))
        self.assertEqual(task_store._REMOTE_TEST_ACTIONS_WORKFLOW_PATH, path)
        self.assertEqual(task_store._REMOTE_TEST_ACTIONS_LABELS, (label,))
        self.assertEqual(settings_migration.WORKFLOW, path)

    def test_dispatch_address_is_derived_from_the_workflow_path(self):
        self.assertEqual(remote_test._HOSTED_DISPATCH_PATH, DISPATCH_PATH)
        self.assertEqual(
            remote_test._HOSTED_DISPATCH_PATH,
            'actions/workflows/' + ci_profile.HOSTED_TEST_WORKFLOW_PATH.rsplit('/', 1)[-1]
            + '/dispatches',
        )

    def test_modules_keep_no_separate_literal_copies(self):
        modules = ('remote_test_part1.py', 'task_store.py', 'settings_migration.py')
        for name in modules:
            constants = _string_constants(PACKAGE / name)
            with self.subTest(module=name):
                self.assertNotIn(WORKFLOW_PATH, constants)
                self.assertNotIn(RUNNER_LABEL, constants)
        self.assertNotIn(
            DISPATCH_PATH, _string_constants(PACKAGE / 'remote_test_part1.py'))


if __name__ == '__main__':
    unittest.main()
