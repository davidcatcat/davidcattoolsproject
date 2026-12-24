"""Doctor gh check uses the isolated AI gh sign-in when its folder is ready."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import doctor


class DoctorAiGithubSignInTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        (self.home / '.config').mkdir(mode=0o755)
        config_dir = self.home / '.config/llmtool'
        config_dir.mkdir(mode=0o700)
        config_dir.chmod(0o700)
        anchors = config_dir / 'owner-anchors.json'
        anchors.write_text(json.dumps({
            'schema_version': 1,
            'github_logins': {'owner': 'example-owner', 'ai': 'example-ai-bot'},
        }), encoding='utf-8')
        anchors.chmod(0o600)
        self.ai_dir = self.home / '.config/gh-ai'
        self.environ = {
            'HOME': str(self.home),
            'PATH': os.defpath,
            'XDG_CONFIG_HOME': str(self.home / '.config'),
            'XDG_STATE_HOME': str(self.home / '.local/state'),
        }

    def make_ai_folder(self):
        self.ai_dir.mkdir(mode=0o700)
        self.ai_dir.chmod(0o700)

    def check(self, *, ai_signed_in=False, other_signed_in=False, extra_env=None):
        calls = []

        def fake_run(argv, **kwargs):
            env = kwargs.get('env')
            calls.append((list(argv), None if env is None else dict(env)))
            if env is not None:
                signed_in = (ai_signed_in
                             and env.get('GH_CONFIG_DIR') == str(self.ai_dir))
            else:
                signed_in = other_signed_in
            return SimpleNamespace(
                returncode=0 if signed_in else 1,
                stdout='synthetic-gh-output',
                stderr='synthetic-gh-error',
            )

        environment = dict(self.environ)
        if extra_env:
            environment.update(extra_env)
        with patch('llmtool.doctor.Path.home', return_value=self.home), \
                patch.dict(os.environ, environment, clear=True), \
                patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                patch('llmtool.doctor.subprocess.run', side_effect=fake_run):
            component = doctor._check_gh()
        return component, calls

    def assert_safe(self, component):
        rendered = json.dumps(component)
        for forbidden in (
                str(self.home), str(self.base), '/usr/local/bin/gh',
                'example-owner', 'example-ai-bot',
                'synthetic-gh-output', 'synthetic-gh-error'):
            self.assertNotIn(forbidden, rendered)

    def test_ai_folder_signed_in_is_pass_while_other_is_not(self):
        self.make_ai_folder()
        component, calls = self.check(ai_signed_in=True, other_signed_in=False)
        self.assertEqual(
            (component['name'], component['code'], component['status']),
            ('gh', 'GH_AUTH_OK', 'PASS'))
        self.assertEqual(component['details'], {
            'available': True, 'sign_in': 'ai', 'authenticated': True,
        })
        self.assertEqual(component['remediation'], '')
        self.assertEqual(len(calls), 1)
        argv, env = calls[0]
        self.assertEqual(argv, ['/usr/local/bin/gh', 'auth', 'status'])
        self.assertIsNotNone(env)
        self.assertEqual(env['GH_CONFIG_DIR'], str(self.ai_dir))
        self.assert_safe(component)

    def test_ai_folder_not_signed_in_fails_with_ai_command_while_other_is(self):
        self.make_ai_folder()
        component, calls = self.check(ai_signed_in=False, other_signed_in=True)
        self.assertEqual(
            (component['name'], component['code'], component['status']),
            ('gh', 'GH_AUTH_UNAUTHENTICATED', 'FAIL'))
        self.assertEqual(component['details'], {
            'available': True, 'sign_in': 'ai', 'authenticated': False,
        })
        self.assertIn('GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login',
                      component['remediation'])
        self.assertNotIn('gh auth status', component['remediation'])
        self.assertNotIn('llmtool doctor', component['remediation'])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]['GH_CONFIG_DIR'], str(self.ai_dir))
        self.assert_safe(component)

    def test_no_ai_folder_uses_the_other_sign_in_as_before(self):
        signed_in, calls = self.check(other_signed_in=True)
        self.assertEqual(
            (signed_in['code'], signed_in['status']),
            ('GH_AUTH_OK', 'PASS'))
        self.assertEqual(signed_in['details'], {
            'available': True, 'sign_in': 'other', 'authenticated': True,
        })
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][1])
        self.assert_safe(signed_in)

        signed_out, calls = self.check(other_signed_in=False)
        self.assertEqual(
            (signed_out['code'], signed_out['status']),
            ('GH_AUTH_UNAUTHENTICATED', 'FAIL'))
        self.assertEqual(signed_out['details'], {
            'available': True, 'sign_in': 'other', 'authenticated': False,
        })
        self.assertEqual(signed_out['remediation'],
                         'Authenticate GitHub CLI using gh auth login.')
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][1])
        self.assert_safe(signed_out)

    def test_refused_ai_folder_uses_the_other_sign_in_as_before(self):
        target = self.base / 'target-gh'
        target.mkdir(mode=0o700)
        self.ai_dir.symlink_to(target)
        component, calls = self.check(other_signed_in=True)
        self.assertEqual(
            (component['code'], component['status']),
            ('GH_AUTH_OK', 'PASS'))
        self.assertEqual(component['details']['sign_in'], 'other')
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][1])
        self.assert_safe(component)

    def test_shell_variable_naming_another_folder_cannot_redirect_the_ai_check(self):
        self.make_ai_folder()
        other_folder = self.base / 'other-gh'
        component, calls = self.check(
            ai_signed_in=True, other_signed_in=False,
            extra_env={'GH_CONFIG_DIR': str(other_folder)})
        self.assertEqual(
            (component['code'], component['status']),
            ('GH_AUTH_OK', 'PASS'))
        self.assertEqual(component['details']['sign_in'], 'ai')
        self.assertEqual(len(calls), 1)
        env = calls[0][1]
        self.assertEqual(env['GH_CONFIG_DIR'], str(self.ai_dir))
        self.assertNotEqual(env['GH_CONFIG_DIR'], str(other_folder))
        self.assert_safe(component)


if __name__ == '__main__':
    unittest.main()
