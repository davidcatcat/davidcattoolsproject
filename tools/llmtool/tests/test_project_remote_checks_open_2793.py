"""#2793 A13.2: declared remote checks run in the merge step, not at publish.

A stand-in for the user's host replaces only the setting reader and the SSH
runner.  The real task advance, check store and merge decision run against the
fixture repository with GitHub simulated as in the plain merge tests.
"""

import contextlib
from types import SimpleNamespace
from unittest import mock

from llmtool import formal_review_setting, local_check_runner, own_repository_trust
from llmtool import project_check_store as store
from llmtool import project_publish, project_remote_checks, remote_check_runner
from llmtool import review_dispatch, task_advance, trust

import test_project_publish_advance_2793 as base

REMOTE = {'name': 'device', 'mode': 'remote', 'command': ['make', 'device-test']}
LOCAL = {'name': 'unit', 'mode': 'local', 'command': ['make', 'test']}
AUTHOR = 'builder'
HOST = 'build.example.invalid'
REPO_PATH = '/srv/example'
SETTING = {
    'ok': True,
    'code': 'REMOTE_CHECK_SETTING_FOUND',
    'place': {'id': 'build-place', 'kind': 'ssh', 'user': AUTHOR, 'host': HOST},
    'repo_path': REPO_PATH,
}
NOT_SET = {'ok': False, 'code': 'REMOTE_CHECK_SETTING_NOT_SET'}


def _remote_result(status=local_check_runner.STATUS_EXITED, exit_code=0):
    stream = local_check_runner.StreamDigest('0' * 64, 0, 0, 0)
    return local_check_runner.LocalCheckResult(
        status=status, exit_code=exit_code, duration_seconds=0.0,
        stdout=stream, stderr=stream,
        execution_mode=remote_check_runner.REMOTE_EXECUTION_MODE)


class RemoteChecksOpenTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions['merge'] = True
        self.project.ci_trust = None
        self.record = self.task()
        self.record.update(record_sha256='b' * 64,
                           published_pr={'pr': 17, 'head_sha': self.fx.start})
        self.store_double = self.store(self.record)
        self.store_double.compare_and_update = self.update
        self.states = []
        self.enterContext(self.stand_ins())
        # The project's registered settings are readable and name no security file.
        self.enterContext(mock.patch.object(trust, 'load_trust', return_value=SimpleNamespace(
            project_id=base.KEY, canonical_root=str(self.fx.repo),
            repository={'slug': base.SLUG}, security_files=())))
        self.enterContext(mock.patch.object(
            own_repository_trust, 'load_own_repository_trust', return_value=SimpleNamespace(
                canonical_root=str(self.fx.base / 'llmtool-own'),
                repository={'slug': base.OWN_SLUG})))
        self.review = self.enterContext(mock.patch.object(
            formal_review_setting, 'required', return_value=False))
        self.api = self.enterContext(mock.patch.object(
            project_publish, '_gh_json',
            return_value=self.pull(self.fx.start)))
        # The question for the changed files: no rule file is changed.
        self.enterContext(mock.patch.object(
            task_advance._ProjectReview, 'get', side_effect=lambda path: (
                [{'filename': 'notes.txt'}] if '/files?' in path else
                {'number': 17, 'head': {'sha': self.record['published_pr']['head_sha']}})))
        for name in ('_fast_forward_after_merge', '_record_own_merge_event',
                     '_ended_task_worktrees', '_lineage_after_merge'):
            self.enterContext(mock.patch.object(
                task_advance, name, side_effect=self.fail_if_called(name)))

    def keys(self):
        return base.KEY, base.TASK_ID, self.fx.start, self.project.trust_digest

    def update(self, task_id, *, expected, **changes):
        self.assertEqual(task_id, base.TASK_ID)
        for field, value in expected.items():
            self.assertEqual(self.record.get(field), value)
        self.states.append(changes['merge_attempt']['state'])
        self.record.update(changes)

    def pull(self, sha, **changes):
        repo = {'full_name': base.SLUG}
        return 0, dict({'number': 17, 'state': 'open', 'merged': False,
                        'head': {'repo': repo, 'ref': 'task', 'sha': sha},
                        'base': {'repo': repo, 'ref': 'main'}}, **changes)

    def allow_merge(self):
        self.api.side_effect = [
            self.pull(self.fx.start), self.pull(self.fx.start),
            self.pull(self.fx.start),
            (0, {'merged': True, 'sha': self.fx.main_head})]

    def run_step(self):
        result = task_advance.advance(task_id=base.TASK_ID, store=self.store_double)
        self.assert_nothing_unprotected()
        return result

    def declared(self, *checks):
        self.project.declared_checks = task_advance._declared_checks(
            {'checks': list(checks)})

    def passed_local(self):
        keys = self.keys()
        store.claim_project_check_record(*keys, ['unit'])
        store.save_project_check_outcome(*keys, 'unit', store.OUTCOME_PASS)
        store.save_project_check_decision(*keys, store.DECISION_PASSED)

    @contextlib.contextmanager
    def host(self, *, setting=SETTING, settings=None, runs=None):
        read_setting = (mock.Mock(side_effect=settings)
                        if settings is not None else mock.Mock(return_value=setting))
        run = mock.Mock(side_effect=runs if runs is not None else [_remote_result()])
        real = project_remote_checks.run_project_remote_checks

        def call(*args, **kwargs):
            kwargs.setdefault('read_setting', read_setting)
            return real(*args, **kwargs)

        with mock.patch.object(project_remote_checks, 'run_project_remote_checks',
                               side_effect=call), \
                mock.patch.object(remote_check_runner, 'run_remote_check', run):
            yield read_setting, run

    def test_only_remote_checks_pass_at_the_published_commit_and_merge(self):
        self.declared(REMOTE)
        self.allow_merge()
        with self.host() as (read_setting, run):
            result = self.run_step()
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['result'], {
            'pr': 17, 'head': self.fx.start, 'merge_sha': self.fx.main_head})
        read_setting.assert_called_once_with(base.KEY)
        self.assertEqual(run.call_count, 1)
        kwargs = run.call_args.kwargs
        self.assertEqual(
            {key: kwargs[key] for key in ('user', 'host', 'repo_path', 'sha', 'argv')},
            {'user': AUTHOR, 'host': HOST, 'repo_path': REPO_PATH,
             'sha': self.fx.start, 'argv': ['make', 'device-test']})
        self.assertIsNone(store.load_project_check_record(*self.keys()))
        record = store.load_project_remote_check_record(*self.keys())
        self.assertEqual((record.checks, record.decision),
                         (('device',), store.DECISION_PASSED))

    def test_stored_pass_is_reused_and_a_new_commit_runs_again(self):
        self.declared(REMOTE)
        self.review.return_value = True
        self.project.permissions['pull_request_write'] = True
        with self.host(runs=[_remote_result(), _remote_result()]) as (_, run), \
                mock.patch.object(review_dispatch, 'dispatch_review',
                                  return_value={'state': 'COMPLETED'}):
            first = self.run_step()
            self.assertEqual(first['step'], 'DISPATCH_REVIEW')
            self.assertEqual(run.call_count, 1)
            again = self.run_step()
            self.assertEqual(again['step'], 'DISPATCH_REVIEW')
            self.assertEqual(run.call_count, 1)
            self.record['published_pr']['head_sha'] = self.fx.main_head
            self.api.return_value = self.pull(self.fx.main_head)
            third = self.run_step()
            self.assertEqual(third['step'], 'DISPATCH_REVIEW')
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.kwargs['sha'], self.fx.main_head)
        self.assertEqual(self.states, [])
        first_head = store.load_project_remote_check_record(
            base.KEY, base.TASK_ID, self.fx.start, self.project.trust_digest)
        new_head = store.load_project_remote_check_record(
            base.KEY, base.TASK_ID, self.fx.main_head, self.project.trust_digest)
        self.assertEqual(first_head.decision, store.DECISION_PASSED)
        self.assertEqual(new_head.decision, store.DECISION_PASSED)

    def test_failed_remote_check_stops_before_review_and_merge(self):
        self.declared(REMOTE)
        self.review.return_value = True
        self.project.permissions['pull_request_write'] = True
        with self.host(runs=[_remote_result(exit_code=1)]) as (_, run), \
                mock.patch.object(review_dispatch, 'dispatch_review') as dispatch:
            first = self.run_step()
            self.assertEqual(first['codes'], ['PROJECT_CHECK_FAILED'])
            self.assertEqual(first['check'], 'device')
            self.assertEqual(self.states, [])
            dispatch.assert_not_called()
            second = self.run_step()
            self.assertEqual(second['codes'], ['PROJECT_CHECK_FAILED'])
            self.assertEqual(second['check'], 'device')
            self.assertEqual(run.call_count, 1)
            dispatch.assert_not_called()
        record = store.load_project_remote_check_record(*self.keys())
        self.assertEqual(record.decision, store.DECISION_FAILED)
        self.assertEqual(record.entries[-1].outcome, store.OUTCOME_FAIL)

    def test_time_limit_stops_with_not_finished_and_the_check_name(self):
        self.declared(REMOTE)
        with self.host(runs=[_remote_result(
                status=local_check_runner.STATUS_TIMEOUT, exit_code=None)]) as (_, run):
            first = self.run_step()
            self.assertEqual(first['codes'], ['PROJECT_CHECK_NOT_FINISHED'])
            self.assertEqual(first['check'], 'device')
            self.assertEqual(self.states, [])
            second = self.run_step()
            self.assertEqual(second['codes'], ['PROJECT_CHECK_NOT_FINISHED'])
            self.assertEqual(second['check'], 'device')
            self.assertEqual(run.call_count, 1)
        record = store.load_project_remote_check_record(*self.keys())
        self.assertEqual(record.decision, store.DECISION_NOT_FINISHED)

    def test_missing_setting_refuses_without_a_host_call_and_can_be_tried_again(self):
        self.declared(REMOTE)
        with self.host(settings=[NOT_SET, SETTING], runs=[_remote_result()]) as (_, run):
            first = self.run_step()
            self.assertEqual(first['codes'], ['REMOTE_CHECK_SETTING_NOT_SET'])
            self.assertEqual(first['check'], 'device')
            self.assertEqual(self.states, [])
            self.assertEqual(run.call_count, 0)
            record = store.load_project_remote_check_record(*self.keys())
            self.assertEqual(record.decision, store.DECISION_REFUSED)
            self.assertEqual(record.entries[-1].outcome, store.OUTCOME_REFUSED)
            self.assertEqual(record.entries[-1].refusal, 'REMOTE_CHECK_SETTING_NOT_SET')
            self.allow_merge()
            second = self.run_step()
            self.assertEqual(second['codes'], [])
            self.assertEqual(run.call_count, 1)
        record = store.load_project_remote_check_record(*self.keys())
        self.assertEqual(record.decision, store.DECISION_PASSED)

    def test_unreachable_host_refuses_without_naming_it_and_can_be_tried_again(self):
        self.declared(REMOTE)
        unreachable = remote_check_runner.RemoteCheckError(
            remote_check_runner.REMOTE_CHECK_HOST_UNREACHABLE)
        with self.host(runs=[unreachable, _remote_result()]) as (_, run):
            first = self.run_step()
            self.assertEqual(first['codes'], ['REMOTE_CHECK_HOST_UNREACHABLE'])
            self.assertEqual(first['check'], 'device')
            self.assertEqual(self.states, [])
            self.assertEqual(run.call_count, 1)
            for marker in (AUTHOR, HOST, REPO_PATH):
                self.assertNotIn(marker, repr(first))
            self.allow_merge()
            second = self.run_step()
            self.assertEqual(second['codes'], [])
            self.assertEqual(run.call_count, 2)
        record = store.load_project_remote_check_record(*self.keys())
        self.assertEqual(record.decision, store.DECISION_PASSED)

    def test_local_and_remote_checks_together_both_pass_and_merge(self):
        self.declared(LOCAL, REMOTE)
        self.passed_local()
        self.allow_merge()
        with self.host() as (_, run):
            result = self.run_step()
        self.assertEqual(result['codes'], [])
        self.assertEqual(run.call_count, 1)
        local = store.load_project_check_record(*self.keys())
        remote = store.load_project_remote_check_record(*self.keys())
        self.assertEqual((local.checks, local.decision),
                         (('unit',), store.DECISION_PASSED))
        self.assertEqual((remote.checks, remote.decision),
                         (('device',), store.DECISION_PASSED))

    def test_plan_option_runs_nothing_and_uses_only_stored_records(self):
        self.declared(REMOTE)
        with self.host() as (read_setting, run):
            planned = task_advance.plan_advance(
                task_id=base.TASK_ID, store=self.store_double)
            self.assertEqual(planned['plan'], True)
            self.assertEqual(planned['codes'], ['PROJECT_MERGE_RECORD_INVALID'])
            self.assertEqual(run.call_count, 0)
            self.assertEqual(read_setting.call_count, 0)
            self.assertIsNone(store.load_project_remote_check_record(*self.keys()))
            self.assertEqual(self.states, [])
        keys = self.keys()
        store.claim_project_remote_check_record(*keys, ['device'])
        store.save_project_remote_check_outcome(*keys, 'device', store.OUTCOME_PASS)
        store.save_project_remote_check_decision(*keys, store.DECISION_PASSED)
        with self.host() as (read_setting, run):
            planned = task_advance.plan_advance(
                task_id=base.TASK_ID, store=self.store_double)
            self.assertEqual(planned['step'], 'PROJECT_MERGED')
            self.assertEqual(planned['codes'], [])
            self.assertEqual(run.call_count, 0)
            self.assertEqual(read_setting.call_count, 0)
            self.assertEqual(self.states, [])

    def test_closed_task_refuses_before_the_host_is_asked(self):
        self.declared(REMOTE)

        class Closed(Exception):
            task_store_error_code = 'TASK_LINEAGE_ENDED'

        def refuse(_task_id):
            raise Closed()

        self.store_double.check_external_action = refuse
        with self.host() as (read_setting, run):
            result = self.run_step()
        self.assertEqual(result['codes'], ['TASK_LINEAGE_ENDED'])
        self.assertEqual(read_setting.call_count, 0)
        self.assertEqual(run.call_count, 0)
        self.assertEqual(self.states, [])

    def test_task_continued_between_two_checks_stops_before_the_second(self):
        second = {'name': 'device-two', 'mode': 'remote',
                  'command': ['make', 'device-two']}
        self.declared(REMOTE, second)
        started = [False]

        class Continued(Exception):
            task_store_error_code = 'TASK_ADVANCE_CONTINUED'

        def guard(_task_id):
            if started[0]:
                raise Continued()

        def first(**kwargs):
            started[0] = True
            return _remote_result()

        self.store_double.check_external_action = guard
        self.api.return_value = self.pull(self.fx.start)
        with self.host(runs=first) as (_, run):
            result = self.run_step()
        self.assertEqual(result['codes'], ['TASK_ADVANCE_CONTINUED'])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.states, [])
        record = store.load_project_remote_check_record(*self.keys())
        self.assertIsNone(record.decision)
        self.assertEqual(len(record.entries), 1)

    def assert_open_pull_request_refused(self, answer, code):
        self.declared(REMOTE)
        self.api.side_effect = [self.pull(self.fx.start), answer]
        with self.host() as (read_setting, run):
            result = self.run_step()
        self.assertEqual(result['codes'], [code])
        self.assertEqual(read_setting.call_count, 0)
        self.assertEqual(run.call_count, 0)
        self.assertEqual(self.states, [])

    def test_open_pull_request_with_another_head_stops_before_the_host(self):
        self.assert_open_pull_request_refused(
            self.pull(self.fx.main_head), 'PROJECT_MERGE_HEAD_MOVED')

    def test_open_pull_request_with_another_base_stops_before_the_host(self):
        answer = self.pull(self.fx.start, base={
            'repo': {'full_name': base.SLUG}, 'ref': 'other'})
        self.assert_open_pull_request_refused(
            answer, 'PROJECT_TARGET_BRANCH_MISMATCH')

    def test_open_pull_request_from_another_repository_stops_before_the_host(self):
        answer = self.pull(self.fx.start, head={
            'repo': {'full_name': 'example-org/other-repo'},
            'ref': 'task', 'sha': self.fx.start})
        self.assert_open_pull_request_refused(
            answer, 'PROJECT_MERGE_PULL_REQUEST_REFUSED')

    def test_unreadable_open_pull_request_answer_stops_before_the_host(self):
        self.assert_open_pull_request_refused((1, None), 'PROJECT_MERGE_UNCLEAR')

