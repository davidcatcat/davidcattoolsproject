"""The one automatic repair after a failed required GitHub check of a project (#5187).

The throwaway project, its real protected Git, its real check records and the
stand-ins for Developer, local checks and pull request come from
test_project_check_repair_5112. GitHub's answers about checks are a table by commit;
the real check reader, cause reader and merge gate judge them. Every file lies in the
temporary folder of the fixture, which is resolved first. Every name, id and log is
made up; the withheld case puts a stand-in in place of the check on emitted text.
"""

import dataclasses
import json
import os
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import board_check_part3, board_data, chat_tui_status, formal_review_setting
from llmtool import project_check_failure, project_check_store as checks
from llmtool import project_merge_decision, project_publish, project_remote_checks
from llmtool import review_repair, start_failure, task_advance, task_store
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError

import test_project_check_repair_5112 as local
from test_project_merge_decision_2793 import CI
import test_project_publish_advance_2793 as base

FAILED = 'REQUIRED_CHECK_FAILED'
UNIT = {'name': 'unit', 'mode': 'local', 'command': ['make', 'test']}
GITHUB = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
ERROR = 'FAIL: test_quokka in the plum tree'
UNCHANGED = 'Pull request #17 is open and unchanged.'
USED = 'The one automatic repair of this Task is used'
SUITE, RUN = 9000, 500


class GithubCheckRepairTests(local.CheckRepairTests):
    # The inherited tests run in their own module.
    for _name in dir(local.CheckRepairTests):
        if _name.startswith('test_'):
            locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        home = self.fx.home
        self.enterContext(mock.patch.dict(os.environ, {
            'HOME': str(home), 'XDG_CONFIG_HOME': str(home / 'config'),
            'XDG_STATE_HOME': str(home / 'state')}))
        self.declare(UNIT, GITHUB)
        self.states, self.heads, self.log, self.log_reads = {}, [], ERROR, 0
        self.enterContext(mock.patch.object(
            project_merge_decision, '_github_read', return_value=self.read))
        self.enterContext(mock.patch.object(
            formal_review_setting, 'security_gate_code', return_value=None))
        self.change('first\n')
        self.accept_first_result()

    # Stand-ins.

    def declare(self, *entries):
        self.project.declared_checks = task_advance._declared_checks(
            {'checks': list(entries), 'ci_trust': CI})
        self.assertIsNotNone(self.project.declared_checks)

    def accept_first_result(self):
        artifact = self.diff(self.fx.start)
        self.root['developer'].update(artifact=artifact, artifact_sha256=self.sha(artifact))

    def read(self, path, max_bytes):
        """GitHub: per commit one push run with the required job and the job ``unit``."""
        if path.endswith('/logs'):
            self.log_reads += 1
            return f'{self.log}\n##[error]Process completed with exit code 1.\n'.encode()
        if '/jobs?' in path:
            head = self.heads[int(path.split('/')[-2]) - RUN]
            state = self.states[head]
            build, unit = {'no cause': ('failure', 'cancelled'),
                           'timed_out': ('timed_out', 'success')}.get(
                               state, ('failure', 'failure'))
            items = [dict(id=number, run_id=RUN + self.heads.index(head), head_sha=head,
                          name=name, status='completed', conclusion=conclusion)
                     for number, name, conclusion in (
                         (7, 'build', build), (8, 'unit (3.12)', unit))]
            return self.page('jobs', items)
        if 'check_suite_id=' in path:
            head = self.heads[int(path.split('check_suite_id=')[1].split('&')[0]) - SUITE]
        else:
            head = path.split('/commits/')[1].split('/')[0]
        if head not in self.heads:
            self.heads.append(head)
        index, state = self.heads.index(head), self.states.get(head, 'success')
        if state == 'unreadable':
            raise OSError
        if '/check-runs?' in path:
            conclusion = {'no cause': 'failure', 'running': None}.get(state, state)
            items = [] if state == 'missing' else [dict(
                id=7, name='build', head_sha=head, conclusion=conclusion,
                status='in_progress' if state == 'running' else 'completed',
                app={'id': 15368}, check_suite={'id': SUITE + index})]
            return self.page('check_runs', items)
        repo = {'full_name': base.SLUG}
        return self.page('workflow_runs', [dict(
            id=RUN + index, check_suite_id=SUITE + index, head_sha=head, event='push',
            path='.github/workflows/example.yml', status='completed',
            repository=repo, head_repository=repo)])

    @staticmethod
    def page(key, items):
        return json.dumps({'total_count': len(items), key: items}).encode()

    # Steps.

    def publish_first(self, state='failure', *, formal=True):
        """The pull request of the first result, whose GitHub check ends as ``state``."""
        self.required.return_value = formal
        answer = self.step()
        self.assertEqual((answer.get('pr'), answer['codes']), (17, []), answer)
        self.states[self.head()] = state
        return self.head()

    def start_repair(self, *, formal=True):
        failed = self.publish_first(formal=formal)
        self.assert_started(self.step(), failed)
        return failed

    def assert_started(self, answer, failed):
        self.assertEqual((answer.get('step'), answer['codes']),
                         (task_advance.REPAIR_PROJECT_CHECK, []), answer)
        self.assertIn(UNCHANGED, answer['message'])
        self.assertEqual(self.delegate.call_count, 1)
        self.assertEqual((self.entry['head_sha'], self.entry['check'], self.pushes[-1]),
                         (failed, 'ci', failed))

    def publish_repair(self, failed):
        answer = self.step()
        self.assertEqual((answer.get('step'), answer['codes'], answer.get('pr')),
                         ('PUBLISH', [], 17), answer)
        self.assertEqual(self.git('rev-parse', 'HEAD^').strip(), failed)
        self.assertEqual(self.root['published_pr'], dict(pr=17, head_sha=self.head()))
        self.assertEqual(self.pushes[-2:], [failed, self.head()])
        return self.head()

    def assert_failed(self, answer, *more, says=UNCHANGED):
        self.assertEqual(answer['codes'], [FAILED, *more], answer)
        if says is not None:
            self.assertIn(says, answer['message'])
            self.assertNotIn('Nothing was pushed', answer['message'])

    def excerpt(self):
        return self.delegate.call_args.args[0].repair_packet[
            'reviewer_text_excerpt_untrusted_data']

    # The repair and the same pull request.

    def test_repair_to_the_same_pull_request_with_formal_review(self):
        failed = self.start_repair()
        packet = self.delegate.call_args.args[0].repair_packet
        self.assertEqual((packet['pr'], packet['failed_head'], packet['version']),
                         (17, failed, 0))
        for part in (f'head={failed}', 'pull_request=17', 'check=ci',
                     'failed_job=unit (3.12)', ERROR):
            self.assertIn(part, self.excerpt())
        self.assertEqual(self.delegate.call_args.args[0].provider, 'claude')
        self.assertEqual(self.runs, ['first\n'])
        acceptance = self.member['pm_assignment']['acceptance'][-1]
        for part in ('pull request #17', 'untrusted', 'do not change, weaken'):
            self.assertIn(part, acceptance)
        # The untrusted text is nowhere but in the order of the Developer.
        self.assertNotIn('quokka', json.dumps(
            [self.root, self.member['pm_assignment']], default=str))
        self.publish_repair(failed)
        self.assertEqual(self.runs, ['first\n', 'fixed\n'])
        self.assertEqual(sum(call[3] == 'POST' for call in self.calls), 1)
        self.assertTrue(start_failure.check_repair_packet_matches(
            packet, self.entry, self.root))
        self.assertEqual([item[2:] for item in self.segments()],
                         [(self.fx.start, failed), (failed, self.head())])
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        self.verdict('PASS')
        self.assertEqual(self.step()['step'], 'PROJECT_MERGED')
        self.assert_closed()

    def test_repair_to_the_same_pull_request_without_formal_review(self):
        failed = self.start_repair(formal=False)
        self.publish_repair(failed)
        self.assertEqual(self.step()['step'], 'PROJECT_MERGED')
        self.dispatch.assert_not_called()
        self.assert_closed()

    def test_a_check_that_fails_after_the_pass_and_the_old_pass(self):
        head = self.publish_first('success')
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        self.verdict('PASS')
        self.states[head] = 'failure'
        self.assert_started(self.step(), head)
        new = self.publish_repair(head)
        answer = self.step()
        self.assertEqual(answer['step'], 'DISPATCH_REVIEW')
        self.assertEqual((answer['result']['head'], answer['result']['version']), (new, 2))
        self.assertNotIn('merge_attempt', self.root)

    # One repair in total.

    def test_a_second_failure_says_that_the_repair_is_used(self):
        for formal in (True, False):
            self.required.return_value = formal
            if formal:
                head = self.publish_repair(self.start_repair())
                self.states[head] = 'failure'
            self.assert_failed(self.step(), says=f'{USED}. {UNCHANGED}')
            plan = self.plan()
            self.assertEqual(plan['codes'], [FAILED])
            self.assertIn(USED, plan['message'])
        self.delegate.assert_called_once()

    def test_a_repair_used_before_the_pull_request_counts(self):
        self.change('broken\n')
        self.accept_first_result()
        self.repaired()
        self.states[self.head()] = 'failure'
        self.assert_failed(self.step(), says=USED)
        self.delegate.assert_called_once()

    def test_the_review_repair_after_the_check_repair(self):
        self.fixes = ['fixed\n', 'reviewed\n']
        failed = self.start_repair()
        repaired = self.publish_repair(failed)
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        self.verdict('FAIL')
        self.assertEqual(self.step().get('step'), 'REPAIR_REVIEW')
        self.assertEqual(self.step().get('step'), 'PUBLISH')
        self.assertEqual([item[2:] for item in self.segments()],
                         [(self.fx.start, failed), (failed, repaired),
                          (repaired, self.head())])
        self.states[self.head()] = 'failure'
        self.assert_failed(self.step())
        self.verdict('PASS')
        self.states[self.head()] = 'success'
        self.assertEqual(self.step()['step'], 'PROJECT_MERGED')
        self.assertEqual(self.delegate.call_count, 2)

    def test_no_check_repair_after_the_review_repair(self):
        self.publish_first('success')
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        self.verdict('FAIL')
        # The failed review goes first, whatever the check says.
        self.states[self.head()] = 'failure'
        self.assertEqual(self.step().get('step'), 'REPAIR_REVIEW')
        self.assertEqual(self.step().get('step'), 'PUBLISH')
        self.states[self.head()] = 'failure'
        self.assert_failed(self.step(), says='after a review is used')
        self.assertIsNone(self.entry)
        self.delegate.assert_called_once()

    def test_a_failed_check_on_the_repaired_commit_pushes_nothing(self):
        self.fixes = ['broken\n']
        failed = self.start_repair()
        for _ in range(2):
            answer = self.step()
            self.assertEqual(answer['codes'], ['PROJECT_CHECK_FAILED'], answer)
            self.assertIn(f'{USED}. {UNCHANGED}', answer['message'])
        self.assertIn(USED, self.plan()['message'])
        self.assertEqual((self.pushes, self.root['published_pr']['head_sha']),
                         ([failed], failed))
        self.assertEqual(self.runs, ['first\n', 'broken\n'])

    # What starts nothing.

    def test_states_that_start_and_spend_nothing(self):
        head = self.publish_first()
        for formal in (True, False):
            self.required.return_value = formal
            for state, code in (
                    ('running', 'REQUIRED_CHECK_PENDING'), ('missing', 'REQUIRED_CHECK_MISSING'),
                    ('cancelled', 'REQUIRED_CHECK_MISSING'), ('timed_out', FAILED),
                    ('no cause', FAILED),
                    ('unreadable', 'REQUIRED_CHECK_UNKNOWN')):
                with self.subTest(state=state, formal=formal):
                    self.states[head] = state
                    answer = self.step()
                    self.assertEqual(len(answer['codes']), 1, answer)
                    self.assertTrue(answer['codes'][0].startswith('REQUIRED_CHECK_'))
                    self.assertEqual(code, answer['codes'][0])
        self.assertEqual((self.log_reads, list(self.records)), (0, [base.TASK_ID]))
        self.assertIsNone(self.entry)
        self.delegate.assert_not_called()

    def test_a_failed_remote_check_starts_nothing(self):
        self.publish_first()
        self.declare(UNIT, {'name': 'far', 'mode': 'remote', 'command': ['make']}, GITHUB)
        with mock.patch.object(
                project_remote_checks, 'run_project_remote_checks',
                return_value=SimpleNamespace(
                    decision=checks.DECISION_FAILED, stopped='far', refusal_code=None)):
            self.assertEqual(self.step()['codes'], ['PROJECT_CHECK_FAILED'])
        self.delegate.assert_not_called()

    def test_an_own_task_starts_nothing(self):
        head = self.publish_first()
        self.root['project_id'] = None
        os.environ.pop(base.PROJECT_ENV)
        with mock.patch.object(review_repair, 'repair_project_check') as start:
            self.step()
        start.assert_not_called()
        # Nor when the start itself is asked for, and the store takes no entry.
        with self.assertRaises(LLMToolError) as caught:
            review_repair.repair_project_check(
                store=self.db, project=self.project, task_id=base.TASK_ID,
                executor_task=base.EXECUTOR, head=head, github_failure=('ci', 'text'))
        self.assertEqual(caught.exception.review_repair_code,
                         review_repair.PROJECT_CHECK_REPAIR_NOT_DUE)
        self.assertEqual(list(self.records), [base.TASK_ID])

    def test_a_running_review_starts_nothing(self):
        head = self.publish_first(formal=False)
        for kind, version in (('formal', 1), ('security', 91)):
            claim = dict(executor_task=base.EXECUTOR, pr=17, head_sha=head, version=version,
                         review_kind=kind, state='DISPATCHED')
            self.root['review_dispatch_claim'][:] = [claim]
            self.assert_failed(self.step(), says='review of this commit is not finished')
            # Nor when the review began after the first look.
            with self.assertRaises(LLMToolError) as caught:
                review_repair.repair_project_check(
                    store=self.db, project=self.project, task_id=base.TASK_ID,
                    executor_task=base.EXECUTOR, head=head, github_failure=('ci', 'text'))
            self.assertEqual(caught.exception.review_repair_code,
                             review_repair.PROJECT_CHECK_REPAIR_NOT_DUE)
        self.assertIsNone(self.entry)
        # A review of an earlier commit, or an older one replaced since, does not count.
        self.root['review_dispatch_claim'][:] = [
            dict(claim, head_sha=self.fx.start), dict(claim, review_kind='formal', version=1),
            dict(claim, review_kind='formal', version=2, state='COMPLETED')]
        self.assertFalse(task_advance._review_running_at(self.root, head))

    def test_another_head_of_worktree_or_pull_request_starts_nothing(self):
        head = self.publish_first()
        self.change('by hand\n')
        self.assert_failed(self.step(), 'REPAIR_HEAD_MOVED', says='is not used')
        self.change('first\n')
        self.remote['task'] = self.fx.main_head
        self.assert_failed(self.step(), project_publish.MERGE_HEAD_MOVED, says='is not used')
        self.assertIsNone(self.entry)
        self.remote['task'] = head
        self.assert_started(self.step(), head)

    # The start.

    def test_a_refused_start_spends_nothing(self):
        head = self.publish_first()
        availability = review_repair.worker_availability
        pause = mock.patch.object(availability, 'route_pause_code',
                                  return_value='ROUTE_PAUSED_STAND_IN')
        quota = mock.patch.object(review_repair, '_repair_quota_gate', return_value=(True, None))
        for refused, code in ((pause, 'ROUTE_PAUSED_STAND_IN'), (quota, availability.REFUSAL_CODE)):
            with refused:
                self.assert_failed(self.step(), code, says='is not used')
            self.assertIsNone(self.entry)
            self.assertEqual(list(self.records), [base.TASK_ID])
        # A refusal of the start itself, after the entry, is started again as the same repair.
        write, self.delegate.side_effect = self.delegate.side_effect, LLMToolError('NOT_NOW')
        self.assert_failed(self.step(), 'NOT_NOW', says='is not used')
        self.assertEqual(self.entry['state'], 'CLAIMED')
        self.delegate.reset_mock()
        self.delegate.side_effect = write
        self.assert_started(self.step(), head)
        self.assertEqual(len(self.records), 2)

    def test_two_calls_at_once_start_one_repair(self):
        seen = []

        def second_call():
            self.during_start = None
            seen.append(self.step())
            self.during_start = second_call if len(seen) == 1 else None

        head = self.publish_first()
        # Once before the entry is written and once while the Developer starts.
        self.during_start = second_call
        with mock.patch.object(task_store, 'LINEAGE_LOCK_TIMEOUT_SECONDS', 0):
            self.assert_started(self.step(), head)
        self.assertEqual([(item['step'], item['codes']) for item in seen],
                         [('WAITING_REPAIR', [])] * 2)
        self.assertEqual(len(self.records), 2)

    def test_a_plan_shows_the_repair_and_starts_nothing(self):
        head = self.publish_first()
        plan = self.plan()
        self.assertEqual((plan['step'], plan['check'], plan['head'], plan['codes']),
                         (task_advance.REPAIR_PROJECT_CHECK, 'ci', head, []))
        self.assertIsNone(self.entry)
        self.delegate.assert_not_called()

    def test_the_text_is_withheld_or_cut_for_the_packet(self):
        self.publish_first()
        # Three-byte letters that need six bytes in the packet.
        self.log = '\n'.join(f'{number} ' + '\u6885' * 60 for number in range(30))
        self.step()
        packet = self.delegate.call_args.args[0].repair_packet
        self.assertLessEqual(len(self.excerpt()), review_repair.MAX_EXCERPT_CHARS)
        self.assertLessEqual(len(start_failure.canonical(packet)), 8192)
        for name in ('unit (3.12)', 'build'):
            self.assertIn(f'failed_job={name}\n', self.excerpt())
        self.assertTrue(self.excerpt().endswith('exit code 1.'))
        withheld = review_repair._github_check_packet(
            self.root, base.EXECUTOR, self.head(), 'ci', project_check_failure.TEXT_WITHHELD)
        self.assertTrue(withheld['reviewer_text_excerpt_untrusted_data'].endswith(
            project_check_failure.TEXT_WITHHELD))
        screen = task_submission_cli._screen_text

        def refuse_log(text, limit):
            if 'failed_job=' in text:
                raise LLMToolError('x')
            return screen(text, limit)

        with mock.patch.object(task_submission_cli, '_screen_text', side_effect=refuse_log):
            packet = review_repair._github_check_packet(
                self.root, base.EXECUTOR, self.head(), 'ci', f'failed_job=unit\n{ERROR}')
        self.assertNotIn('quokka', json.dumps(packet))
        self.assertIn('withheld', packet['reviewer_text_excerpt_untrusted_data'])

    def test_a_long_log_loses_its_start_and_each_job_keeps_its_name(self):
        text = ('failed_job=a\n' + 'x' * 900 + '\nlast a\nfailed_job=b\n' + 'y\n' * 300 +
                'last b')
        cut = review_repair._shorter_job_logs(text, 300)
        self.assertEqual(len(cut), 300)
        for part in ('failed_job=a\n', '\nlast a\n', 'failed_job=b\n', '\nlast b'):
            self.assertIn(part, cut)
        self.assertEqual(review_repair._shorter_job_logs(text, len(text)), text)
        self.assertEqual(review_repair._shorter_job_logs('z' * 50, 20), 'z' * 20)

    # The run and its end.

    def test_a_running_repair_is_waited_for_and_shown(self):
        failed = self.start_repair()
        self.assertEqual(board_data._check_repair_step(self.root, self.records.get), 'PUBLISH')
        self.member['developer'].update(state='DEVELOPER_DISPATCHING', artifact=None)
        reads = [mock.patch.object(project_publish, 'read_merged_pull_request',
                                   side_effect=project_publish.ProjectGitError(code))
                 for code in (project_publish.PULL_REQUEST_CONFLICT,
                              project_publish.PULL_REQUEST_UNREADABLE)]
        answer = self.step()
        self.assertEqual((answer['step'], answer['codes']), ('WAITING_REPAIR', []))
        self.assertNotIn('Nothing', answer['message'])
        for read in reads:
            with read:
                self.assertEqual(self.step()['step'], 'WAITING_REPAIR')
        self.assertEqual(self.plan()['step'], 'WAITING_REPAIR')
        self.assertEqual(chat_tui_status.stage(self.root)[0], 'REPAIRING')
        self.assertIn('check repair', chat_tui_status.stage(self.root)[1])
        self.assertEqual(board_data._check_repair_step(self.root, self.records.get),
                         'WAITING_REPAIR')
        with mock.patch.object(board_check_part3, '_bc') as parts:
            part = parts.return_value
            part._merged.return_value, part._pr_number.return_value = False, None
            board_check_part3._classify_task(
                SimpleNamespace(record=self.records.get, covered_tasks=set()),
                {}, base.TASK_ID, {}, {})
        self.assertEqual(part._classify_repair.call_args.kwargs, {'repair': self.entry})
        # No second Developer may start in the same worktree.
        self.verdict('FAIL')
        with self.assertRaises(LLMToolError) as caught:
            review_repair.repair_review(
                store=self.db, task_id=base.TASK_ID, executor_task=base.EXECUTOR,
                pr_number=17, auto=True)
        self.assertEqual(caught.exception.review_repair_code, local.UNSUPPORTED)
        # A review of this head that was claimed later shows that the repair ended.
        self.root['review_dispatch_claim'][-1]['claimed_at'] = '9999-01-01T00:00:00Z'
        self.assertIsNone(chat_tui_status._check_repairing(self.root))
        self.root['review_dispatch_claim'].clear()
        # At the next head the repair is over.
        self.root['published_pr'] = dict(pr=17, head_sha='c' * 40)
        self.assertIsNone(board_data._check_repair_step(self.root, self.records.get))
        self.assertIsNone(chat_tui_status._check_repairing(self.root))
        self.assertNotEqual(failed, 'c' * 40)

    def test_a_repair_that_never_started_can_be_started_again(self):
        self.start_repair()
        self.change('first\n')
        self.member['developer'].update(state='BLOCKED', artifact=None)
        with mock.patch.object(task_advance, 'derive_advance_repair_state',
                               return_value='START_FAILED'):
            self.assert_failed(self.step(), 'DEVELOPER_START_FAILED', says=(
                f'llmtool task retry-start {self.member["task_id"]} '
                f'--executor-task {base.EXECUTOR}'))
        packet = self.delegate.call_args.args[0].repair_packet
        restart = task_submission_cli._start_retry_repair_packet
        self.assertEqual(restart(self.db, self.member), packet)
        for change in (dict(published_pr=dict(pr=17, head_sha='c' * 40)),
                       dict(published_pr=dict(pr=18, head_sha=self.head())),
                       dict(merge_attempt=dict(state='UNKNOWN'))):
            with self.subTest(change), mock.patch.dict(self.root, change):
                self.assertRaises(LLMToolError, restart, self.db, self.member)

    def test_a_repair_without_a_change_leaves_the_pull_request(self):
        self.fixes = [None]
        failed = self.start_repair()
        self.assert_failed(self.step(), says=f'without a usable change. That repair is used. '
                                             f'{UNCHANGED}')
        self.assertIn('without a usable change', self.plan()['message'])
        self.assertEqual((self.pushes, self.head()), ([failed], failed))
        # What such a repair left in the worktree is never committed.
        self.member['developer'].update(state='DEVELOPER_UNAVAILABLE', artifact=None)
        self.change('left over\n')
        answer = self.step()
        self.assertEqual(answer['codes'], [local.UNSUPPORTED])
        self.change('first\n')
        # A check that passes when it is run again lets the Task go on.
        self.states[failed] = 'success'
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        self.fixes = ['reviewed\n']
        self.verdict('FAIL')
        self.assertEqual(self.step().get('step'), 'REPAIR_REVIEW')
        self.assertEqual(self.step().get('step'), 'PUBLISH')

    # The push.

    def test_an_interrupted_publish_is_completed_by_the_next_call(self):
        failed = self.start_repair()
        with mock.patch.object(self.db, 'record_published_pr', side_effect=OSError):
            self.assertEqual(self.step()['codes'], ['PUBLISH_PR_RECORD_FAILED'])
        self.assertEqual(self.root['published_pr']['head_sha'], failed)
        self.assertEqual(self.remote['task'], self.head())
        self.publish_repair(failed)
        self.assertEqual((len(self.pushes), self.runs), (2, ['first\n', 'fixed\n']))

    def test_any_other_remote_head_is_refused(self):
        failed = self.start_repair()
        for other, code in ((self.fx.start, local.UNSUPPORTED),
                            (self.fx.main_head, 'PUBLISH_NON_FAST_FORWARD')):
            self.remote['task'] = other
            answer = self.step()
            self.assertEqual(answer['codes'], [code], answer)
            self.assertIn('only while the branch of pull request #17', answer['message'])
        self.assertEqual((self.pushes, self.head()), ([failed], failed))
        self.remote['task'] = failed
        self.publish_repair(failed)

    def test_later_steps_refuse_any_other_head(self):
        failed = self.start_repair()
        good = self.publish_repair(failed)
        evidence = dict(self.root['completion']['evidence'], root=self.fx.root)

        def admitted(head):
            return task_submission_cli.result_head_admitted(
                self.root, self.db, evidence, executor_task=base.EXECUTOR,
                root=self.fx.root, recorded_head=failed, head=head)

        self.assertTrue(admitted(good))
        self.foreign_commit()
        self.assertFalse(admitted(self.head()))
        self.root['published_pr'] = dict(pr=17, head_sha=self.head())
        for formal in (True, False):
            self.required.return_value = formal
            self.assertEqual(self.step()['codes'], [local.UNSUPPORTED])
        with mock.patch.object(type(self), 'registration', dataclasses.replace(
                self._registration, result_sha=self.head())):
            self.assertRaises(LLMToolError, self.segments)
        self.dispatch.assert_not_called()

    def test_a_damaged_entry_is_refused(self):
        self.start_repair()
        for damaged in (None, [], dict(self.entry, extra=1)):
            with self.subTest(damaged), mock.patch.dict(
                    self.root, project_check_repair=damaged):
                answer = self.step()
                self.assertEqual(answer['codes'], [local.UNSUPPORTED])
                self.assertIn('cannot be read', answer['message'])
        self.delegate.assert_called_once()


class FailingTestsPacketTests(unittest.TestCase):
    """The packet of three jobs with the same nine failures; needs no project."""

    HEAD = 'a' * 40

    def text(self, error='{} plums are missing', others='##[error]exit code 1.'):
        """What the real cause reader gives for made-up logs of a long run."""
        lines = []
        for number in range(9):
            lines += ['=' * 70, f'FAIL: test_quokka_{number} (tests.test_plum.Tree)', '-' * 70,
                      'Traceback (most recent call last):', '  File "x.py", line 1',
                      'AssertionError: ' + error.format(number), '']
        lines += ['-' * 70, 'Ran 99 tests in 1.0s', '', 'FAILED (failures=9)']
        lines += ['step output'] * 500 + ['##[error]Process completed with exit code 1.']
        names = {7: 'build', 8: 'unit (3.11)', 9: 'unit (3.12)', 10: 'unit (3.13)'}

        def read(path, max_bytes):
            if path.endswith('/logs'):
                return ('\n'.join(lines) if '/jobs/7/' not in path else others).encode()
            repo = {'full_name': base.SLUG}
            key, items = (
                ('check_runs', [dict(id=7, name='build', head_sha=self.HEAD, status='completed',
                                     conclusion='failure', app={'id': 15368},
                                     check_suite={'id': SUITE})])
                if '/check-runs?' in path else
                ('jobs', [dict(id=number, run_id=RUN, head_sha=self.HEAD, name=name,
                               status='completed', conclusion='failure')
                          for number, name in names.items()])
                if '/jobs?' in path else
                ('workflow_runs', [dict(
                    id=RUN, check_suite_id=SUITE, head_sha=self.HEAD, event='push',
                    path='.github/workflows/example.yml', status='completed',
                    repository=repo, head_repository=repo)]))
            return GithubCheckRepairTests.page(key, items)

        answer = project_check_failure.read_check_failure(
            read, base.SLUG, self.HEAD, 'build', 15368, '.github/workflows/example.yml')
        self.assertTrue(answer.found, answer)
        return answer.text

    def packet(self, text):
        packet = review_repair._github_check_packet(
            {'task_id': base.TASK_ID, 'published_pr': {'pr': 17}}, base.EXECUTOR,
            self.HEAD, 'ci', text)
        self.assertLessEqual(len(start_failure.canonical(packet)), 8192)
        excerpt = packet['reviewer_text_excerpt_untrusted_data']
        self.assertLessEqual(len(excerpt), review_repair.MAX_EXCERPT_CHARS)
        return excerpt

    def assert_named(self, excerpt, tests=9):
        lines = excerpt.splitlines()
        for job in ('unit (3.11)', 'unit (3.12)', 'unit (3.13)', 'build'):
            self.assertEqual(lines.count(f'failed_job={job}'), 1, excerpt)
        self.assertEqual([line for line in lines if line.startswith('- ')],
                         [f'- tests.test_plum.Tree.test_quokka_{number}'
                          for number in range(tests)])
        self.assertIn(f'failing_tests=9 left_out={9 - tests}', lines)

    def test_every_failing_test_is_named_once_with_its_error(self):
        excerpt = self.packet(self.text())
        self.assert_named(excerpt)
        for number in range(9):
            self.assertEqual(excerpt.count(f'{number} plums are missing'), 1)

    def test_the_end_of_a_log_is_cut_before_a_list(self):
        text = self.text(others='y' * 3000 + '##[error]end')
        self.assertGreater(len(text), review_repair.MAX_EXCERPT_CHARS - 5)
        excerpt = self.packet(text)
        self.assertEqual(len(excerpt), review_repair.MAX_EXCERPT_CHARS)
        lists = text.partition('failed_job=build')[0]
        self.assertIn(lists, excerpt)
        self.assertTrue(excerpt.endswith('yyy##[error]end'))
        # Then the error lines go, and the names last.
        names = len(lists) - sum(len(line) + 1 for line in lists.splitlines()
                                 if line.startswith('  '))
        room = names + len('failed_job=build')
        cut = review_repair._shorter_job_logs(text, room)
        self.assert_named(cut)
        self.assertEqual((len(cut), '  ' in cut), (room, False))
        cut = review_repair._shorter_job_logs(text, room - 1)
        self.assertLess(len(cut), room)
        self.assert_named(cut, 8)

    def test_long_error_lines_that_need_more_room_in_the_packet(self):
        # Three-byte letters that need six bytes in the packet.
        excerpt = self.packet(self.text('{} ' + '\u6885' * 900))
        self.assert_named(excerpt)
        for number in range(9):
            self.assertIn(f'  AssertionError: {number} \u6885', excerpt)


class GithubEntryStoreTests(local.StoreTests):
    """The entry of a Task with a pull request, in the real Task store."""

    test_one_entry_written_before_the_start_and_judged_strictly = None
    test_a_given_up_or_replaced_task_takes_its_repair_along = None

    def test_the_entry_may_be_written_at_the_published_head_only(self):
        moved = task_store.PROJECT_CHECK_REPAIR_TRANSITION_INVALID
        self.store.record_published_pr(self.task['task_id'], 17, 'a' * 40)
        self.refuses(moved, dict(self.entry, head_sha='b' * 40))
        self.refuses(moved, dict(self.entry, state='DISPATCHED'))
        self.write(self.entry)
        self.write(dict(self.entry, state='DISPATCHED'))
        self.refuses(moved, dict(self.entry, state='DISPATCHED', repair_task_id='e' * 32))
        published = {'published_pr': dict(pr=17, head_sha='a' * 40)}
        for current in (dict(published, merge_attempt=dict(state='UNKNOWN')),
                        dict(published, review_repair_claims=[{}]),
                        dict(published, abandonment={})):
            with self.subTest(current), self.assertRaises(LLMToolError):
                task_store._check_project_check_repair_write(
                    dict(self.task, **current), {'project_check_repair': self.entry})


if __name__ == '__main__':
    unittest.main()
