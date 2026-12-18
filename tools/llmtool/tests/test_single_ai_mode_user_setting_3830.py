"""#3830: the user-level single-AI mode settings file.

Design note docs/design/single-ai-mode-3830.md section 2.
Tests use a temporary settings path and policy file; no credential-shaped
string is used. No subprocess, no network.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import repair_policy, single_ai_mode
from llmtool.errors import LLMToolError


BASE = {
    'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 3,
    'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
    'test_fail_max': 5, 'review_fail_max': 6,
    'waiting_notify_after_hours': 24,
}
KEY = 'single_ai_mode'
CLAUDE = frozenset({'claude'})
_ORIGINAL_SETTING_PATH = single_ai_mode.setting_path


class _SettingFiles(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / 'single-ai-mode.json'
        self.policy = self.directory / 'policy.json'
        self.write_policy(BASE)
        for target, name, replacement in (
                (single_ai_mode, 'setting_path', lambda *args: self.path),
                (repair_policy, 'policy_path', lambda *args: self.policy)):
            patcher = patch.object(target, name, side_effect=replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_policy(self, data):
        self.policy.write_text(json.dumps(data), encoding='utf-8')

    def write_setting(self, data):
        self.path.write_text(json.dumps(data), encoding='utf-8')


class ModeFromFileTests(_SettingFiles):
    def test_exact_on_file_turns_mode_on_without_policy_value(self):
        self.write_setting({KEY: True})
        self.assertIs(single_ai_mode.enabled(), True)
        self.assertIs(
            single_ai_mode.same_family_allowed(CLAUDE, 'claude-reviewer'), True)

    def test_exact_on_file_turns_mode_on_with_policy_false(self):
        self.write_policy(dict(BASE, **{KEY: False}))
        self.write_setting({KEY: True})
        self.assertIs(single_ai_mode.enabled(), True)

    def test_exact_on_file_still_answers_when_policy_refuses(self):
        self.write_setting({KEY: True})
        with patch.object(repair_policy, 'load_policy',
                          side_effect=LLMToolError('POLICY_INVALID')):
            self.assertIs(single_ai_mode.enabled(), True)
        self.path.unlink()
        with patch.object(repair_policy, 'load_policy',
                          side_effect=LLMToolError('POLICY_INVALID')):
            self.assertIs(single_ai_mode.enabled(), False)

    def test_the_file_is_read_at_each_call_and_never_cached(self):
        self.assertIs(single_ai_mode.enabled(), False)
        self.write_setting({KEY: True})
        self.assertIs(single_ai_mode.enabled(), True)
        self.write_setting({KEY: True})
        self.assertIs(single_ai_mode.enabled(), True)
        self.write_setting({KEY: False})
        self.assertIs(single_ai_mode.enabled(), False)
        self.write_setting({KEY: True})
        self.assertIs(single_ai_mode.enabled(), True)
        self.path.unlink()
        self.assertIs(single_ai_mode.enabled(), False)


class PolicyAndBadFileTests(_SettingFiles):
    def test_policy_value_keeps_working_without_the_file(self):
        self.write_policy(dict(BASE, **{KEY: True}))
        self.assertIs(single_ai_mode.enabled(), True)
        self.assertIs(
            single_ai_mode.same_family_allowed(CLAUDE, 'claude-reviewer'), True)
        self.write_policy(dict(BASE, **{KEY: False}))
        self.assertIs(single_ai_mode.enabled(), False)
        self.write_policy(BASE)
        self.assertIs(single_ai_mode.enabled(), False)

    def test_bad_file_never_turns_the_mode_on(self):
        cases = (
            ('absent', None),
            ('empty', ''),
            ('not JSON', 'not json'),
            ('too large', json.dumps({KEY: True}) + ' ' * single_ai_mode.MAX_SETTING_BYTES),
            ('JSON true', 'true'),
            ('JSON list', '[]'),
            ('JSON string', '"true"'),
            ('JSON null', 'null'),
            ('JSON number', '1'),
            ('empty object', '{}'),
            ('other key', '{"enabled": true}'),
            ('value false', json.dumps({KEY: False})),
            ('value 1', json.dumps({KEY: 1})),
            ('value "on"', json.dumps({KEY: 'on'})),
            ('extra key', json.dumps({KEY: True, 'extra': True})),
            ('nested value', json.dumps({KEY: {KEY: True}})),
        )
        for label, content in cases:
            with self.subTest(case=label):
                if self.path.exists():
                    self.path.unlink()
                if content is not None:
                    self.path.write_text(content, encoding='utf-8')
                self.assertIs(single_ai_mode.enabled(), False)

    def test_bad_file_leaves_the_policy_answer_alone(self):
        cases = ('not json', '[]', '{}', json.dumps({KEY: False}),
                 json.dumps({KEY: True, 'extra': True}),
                 json.dumps({KEY: 1}))
        self.write_policy(dict(BASE, **{KEY: True}))
        for content in cases:
            with self.subTest(content=content):
                self.path.write_text(content, encoding='utf-8')
                self.assertIs(single_ai_mode.enabled(), True)
        self.write_policy(BASE)
        for content in cases:
            with self.subTest(content=content):
                self.path.write_text(content, encoding='utf-8')
                self.assertIs(single_ai_mode.enabled(), False)

    def test_directory_and_symlink_files_never_turn_the_mode_on(self):
        self.path.mkdir()
        self.assertIs(single_ai_mode.enabled(), False)
        self.path.rmdir()
        target = self.directory / 'target.json'
        target.write_text(json.dumps({KEY: True}), encoding='utf-8')
        self.path.symlink_to(target)
        self.assertIs(single_ai_mode.enabled(), False)

    @unittest.skipIf(os.getuid() == 0, 'root can read a mode-0 file')
    def test_unreadable_file_never_turns_the_mode_on(self):
        self.write_setting({KEY: True})
        self.path.chmod(0)
        try:
            self.assertIs(single_ai_mode.enabled(), False)
        finally:
            self.path.chmod(0o600)

    def test_setting_path_is_beside_the_formal_review_setting(self):
        home = Path('/home/example')
        self.assertEqual(
            _ORIGINAL_SETTING_PATH(home),
            home / '.config/llmtool/single-ai-mode.json')


if __name__ == '__main__':
    unittest.main()
