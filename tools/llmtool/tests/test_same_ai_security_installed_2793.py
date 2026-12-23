"""#2793: the same-AI security review of a user's own project in an installed copy.

The layout check, the reader of llmtool's own trust file and the dispatch gate
are real: each test places a made-up package tree and a home under a temporary
directory. The selected project's trust, the mode, the dispatch policy and the
writer family are fixed fakes. No subprocess, no network, no credential-shaped
string.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from llmtool import (review_dispatch, same_family_verdict, single_ai_mode,
                     task_completion, trust, worker_dispatch)

TASK = {'task_id': 'c' * 32, 'project_id': 'sample'}
CLAUDE, FAMILIES = 'claude-reviewer', frozenset({'claude'})
SAME = {'author': 'claude', 'reviewer': 'claude'}
VERDICT = '\n'.join((
    '<!-- activity: type=security_review_verdict actor=Claude target=PM status=PASS -->',
    f'Verdict: PASS | Version: v91 | HEAD: {"b" * 40}',
    'SECURITY ACCEPT',
    f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={"c" * 32} run={"d" * 32} '
    f'contract={"e" * 64} head={"b" * 40}',
    'LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude'))
LAYOUTS = ('installed', 'checkout')


class InstalledSameAiSecurityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.folder('home')
        self.enterContext(mock.patch.dict(
            os.environ, {'HOME': str(self.home), trust.PROJECT_ENV: 'sample'}))
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        self.site = self.folder('site-packages')
        self.project = SimpleNamespace(
            project_id='sample', canonical_root=str(self.folder('project')),
            repository={'slug': 'example/sample'})
        self.mode, self.allowed = True, {CLAUDE}

        def patch(obj, name, **kwargs):
            return self.enterContext(mock.patch.object(obj, name, **kwargs))

        # Both trust readers and the gate take the home from the user database.
        patch(trust.pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=str(self.home)))
        patch(trust, 'load_trust', side_effect=lambda: self.project)
        patch(worker_dispatch.sysconfig, 'get_path', return_value=str(self.site))
        patch(single_ai_mode, 'enabled', side_effect=lambda: self.mode)
        patch(task_completion, '_head_writer_families', return_value=FAMILIES)
        patch(review_dispatch.reviewer_setting, 'reviewers', return_value=None)
        patch(review_dispatch, '_policy', side_effect=lambda _task, key: SimpleNamespace(
            allowed=key in self.allowed, reason_code='OWNER_PAUSED'))
        self.use_layout('installed')

    def folder(self, *parts, mode=0o755):
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(mode)
        return path

    def use_layout(self, layout):
        self.package = (self.folder('site-packages', 'llmtool') if layout == 'installed'
                        else self.folder('repo', 'tools', 'llmtool', 'llmtool'))
        self.enterContext(mock.patch.object(
            worker_dispatch, '__file__', str(self.package / 'worker_dispatch.py')))
        self.assertEqual(worker_dispatch._installed_layout(), layout == 'installed')

    def config_folder(self, mode=0o700):
        self.folder('home', '.config')
        return self.folder('home', '.config', 'llmtool', mode=mode)

    def write_own_trust(self, slug='example/llmtool', canonical_root=None):
        """A valid trust file of llmtool itself."""
        workflow = {'path': '.github/workflows/ci.yml', 'name': 'ci', 'runner_names': None,
                    'runner_labels': ['ubuntu-latest'], 'code_check': 'code',
                    'docs_check': 'docs'}
        path = self.config_folder() / 'trust.json'
        path.write_text(json.dumps({
            'schema_version': 1,
            'canonical_root': canonical_root or str(self.folder('own')),
            'workspace_root': str(self.folder('work')),
            'tasks_root': str(self.folder('work', 'tasks')),
            'repository': {
                'slug': slug, 'allowed_origins': [f'https://github.com/{slug}.git'],
                'approval_refs': {'reviewer_host_policy_issue': 1, 'worker_dispatch_issue': 2,
                                  'worker_dispatch_evidence_pr': 3,
                                  'retain_release_issues': [4]}},
            'ci_trust': {'mode': 'github-hosted', 'github_actions_app_id': 15368,
                         'workflows': [workflow], 'not_run_checks': []},
            'tools': {'git': None, 'gh_path': None, 'lsof': None}}), encoding='utf-8')
        path.chmod(0o600)
        return path

    def assert_answer(self, expected, task=TASK, own_project=None):
        """The project question, the permission and the counting of a verdict."""
        self.assertIs(same_family_verdict.own_project_of_user(task),
                      expected if own_project is None else own_project)
        self.assertIs(same_family_verdict.security_allowed(task, FAMILIES, CLAUDE), expected)
        self.assertEqual(same_family_verdict.security_review(VERDICT, task),
                         SAME if expected else None)

    def test_a_missing_trust_file_is_yes_only_in_an_installed_copy(self):
        for folder in ('absent', 'private', 'ordinary'):
            if folder != 'absent':
                self.config_folder(0o700 if folder == 'private' else 0o755)
            for layout in LAYOUTS:
                with self.subTest(folder=folder, layout=layout):
                    self.use_layout(layout)
                    self.assert_answer(layout == 'installed')

    def test_an_own_trust_file_is_compared_in_every_layout(self):
        for layout in LAYOUTS:
            self.use_layout(layout)
            for case, options, expected in (
                    ('other repository', {}, True),
                    ('same name', {'slug': 'Example/Sample'}, False),
                    ('same folder', {'canonical_root': self.project.canonical_root}, False)):
                with self.subTest(layout=layout, case=case):
                    self.write_own_trust(**options)
                    self.assert_answer(expected)

    def test_a_trust_file_that_cannot_be_used_is_no(self):
        path = self.write_own_trust()
        self.assert_answer(True)
        with self.subTest('file not private'):
            path.chmod(0o644)
            self.assert_answer(False)
            path.chmod(0o600)
        with self.subTest('folder not private'):
            self.config_folder(0o755)
            self.assert_answer(False)
            self.config_folder()
        with self.subTest('malformed'):
            path.write_text('{malformed', encoding='utf-8')
            self.assert_answer(False)
        path.unlink()
        with self.subTest('dangling link'):
            path.symlink_to(self.root / 'nowhere')
            self.assert_answer(False)
            path.unlink()
        with self.subTest('no file in an unsafe folder'):
            self.config_folder(0o777)
            self.assert_answer(False)
        self.config_folder()
        self.assert_answer(True)

    def test_a_project_that_overlaps_the_running_llmtool_is_no(self):
        link = self.root / 'link'
        link.symlink_to(self.package)
        for case, folder in (('is', self.package), ('holds', self.site),
                             ('lies in', self.folder('site-packages', 'llmtool', 'inner')),
                             ('link', link)):
            with self.subTest(case=case):
                self.project.canonical_root = str(folder)
                self.assert_answer(False)
        # A name that only begins like the folder is another folder.
        self.project.canonical_root = str(self.folder('site-packages', 'llmtool-other'))
        self.assert_answer(True)

    def test_the_other_conditions_stay(self):
        for task in ({'task_id': 'c' * 32}, dict(TASK, project_id='another'), None):
            with self.subTest(task=task):
                self.assert_answer(False, task)
        with self.subTest('another allowed AI'):
            self.allowed.add('codex-reviewer')
            self.assert_answer(False, own_project=True)
            self.allowed.remove('codex-reviewer')
        with self.subTest('mode off'):
            self.mode = False
            self.assert_answer(False, own_project=True)
            self.mode = True
        with self.subTest('no label'):
            self.assertIsNone(same_family_verdict.security_review(
                VERDICT.rsplit('\n', 1)[0], TASK))


if __name__ == '__main__':
    unittest.main()
