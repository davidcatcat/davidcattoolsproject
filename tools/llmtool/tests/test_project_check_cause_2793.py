"""#2793: a refused project advance names each unknown GitHub check with its cause.

The real advance step, plan and merge decision run on the throwaway project of
the publish tests. Only the start of ``gh`` for a check is replaced. The sample
texts hold spaces and capitals, so no digest, number or path can contain them.
"""

import json
import os
from unittest import mock

from llmtool import formal_review_setting, project_check_store as checks
from llmtool import project_merge_decision, project_publish, review_dispatch, task_advance
from llmtool.github_check_fetch import github_check_read
from llmtool.project_checks import validate_project_checks

import test_project_publish_advance_2793 as base
from test_project_merge_decision_2793 import CI, _FakeGh

UNIT, FIRST, SECOND = 'Unit Wombat', 'Code Wombat', 'Docs Wombat'
GITHUB_TEXT = 'Quokka Says No'
TRUST = dict(CI, workflows=[dict(CI['workflows'][0], code_check='Build Emu',
                                 docs_check='Docs Emu')])
GITHUB_NAMES = {'Build%20Emu': (7, 'Build Emu'), 'Docs%20Emu': (8, 'Docs Emu')}
UNKNOWN = 'REQUIRED_CHECK_UNKNOWN'
NOT_PUSH = 'GITHUB_RUN_BINDING_EVENT_NOT_PUSH'
PUSH_MESSAGE = (
    'Only a run that a push event started at the published commit counts for a GitHub '
    'check. The guide a13-github-checks.md has the way out.')


class ProjectCheckCauseTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions = dict(self.project.permissions, merge=True,
                                        pull_request_write=True)
        self.project.ci_trust = TRUST
        self.declare((FIRST, 'Build Emu'))
        self.record = self.task()
        self.record.update(record_sha256='b' * 64,
                           published_pr={'pr': 17, 'head_sha': self.fx.start})
        self.store_double = self.store(self.record)
        self.enterContext(self.stand_ins())
        self.review = self.enterContext(mock.patch.object(
            formal_review_setting, 'required', return_value=False))
        repo = {'full_name': base.SLUG}
        self.enterContext(mock.patch.object(project_publish, '_gh_json', return_value=(0, {
            'number': 17, 'state': 'open', 'merged': False,
            'head': {'repo': repo, 'ref': 'task', 'sha': self.fx.start},
            'base': {'repo': repo, 'ref': 'main'}})))
        self.dispatch = self.enterContext(mock.patch.object(
            review_dispatch, 'dispatch_review', return_value={'state': 'COMPLETED'}))
        # What GitHub says: the event of the run behind each check, by run number.
        self.events, self.conclusion = {7: 'push', 8: 'push'}, 'success'
        self.answer = self.github
        self.gh = _FakeGh(lambda path: self.answer(path))
        self.enterContext(mock.patch.object(
            project_merge_decision, '_github_read',
            side_effect=lambda: github_check_read({}, popen=self.gh)))

    def declare(self, *github, local=False):
        entries = [{'name': name, 'mode': 'github', 'github_check': check}
                   for name, check in github]
        if local:
            entries.append({'name': UNIT, 'mode': 'local', 'command': ['example-check']})
        self.project.declared_checks = validate_project_checks(entries, ci_trust=TRUST)

    def github(self, path):
        if 'check-runs' in path:
            number, name = next(value for key, value in GITHUB_NAMES.items() if key in path)
            key, items = 'check_runs', [{
                'id': number, 'name': name, 'head_sha': self.fx.start, 'status': 'completed',
                'conclusion': self.conclusion, 'app': {'id': 15368},
                'check_suite': {'id': number + 9000}, 'output': {'title': GITHUB_TEXT}}]
        else:
            number = next(n for n in self.events if f'check_suite_id={n + 9000}' in path)
            event, repo = self.events[number], {'full_name': base.SLUG}
            key, items = 'workflow_runs', [] if event is None else [{
                'id': 501, 'check_suite_id': number + 9000, 'head_sha': self.fx.start,
                'event': event, 'path': '.github/workflows/example.yml',
                'repository': repo, 'head_repository': repo, 'display_title': GITHUB_TEXT}]
        return 0, json.dumps({'total_count': len(items), key: items}).encode(), b''

    def both(self, *, review):
        """The answers of the real advance and of its plan."""
        self.review.return_value = review
        real = task_advance.advance(task_id=base.TASK_ID, store=self.store_double,
                                    github_get=self.fail_if_called('github_get'))
        plan = task_advance.plan_advance(task_id=base.TASK_ID, store=self.store_double)
        self.assert_nothing_unprotected()
        return real, plan

    def assert_refused(self, code, causes=None, message=None):
        """The whole answer, before a review and at the merge, is exactly this."""
        shown = {} if causes is None else {'check_causes': causes}
        if message is not None:
            shown['message'] = message
        for review in (True, False):
            with self.subTest(review=review):
                real, plan = self.both(review=review)
                self.assertEqual(real, dict(
                    task_id=base.TASK_ID, step='REFUSED', result=None, next='REFUSED',
                    codes=[code], acked=[], **shown))
                self.assertEqual(plan, dict(
                    task_id=base.TASK_ID, plan=True, advisory=True, step='REFUSED',
                    codes=[code], **shown))
                self.assertNotIn(GITHUB_TEXT, json.dumps([real, plan]))
        self.dispatch.assert_not_called()

    def decide(self):
        return project_merge_decision.decide_project_task_merge(
            project=base.KEY, task=base.TASK_ID, head=self.fx.start,
            trust_digest=self.project.trust_digest, repository=base.SLUG,
            checks_result=self.project.declared_checks, ci_trust=TRUST)

    def test_green_check_of_a_pull_request_run(self):
        self.events[7] = 'pull_request'
        self.assert_refused(UNKNOWN, [{'check': FIRST, 'cause': NOT_PUSH}], PUSH_MESSAGE)
        # Two reads for each decision: two decisions before a review, one at the
        # merge, each for the real advance and for the plan.
        self.assertEqual(len(self.gh.calls), 12)

    def test_carried_cause_takes_no_part_in_a_comparison(self):
        self.events[7] = 'pull_request'
        self.review.return_value = False
        result = self.decide()
        self.assertEqual(result.causes, ((FIRST, NOT_PUSH),))
        self.assertEqual(result, project_merge_decision.ProjectMergeDecision(
            False, UNKNOWN, False))

    def test_refused_permission(self):
        self.answer = lambda _path: (
            1, json.dumps({'message': f'{GITHUB_TEXT}: Resource not accessible'}).encode(),
            b'(HTTP 403)')
        self.assert_refused(UNKNOWN, [
            {'check': FIRST, 'cause': 'GITHUB_CHECK_READER_PERMISSION_DENIED'}])

    def test_missing_workflow_run(self):
        self.events[7] = None
        self.assert_refused(UNKNOWN, [
            {'check': FIRST, 'cause': 'GITHUB_RUN_BINDING_NO_RUN'}])

    def test_code_outside_the_fixed_lists_is_shown_as_no_cause(self):
        # A malformed listing: its code belongs to neither fixed list.
        self.answer = lambda _path: (0, json.dumps(
            {'total_count': GITHUB_TEXT, 'check_runs': []}).encode(), b'')
        self.assert_refused(UNKNOWN, [{'check': FIRST, 'cause': None}])

    def test_only_the_unknown_one_of_two_checks_is_named(self):
        self.declare((FIRST, 'Build Emu'), (SECOND, 'Docs Emu'), local=True)
        self.store_local_pass()
        self.events[8] = 'pull_request'
        self.assert_refused(UNKNOWN, [{'check': SECOND, 'cause': NOT_PUSH}], PUSH_MESSAGE)

    def test_known_states_keep_their_code_and_get_no_cause(self):
        self.events[7] = 'pull_request'
        for conclusion, code in (('failure', 'REQUIRED_CHECK_FAILED'),
                                 ('skipped', 'REQUIRED_CHECK_MISSING')):
            with self.subTest(conclusion=conclusion):
                self.conclusion = conclusion
                self.assert_refused(code)

    def test_passed_check_of_a_push_run_gives_no_cause(self):
        real, plan = self.both(review=True)
        self.assertEqual((real['step'], plan['step']), ('DISPATCH_REVIEW',) * 2)
        self.assertNotIn('check_causes', real)
        self.assertNotIn('check_causes', plan)
        self.dispatch.assert_called_once()
        self.review.return_value = False
        result = self.decide()
        self.assertTrue(result.allowed)
        self.assertEqual(result.causes, ())

    def store_local_pass(self):
        keys = (base.KEY, base.TASK_ID, self.fx.start, self.project.trust_digest)
        checks.claim_project_check_record(*keys, [UNIT])
        checks.save_project_check_outcome(*keys, UNIT, checks.OUTCOME_PASS)
        checks.save_project_check_decision(*keys, checks.DECISION_PASSED)

    def test_unreadable_stored_record_is_named_and_no_github_check(self):
        self.store_local_pass()
        path, = (self.fx.home / 'config').rglob(checks.PROJECT_CHECK_RECORD_FILENAME)
        os.truncate(path, 1)
        for local in (False, True):
            with self.subTest(local=local):
                self.declare((FIRST, 'Build Emu'), local=local)
                # The merge decision keeps its own code for the record.
                self.assert_refused('PROJECT_MERGE_RECORD_INVALID')
                # The step before a review answers a record that broke since then.
                step, passed = task_advance._advance_project_review(
                    self.project, self.record, self.store_double, False,
                    self.dispatch, mock.Mock())
                self.assertIsNone(passed)
                self.assertEqual((step['step'], step['codes']), ('REFUSED', [UNKNOWN]))
                self.assertEqual(step['check_causes'],
                                 [{'cause': 'STORED_CHECK_RECORD_UNREADABLE'}])
                self.assertNotIn('message', step)
        self.assertEqual(self.gh.calls, [])
        self.dispatch.assert_not_called()
