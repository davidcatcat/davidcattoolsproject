"""Project Task merge decisions with a private temporary store and setting."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from llmtool import formal_review_setting, project_check_store as store
from llmtool import project_merge_decision as decision
from llmtool.merge_gate_decision import MERGE_ALLOWED, FormalPass
from llmtool.project_checks import validate_project_checks


HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
LOCAL = {'name': 'unit', 'mode': 'local', 'command': ['example-check']}
CI = {
    'mode': 'github-hosted', 'github_actions_app_id': 15368,
    'not_run_checks': [],
    'workflows': [{
        'name': 'example.yml', 'path': '.github/workflows/example.yml',
        'runner_names': None, 'runner_labels': ['ubuntu-latest'],
        'code_check': 'build', 'docs_check': None,
    }],
}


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

    def passed(self):
        store.claim_project_check_record(**self.keys, check_names=['unit'])
        store.save_project_check_outcome(
            **self.keys, check_name='unit', outcome=store.OUTCOME_PASS)
        store.save_project_check_decision(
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

    def test_other_keys_and_changed_declaration_stop_before_join(self):
        self.passed()
        for changes in (
                dict(project='other-project'), dict(task='task-2'),
                dict(head=OTHER_HEAD), dict(trust_digest='d' * 64),
                dict(checks_result=validate_project_checks(
                    [dict(LOCAL, name='changed')]))):
            with self.subTest(changes=changes):
                self.assert_record_refused(**changes)

    def test_planned_github_check_refuses_even_with_review_off(self):
        self.passed()
        self.review_off()
        github = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
        checks = validate_project_checks([LOCAL, github], ci_trust=CI)
        with patch.object(decision, '_refuse_read',
                          wraps=decision._refuse_read) as read:
            result = self.decide(checks_result=checks)
            read.assert_called()
        self.assertFalse(result.allowed)
        self.assertTrue(result.code.startswith('REQUIRED_CHECK_'))
