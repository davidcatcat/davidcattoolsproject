"""The one automatic repair after a failed declared local check of a project (#5112).

The throwaway project, its real protected Git and its real check records come from
test_project_publish_advance_2793; Developer, checks and GitHub are stand-ins from
here and from test_project_review_repair_2793. Every file lies in the temporary
folder of the fixture, which is resolved first. No test holds a credential-shaped
string: the withheld case puts a stand-in in place of the check on emitted output.
"""

import dataclasses
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import active_pm_inbox, board_data, chat_tui_status, dead_run_closure
from llmtool import formal_review_setting, local_check_runner, project_check_step
from llmtool import project_check_store as checks
from llmtool import review_repair, start_failure, supersede_closure, task_advance
from llmtool import task_completion, task_status, task_store, task_submission_cli
from llmtool import test_output_excerpts
from llmtool.errors import LLMToolError

from test_project_merge_decision_2793 import CI
import test_project_publish_advance_2793 as base
import test_project_review_repair_2793 as review
from test_task_status import record as stored_record

OUTPUT = 'made-up finding on the plum tree'
STAMP = '2026-12-19T00:00:00Z'
UNSUPPORTED = task_advance.PROJECT_REPAIR_CHAIN_UNSUPPORTED


class CheckRepairTests(review.ProjectRepairTests):
    # The inherited tests of the review repair run in their own module.
    test_one_repair_pass_and_merge_on_same_pull = None
    test_second_fail_and_extra_members_stop = None

    @property
    def registration(self):
        """The registration as the lifecycle's real recording step left it."""
        return dataclasses.replace(self._registration, result_sha=self.fx.registered_head())

    @registration.setter
    def registration(self, value):
        self._registration = value

    def setUp(self):
        self.real_popen = subprocess.Popen
        super().setUp()
        del self.root['published_pr'], self.remote['task']
        self.root['review_dispatch_claim'].clear()
        self.root.pop('review_repair_claims')
        self.comments.clear()
        self.db.mark_merged_into = self.mark
        self.required = self.enterContext(mock.patch.object(
            formal_review_setting, 'required', return_value=True))
        self.enterContext(mock.patch.object(
            project_check_step, '_save_output', side_effect=self.save_output))
        self.runs, self.pushes = [], []
        self.outcome = None
        self.fixes = ['fixed\n']
        self.during_start = None
        self.change('broken\n')
        artifact = self.diff(self.fx.start)
        self.root['developer'].update(artifact=artifact, artifact_sha256=self.sha(artifact))

    # Stand-ins.

    def change(self, text):
        (self.fx.worktree / 'README').write_text(text, encoding='utf-8')

    @staticmethod
    def sha(text):
        return hashlib.sha256(text.encode()).hexdigest()

    def diff(self, head):
        return self.git('diff', '--binary', '--no-ext-diff', '--no-textconv',
                        '--no-renames', head)

    def git(self, *args):
        return base.runner.run_project_git(
            self.fx.root, self.fx.common, list(args),
            allowed_origins=[base.ORIGIN]).stdout.decode()

    def save_output(self, keys, name, exit_code, _kept):
        return checks.save_project_check_output(
            *keys, name, exit_code, OUTPUT.encode(), b'')

    def local_check(self, argv, directory, timeout, limit, env):
        text = (Path(directory) / 'README').read_text(encoding='utf-8')
        self.runs.append(text)
        result = super().local_check(argv, directory, timeout, limit, env)
        if self.outcome == 'refused':
            raise OSError
        if self.outcome == 'timeout':
            return dataclasses.replace(
                result, status=local_check_runner.STATUS_TIMEOUT, exit_code=None)
        return dataclasses.replace(result, exit_code=7 if text.startswith('broken') else 0)

    def update(self, task_id, *, expected, **changes):
        # The rule of the real store decides about the new entry.
        task_store._check_project_check_repair_write(self.records[task_id], changes)
        super().update(task_id, expected=expected, **changes)

    def mark(self, task_id, *, merged_task_id, pr):
        self.records[task_id]['merged_into'] = {'task_id': merged_task_id, 'pr': pr}
        return self.records[task_id]

    def create(self, args, **kwargs):
        if self.during_start:
            self.during_start()
        return super().create(args, **kwargs)

    def write(self, args, *, store):
        """The Developer stand-in: one change, or None for a run without one."""
        if self.during_start:
            self.during_start()
        packet = args.repair_packet
        head = packet['failed_head']
        self.assertEqual((args.cwd, args.executor_task), (self.fx.root, base.EXECUTOR))
        self.assertEqual(self.head(), head)
        fix = self.fixes.pop(0)
        if fix is not None:
            self.change(fix)
        artifact = self.diff(head)
        store.get(args.task_id).update(
            repair_packet=start_failure.canonical(packet),
            completion=self.root['completion'],
            developer=dict(self.root['developer'], source_sha=head, artifact=artifact,
                           executor_task_id=base.EXECUTOR, artifact_format='unified_diff',
                           artifact_sha256=self.sha(artifact)))
        return 0

    def pushed(self, root, common, slug, origins, head, branch):
        self.assertEqual((slug, branch, self.fx.registered_head()), (base.SLUG, 'task', head))
        self.assertEqual(self.decision(head), checks.DECISION_PASSED)
        self.pushes.append(head)
        self.remote[branch] = head

    def publish(self, task_id, number, head):
        self.assertEqual((task_id, head), (base.TASK_ID, self.remote['task']))
        self.root['published_pr'] = dict(pr=number, head_sha=head)

    def github(self, root, args):
        if args[1] == f'repos/{base.SLUG}/pulls' and args[3] == 'GET':
            self.calls.append(args)
            return SimpleNamespace(returncode=0, stdout=b'[]')
        return super().github(root, args)

    # Reading.

    def decision(self, head):
        record = checks.load_project_check_record(
            base.KEY, base.TASK_ID, head, self.project.trust_digest)
        return None if record is None else record.decision

    def head(self):
        return self.git('rev-parse', 'HEAD').strip()

    @property
    def entry(self):
        return self.root.get('project_check_repair')

    @property
    def member(self):
        return self.records[self.entry['repair_task_id']]

    def plan(self):
        return task_advance.plan_advance(task_id=base.TASK_ID, store=self.db)

    def fail_first(self):
        answer = self.step()
        self.assertEqual((answer.get('step'), answer['codes']),
                         (task_advance.REPAIR_PROJECT_CHECK, []), answer)
        self.assertIn('automatic repair', answer['message'])
        self.assertEqual((self.pushes, self.delegate.call_count), ([], 1))
        self.assertEqual(self.entry['head_sha'], self.head())
        return self.head()

    def repaired(self):
        failed = self.fail_first()
        published = self.step()
        self.assertEqual((published.get('step'), published['codes']), ('PUBLISH', []), published)
        self.assertEqual(self.pushes, [self.head()])
        return failed

    def assert_stops(self, answer, *more, says=None):
        self.assertEqual(answer['codes'], ['PROJECT_CHECK_FAILED', *more], answer)
        if says is not None:
            self.assertIn(says, answer['message'])
        self.assertEqual(self.pushes, [])
        self.assertNotIn('published_pr', self.root)

    def commit_by_hand(self):
        with mock.patch.object(subprocess, 'Popen', self.real_popen):
            self.fx.plain('-c', 'core.hooksPath=/dev/null', 'commit', '-q', '-am', 'by hand')

    def foreign_commit(self):
        self.change('foreign\n')
        self.commit_by_hand()

    # The repair and the publish.

    def test_failure_repair_and_publish_with_two_commits(self):
        failed = self.repaired()
        self.assertEqual(self.runs, ['broken\n', 'fixed\n'])
        self.assertEqual(self.git('rev-list', '--reverse', f'{self.fx.start}..HEAD').split(),
                         [failed, self.head()])
        self.assertEqual(self.root['published_pr'], dict(pr=17, head_sha=self.head()))
        self.assertEqual(sum(call[3] == 'POST' for call in self.calls), 1)
        self.assertNotIn('review_repair_claims', self.root)
        entry = task_store.project_check_repair(self.root)
        self.assertEqual((entry['check'], entry['state'], entry['trust_digest']),
                         ('unit', 'DISPATCHED', self.project.trust_digest))
        args = self.delegate.call_args.args[0]
        self.assertEqual((args.provider, args.read_path, args.write_path),
                         ('claude', ['README'], ['README']))
        text = args.repair_packet['reviewer_text_excerpt_untrusted_data']
        for part in (f'head={failed}', 'exit_code=7', 'check=unit', OUTPUT):
            self.assertIn(part, text)
        assignment = self.member['pm_assignment']
        self.assertEqual(assignment['goal'], self.root['pm_assignment']['goal'])
        self.assertEqual(assignment['acceptance'][0], 'Correct the report')
        last_acceptance = assignment['acceptance'][-1]
        for part in ('contained', 'home folder', 'socket file', 'Docker', 'change nothing'):
            self.assertIn(part, last_acceptance)
        # The stored packet stays bound for `task retry-start`.
        self.assertTrue(start_failure.check_repair_packet_matches(
            args.repair_packet, entry, self.root))

    def test_second_failure_stops_and_says_the_repair_is_used(self):
        self.fixes = ['broken again\n']
        self.fail_first()
        for answer in (self.step(), self.step()):
            self.assert_stops(answer, says='The one automatic repair of this Task is used')
            self.assertIn('run contained', answer['check_containment'])
        plan = self.plan()
        self.assertEqual(plan['codes'], ['PROJECT_CHECK_FAILED'])
        self.assertIn('used', plan['message'])
        self.assertEqual((self.delegate.call_count, len(self.runs)), (1, 2))

    def test_a_repair_without_a_change_leaves_the_first_commit(self):
        self.fixes = [None]
        failed = self.fail_first()
        self.assert_stops(self.step(), says='without a usable change')
        self.assertEqual((self.head(), self.fx.registered_head()), (failed, failed))
        self.delegate.assert_called_once()
        # What such a repair left in the worktree is never committed.
        self.member['developer'].update(state='DEVELOPER_UNAVAILABLE', artifact=None)
        self.change('left over\n')
        self.assertEqual(self.step()['codes'], [UNSUPPORTED])
        self.assertEqual(self.head(), failed)

    def test_a_repair_that_never_started_names_the_existing_restart(self):
        failed = self.fail_first()
        self.change('broken\n')
        self.member['developer'].update(state='BLOCKED', artifact=None)
        with mock.patch.object(task_advance, 'derive_advance_repair_state',
                               return_value='START_FAILED'):
            answer = self.step()
        self.assert_stops(answer, 'DEVELOPER_START_FAILED', says=(
            f'llmtool task retry-start {self.member["task_id"]} '
            f'--executor-task {base.EXECUTOR}'))
        self.assertEqual(task_submission_cli._start_retry_repair_packet(
            self.db, self.member), self.delegate.call_args.args[0].repair_packet)
        self.assertEqual(self.entry['head_sha'], failed)

    def test_a_refused_start_spends_nothing(self):
        pause = mock.patch.object(review_repair.worker_availability, 'route_pause_code',
                                  return_value='ROUTE_PAUSED_STAND_IN')
        quota = mock.patch.object(review_repair, '_repair_quota_gate', return_value=(True, None))
        for refused, code in ((pause, 'ROUTE_PAUSED_STAND_IN'),
                              (quota, review_repair.worker_availability.REFUSAL_CODE)):
            with refused:
                self.assert_stops(self.step(), code, says='is not used')
            self.assertIsNone(self.entry)
            self.assertEqual(list(self.records), [base.TASK_ID])
        # A refusal of the start itself, after the entry, is started again as the same repair.
        write, self.delegate.side_effect = self.delegate.side_effect, LLMToolError('NOT_NOW')
        self.assert_stops(self.step(), 'NOT_NOW', says='is not used')
        self.assertEqual(self.entry['state'], 'CLAIMED')
        self.delegate.reset_mock()
        self.delegate.side_effect = write
        self.repaired()
        self.assertEqual((len(self.records), len(self.runs)), (2, 2))

    def test_two_calls_at_once_start_one_repair(self):
        seen = []

        def second_call():
            self.during_start = None
            seen.append(self.step())
            self.during_start = second_call if len(seen) == 1 else None

        # Once before the entry is written and once while the Developer starts.
        self.during_start = second_call
        with mock.patch.object(task_store, 'LINEAGE_LOCK_TIMEOUT_SECONDS', 0):
            self.fail_first()
        self.assertEqual([(item['step'], item['codes']) for item in seen],
                         [('WAITING_REPAIR', [])] * 2)
        self.assertEqual(len(self.records), 2)
        self.assertRaises(LLMToolError, self.update, base.TASK_ID, expected={},
                          project_check_repair=dict(self.entry, repair_task_id='c' * 32))

    def test_a_running_repair_is_waited_for(self):
        self.fail_first()
        self.member['developer'].update(state='DEVELOPER_DISPATCHING', artifact=None)
        answer = self.step()
        self.assertEqual((answer['step'], answer['codes']), ('WAITING_REPAIR', []))
        self.assertIn('waits', answer['message'])
        self.assertEqual(self.plan()['step'], 'WAITING_REPAIR')
        self.assertEqual(chat_tui_status.stage(self.root)[0], 'REPAIRING')
        self.assertEqual(board_data._check_repair_step(self.root, self.records.get),
                         'WAITING_REPAIR')
        self.assertEqual(board_data._repair_ids(self.root), [self.member['task_id']])

    def test_a_plan_shows_the_repair_and_starts_nothing(self):
        with mock.patch.object(review_repair, 'repair_project_check',
                               side_effect=LLMToolError('REFUSED_STAND_IN')):
            self.step()
        plan = self.plan()
        self.assertEqual((plan['step'], plan['check']),
                         (task_advance.REPAIR_PROJECT_CHECK, 'unit'))
        self.assertIsNone(self.entry)
        self.delegate.assert_not_called()

    def test_checks_that_start_nothing(self):
        for outcome, code in (('timeout', 'PROJECT_CHECK_NOT_FINISHED'),
                              ('refused', 'PROJECT_DECLARED_CHECKS_REFUSED')):
            with self.subTest(outcome):
                self.outcome = outcome
                answer = self.step()
                self.assertEqual(answer['codes'], [code])
                self.assertIn('run contained', answer['check_containment'])
                self.assertIsNotNone(self.decision(self.head()))
                self.assertIsNone(review_repair.failed_project_check(
                    self.project, base.TASK_ID, self.head()))
                # Each decision is kept for its trust digest.
                self.project.trust_digest = 'c' * 64
        for mode in ('remote', 'github'):
            with self.subTest(mode):
                entry = {'name': 'far', 'mode': mode}
                entry.update({'command': ['make']} if mode == 'remote' else
                             {'github_check': 'build'})
                declared = task_advance._declared_checks({'checks': [entry], 'ci_trust': CI})
                self.assertIsNotNone(declared)
                self.assertIsNone(review_repair.failed_project_check(
                    declared_project(self.project, declared), base.TASK_ID, self.head()))
        self.assertIsNone(self.entry)
        self.delegate.assert_not_called()

    def test_a_failure_after_the_pull_request_starts_nothing(self):
        self.outcome = 'pass'
        self.change('fine\n')
        self.assertEqual(self.step()['pr'], 17)
        keys = base.KEY, base.TASK_ID, self.head(), 'd' * 64
        self.project.trust_digest = keys[-1]
        checks.claim_project_check_record(*keys, ['unit'])
        checks.save_project_check_outcome(*keys, 'unit', checks.OUTCOME_FAIL)
        checks.save_project_check_decision(*keys, checks.DECISION_FAILED)
        with self.assertRaises(LLMToolError) as caught:
            review_repair.repair_project_check(
                store=self.db, project=self.project, task_id=base.TASK_ID,
                executor_task=base.EXECUTOR, head=self.head())
        self.assertEqual(caught.exception.review_repair_code,
                         review_repair.PROJECT_CHECK_REPAIR_NOT_DUE)
        self.assertEqual(list(self.records), [base.TASK_ID])

    def test_an_own_task_never_reaches_the_repair(self):
        refusal = task_advance._PublishRefusal('PROJECT_CHECK_FAILED')
        own = self.task(['README'], project_id=None)
        self.records[base.TASK_ID] = own
        os.environ.pop(base.PROJECT_ENV, None)
        d6 = dict(state='DIRTY', dirty=True, root=self.fx.root, branch='task',
                  result_head=self.fx.start, recorded_result_head=self.fx.start,
                  task_id=base.EXECUTOR, common_dir=self.fx.common)
        with mock.patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                mock.patch.object(task_advance, '_publish_task', side_effect=refusal), \
                mock.patch.object(review_repair, 'repair_project_check') as start:
            answer = task_advance.advance(task_id=base.TASK_ID, store=self.db)
        self.assertEqual(answer['codes'], ['PROJECT_CHECK_FAILED'])
        start.assert_not_called()

    def test_withheld_or_missing_output_gives_no_text(self):
        with mock.patch.object(test_output_excerpts, '_emitted_json_sensitive',
                               return_value=True):
            self.fail_first()
        text = self.delegate.call_args.args[0].repair_packet[
            'reviewer_text_excerpt_untrusted_data']
        self.assertIn('withheld', text)
        self.assertNotIn(OUTPUT, text)
        self.assertIn('No output', review_repair._project_check_text(None, 800))
        # Text the screen of the packet refuses is left out the same way.
        kept = checks.ProjectCheckOutput('unit', 7, stdout=OUTPUT)
        with mock.patch.object(task_submission_cli, '_screen_text', side_effect=LLMToolError('x')):
            self.assertNotIn(OUTPUT, review_repair._project_check_text(kept, 800))

    # The later steps.

    def test_the_review_repair_stays_available_and_the_merge_closes_the_check_repair(self):
        self.fixes = ['fixed\n', 'reviewed\n']
        self.repaired()
        self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
        # The Reviewer is held against the writer of the repair commit too.
        families = task_completion._head_writer_families(self.root)
        profile = self.member['developer']['provider_profile']
        self.member['developer']['provider_profile'] = 'codex'
        self.assertEqual(task_completion._head_writer_families(self.root),
                         families | {'codex'})
        self.member['developer']['provider_profile'] = profile
        self.verdict('FAIL')
        first = self.step()
        self.assertEqual(first.get('step'), 'REPAIR_REVIEW', first)
        self.assertEqual(self.step().get('step'), 'PUBLISH')
        segments = self.segments()
        self.assertEqual([item[2:] for item in segments],
                         [(self.fx.start, self.entry['head_sha']),
                          (self.entry['head_sha'], self.pushes[0]),
                          (self.pushes[0], self.pushes[1])])
        self.verdict('PASS')
        merged = self.step()
        self.assertEqual((merged['step'], merged['codes']), ('PROJECT_MERGED', []), merged)
        self.assert_closed()

    def test_merge_without_formal_review(self):
        self.required.return_value = False
        self.repaired()
        with mock.patch.object(formal_review_setting, 'security_gate_code', return_value=None):
            self.assertEqual(self.step()['step'], 'PROJECT_MERGED')
        # A closing that failed is finished by the next call.
        del self.member['merged_into']
        self.assertEqual(self.step()['step'], 'PROJECT_MERGE_DONE')
        self.assert_closed()

    def test_the_merge_of_a_replacing_task_closes_the_check_repair(self):
        self.fixes = [None]
        self.fail_first()
        successor = dict(self.root, task_id='c' * 32, continues=base.TASK_ID,
                         published_pr=dict(pr=17, head_sha=self.head()))
        del successor['project_check_repair']
        merged = {'step': 'PROJECT_MERGED', 'codes': []}
        close = partial(task_advance._close_project_check_repair, store=self.db, plan=False)
        self.assertEqual(close(dict(merged), record=successor), merged)
        self.assertEqual(self.member['merged_into'], {'task_id': 'c' * 32, 'pr': 17})

    def assert_closed(self):
        self.assertEqual(self.member['merged_into'], {'task_id': base.TASK_ID, 'pr': 17})
        self.assertEqual(task_status.derive_state(self.member), 'COMPLETED')
        self.assertEqual(chat_tui_status.stage(self.member)[0], 'DONE')
        self.assertTrue(board_data._is_finished(self.member))
        self.assertTrue(active_pm_inbox._closed_repair(self.member))

    def segments(self):
        return task_submission_cli._completion_repair_artifact_segments(
            self.root, self.db, executor_task=base.EXECUTOR, common_dir=self.fx.common,
            root=self.fx.root, branch='task', source_sha=self.fx.start)

    def test_a_foreign_commit_is_refused_before_the_publish(self):
        self.fail_first()
        failed = self.head()
        self.commit_by_hand()
        self.foreign_commit()
        self.assertEqual(self.step()['codes'], [UNSUPPORTED])
        self.assertEqual((self.pushes, self.fx.registered_head()), ([], failed))

    def test_later_steps_refuse_any_other_head(self):
        for formal in (True, False):
            self.required.return_value = formal
            if formal:
                self.repaired()
                self.assertEqual(len(self.segments()), 2)
                good = self.root['published_pr']['head_sha']
                self.foreign_commit()
                self.verdict('FAIL')
            self.root['published_pr'] = dict(pr=17, head_sha=self.head())
            self.assertEqual(self.step()['codes'], [UNSUPPORTED])
            with mock.patch.object(type(self), 'registration', dataclasses.replace(
                    self._registration, result_sha=self.head())):
                self.assertRaises(LLMToolError, self.segments)
                evidence = dict(self.root['completion']['evidence'], root=self.fx.root)
                for head, admitted in ((self.head(), False), (good, True)):
                    self.assertIs(task_submission_cli.result_head_admitted(
                        self.root, self.db, evidence, executor_task=base.EXECUTOR,
                        root=self.fx.root, recorded_head=head, head=head), admitted)
                with self.assertRaises(LLMToolError) as caught:
                    review_repair.repair_review(
                        store=self.db, task_id=base.TASK_ID, executor_task=base.EXECUTOR,
                        pr_number=17, auto=True)
                self.assertEqual(caught.exception.review_repair_code, UNSUPPORTED)
        self.delegate.assert_called_once()
        self.dispatch.assert_not_called()


def declared_project(project, declared):
    return SimpleNamespace(key=project.key, trust_digest=project.trust_digest,
                           declared_checks=declared)


class StoreTests(unittest.TestCase):
    """The entry in the real Task store, and what closes a repair Task."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        home = self.folder / 'home'
        home.mkdir()
        env = self.enterContext(mock.patch.dict(os.environ, {
            'HOME': str(home), 'XDG_CONFIG_HOME': str(home / 'config'),
            'XDG_STATE_HOME': str(home / 'state')}))
        env.pop(base.PROJECT_ENV, None)
        binding = dict(project_id=base.KEY, trust_binding_sha256='1' * 64, trust_sha256='2' * 64)
        shape = dict(binding, schema_version=2, developer=None, pm_assignment=None,
                     state='PM_PENDING', pm_session_id='pm-' + '3' * 32)
        self.task = stored_record(self.folder, **shape)
        self.repair = stored_record(self.folder, **shape)
        self.store = task_store.TaskStore(self.folder / 'tasks')
        self.entry = dict(
            executor_task=base.EXECUTOR, head_sha='a' * 40, check='unit', trust_digest='b' * 64,
            repair_task_id=self.repair['task_id'], packet_sha256='c' * 64, state='CLAIMED',
            claimed_at=STAMP)

    def write(self, entry):
        return self.store.compare_and_update(
            self.task['task_id'], expected={'run_id': self.task['run_id']},
            project_check_repair=entry)

    def refuses(self, code, entry):
        with self.assertRaises(LLMToolError) as caught:
            self.write(entry)
        self.assertEqual(caught.exception.task_store_error_code, code)

    def test_one_entry_written_before_the_start_and_judged_strictly(self):
        moved = task_store.PROJECT_CHECK_REPAIR_TRANSITION_INVALID
        self.refuses(moved, dict(self.entry, state='DISPATCHED'))
        self.write(self.entry)
        self.write(dict(self.entry, check='lint', packet_sha256='d' * 64))
        started = dict(self.entry, check='lint', packet_sha256='d' * 64, state='DISPATCHED')
        self.write(started)
        for other in (self.entry, dict(started, repair_task_id='e' * 32),
                      dict(started, head_sha='f' * 40)):
            self.refuses(moved, other)
        for damaged in (None, [], {}, [started], dict(started, extra=1),
                        dict(started, head_sha='a'), dict(started, state='FAILED'),
                        dict(started, repair_task_id=self.task['task_id'])):
            with self.subTest(damaged):
                self.refuses(task_store.PROJECT_CHECK_REPAIR_INVALID, damaged)
                self.assertRaises(LLMToolError, task_store.project_check_repair,
                                  dict(self.task, project_check_repair=damaged))
        self.assertEqual(self.store.repair_root_id(self.repair['task_id']),
                         self.task['task_id'])
        self.assertRaises(LLMToolError, self.store.create,
                          dict(self.task, task_id='9' * 32, project_check_repair=self.entry))

    def test_a_given_up_or_replaced_task_takes_its_repair_along(self):
        self.write(self.entry)
        reports = dead_run_closure._reason(
            dict(self.store.get(self.task['task_id']), developer=dict(
                state='DEVELOPER_UNAVAILABLE')), self.task['pm_session_id'], (), (), ())
        self.assertEqual(reports[1], dead_run_closure.REPAIR_CLAIM)
        index = supersede_closure._Index(SimpleNamespace(
            task_ids=lambda: ['t'], get=lambda _id: {}))
        self.assertEqual(index.claims, {})
        self.store.record_published_pr(self.task['task_id'], 17, 'a' * 40)
        self.assertEqual(supersede_closure._Index(self.store).claims,
                         {self.repair['task_id']: {17}})
        # The project selection of a command needs a registered trust file.
        with mock.patch.object(task_submission_cli, '_command_store',
                               return_value=self.store), \
                mock.patch.object(task_submission_cli, '_with_task_worktrees',
                                  side_effect=lambda result, *_: result), \
                mock.patch.object(task_submission_cli, '_print') as shown:
            task_submission_cli.run_task_abandon(SimpleNamespace(
                task_id=self.task['task_id'], pm_session=self.task['pm_session_id'],
                reason='Made anew'),
                store=self.store)
        self.assertTrue(shown.call_args.args[0]['check_repair_task']['closed'])
        for item in (self.task, self.repair):
            self.assertEqual(task_status.derive_state(self.store.get(item['task_id'])),
                             'ABANDONED')


if __name__ == '__main__':
    unittest.main()
