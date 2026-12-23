"""Optional claude_account section of the user-config plan (#2793).

Every fixture value is synthetic; no test uses a credential-shaped string.
Temporary directories only; no network or process is started.  The real YAML
reader, ``role_config`` and the Codex reader judge the results.
"""

import contextlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import config, role_config, task_submission_cli
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp

MODEL = 'gpt-synthetic-developer'
EFFORT = 'medium'
CLAUDE_MODEL = 'claude-synthetic-model'
BY_HAND = 'USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND'
INPUT_INVALID = ucp.USER_CONFIG_PLAN_INPUT_INVALID


def base_input():
    return {
        'schema_version': 1,
        'repository': {'slug': 'example/synthetic', 'dispatch_issue': 7,
                       'dispatch_evidence_pr': 8},
        'policy': {'evidence_ref': 'https://github.com/example/synthetic/issues/7',
                   'decided_at': '2026-01-01'},
        'developer_routes': {'agy': {'default_model': 'gemini-synthetic-model',
                                     'default_effort': 'low'}},
    }


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


class ClaudeAccountTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-claude-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.base = Path(temp).resolve()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.config_dir.mkdir(parents=True)
        self.config_dir.chmod(0o700)
        self.path = self.config_dir / 'config.yaml'
        self.folder = self.base / 'claude-private-folder'
        self.folder.mkdir(mode=0o700)
        self.folder.chmod(0o700)

    @contextlib.contextmanager
    def home_environment(self):
        with mock.patch.dict(os.environ, {'HOME': str(self.home)}):
            for name in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
                os.environ.pop(name, None)
            yield

    def document(self, roles=None, config_dir=None, **extra):
        doc = base_input()
        doc['claude_account'] = {
            'config_dir': str(self.folder if config_dir is None else config_dir),
            'roles': (['claude-developer'] if roles is None else roles),
        }
        doc.update(extra)
        return doc

    def plan(self, document):
        return ucp.build_user_config_plan(
            encode(document), env={}, home=str(self.home))

    def apply(self, document, digest):
        return uca.apply_user_config_plan(
            encode(document), digest, env={}, home=str(self.home))

    def snapshot(self):
        return {str(path): (path.lstat().st_mode, path.lstat().st_ino,
                            path.read_bytes() if path.is_file() else None)
                for path in self.base.rglob('*')}

    def assertRefused(self, document, code):
        before = self.snapshot()
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(document)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.snapshot(), before)
        return caught.exception

    def read_user(self):
        return config._read_yaml(self.path, 'user config')

    def resolve(self, role):
        with self.home_environment():
            if role == 'claude-developer':
                return role_config.resolve_role(
                    role, environ={}, home=str(self.home),
                    route_config={'default_model': CLAUDE_MODEL,
                                  'default_effort': 'high'})
            return role_config.resolve_role(
                role, environ={}, home=str(self.home),
                role_registry={'roles': {
                    'codex-reviewer': {'default_model': 'gpt-synthetic-reviewer'},
                    'claude-reviewer': {'default_model': CLAUDE_MODEL},
                    'agy-reviewer': {'default_model': CLAUDE_MODEL},
                    'codex-debug': {'default_model': 'gpt-synthetic-debug'},
                    'claude-debug': {'default_model': CLAUDE_MODEL},
                }})

    def codex_developer_reads(self):
        with self.home_environment():
            for name in list(os.environ):
                if name.startswith('LLMTOOL_ROLE_'):
                    del os.environ[name]
            provider, effort = task_submission_cli._codex_developer_profile()
        return provider['model'], effort

    def test_absent_file_is_made_with_one_or_all_three_roles(self):
        cases = (
            ('one role', ['claude-developer']),
            ('all three', ['claude-developer', 'claude-reviewer',
                           'claude-debug']),
        )
        for label, roles in cases:
            with self.subTest(label):
                if self.path.exists():
                    self.path.unlink()
                document = self.document(roles=roles)
                before = self.snapshot()
                plan = self.plan(document)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(plan.text.count('file=config.yaml'), 1)
                self.assertIn(
                    'file=config.yaml state=absent action=create', plan.text)

                result = self.apply(document, plan.plan_digest)
                self.assertEqual(
                    (result.files[-1].name, result.files[-1].action),
                    ('config.yaml', 'created'))
                self.assertEqual(self.path.read_bytes(),
                                 plan.files[-1].planned_bytes)
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
                user = self.read_user()
                accounts, configured = role_config.validate_role_config(user)
                account = accounts['claude']
                self.assertEqual(account, {'kind': 'claude',
                                           'config_dir': str(self.folder)})
                role_config._validate_account_dir(account['config_dir'])
                self.assertEqual(set(configured), set(roles))
                for role in roles:
                    self.assertEqual(configured[role],
                                     {'account': 'claude'})
                    resolved = self.resolve(role)
                    self.assertEqual(resolved['config_dir'], str(self.folder))
                    self.assertEqual(resolved['provider'], 'claude')

    def test_together_with_codex_section_makes_one_file(self):
        document = self.document(
            roles=['claude-developer', 'claude-reviewer', 'claude-debug'],
            codex_developer={'model': MODEL, 'effort': EFFORT})
        plan = self.plan(document)
        self.assertEqual(plan.text.count('file=config.yaml'), 1)
        self.assertEqual(
            [item.name for item in plan.files].count('config.yaml'), 1)

        result = self.apply(document, plan.plan_digest)
        self.assertEqual(
            [item.name for item in result.files].count('config.yaml'), 1)
        self.assertEqual(self.codex_developer_reads(), (MODEL, EFFORT))
        user = self.read_user()
        accounts, configured = role_config.validate_role_config(user)
        self.assertEqual(accounts['claude']['config_dir'], str(self.folder))
        self.assertEqual(set(configured),
                         {'claude-developer', 'claude-reviewer',
                          'claude-debug'})
        self.assertEqual(
            self.resolve('claude-developer')['config_dir'], str(self.folder))

    def test_present_file_with_asked_accounts_and_codex_is_kept(self):
        document = self.document(
            roles=['claude-developer', 'claude-reviewer'],
            codex_developer={'model': MODEL, 'effort': EFFORT})
        self.apply(document, self.plan(document).plan_digest)
        before = (self.path.stat().st_ino, self.path.read_bytes())
        kept = self.plan(document)
        self.assertEqual(kept.files[-1].action, 'keep')
        result = self.apply(document, kept.plan_digest)
        self.assertEqual(result.files[-1].action, 'kept')
        self.assertEqual((self.path.stat().st_ino,
                          self.path.read_bytes()), before)

    def test_present_file_with_another_folder_refuses_without_values(self):
        document = self.document()
        self.apply(document, self.plan(document).plan_digest)
        other = self.base / 'claude-other-folder'
        other.mkdir(mode=0o700)
        other.chmod(0o700)
        changed = self.document(config_dir=other)
        error = self.assertRefused(changed, BY_HAND)
        self.assertIn('by hand as the install guide shows', str(error))
        self.assertNotIn(str(self.folder), str(error))
        self.assertNotIn(str(other), str(error))
        self.assertNotIn('claude-private-folder', str(error))

    def test_private_folder_is_checked_before_anything_is_written(self):
        missing = self.base / 'claude-missing-folder'
        writable = self.base / 'claude-writable-folder'
        writable.mkdir(mode=0o700)
        writable.chmod(0o770)
        link = self.base / 'claude-link-folder'
        link.symlink_to(self.folder)
        for label, folder in (('missing', missing),
                              ('group writable', writable),
                              ('link', link)):
            with self.subTest(label):
                error = self.assertRefused(
                    self.document(config_dir=folder), INPUT_INVALID)
                self.assertNotIn(str(folder), str(error))
                self.assertFalse(self.path.exists())

    def test_wrong_role_double_role_unknown_key_and_bad_shape_are_refused(self):
        bad_documents = (
            self.document(roles=['claude-reviewer', 'codex-reviewer']),
            self.document(roles=['claude-developer', 'claude-developer']),
            self.document(roles=[]),
            self.document(roles='claude-developer'),
            self.document(extra='x'),
        )
        unknown_key = self.document()
        unknown_key['claude_account']['other'] = 'x'
        bad_documents += (unknown_key,)
        no_roles = self.document()
        del no_roles['claude_account']['roles']
        bad_documents += (no_roles,)
        for document in bad_documents:
            with self.subTest(document=document):
                self.assertRefused(document, INPUT_INVALID)

    def test_no_output_shows_the_folder_path(self):
        document = self.document()
        plan = self.plan(document)
        self.assertNotIn(str(self.folder), plan.text)
        self.assertNotIn('claude-private-folder', plan.text)
        result = self.apply(document, plan.plan_digest)
        self.assertNotIn(str(self.folder), repr(result))
        self.assertNotIn('claude-private-folder', repr(result))
        self.assertEqual(
            [(item.name, item.action) for item in result.files],
            [('worker-dispatch.json', 'created'),
             ('developer-routes.json', 'created'),
             ('config.yaml', 'created')])

    def test_without_the_section_plan_and_digest_are_unchanged(self):
        document = base_input()
        absent = self.plan(document)
        self.path.write_bytes(b'own: [unread')
        present = self.plan(document)
        for plan in (absent, present):
            self.assertEqual(tuple(item.name for item in plan.files),
                             ucp.PLANNED_FILES)
            self.assertNotIn('config.yaml', plan.text)
        self.assertEqual(present.plan_digest, absent.plan_digest)


if __name__ == '__main__':
    unittest.main()
