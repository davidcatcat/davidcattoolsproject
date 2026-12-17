"""#2793 piece 4: submission default test commands take folders from the layout."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import task_submission_cli
from llmtool.test_layout import TestLayout

_MAIN_FOLDER = 'tools/llmtool/tests'
_OTHER_LAYOUT = TestLayout(
    search_dirs=('pkg/tests',),
    unittest_dirs=('pkg/tests',),
    unittest_discovery_root='tests',
    unittest_discovery_cwd='pkg',
)


def _admitted_stems(task):
    """Stand-in for remote admission: admit every evidence test module."""
    return [Path(item['path']).stem
            for item in task['completion']['evidence']['tests']]


def _task(test_commands=None):
    contract = {'goal': 'bounded goal', 'criteria': []}
    if test_commands is not None:
        contract['test_commands'] = test_commands
    return {'task_id': 'a' * 32, 'run_id': 'b' * 32,
            'task_binding': {'contract_digest': 'c' * 64},
            'task_contract': contract}


def _paths(task, read_paths):
    with patch.object(task_submission_cli.remote_test, '_admitted_modules',
                      side_effect=_admitted_stems):
        return task_submission_cli._remote_task_test_paths(task, read_paths=read_paths)


def _prompt_commands(read_paths):
    with patch.object(task_submission_cli, '_remote_receipt_test_policy',
                      return_value='LOCAL'):
        prompt = task_submission_cli._codex_direct_prompt(
            _task(), source_sha='d' * 40, read_paths=read_paths,
            write_paths=['src.py'], acceptance=['ok'], pm_goal='g',
            model='codex-test', reasoning_effort='high')
    packet = json.loads(prompt.split('TASK_CONTRACT_JSON=', 1)[1])
    return packet['test_commands']


def _command(start, name, cwd):
    return {'argv': ['python3', '-m', 'unittest', 'discover', '-s', start,
                     '-p', name], 'cwd': cwd}


class DefaultLayoutMatchesMainTest(unittest.TestCase):
    READ = [f'{_MAIN_FOLDER}/test_beta.py', f'{_MAIN_FOLDER}/test_alpha.py',
            f'{_MAIN_FOLDER}/sub/test_nested.py', f'{_MAIN_FOLDER}/helper.py',
            'scripts/test_script.py', 'src.py']

    def test_remote_task_test_paths_match_main(self):
        self.assertEqual(_paths(_task(), self.READ), (
            f'{_MAIN_FOLDER}/test_alpha.py', f'{_MAIN_FOLDER}/test_beta.py'))

    def test_remote_task_contract_command_shape_matches_main(self):
        good = _task([_command(_MAIN_FOLDER, 'test_alpha.py', '.')])
        self.assertEqual(_paths(good, ()), (f'{_MAIN_FOLDER}/test_alpha.py',))
        for bad in (_command('tests', 'test_alpha.py', '.'),
                    _command(_MAIN_FOLDER, 'test_alpha.py', 'tools')):
            self.assertEqual(_paths(_task([bad]), ()), ())

    def test_codex_prompt_commands_match_main(self):
        self.assertEqual(_prompt_commands(self.READ), [
            _command(_MAIN_FOLDER, 'test_beta.py', '.'),
            _command(_MAIN_FOLDER, 'test_alpha.py', '.'),
        ])


class OtherLayoutChangesFoldersTest(unittest.TestCase):
    READ = ['pkg/tests/test_alpha.py', f'{_MAIN_FOLDER}/test_beta.py', 'src.py']

    def setUp(self):
        patcher = patch.object(task_submission_cli, '_submission_test_layout',
                               return_value=_OTHER_LAYOUT)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_remote_task_test_paths_follow_layout(self):
        self.assertEqual(_paths(_task(), self.READ), ('pkg/tests/test_alpha.py',))
        good = _task([_command('tests', 'test_alpha.py', 'pkg')])
        self.assertEqual(_paths(good, ()), ('pkg/tests/test_alpha.py',))
        main_shape = _task([_command(_MAIN_FOLDER, 'test_alpha.py', '.')])
        self.assertEqual(_paths(main_shape, ()), ())

    def test_codex_prompt_commands_follow_layout(self):
        self.assertEqual(_prompt_commands(self.READ),
                         [_command('tests', 'test_alpha.py', 'pkg')])


if __name__ == '__main__':
    unittest.main()
