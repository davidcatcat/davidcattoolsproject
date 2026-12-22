"""Plain project advance with a private check store and simulated GitHub."""

import contextlib
from unittest import mock

from llmtool import formal_review_setting, project_check_store as checks
from llmtool import project_publish, review_dispatch, task_advance

import test_project_publish_advance_2793 as base
from test_project_merge_decision_2793 import CI


class ProjectMergeAdvanceTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions['merge'] = True
        self.project.ci_trust = CI
        self.record = self.task()
        self.record.update(record_sha256='b' * 64,
                           published_pr={'pr': 17, 'head_sha': self.fx.start})
        self.store_double = self.store(self.record)
        self.store_double.compare_and_update = self.update
        self.states = []
        self.enterContext(self.stand_ins())
        self.review = self.enterContext(mock.patch.object(
            formal_review_setting, 'required', return_value=False))
        self.api = self.enterContext(mock.patch.object(project_publish, '_gh_json'))
        for name in ('_fast_forward_after_merge', '_record_own_merge_event',
                     '_ended_task_worktrees', '_lineage_after_merge'):
            self.enterContext(mock.patch.object(task_advance, name,
                                                side_effect=self.fail_if_called(name)))

    def update(self, task_id, *, expected, **changes):
        self.assertEqual(task_id, base.TASK_ID)
        for field, value in expected.items():
            self.assertEqual(self.record.get(field), value)
        self.states.append(changes['merge_attempt']['state'])
        self.record.update(changes)

    def passed(self):
        keys = (base.KEY, base.TASK_ID, self.fx.start, self.project.trust_digest)
        checks.claim_project_check_record(*keys, ['unit'])
        checks.save_project_check_outcome(*keys, 'unit', checks.OUTCOME_PASS)
        checks.save_project_check_decision(*keys, checks.DECISION_PASSED)

    def run_step(self):
        result = task_advance.advance(task_id=base.TASK_ID, store=self.store_double,
                                      github_get=self.fail_if_called('github_get'))
        self.assert_nothing_unprotected()
        return result

    def pull(self, head):
        repo = {'full_name': base.SLUG}
        return 0, {'number': 17, 'state': 'open', 'merged': False,
                   'head': {'repo': repo, 'ref': 'task', 'sha': head},
                   'base': {'repo': repo, 'ref': 'main'}}

    def test_exact_head_merge_and_terminal_replay(self):
        self.passed()
        self.api.side_effect = [self.pull(self.fx.start),
                                (0, {'merged': True, 'sha': self.fx.main_head})]
        result = self.run_step()
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['result'], {'pr': 17, 'head': self.fx.start,
                                            'merge_sha': self.fx.main_head})
        path = f'repos/{base.SLUG}/pulls/17'
        self.assertEqual(self.api.call_args_list, [
            mock.call(['api', path, '--method', 'GET']),
            mock.call(['api', path + '/merge', '--method', 'PUT',
                       '-f', 'merge_method=squash', '-f', 'sha=' + self.fx.start])])
        self.assertEqual(self.states, ['CLAIMED', 'MERGED'])
        self.assertEqual(self.record['merge_attempt']['head_sha'], self.fx.start)
        self.assertEqual(self.record['publish_operations'][-1]['observed_head'],
                         self.fx.main_head)
        with mock.patch.object(task_advance, '_load_project') as load:
            self.assertEqual(self.run_step()['codes'], ['PROJECT_MERGE_DONE'])
            load.assert_not_called()
        self.assertEqual(self.api.call_count, 2)
        self.review.assert_called_once()

    def test_invalid_record_stops_before_worktree_or_api(self):
        with mock.patch.object(task_advance, '_d6_snapshot') as snapshot:
            self.assertEqual(self.run_step()['codes'], ['PROJECT_MERGE_RECORD_INVALID'])
            snapshot.assert_not_called()
        self.api.assert_not_called()
        self.assertEqual(self.states, [])

    def formal(self, head=None, word='PASS'):
        if self.project.declared_checks.checks:
            self.passed()
        self.review.return_value = True
        self.project.permissions['pull_request_write'] = True
        if head is None:
            return
        run, contract = 'c' * 32, 'd' * 64
        text = ('<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->\n'
                f'Verdict: PASS | Version: v1 | HEAD: {head}\n'
                'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
                f'LLMTOOL-REVIEW-BINDING v1 task={base.TASK_ID} run={run} '
                f'contract={contract} head={head}')
        if word == 'FAIL':
            text = text.replace('status=PASS', 'status=FIX').replace('Verdict: PASS', 'Verdict: FAIL')
            text = text.replace('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n', '')
        self.record.update(run_id=run, task_binding=dict(contract_digest=contract),
                           developer=dict(provider_profile='claude'))
        self.record['review_dispatch_claim'] = [dict(
            executor_task=self.record['completion']['executor_task_id'], pr=17,
            head_sha=head, state='COMPLETED', version=1, review_kind='formal',
            updated_at='2026-12-19T00:00:00Z',
            review_result=dict(task_id=base.TASK_ID, run_id=run, contract_digest=contract,
                               head=head, verdict=word, review_text=text))]
        return text

    def test_dispatch_once_when_missing_or_on_another_head(self):
        self.formal(self.fx.main_head)
        with mock.patch.object(review_dispatch, 'dispatch_review',
                               return_value={'state': 'COMPLETED'}) as dispatch:
            self.assertEqual(self.run_step()['step'], 'DISPATCH_REVIEW')
            dispatch.assert_called_once()
            self.assertEqual(dispatch.call_args.kwargs['version'], 2)
            self.assertEqual(dispatch.call_args.kwargs['pr_number'], 17)
        self.api.assert_not_called()
        self.assertEqual(self.states, [])

    def test_first_dispatch_and_permission_refusal(self):
        self.formal()
        with mock.patch.object(review_dispatch, 'dispatch_review',
                               return_value={'state': 'COMPLETED'}) as dispatch:
            self.project.permissions['pull_request_write'] = False
            self.assertEqual(self.run_step()['codes'], ['PROJECT_PERMISSION_DENIED'])
            dispatch.assert_not_called()
            self.project.permissions['pull_request_write'] = True
            self.assertEqual(self.run_step()['step'], 'DISPATCH_REVIEW')
            dispatch.assert_called_once()
            self.assertEqual(dispatch.call_args.kwargs['version'], 1)
        self.api.assert_not_called()

    def test_fail_stops_without_merge(self):
        self.formal(self.fx.start, 'FAIL')
        self.assertEqual(self.run_step()['codes'], ['PROJECT_FORMAL_REVIEW_FAILED'])
        self.api.assert_not_called()
        self.assertEqual(self.states, [])

    @contextlib.contextmanager
    def posted(self, text):
        with mock.patch.object(review_dispatch, '_resolve_github_login', return_value='reviewer'), \
                mock.patch.object(task_advance._ProjectReview, 'get', return_value=[
                    dict(id=7, body=text, user=dict(login='reviewer'))]):
            yield

    def assert_not_tested_refusal(self):
        """The same answer twice, with no claim, merge request or second pull request."""
        with mock.patch.object(task_advance, '_publish_task') as publish:
            first = self.run_step()
            self.assertEqual(self.run_step(), first)
            publish.assert_not_called()
        self.assertEqual((first['step'], first['codes']),
                         ('REFUSED', ['NOT_TESTED_AUTO_MERGE_FORBIDDEN']))
        self.assertEqual(first['message'], (
            'This project has no checks, so llmtool does not merge pull request #17. '
            'You can merge it on GitHub.'))
        self.api.assert_not_called()
        self.assertEqual(self.states, [])
        self.assertNotIn('merge_attempt', self.record)
        return first

    def test_no_checks_refused_with_review_off(self):
        self.project.declared_checks = task_advance._declared_checks({'checks': []})
        first = self.assert_not_tested_refusal()
        planned = task_advance.plan_advance(task_id=base.TASK_ID, store=self.store_double)
        self.assertEqual((planned['codes'], planned['message']),
                         (first['codes'], first['message']))

    def test_no_checks_reviewed_first_and_refused_after_pass(self):
        self.project.declared_checks = task_advance._declared_checks({'checks': []})
        self.review.return_value = True
        self.project.permissions['pull_request_write'] = True
        with mock.patch.object(review_dispatch, 'dispatch_review',
                               return_value={'state': 'COMPLETED'}) as dispatch:
            self.assertEqual(self.run_step()['step'], 'DISPATCH_REVIEW')
            dispatch.assert_called_once()
        with self.posted(self.formal(self.fx.start)):
            self.assert_not_tested_refusal()

    def test_posted_formal_pass_merges_published_head(self):
        text = self.formal(self.fx.start)
        self.api.side_effect = [self.pull(self.fx.start),
                                (0, {'merged': True, 'sha': self.fx.main_head})]
        with self.posted(text):
            self.assertEqual(self.run_step()['step'], 'PROJECT_MERGED')
        self.assertEqual(self.states, ['CLAIMED', 'MERGED'])
        self.assertEqual(self.api.call_args.args[0][-1], 'sha=' + self.fx.start)

    def test_trust_reread_before_merge(self):
        self.passed()
        changed = mock.Mock(trust_digest='c' * 64)
        with mock.patch.object(task_advance, '_load_project', side_effect=[self.project, changed]):
            self.assertEqual(self.run_step()['codes'], ['PROJECT_MERGE_TRUST_CHANGED'])
        self.api.assert_not_called()
        self.assertEqual(self.states, [])

    def test_merge_refusal_stops_without_success_record(self):
        self.passed()
        self.api.side_effect = [self.pull(self.fx.main_head)]
        self.assertEqual(self.run_step()['codes'], ['PROJECT_MERGE_HEAD_MOVED'])
        self.assertEqual(self.api.call_count, 1)
        self.assertEqual(self.states, ['CLAIMED', 'UNKNOWN'])
        self.assertNotIn('publish_operations', self.record)
