"""Tests for #3789: Developer output screen allows Cf/control chars only in hunk context/removed lines."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import task_submission_cli as submission_cli


ZWSP = '\u200b'
CTRL = '\x01'


class OutputScreenContextCharsTests(unittest.TestCase):
    TARGET = 'sample.py'

    def _diff(self, body, *, header=None, old_path=None, new_path=None, hunk_header='@@ -1,2 +1,2 @@'):
        target = self.TARGET
        header = f'diff --git a/{target} b/{target}' if header is None else header
        old_path = f'--- a/{target}' if old_path is None else old_path
        new_path = f'+++ b/{target}' if new_path is None else new_path
        return f'{header}\n{old_path}\n{new_path}\n{hunk_header}\n{body}'

    def test_format_and_control_chars_in_hunk_context_line_are_allowed(self):
        for label, char in (('zwsp', ZWSP), ('ctrl', CTRL)):
            with self.subTest(char=label):
                diff = (
                    f'diff --git a/{self.TARGET} b/{self.TARGET}\n'
                    f'--- a/{self.TARGET}\n+++ b/{self.TARGET}\n'
                    '@@ -1,3 +1,3 @@\n'
                    f' keep{char}\n'
                    '-old\n'
                    '+new\n'
                    ' tail\n'
                )
                self.assertIsNone(submission_cli._strict_developer_output_rejection(
                    diff, [self.TARGET]))
                self.assertIsNone(submission_cli._developer_output_rejection(
                    diff, [self.TARGET]))
                source_files = {self.TARGET: f'keep{char}\nold\ntail\n'}
                normalized, _tokens, rejection = submission_cli._developer_normalized_output(
                    diff, [self.TARGET], source_files=source_files)
                self.assertIsNone(rejection)
                self.assertEqual(normalized, diff)

    def test_format_and_control_chars_in_hunk_removed_line_are_allowed(self):
        for label, char in (('zwsp', ZWSP), ('ctrl', CTRL)):
            with self.subTest(char=label):
                diff = self._diff(f'-old{char}\n+new\n tail\n')
                self.assertIsNone(submission_cli._strict_developer_output_rejection(
                    diff, [self.TARGET]))
                self.assertIsNone(submission_cli._developer_output_rejection(
                    diff, [self.TARGET]))
                source_files = {self.TARGET: f'old{char}\ntail\n'}
                normalized, _tokens, rejection = submission_cli._developer_normalized_output(
                    diff, [self.TARGET], source_files=source_files)
                self.assertIsNone(rejection)
                self.assertEqual(normalized, diff)

    def test_format_and_control_chars_in_screened_diff_parts_are_refused(self):
        for label, char in (('zwsp', ZWSP), ('ctrl', CTRL)):
            cases = {
                'added line': self._diff(f'-old\n+new{char}\n tail\n'),
                'file header diff --git': self._diff(
                    '-old\n+new\n tail\n',
                    header=f'diff --git a/sample{char}.py b/sample{char}.py',
                    old_path=f'--- a/sample{char}.py',
                    new_path=f'+++ b/sample{char}.py',
                ),
                'file header index': (
                    f'diff --git a/{self.TARGET} b/{self.TARGET}\n'
                    f'index 1111111..2222222 100644{char}\n'
                    f'--- a/{self.TARGET}\n+++ b/{self.TARGET}\n'
                    '@@ -1 +1 @@\n-old\n+new\n'
                ),
                'old path line': self._diff('-old\n+new\n tail\n', old_path=f'--- a/{self.TARGET}{char}'),
                'new path line': self._diff('-old\n+new\n tail\n', new_path=f'+++ b/{self.TARGET}{char}'),
                'hunk header': self._diff('-old\n+new\n tail\n', hunk_header=f'@@ -1,2 +1,2 @@ def fn{char}():'),
                'leading line outside hunk': f'prose{char}\n' + self._diff('-old\n+new\n tail\n'),
                'trailing line outside hunk': self._diff('-old\n+new\n tail\n') + f'outside{char}\n',
                'plain text outside hunk': f'plain text{char}\n',
            }
            for part, payload in cases.items():
                with self.subTest(char=label, part=part):
                    self.assertEqual(
                        submission_cli._strict_developer_output_rejection(payload, [self.TARGET]),
                        'DEVELOPER_OUTPUT_INVALID_TEXT',
                    )

    def test_mismatched_context_with_format_char_fails_source_and_apply_checks(self):
        fake_context_diff = (
            f'diff --git a/{self.TARGET} b/{self.TARGET}\n'
            f'--- a/{self.TARGET}\n+++ b/{self.TARGET}\n'
            '@@ -1,2 +1,2 @@\n'
            f' VALUE = 1{ZWSP}\n'
            '-OLD = 1\n'
            '+OLD = 2\n'
        )
        self.assertIsNone(submission_cli._strict_developer_output_rejection(
            fake_context_diff, [self.TARGET]))

        # Source-pinned reanchor check refuses because the context line does not match the file.
        normalized, _tokens, rejection = submission_cli._developer_normalized_output(
            fake_context_diff, [self.TARGET], source_files={self.TARGET: 'VALUE = 1\nOLD = 1\n'})
        self.assertIsNone(normalized)
        self.assertEqual(rejection, 'DEVELOPER_OUTPUT_INVALID_DIFF')

        # Git apply check in a temporary repo also refuses the forged context line.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / self.TARGET).write_text('VALUE = 1\nOLD = 1\n', encoding='utf-8')
            subprocess.run(['/usr/bin/git', 'init', '-b', 'main'], cwd=root,
                           check=True, capture_output=True)
            subprocess.run(['/usr/bin/git', 'config', 'user.name', 'Test Fixture'],
                           cwd=root, check=True, capture_output=True)
            subprocess.run(['/usr/bin/git', 'config', 'user.email', 'test@example.invalid'],
                           cwd=root, check=True, capture_output=True)
            subprocess.run(['/usr/bin/git', 'add', self.TARGET], cwd=root,
                           check=True, capture_output=True)
            subprocess.run(['/usr/bin/git', 'commit', '-m', 'init'], cwd=root,
                           check=True, capture_output=True)
            head_sha = subprocess.check_output(
                ['/usr/bin/git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
            self.assertFalse(submission_cli._text_developer_apply_check(
                root, head_sha, fake_context_diff))

    def test_other_screen_refusal_codes_are_unchanged(self):
        valid = self._diff('-old\n+new\n tail\n')
        self.assertEqual(
            submission_cli._strict_developer_output_rejection('   ', [self.TARGET]),
            'DEVELOPER_OUTPUT_INVALID_ENVELOPE',
        )
        self.assertEqual(
            submission_cli._strict_developer_output_rejection('\ud800', [self.TARGET]),
            'DEVELOPER_OUTPUT_INVALID_TEXT',
        )
        self.assertEqual(
            submission_cli._strict_developer_output_rejection(
                f'diff --git a/{self.TARGET} b/{self.TARGET}\n' + ('x' * (submission_cli.RESPONSE_LIMIT + 1)),
                [self.TARGET],
            ),
            'DEVELOPER_OUTPUT_TOO_LARGE',
        )
        self.assertEqual(
            submission_cli._strict_developer_output_rejection('not a diff\n', [self.TARGET]),
            'DEVELOPER_OUTPUT_INVALID_ENVELOPE',
        )
        self.assertEqual(
            submission_cli._strict_developer_output_rejection(
                f'diff --git a/{self.TARGET} b/{self.TARGET}\n--- a/other.py\n+++ b/{self.TARGET}\n@@ -1 +1 @@\n-a\n+b\n',
                [self.TARGET],
            ),
            'DEVELOPER_OUTPUT_INVALID_DIFF',
        )
        self.assertEqual(
            submission_cli._strict_developer_output_rejection(
                valid.replace(self.TARGET, 'outside.py'), [self.TARGET]),
            'DEVELOPER_OUTPUT_OUT_OF_SCOPE',
        )
        new_file = (
            f'diff --git a/{self.TARGET} b/{self.TARGET}\nnew file mode 100644\n'
            f'--- /dev/null\n+++ b/{self.TARGET}\n@@ -0,0 +1 @@\n+new\n'
        )
        self.assertEqual(
            submission_cli._strict_developer_output_rejection(
                new_file, [self.TARGET], allow_new_files=False),
            'DEVELOPER_OUTPUT_NEW_FILE_UNSUPPORTED',
        )
        with patch('llmtool.developer_diff_screen._emitted_sensitive', return_value=True):
            self.assertEqual(
                submission_cli._strict_developer_output_rejection(valid, [self.TARGET]),
                'DEVELOPER_OUTPUT_SENSITIVE',
            )


if __name__ == '__main__':
    unittest.main()
