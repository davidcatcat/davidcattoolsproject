"""A project with only GitHub checks publishes without a record and is read at merge."""

import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from llmtool import ai_github_exec, formal_review_setting
from llmtool import project_check_step
from llmtool import project_check_store as store
from llmtool import project_merge_decision as decision
from llmtool.merge_gate_decision import MERGE_ALLOWED
from llmtool.project_checks import ProjectCheck, validate_project_checks


HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
GITHUB = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
REMOTE = {'name': 'device', 'mode': 'remote', 'command': ['example-check']}
CI = {
    'mode': 'github-hosted', 'github_actions_app_id': 15368,
    'not_run_checks': [],
    'workflows': [{
        'name': 'example.yml', 'path': '.github/workflows/example.yml',
        'runner_names': None, 'runner_labels': ['ubuntu-latest'],
        'code_check': 'build', 'docs_check': None,
    }],
}


class _GhProcess:
    def __init__(self, returncode, stdout, stderr=b''):
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self._returncode = returncode

    def wait(self, timeout=None):
        return self._returncode

    def kill(self):
        pass


class _FakeGh:
    def __init__(self, answer):
        self._answer = answer
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        return _GhProcess(*self._answer(argv[-1]))


class GithubOnlyPublishTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = directory.name
        self.store_keys = dict(project='sample-project', task='task-1', head=HEAD,
                               trust_digest='c' * 64, env={}, home=self.home)

    def publish(self, checks):
        def export(_head):
            raise AssertionError('github-only publish must not export')

        report = {}
        answer = project_check_step.publish_checks(
            'sample-project', 'task-1', HEAD, 'c' * 64, checks, export, report=report)
        self.assertEqual(report, {})  # Nothing about containment: no local check.
        return answer

    def test_github_only_publishes_without_record_and_keeps_refusals(self):
        github_only = validate_project_checks([GITHUB], ci_trust=CI).checks
        self.assertEqual(self.publish(github_only), (store.DECISION_PASSED, None))
        self.assertIsNone(store.load_project_check_record(**self.store_keys))
        self.assertIsNone(store.load_project_remote_check_record(**self.store_keys))
        remote_only = validate_project_checks([REMOTE]).checks
        self.assertEqual(self.publish(remote_only), (store.DECISION_PASSED, None))
        self.assertIsNone(store.load_project_check_record(**self.store_keys))
        self.assertIsNone(store.load_project_remote_check_record(**self.store_keys))
        unknown = (ProjectCheck(name='odd', mode='unknown'),)
        self.assertEqual(self.publish(()), (store.DECISION_REFUSED, None))
        self.assertEqual(self.publish(unknown), (store.DECISION_REFUSED, None))


class GithubOnlyMergeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = directory.name
        self.keys = dict(project='sample-project', task='task-1', head=HEAD,
                         trust_digest='c' * 64, env={}, home=self.home)
        self.setting = Path(self.home) / 'review.json'
        setting_path = patch.object(formal_review_setting, 'setting_path',
                                    return_value=self.setting)
        setting_path.start()
        self.addCleanup(setting_path.stop)
        self.setting.write_text('{"formal_review":"not_required"}',
                                encoding='utf-8')
        self.github_only = validate_project_checks([GITHUB], ci_trust=CI)

    def decide(self, **changes):
        values = dict(self.keys, repository='example/sample',
                      checks_result=self.github_only, ci_trust=CI,
                      formal_pass=None)
        values.update(changes)
        return decision.decide_project_task_merge(**values)

    def _gh_setup(self):
        gh_bin = Path(self.home) / 'bin'
        gh_bin.mkdir(exist_ok=True)
        gh_program = gh_bin / 'gh'
        gh_program.write_text('#!/bin/sh\nexit 1\n', encoding='utf-8')
        gh_program.chmod(0o755)
        gh_config = str(Path(self.home) / 'gh-ai')
        return str(gh_bin), os.path.realpath(gh_program), gh_config

    def _gh_answers(self, check_runs=None, workflow_runs=None):
        if check_runs is None:
            check_runs = [{
                'id': 7, 'name': 'build', 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'success',
                'app': {'id': 15368}, 'check_suite': {'id': 9001},
            }]
        if workflow_runs is None:
            workflow_runs = [{
                'id': 501, 'check_suite_id': 9001, 'head_sha': HEAD,
                'event': 'push', 'path': '.github/workflows/example.yml',
                'repository': {'full_name': 'example/sample'},
                'head_repository': {'full_name': 'example/sample'},
            }]

        def answer(path):
            if 'check-runs' in path:
                payload = {'total_count': len(check_runs), 'check_runs': check_runs}
            else:
                payload = {'total_count': len(workflow_runs), 'workflow_runs': workflow_runs}
            return 0, json.dumps(payload).encode('utf-8'), b''

        return answer

    def _read_with(self, answer):
        gh_bin, _, gh_config = self._gh_setup()
        gh = _FakeGh(answer)
        patches = (
            patch.object(ai_github_exec, 'verified_ai_env',
                         return_value={'GH_CONFIG_DIR': gh_config, 'PATH': gh_bin}),
            patch.object(decision.subprocess, 'Popen', side_effect=gh),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return gh

    def test_allows_passed_github_check_without_stored_record(self):
        gh = self._read_with(self._gh_answers())
        result = self.decide()
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, MERGE_ALLOWED)
        self.assertEqual(len(gh.calls), 2)

    def test_refuses_each_non_passing_github_check_state(self):
        cases = (
            ('failed', self._gh_answers(check_runs=[{
                'id': 7, 'name': 'build', 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'failure',
                'app': {'id': 15368}, 'check_suite': {'id': 9001},
            }]), 'REQUIRED_CHECK_FAILED'),
            ('running', self._gh_answers(check_runs=[{
                'id': 7, 'name': 'build', 'head_sha': HEAD,
                'status': 'in_progress', 'conclusion': None,
                'app': {'id': 15368}, 'check_suite': {'id': 9001},
            }]), 'REQUIRED_CHECK_PENDING'),
            ('missing', self._gh_answers(check_runs=[]), 'REQUIRED_CHECK_MISSING'),
            ('foreign head', self._gh_answers(check_runs=[{
                'id': 7, 'name': 'build', 'head_sha': OTHER_HEAD,
                'status': 'completed', 'conclusion': 'success',
                'app': {'id': 15368}, 'check_suite': {'id': 9001},
            }]), 'REQUIRED_CHECK_MISSING'),
            ('unknown workflow', self._gh_answers(workflow_runs=[{
                'id': 501, 'check_suite_id': 9001, 'head_sha': HEAD,
                'event': 'push', 'path': '.github/workflows/untrusted.yml',
                'repository': {'full_name': 'example/sample'},
                'head_repository': {'full_name': 'example/sample'},
            }]), 'REQUIRED_CHECK_UNKNOWN'),
        )
        for label, answer, code in cases:
            with self.subTest(case=label):
                gh_bin, _, gh_config = self._gh_setup()
                with patch.object(
                        ai_github_exec, 'verified_ai_env',
                        return_value={'GH_CONFIG_DIR': gh_config, 'PATH': gh_bin}), \
                        patch.object(decision.subprocess, 'Popen',
                                     side_effect=_FakeGh(answer)):
                    result = self.decide()
                self.assertFalse(result.allowed)
                self.assertEqual(result.code, code)

    def test_refuses_failed_read_and_missing_read_answer(self):
        gh_bin, _, gh_config = self._gh_setup()
        with patch.object(ai_github_exec, 'verified_ai_env',
                          return_value={'GH_CONFIG_DIR': gh_config, 'PATH': gh_bin}), \
                patch.object(decision.subprocess, 'Popen',
                             side_effect=_FakeGh(lambda _path: (
                                 1, b'', b'synthetic read failure\n'))):
            failed = self.decide()
        self.assertFalse(failed.allowed)
        self.assertEqual(failed.code, 'REQUIRED_CHECK_UNKNOWN')
        with patch.object(ai_github_exec, 'verified_ai_env', return_value=None), \
                patch.object(decision.subprocess, 'Popen',
                             side_effect=AssertionError('no gh start')):
            no_answer = self.decide()
        self.assertFalse(no_answer.allowed)
        self.assertEqual(no_answer.code, 'REQUIRED_CHECK_UNKNOWN')

    def test_refuses_stored_local_or_remote_record_that_does_not_belong(self):
        cases = (
            ('local', store.claim_project_check_record,
             store.save_project_check_outcome,
             store.save_project_check_decision),
            ('remote', store.claim_project_remote_check_record,
             store.save_project_remote_check_outcome,
             store.save_project_remote_check_decision),
        )
        for label, claim, save_outcome, save_decision in cases:
            with self.subTest(case=label):
                task = f'task-{label}'
                keys = dict(self.keys, task=task)
                claim(**keys, check_names=('unit',))
                save_outcome(**keys, check_name='unit', outcome=store.OUTCOME_PASS)
                save_decision(**keys, decision=store.DECISION_PASSED)
                with patch.object(decision, 'decide_project_merge') as join:
                    result = self.decide(task=task)
                    join.assert_not_called()
                self.assertFalse(result.allowed)
                self.assertEqual(result.code, decision.PROJECT_MERGE_RECORD_INVALID)


if __name__ == '__main__':
    unittest.main()
