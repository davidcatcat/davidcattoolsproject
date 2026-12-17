import json
import unittest
from unittest.mock import patch

from llmtool import task_submission_cli


def _task():
    return {
        'task_id': 'a' * 32, 'run_id': 'b' * 32,
        'task_binding': {'contract_digest': 'c' * 64},
        'task_contract': {'goal': 'bounded goal', 'criteria': [],
                          'test_commands': [['python3', '-m', 'unittest']]},
    }


def _prompt(policy):
    with patch.object(task_submission_cli, '_remote_receipt_test_policy',
                      return_value=policy):
        return task_submission_cli._codex_direct_prompt(
            _task(), source_sha='d' * 40, read_paths=['src.py'],
            write_paths=['src.py'], acceptance=['expected behavior'],
            pm_goal='selected Developer goal', model='gpt-6-luna',
            reasoning_effort='high')


class CodexPromptBytecodeTests(unittest.TestCase):
    def test_remote_prompt_forbids_bytecode_folder_and_worktree_cache_folder(self):
        prompt = _prompt('REMOTE_RECEIPT')
        self.assertIn('Do not run unittest in the sandbox.', prompt)
        self.assertIn('via llmtool task remote-test.', prompt)
        self.assertIn('python3 -m py_compile on changed files', prompt)
        self.assertIn('tests[] lists commands actually run.', prompt)
        self.assertIn('keeps bytecode outside the worktree', prompt)
        self.assertIn('do not set a bytecode folder or cache variable yourself', prompt)
        self.assertIn('leave no cache folder', prompt)
        self.assertIn('in the worktree', prompt)
        self.assertIn('refused whole', prompt)
        packet = json.loads(prompt.split('TASK_CONTRACT_JSON=', 1)[1])
        self.assertEqual(packet['test_policy'], 'REMOTE_RECEIPT')
        self.assertIn('remote_test_bytecode_rule', packet)

    def test_local_prompt_is_unchanged_and_has_no_bytecode_rule(self):
        prompt = _prompt('LOCAL')
        static = prompt.split('TASK_CONTRACT_JSON=', 1)[0]
        self.assertIn('Run only listed test_commands;', static)
        self.assertNotIn('bytecode', prompt)
        self.assertNotIn('cache folder', prompt)
        packet = json.loads(prompt.split('TASK_CONTRACT_JSON=', 1)[1])
        self.assertEqual(packet['test_policy'], 'LOCAL')
        self.assertNotIn('remote_test_bytecode_rule', packet)


if __name__ == '__main__':
    unittest.main()
