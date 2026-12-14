"""#4199: build advisory test-request commands from a Task record."""

import ast
from pathlib import Path
import re
import unittest
from unittest import mock

from llmtool import test_profile
from llmtool import test_request_commands as builder
from llmtool import test_request_run as runner


PACKAGE = Path(__file__).resolve().parents[1] / 'llmtool'
MODULE = PACKAGE / 'test_request_commands.py'


def _task(read_paths=(), write_paths=()):
    return {
        'task_id': 'task-1',
        'developer': {
            'read_paths': list(read_paths),
            'write_paths': list(write_paths),
        },
    }


class TestRequestCommandsTests(unittest.TestCase):
    def test_two_admitted_modules_pin_whole_list_and_pass_runner_check(self):
        task = _task(
            read_paths=['tools/llmtool/tests/test_zeta.py'],
            write_paths=[
                'tools/llmtool/tests/test_alpha.py',
                'tools/llmtool/tests/test_zeta.py',
            ],
        )
        commands = builder.test_request_commands(task)
        expected = [
            {'argv': ['python3', '-m', 'venv', 'venv'], 'cwd': '.'},
            {
                'argv': ['venv/bin/python', '-m', 'pip', 'install', '-r',
                         'tools/llmtool/requirements-ci.txt'],
                'cwd': '.',
            },
            {
                'argv': ['venv/bin/python', '-m', 'pip', 'install',
                         '--no-deps', '-e', 'tools/llmtool'],
                'cwd': '.',
            },
            {
                'argv': ['../../venv/bin/python', '-m', 'unittest',
                         'discover', '-s', 'tests', '-p', 'test_alpha.py'],
                'cwd': 'tools/llmtool',
            },
            {
                'argv': ['../../venv/bin/python', '-m', 'unittest',
                         'discover', '-s', 'tests', '-p', 'test_zeta.py'],
                'cwd': 'tools/llmtool',
            },
        ]
        self.assertEqual(commands, expected)
        self.assertEqual(
            runner._commands(commands),
            [(cmd['argv'], cmd['cwd']) for cmd in expected],
        )
        for cmd in commands:
            self.assertEqual(runner._commands([cmd]), [(cmd['argv'], cmd['cwd'])])

    def test_no_declared_test_module_returns_none(self):
        for task in (
            _task(),
            _task(
                read_paths=['tools/llmtool/llmtool/test_request_commands.py'],
                write_paths=['tools/llmtool/llmtool/test_profile.py'],
            ),
        ):
            with self.subTest(task=task):
                self.assertIsNone(builder.test_request_commands(task))

    def test_other_task_shapes_return_none(self):
        cases = [
            None,
            [],
            'task',
            7,
            {},
            {'developer': None},
            {'developer': []},
            {'developer': {'read_paths': 'not-a-list', 'write_paths': [123, None]}},
        ]
        for value in cases:
            with self.subTest(value=value):
                self.assertIsNone(builder.test_request_commands(value))

    def test_unusable_test_profile_returns_none(self):
        task = _task(read_paths=['tools/llmtool/tests/test_alpha.py'])
        with mock.patch.object(test_profile, 'default_profile', return_value=None):
            self.assertIsNone(builder.test_request_commands(task))
        with mock.patch.object(test_profile, 'default_profile',
                               side_effect=RuntimeError('broken')):
            self.assertIsNone(builder.test_request_commands(task))
        with mock.patch.object(test_profile, 'default_profile',
                               return_value='not-a-profile'):
            self.assertIsNone(builder.test_request_commands(task))
        script_only = test_profile.TestProfile((
            (re.compile(r'scripts/test_[A-Za-z0-9_]+\.py\Z'), 'script'),
        ))
        with mock.patch.object(test_profile, 'default_profile',
                               return_value=script_only):
            self.assertIsNone(builder.test_request_commands(task))

    def test_unadmitted_test_files_are_left_out(self):
        task = _task(
            read_paths=[
                'scripts/test_script.py',
                'tools/llmtool/tests/helper.py',
                'tools/llmtool/tests/test_Upper.py',
                'other/tests/test_other.py',
            ],
            write_paths=['tools/llmtool/tests/test_kept.py'],
        )
        commands = builder.test_request_commands(task)
        self.assertIsNotNone(commands)
        self.assertEqual(len(commands), 4)
        self.assertEqual(
            commands[3],
            {
                'argv': ['../../venv/bin/python', '-m', 'unittest',
                         'discover', '-s', 'tests', '-p', 'test_kept.py'],
                'cwd': 'tools/llmtool',
            },
        )

    def test_only_offer_names_the_command_builder(self):
        users = []
        for path in sorted(PACKAGE.rglob('*.py')):
            if path == MODULE:
                continue
            text = path.read_text(encoding='utf-8')
            if 'test_request_commands' in text:
                users.append(path.relative_to(PACKAGE).as_posix())
            if path == PACKAGE / 'test_request_offer.py':
                continue
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    self.assertFalse(
                        any(alias.name.split('.')[-1] == 'test_request_commands'
                            for alias in node.names),
                        path.name,
                    )
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ''
                    self.assertNotEqual(
                        module.split('.')[-1], 'test_request_commands', path.name)
                    if module in ('', 'llmtool'):
                        self.assertFalse(
                            any(alias.name == 'test_request_commands'
                                for alias in node.names),
                            path.name,
                        )
        self.assertEqual(users, ['test_request_offer.py'])


if __name__ == '__main__':
    unittest.main()
