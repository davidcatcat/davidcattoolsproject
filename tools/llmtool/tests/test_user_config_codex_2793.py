"""Optional Codex Developer section of the user-config plan (#2793).

Every fixture value is synthetic; no test uses a credential-shaped string.
Temporary directories only; no network or process is started.
"""

import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import project_atomic_write, task_submission_cli
from llmtool import user_config_apply as uca
from llmtool import user_config_plan as ucp

MODEL = 'gpt-synthetic-developer'
EFFORT = 'medium'
BY_HAND = 'USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND'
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


def codex_input(model=MODEL, effort=EFFORT, **extra):
    document = base_input()
    document['codex_developer'] = dict(extra, model=model, effort=effort)
    return document


def encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


def profile_yaml(model=MODEL, effort=EFFORT, more=''):
    return ('# my own note\n'
            'providers:\n'
            '  codex-developer:\n'
            '    type: codex-cli\n'
            '    model: ' + model + '\n'
            '    provider_options: {reasoning_effort: ' + effort + '}\n' + more)


class CodexPlanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.mkdtemp(prefix='llmtool-user-config-codex-')
        self.addCleanup(shutil.rmtree, temp, True)
        self.home = Path(temp).resolve()
        self.config_dir = self.home / '.config' / 'llmtool'
        self.config_dir.mkdir(parents=True)
        self.config_dir.chmod(0o700)
        self.path = self.config_dir / 'config.yaml'

    def plan(self, document):
        return ucp.build_user_config_plan(
            encode(document), env={}, home=str(self.home))

    def apply(self, document, digest):
        return uca.apply_user_config_plan(
            encode(document), digest, env={}, home=str(self.home))

    def snapshot(self):
        return {str(path): (path.lstat().st_mtime_ns,
                            path.read_bytes() if path.is_file() else None)
                for path in self.home.rglob('*')}

    def assertRefused(self, document, code):
        before = self.snapshot()
        with self.assertRaises(ucp.UserConfigPlanError) as caught:
            self.plan(document)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.snapshot(), before)
        return caught.exception

    def codex_developer_reads(self):
        """What the Codex Developer itself takes from the temporary home."""
        with mock.patch.dict(os.environ, {'HOME': str(self.home)}):
            for name in list(os.environ):
                if (name in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME') or
                        name.startswith('LLMTOOL_ROLE_')):
                    del os.environ[name]
            provider, effort = task_submission_cli._codex_developer_profile()
        return provider['model'], effort

    def test_absent_file_is_planned_made_and_read_by_the_codex_developer(self):
        document = codex_input()
        before = self.snapshot()
        plan = self.plan(document)
        self.assertEqual(self.snapshot(), before)
        self.assertIn('file=config.yaml state=absent action=create', plan.text)

        result = self.apply(document, plan.plan_digest)
        self.assertEqual((result.files[-1].name, result.files[-1].action),
                         ('config.yaml', 'created'))
        self.assertEqual(self.path.read_bytes(), plan.files[-1].planned_bytes)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(
            sorted(path.name for path in self.config_dir.iterdir()
                   if not path.name.endswith('.lock')),
            ['config.yaml', 'developer-routes.json', 'worker-dispatch.json'])
        self.assertEqual(self.codex_developer_reads(), (MODEL, EFFORT))
        policy = json.loads(
            (self.config_dir / ucp.POLICY_FILE).read_text(encoding='utf-8'))
        self.assertEqual(policy['workers']['codex-developer']['dispatch'], 'PAUSED')

    def test_present_file_with_the_asked_values_is_kept(self):
        cases = {
            'profile': profile_yaml(),
            'role over profile': profile_yaml(
                'gpt-synthetic-other', 'low',
                'roles:\n  codex-developer:\n'
                '    model: ' + MODEL + '\n    effort: ' + EFFORT + '\n'),
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.path.write_text(text, encoding='utf-8')
                before = self.path.stat()
                self.assertEqual(self.codex_developer_reads(), (MODEL, EFFORT))
                plan = self.plan(codex_input())
                self.assertEqual(plan.files[-1].action, 'keep')
                result = self.apply(codex_input(), plan.plan_digest)
                self.assertEqual(result.files[-1].action, 'kept')
                self.assertEqual(self.path.read_text(encoding='utf-8'), text)
                self.assertEqual(self.path.stat().st_ino, before.st_ino)

    def test_present_file_with_a_different_entry_refuses_without_its_values(self):
        cases = {
            'other model': profile_yaml(model='gpt-synthetic-private'),
            'other effort': profile_yaml(effort='low'),
            'other role model': profile_yaml(
                more='roles: {codex-developer: {model: gpt-synthetic-private}}\n'),
            'role of another provider': profile_yaml(
                more='roles: {codex-developer: {provider: claude}}\n'),
            'no profile': 'roles: {codex-developer: {model: ' + MODEL +
                          ', effort: ' + EFFORT + '}}\n',
            'empty': '',
            'not readable': 'synthetic-private: [',
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.path.write_text(text, encoding='utf-8')
                error = self.assertRefused(codex_input(), BY_HAND)
                self.assertIn('by hand as the install guide shows', str(error))
                self.assertNotIn('synthetic', str(error))

    def test_file_that_appears_before_the_write_is_not_replaced(self):
        document = codex_input()
        plan = self.plan(document)
        real_write = project_atomic_write.write_project_file

        def write(path, raw):
            result = real_write(path, raw)
            if Path(path).name.startswith('.config.'):
                self.path.write_text('mine', encoding='utf-8')
            return result

        with mock.patch.object(project_atomic_write, 'write_project_file', write):
            with self.assertRaises(uca.UserConfigApplyError) as caught:
                self.apply(document, plan.plan_digest)
        self.assertEqual(caught.exception.code, uca.USER_CONFIG_APPLY_FAILED)
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'mine')
        self.assertEqual(list(self.config_dir.glob('.config.*')), [])

    def test_wrong_model_effort_or_extra_key_is_refused(self):
        cases = {
            'malformed model': codex_input(model='gpt synthetic'),
            'model of another family': codex_input(model='claude-synthetic'),
            'model of no known family': codex_input(model='synthetic'),
            'effort': codex_input(effort='synthetic'),
            'model not a string': codex_input(model=7),
            'no effort': dict(base_input(), codex_developer={'model': MODEL}),
            'not an object': dict(base_input(), codex_developer=[]),
            'account': codex_input(account='synthetic'),
        }
        for label, document in cases.items():
            with self.subTest(label):
                self.assertRefused(document, INPUT_INVALID)

    def test_without_the_section_the_plan_is_unchanged(self):
        absent = self.plan(base_input())
        self.path.write_text('not: [read', encoding='utf-8')
        present = self.plan(base_input())
        for plan in (absent, present):
            self.assertEqual(tuple(item.name for item in plan.files),
                             ucp.PLANNED_FILES)
            self.assertNotIn('config.yaml', plan.text)
        self.assertEqual(present.plan_digest, absent.plan_digest)


if __name__ == '__main__':
    unittest.main()
