"""Project Task merge decisions with a private temporary store and setting."""

import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from llmtool import ai_github_exec, formal_review_setting
from llmtool import project_check_store as store
from llmtool import project_merge_decision as decision
from llmtool.merge_gate_decision import MERGE_ALLOWED, FormalPass
from llmtool.project_checks import validate_project_checks


HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
LOCAL = {'name': 'unit', 'mode': 'local', 'command': ['example-check']}
REMOTE = {'name': 'device', 'mode': 'remote', 'command': ['example-check']}
GITHUB = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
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


class ProjectTaskMergeTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.keys = dict(project='sample-project', task='task-1', head=HEAD,
                         trust_digest='c' * 64, env={}, home=directory.name)
        self.setting = Path(directory.name) / 'review.json'
        setting_path = patch.object(formal_review_setting, 'setting_path',
                                    return_value=self.setting)
        setting_path.start()
        self.addCleanup(setting_path.stop)

    def review_off(self):
        self.setting.write_text('{"formal_review":"not_required"}',
                                encoding='utf-8')

    def passed(self, local=('unit',), remote=()):
        if local:
            store.claim_project_check_record(**self.keys, check_names=local)
            for name in local:
                store.save_project_check_outcome(
                    **self.keys, check_name=name, outcome=store.OUTCOME_PASS)
            store.save_project_check_decision(
                **self.keys, decision=store.DECISION_PASSED)
        if remote:
            store.claim_project_remote_check_record(**self.keys, check_names=remote)
            for name in remote:
                store.save_project_remote_check_outcome(
                    **self.keys, check_name=name, outcome=store.OUTCOME_PASS)
            store.save_project_remote_check_decision(
                **self.keys, decision=store.DECISION_PASSED)

    def decide(self, **changes):
        values = dict(self.keys, repository='example/sample', ci_trust=CI,
                      checks_result=validate_project_checks([LOCAL]))
        values.update(changes)
        return decision.decide_project_task_merge(**values)

    def assert_record_refused(self, **changes):
        with patch.object(decision, 'decide_project_merge') as join:
            result = self.decide(**changes)
            join.assert_not_called()
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, decision.PROJECT_MERGE_RECORD_INVALID)

    def test_setting_is_read_each_time_and_no_pass_is_invented(self):
        self.passed()
        for review, code in (
                (None, 'FORMAL_PASS_MISSING'),
                (FormalPass(False, HEAD), 'FORMAL_PASS_NOT_PASSED'),
                (FormalPass(True, OTHER_HEAD), 'FORMAL_PASS_HEAD_MISMATCH'),
                (FormalPass(True, HEAD), MERGE_ALLOWED)):
            with self.subTest(review=review):
                result = self.decide(formal_pass=review)
                self.assertTrue(result.formal_review_required)
                self.assertEqual(result.allowed, code == MERGE_ALLOWED)
                self.assertEqual(result.code, code)

        self.review_off()
        with patch.object(decision, 'decide_project_merge',
                          wraps=decision.decide_project_merge) as join:
            result = self.decide()
            self.assertIsNone(join.call_args.kwargs['formal_pass'])
            self.assertEqual(join.call_args.kwargs['merge_kind'], 'automatic')
        self.assertFalse(result.formal_review_required)
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, MERGE_ALLOWED)

    def test_missing_unfinished_and_failed_records_stop_before_join(self):
        self.review_off()
        self.assert_record_refused()
        store.claim_project_check_record(**self.keys, check_names=['unit'])
        self.assert_record_refused()
        store.save_project_check_outcome(
            **self.keys, check_name='unit', outcome=store.OUTCOME_FAIL)
        store.save_project_check_decision(
            **self.keys, decision=store.DECISION_FAILED)
        self.assert_record_refused()

    def test_empty_list_is_refused_by_the_gate_with_and_without_review(self):
        empty = validate_project_checks([])
        forbidden = 'NOT_TESTED_AUTO_MERGE_FORBIDDEN'

        def check(code, required, review=None):
            with patch.object(decision, 'decide_project_merge',
                              wraps=decision.decide_project_merge) as join:
                result = self.decide(checks_result=empty, formal_pass=review)
            join.assert_called_once()
            self.assertEqual(join.call_args.kwargs['scope'], decision.NO_CHECKS_SCOPE)
            self.assertEqual(join.call_args.kwargs['reason'], decision.NO_CHECKS_REASON)
            self.assertEqual(result, decision.ProjectMergeDecision(False, code, required))

        check('FORMAL_PASS_MISSING', True)
        check(forbidden, True, FormalPass(True, HEAD))
        self.review_off()
        check(forbidden, False)

    def test_other_keys_and_changed_declaration_stop_before_join(self):
        self.passed()
        for changes in (
                dict(project='other-project'), dict(task='task-2'),
                dict(head=OTHER_HEAD), dict(trust_digest='d' * 64),
                dict(checks_result=validate_project_checks(
                    [dict(LOCAL, name='changed')]))):
            with self.subTest(changes=changes):
                self.assert_record_refused(**changes)

    def _gh_setup(self):
        gh_bin = Path(self.keys['home']) / 'bin'
        gh_bin.mkdir()
        gh_program = gh_bin / 'gh'
        gh_program.write_text('#!/bin/sh\nexit 1\n', encoding='utf-8')
        gh_program.chmod(0o755)
        gh_config = str(Path(self.keys['home']) / 'gh-ai')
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

    def test_github_check_passes_with_signed_in_program_and_closed_env(self):
        self.passed()
        self.review_off()
        gh_bin, gh_program, gh_config = self._gh_setup()
        github = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
        checks = validate_project_checks([LOCAL, github], ci_trust=CI)
        gh = _FakeGh(self._gh_answers())
        with patch.object(ai_github_exec, 'verified_ai_env',
                          return_value={'GH_CONFIG_DIR': gh_config, 'PATH': gh_bin}), \
                patch.dict(os.environ, {'LLMTOOL_SYNTHETIC_PROCESS_ONLY': 'process-val'}), \
                patch.object(decision.subprocess, 'Popen', side_effect=gh):
            result = self.decide(checks_result=checks)
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, MERGE_ALLOWED)
        self.assertEqual(len(gh.calls), 2)
        for argv, kwargs in gh.calls:
            self.assertEqual(argv[0], gh_program)
            self.assertEqual(argv[1:4], ['api', '--method', 'GET'])
            self.assertIs(kwargs['shell'], False)
            self.assertEqual(kwargs['env']['GH_CONFIG_DIR'], gh_config)
            self.assertEqual(kwargs['env']['PATH'], '/usr/bin:/bin')
            self.assertNotIn('LLMTOOL_SYNTHETIC_PROCESS_ONLY', kwargs['env'])

    def test_github_check_refusals_and_later_advance_rereads(self):
        self.passed()
        self.review_off()
        gh_bin, _, gh_config = self._gh_setup()
        github = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
        checks = validate_project_checks([LOCAL, github], ci_trust=CI)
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
            ('untrusted workflow', self._gh_answers(workflow_runs=[{
                'id': 501, 'check_suite_id': 9001, 'head_sha': HEAD,
                'event': 'push', 'path': '.github/workflows/untrusted.yml',
                'repository': {'full_name': 'example/sample'},
                'head_repository': {'full_name': 'example/sample'},
            }]), 'REQUIRED_CHECK_UNKNOWN'),
            ('unreadable', lambda _path: (
                1, b'', b'X-Synthetic-Header: synthetic-header\ngh: synthetic-account\n'),
             'REQUIRED_CHECK_UNKNOWN'),
        )
        for label, answer, code in cases:
            with self.subTest(case=label), \
                    patch.object(ai_github_exec, 'verified_ai_env',
                                 return_value={'GH_CONFIG_DIR': gh_config, 'PATH': gh_bin}), \
                    patch.object(decision.subprocess, 'Popen', side_effect=_FakeGh(answer)):
                result = self.decide(checks_result=checks)
            self.assertFalse(result.allowed)
            self.assertEqual(result.code, code)
            for marker in ('synthetic-header', 'synthetic-account', gh_config):
                self.assertNotIn(marker, repr(result))

        # A later advance reads again and allows once the check passes.
        with patch.object(ai_github_exec, 'verified_ai_env',
                          return_value={'GH_CONFIG_DIR': gh_config, 'PATH': gh_bin}), \
                patch.object(decision.subprocess, 'Popen',
                             side_effect=_FakeGh(self._gh_answers())):
            result = self.decide(checks_result=checks)
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, MERGE_ALLOWED)

    def test_all_three_kinds_pass_with_each_stored_mode(self):
        self.passed(('unit',), ('device',))
        self.review_off()
        gh_bin, _, gh_config = self._gh_setup()
        checks = validate_project_checks([REMOTE, GITHUB, LOCAL], ci_trust=CI)
        with patch.object(ai_github_exec, 'verified_ai_env',
                          return_value={'GH_CONFIG_DIR': gh_config, 'PATH': gh_bin}), \
                patch.object(decision.subprocess, 'Popen',
                             side_effect=_FakeGh(self._gh_answers())), \
                patch.object(decision, 'decide_project_merge',
                             wraps=decision.decide_project_merge) as join:
            result = self.decide(checks_result=checks)
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, MERGE_ALLOWED)
        self.assertEqual(
            {name: item.execution_mode for name, item
             in join.call_args.kwargs['local_results'].items()},
            {'device': 'remote', 'unit': 'local'})

    def test_record_must_hold_exactly_the_declared_checks_in_order(self):
        self.review_off()
        three = [LOCAL, GITHUB, REMOTE]
        two_remote = [LOCAL, GITHUB, dict(REMOTE, name='other'), REMOTE]
        cases = (
            ('without the remote check', 'task-a', ('unit',), (), three),
            ('without the local check', 'task-b', (), ('device',), three),
            ('remote check in the local record', 'task-c', ('unit', 'device'), (),
             three),
            ('another remote order', 'task-d', ('unit',), ('device', 'other'),
             two_remote),
            ('surplus remote check', 'task-e', ('unit',), ('device', 'extra'), three),
            ('github check stored', 'task-f', ('unit', 'ci'), ('device',), three),
        )
        for label, task, local, remote, entries in cases:
            with self.subTest(case=label):
                self.keys['task'] = task
                self.passed(local, remote)
                self.assert_record_refused(
                    checks_result=validate_project_checks(entries, ci_trust=CI))

    def test_remote_only_needs_no_local_record_and_refuses_one(self):
        self.review_off()
        remote_only = validate_project_checks([REMOTE])
        self.assert_record_refused(checks_result=remote_only)
        self.keys['task'] = 'task-r'
        self.passed(('device',), ('device',))
        self.assert_record_refused(checks_result=remote_only)
        self.keys['task'] = 'task-s'
        self.passed((), ('device',))
        with patch.object(decision, 'decide_project_merge',
                          wraps=decision.decide_project_merge) as join:
            result = self.decide(task='task-s', checks_result=remote_only)
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, MERGE_ALLOWED)
        self.assertEqual(
            {name: item.execution_mode for name, item
             in join.call_args.kwargs['local_results'].items()},
            {'device': 'remote'})

    def test_local_checks_only_makes_no_github_reading(self):
        self.passed()
        self.review_off()
        with patch.object(ai_github_exec, 'verified_ai_env',
                          side_effect=AssertionError('no sign-in read')), \
                patch.object(decision.subprocess, 'Popen',
                             side_effect=AssertionError('no gh start')):
            result = self.decide()
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, MERGE_ALLOWED)
