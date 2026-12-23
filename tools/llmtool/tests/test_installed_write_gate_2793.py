"""Installed-write gate (A13.6): writing commands refuse a non-fresh tree.

The CLI entry is driven with ``source_freshness.install_state`` patched to a
source checkout (None), a verified installed tree (FRESH), and a fixed refusal
code. Command handlers are patched so these tests never write real state.
"""

import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import cli, consent_cli, installed_write_gate, source_freshness
from llmtool.errors import LLMToolError


def _snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob('*')) if path.is_file()}


class InstalledWriteGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o700)
        self.operation = sorted(consent_cli.ALLOWED_OPERATIONS)[0]

    def _covered_cases(self):
        return (
            ('trust init', ['trust', 'init'], 'run_trust'),
            ('project register', ['project', 'register'], 'run_project_register'),
            ('project register --apply',
             ['project', 'register', '--apply', '--config', 'x',
              '--plan-digest', 'y'], 'run_project_register'),
            ('project update', ['project', 'update'], 'run_project_update'),
            ('project update --apply',
             ['project', 'update', 'demo', '--apply', '--config', 'x',
              '--plan-digest', 'y'], 'run_project_update'),
            ('project unregister', ['project', 'unregister'],
             'run_project_unregister'),
            ('project unregister --apply',
             ['project', 'unregister', 'demo', '--apply',
              '--plan-digest', 'y'], 'run_project_unregister'),
            ('project worktree',
             ['project', 'worktree', 'demo', '--name', 'wt',
              '--route', 'opencode', '--branch', 'task/wt',
              '--base-sha', 'a' * 40], 'run_project_worktree'),
            ('user-config --apply',
             ['user-config', '--apply', '--file', 'x', '--plan-digest', 'y'],
             'run_user_config'),
            ('user-config apply',
             ['user-config', 'apply', '--file', 'x', '--plan-digest', 'y'],
             'run_user_config'),
            ('setup --apply', ['setup', '--apply', '--plan-digest', 'x'], 'run_setup'),
            ('setup run', ['setup', 'run'], 'run_setup'),
            ('setup guided default', ['setup'], 'run_setup'),
            ('consent grant', ['consent', 'grant', '--operation', self.operation],
             'run_consent'),
            ('consent revoke', ['consent', 'revoke'], 'run_consent'),
            ('configure', ['configure'], 'run_configure'),
            ('config init', ['config', 'init'], 'init_config'),
            ('config init --force', ['config', 'init', '--force'], 'init_config'),
        )

    def _call(self, argv, state):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(source_freshness, 'install_state', return_value=state), \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_covered_commands_pass_for_source_and_fresh_install(self):
        for label, argv, handler_name in self._covered_cases():
            for state in (None, 'FRESH'):
                with self.subTest(case=label, state=state):
                    with patch.object(cli, handler_name,
                                      return_value=0) as handler:
                        code, _out, _err = self._call(argv, state)
                    self.assertEqual(code, 0)
                    handler.assert_called_once()

    def test_covered_commands_refuse_with_fixed_code_and_write_nothing(self):
        refusal = 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'
        for label, argv, handler_name in self._covered_cases():
            with self.subTest(case=label):
                before = _snapshot(self.base)
                with patch.object(cli, handler_name,
                                  side_effect=AssertionError(
                                      'writing handler must not run')) as handler, \
                        patch.dict(os.environ, {
                            'HOME': str(self.home),
                            'XDG_CONFIG_HOME': str(self.home / '.config'),
                            'LLMTOOL_ALLOW_STALE_SOURCE': '1',
                        }):
                    os.environ.pop('XDG_STATE_HOME', None)
                    code, out, err = self._call(argv, refusal)
                self.assertEqual(code, 1)
                self.assertEqual(out, '')
                self.assertEqual(err, 'llmtool: ' + refusal + '\n')
                self.assertEqual(_snapshot(self.base), before)
                handler.assert_not_called()

    def test_read_only_commands_never_consult_install_state(self):
        cases = (
            ('doctor', ['doctor'], 'llmtool.doctor.run_doctor'),
            ('roles', ['roles'], 'llmtool.cli.run_roles'),
            ('uninstall-report', ['uninstall-report'],
             'llmtool.cli.run_uninstall_report'),
            ('setup --plan', ['setup', '--plan'], 'llmtool.cli.run_setup'),
            ('user-config --plan', ['user-config', '--plan', '--file', 'x'],
             'llmtool.cli.run_user_config'),
            ('trust show', ['trust', 'show'], 'llmtool.cli.run_trust'),
            ('consent show', ['consent', 'show'], 'llmtool.cli.run_consent'),
            ('project list', ['project', 'list'], 'llmtool.cli.run_project_list'),
            ('config path', ['config', 'path'], 'llmtool.cli.user_config_path'),
        )
        for label, argv, target in cases:
            with self.subTest(case=label):
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.object(source_freshness, 'install_state',
                                  side_effect=AssertionError(
                                      'read-only command must not consult it')) as lookup, \
                        patch(target, return_value=0) as handler, \
                        contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    code = cli.main(argv)
                self.assertEqual(code, 0)
                handler.assert_called_once()
                lookup.assert_not_called()

    def test_help_never_consults_install_state(self):
        with patch.object(source_freshness, 'install_state',
                          side_effect=AssertionError(
                              'help must not consult install state')) as lookup, \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                cli.main(['--help'])
        self.assertEqual(caught.exception.code, 0)
        lookup.assert_not_called()

    def test_gate_uses_fixed_codes_unknown_for_other_answers_and_no_override(self):
        for state in (None, 'FRESH'):
            with self.subTest(state=state), \
                    patch.object(source_freshness, 'install_state',
                                 return_value=state):
                self.assertIsNone(installed_write_gate.require_fresh_install())

        for code in ('LLMTOOL_ARTIFACT_METADATA_MISSING',
                     'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH',
                     'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'):
            with self.subTest(code=code), \
                    patch.object(source_freshness, 'install_state',
                                 return_value=code), \
                    patch.dict(os.environ, {'LLMTOOL_ALLOW_STALE_SOURCE': '1'}):
                with self.assertRaises(LLMToolError) as caught:
                    installed_write_gate.require_fresh_install()
            self.assertEqual(caught.exception.completion_code, code)
            self.assertEqual(str(caught.exception), code)

        for value in ('', 'STALE', 'LLMTOOL_SOURCE_STALE', 'LLMTOOL_ARTIFACT',
                      'LLMTOOL_ARTIFACTICAL', 'FRESH ', 7, True, object()):
            with self.subTest(value=repr(value)), \
                    patch.object(source_freshness, 'install_state',
                                 return_value=value), \
                    patch.dict(os.environ, {'LLMTOOL_ALLOW_STALE_SOURCE': '1'}):
                with self.assertRaises(LLMToolError) as caught:
                    installed_write_gate.require_fresh_install()
            self.assertEqual(caught.exception.completion_code,
                             'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN')
            self.assertEqual(str(caught.exception),
                             'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN')


if __name__ == '__main__':
    unittest.main()
