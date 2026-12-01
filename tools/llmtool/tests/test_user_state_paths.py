"""Tests for llmtool.user_state_paths (pure state-path resolution)."""

import os
import unittest
from unittest.mock import patch

from llmtool.project_key import PROJECT_KEY_INVALID, ProjectKeyError
from llmtool.user_state_paths import (
    BOOTSTRAP_REPORT_FILENAME,
    CODE_STATE_DIR_NOT_ABSOLUTE,
    CODE_TASK_ID_INVALID,
    CODE_XDG_STATE_HOME_NOT_ABSOLUTE,
    D6StatePaths,
    RETENTION_DIRNAME,
    UserStateDirError,
    d6_state_paths,
    user_state_dir,
)


class _StrSubclass(str):
    pass


class UserStateDirTests(unittest.TestCase):
    def test_defaults_to_dot_local_state_llmtool_under_home(self):
        self.assertEqual(
            user_state_dir({}, '/synthetic/alice'),
            '/synthetic/alice/.local/state/llmtool',
        )

    def test_uses_absolute_xdg_state_home_unchanged(self):
        self.assertEqual(
            user_state_dir({'XDG_STATE_HOME': '/synthetic/xdg-state'}, '/synthetic/alice'),
            '/synthetic/xdg-state',
        )

    def test_ignores_process_environment(self):
        with patch.dict(os.environ, {'XDG_STATE_HOME': '/synthetic/from-process-env'}):
            self.assertEqual(
                user_state_dir({}, '/synthetic/alice'),
                '/synthetic/alice/.local/state/llmtool',
            )

    def test_refuses_relative_empty_or_invalid_xdg_state_home_without_leaking(self):
        invalid_values = (
            '',
            'relative/state',
            '.',
            '..',
            '/synthetic/bad\0path',
            None,
            123,
            _StrSubclass('/synthetic/subclass'),
        )
        for bad in invalid_values:
            with self.subTest(bad=bad):
                with self.assertRaises(UserStateDirError) as ctx:
                    user_state_dir({'XDG_STATE_HOME': bad}, '/synthetic/alice')
                self.assertEqual(ctx.exception.code, CODE_XDG_STATE_HOME_NOT_ABSOLUTE)
                self.assertEqual(str(ctx.exception), CODE_XDG_STATE_HOME_NOT_ABSOLUTE)
                if isinstance(bad, str) and bad:
                    self.assertNotIn(bad, str(ctx.exception))


class D6StatePathsTests(unittest.TestCase):
    def test_returns_report_path_and_retention_dir_for_valid_inputs(self):
        result = d6_state_paths(
            '/synthetic/alice/.local/state/llmtool',
            'proj-alpha-1',
            'task-001',
        )
        expected_base = '/synthetic/alice/.local/state/llmtool/projects/proj-alpha-1/d6/task-001'
        expected_report = expected_base + '/' + BOOTSTRAP_REPORT_FILENAME
        expected_retention = expected_base + '/' + RETENTION_DIRNAME

        self.assertIsInstance(result, D6StatePaths)
        self.assertEqual(result.bootstrap_report_path, expected_report)
        self.assertEqual(result.retention_dir, expected_retention)
        report_path, retention_dir = result
        self.assertEqual(report_path, expected_report)
        self.assertEqual(retention_dir, expected_retention)

    def test_refuses_invalid_state_dir_without_leaking(self):
        for bad in ('', 'relative/state', '.', '..', '/synthetic/bad\0dir', None, 42):
            with self.subTest(bad=bad):
                with self.assertRaises(UserStateDirError) as ctx:
                    d6_state_paths(bad, 'proj-alpha-1', 'task-001')
                self.assertEqual(ctx.exception.code, CODE_STATE_DIR_NOT_ABSOLUTE)
                self.assertEqual(str(ctx.exception), CODE_STATE_DIR_NOT_ABSOLUTE)
                if isinstance(bad, str) and bad:
                    self.assertNotIn(bad, str(ctx.exception))

    def test_refuses_invalid_project_key_with_project_key_error(self):
        invalid_keys = (
            '',
            'Proj-Alpha',
            'proj_alpha',
            '-proj',
            'proj-',
            'proj/alpha',
            '../escape',
            'a' * 65,
            None,
            123,
            _StrSubclass('proj-alpha'),
        )
        for bad in invalid_keys:
            with self.subTest(bad=bad):
                with self.assertRaises(ProjectKeyError) as ctx:
                    d6_state_paths('/synthetic/state', bad, 'task-001')
                self.assertEqual(ctx.exception.code, PROJECT_KEY_INVALID)
                self.assertEqual(str(ctx.exception), PROJECT_KEY_INVALID)
                if isinstance(bad, str) and bad:
                    self.assertNotIn(bad, str(ctx.exception))

    def test_refuses_invalid_task_id_without_leaking(self):
        invalid_task_ids = (
            '',
            '.',
            '..',
            '../other',
            'a/b',
            '/abs',
            'a/',
            'a\\b',
            'a\0b',
            'a\nb',
            'a\tb',
            'a\x7fb',
            None,
            123,
            b'task-001',
            _StrSubclass('task-001'),
        )
        for bad in invalid_task_ids:
            with self.subTest(bad=bad):
                with self.assertRaises(UserStateDirError) as ctx:
                    d6_state_paths('/synthetic/state', 'proj-alpha-1', bad)
                self.assertEqual(ctx.exception.code, CODE_TASK_ID_INVALID)
                self.assertEqual(str(ctx.exception), CODE_TASK_ID_INVALID)
                if isinstance(bad, str) and bad:
                    self.assertNotIn(bad, str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
