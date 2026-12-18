"""Plain project advance with a private check store and simulated GitHub."""

from unittest import mock

from llmtool import formal_review_setting, project_check_store as checks
from llmtool import project_publish, task_advance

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

    def test_decision_and_review_stop_before_worktree_or_api(self):
        with mock.patch.object(task_advance, '_d6_snapshot') as snapshot:
            self.assertEqual(self.run_step()['codes'], ['PROJECT_MERGE_RECORD_INVALID'])
            self.passed()
            self.review.return_value = True
            self.assertEqual(self.run_step()['codes'], ['PROJECT_FORMAL_REVIEW_UNSUPPORTED'])
            snapshot.assert_not_called()
        self.api.assert_not_called()
        self.assertEqual(self.states, [])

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
