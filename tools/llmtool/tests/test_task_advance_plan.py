"""#1019: `task advance --plan` reports the next step and changes nothing.

Each case runs the plan and the real advance from the same state. Every action
(provider, GitHub write, git, event, TaskStore write) is a fake that records its
name, so the plan is proved to make none of them.
"""

import contextlib
import copy
import hashlib
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from llmtool import active_pm_inbox
from llmtool import gw_agent_sessions
from llmtool import merge_train_store
from llmtool import task_advance
from llmtool import task_completion
from llmtool import task_submission_cli
from llmtool.cli import parser_for_cli
from llmtool.task_store import _json_bytes, external_action_refusal


# #1019: a merge advance fast-forwards the installed checkout; the plan never
# does. These plan/real parity tests must never touch a real checkout, so the
# fast-forward is stubbed here; test_task_advance_autoff_1019 tests it against
# real git repositories.
_fast_forward_patch = None


def setUpModule():
    global _fast_forward_patch
    _fast_forward_patch = patch('llmtool.task_advance._fast_forward_installed_checkout',
                                return_value=None)
    _fast_forward_patch.start()


def tearDownModule():
    global _fast_forward_patch
    if _fast_forward_patch is not None:
        _fast_forward_patch.stop()


TASK = '1' * 32
RUN = '2' * 32
REPAIR_TASK = '3' * 32
HEAD = 'a' * 40
OLD_HEAD = 'b' * 40
MAIN_SHA = 'e' * 40
MERGE_SHA = 'd' * 40


def base_record(**changes):
    record = {
        'task_id': TASK, 'run_id': RUN, 'record_sha256': 'f' * 64,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [], 'review_repair_claims': [],
        'completion_events': [],
        'remote_test_outcomes': [{'result': 'ADMISSION_DENIED',
            'code': 'MODULE_NOT_ADMITTED', 'executor_task': 'executor-1',
            'sha': HEAD, 'modules': []}],
    }
    record.update(changes)
    return record


def reviewed_record(outcome=None, *, state='DISPATCHED', verdict=None, **changes):
    claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': state}
    if verdict is not None:
        claim['review_result'] = {'verdict': verdict}
    events = [] if outcome is None else [{
        'event_id': '4' * 32, 'source': 'REVIEWER', 'source_sha': HEAD,
        'version': 1, 'outcome': outcome}]
    return base_record(review_dispatch_claim=[claim], completion_events=events, **changes)


def ready_record(**changes):
    return reviewed_record(
        'REVIEW_PASS', state='COMPLETED', verdict='PASS',
        completion={'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
                    'evidence': {'result': {'result_head': HEAD},
                                 'review_pr_ci': {'stage': 'READY'}}},
        **changes)


def lineage(state):
    return {'lineage_id': '9' * 32, 'kind': 'child', 'state': state}


def receipt(record, result):
    value = {'task_id': record['task_id'], 'run_id': record['run_id'],
             'executor_task': 'executor-1', 'source_sha': HEAD, 'result': result,
             'modules': ['test_task_advance'], 'ran_total': 1, 'elapsed_s': 0.01}
    value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
    return value


def d6(*, clean=True):
    return {'root': '/repo/task', 'task_id': 'executor-1', 'result_head': HEAD,
            'recorded_result_head': HEAD, 'registered_result_head': HEAD,
            'dirty': not clean}


def check_run(name='check (Linux 3.14)', *, status='completed', conclusion='success'):
    return {'id': 1, 'head_sha': HEAD, 'name': name, 'status': status,
            'conclusion': conclusion}


def github(*, runs=None, files=('src/module.py',), labels=(), merged=False, others=None):
    """A read-only fake GitHub for PR 17 (and any other PRs in others)."""
    runs = [check_run()] if runs is None else runs
    pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'closed' if merged else 'open',
          'merged': merged, 'mergeable': True,
          'labels': [{'name': name} for name in labels]}
    if merged:
        pr['merge_commit_sha'] = MERGE_SHA

    def get(path):
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path.startswith('compare/'):
            return {'status': 'ahead'}
        if path.startswith('commits/'):
            return {'total_count': len(runs), 'check_runs': copy.deepcopy(runs)}
        if path.startswith('check-runs/'):
            return dict(runs[0], output={'title': 'Tests failed',
                                         'summary': 'FAIL: test_example'})
        if path.endswith('/files?per_page=100'):
            return [{'filename': name} for name in files]
        if path.startswith('issues/'):
            return []
        if path == 'pulls/17':
            return copy.deepcopy(pr)
        if others and path in others:
            return copy.deepcopy(others[path])
        return []
    return get


class Store:
    """One Task record in memory; every write and lease is recorded."""

    def __init__(self, record, calls):
        self.record, self.calls = record, calls

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def task_ids(self):
        return [self.record['task_id']]

    def advance_lease(self, _task_id):
        self.calls.append('lease')
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        code = external_action_refusal(self.record)
        if code is not None:
            error = RuntimeError(code)
            error.task_store_error_code = code
            raise error

    def compare_and_update(self, _task_id, *, expected, **changes):
        self.calls.append('store.compare_and_update')
        self.record.update(copy.deepcopy(changes))
        return self.record

    def record_published_pr(self, *_args):
        self.calls.append('store.record_published_pr')

    def record_publish_operation(self, *_args):
        self.calls.append('store.record_publish_operation')

    def record_completion_event(self, *_args, **_kwargs):
        self.calls.append('store.record_completion_event')
        return {'created': True}


class PlanCase(unittest.TestCase):
    def run_one(self, entry, record, *, snapshot=None, git_code=1, **options):
        """Run plan_advance or advance; return (result, calls, store)."""
        calls = []
        store = Store(copy.deepcopy(record), calls)
        snapshot = d6() if snapshot is None else snapshot

        def effect(name, value=None):
            def call(*_args, **_kwargs):
                calls.append(name)
                return copy.deepcopy(value)
            return call

        def runner(name, code):
            def run(_root, args):
                calls.append((name, args[0], args[1]))
                return type('R', (), {'returncode': code, 'stdout': b''})()
            return run

        git, gh = runner('git', git_code), runner('gh', 0)
        options.setdefault('github_get', github())
        with patch.object(task_advance, '_d6_snapshot',
                          side_effect=lambda *_a, **_k: dict(snapshot)), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_publish_task',
                          side_effect=effect('publish', {'pr': 17, 'head': HEAD})), \
             patch.object(task_advance, '_publish_run_git', side_effect=git), \
             patch.object(task_advance, '_publish_run_gh', side_effect=gh), \
             patch.object(task_submission_cli, 'run_task_remote_test',
                          side_effect=effect('remote_test', 0)), \
             patch.object(task_submission_cli, 'run_task_complete',
                          side_effect=effect('complete', 0)), \
             patch.object(task_submission_cli, 'lineage_close_merged',
                          side_effect=effect('lineage_close')), \
             patch.object(merge_train_store, 'find_by_pr', return_value=None), \
             patch.object(active_pm_inbox, 'ack', side_effect=effect('ack')), \
             redirect_stdout(io.StringIO()):
            result = entry(
                task_id=record['task_id'], store=store, pr_number=17, cwd='/repo/task',
                dispatch_review_call=effect('dispatch', {'state': 'DISPATCHED'}),
                repair_review_call=effect('repair', {'state': 'DISPATCHED'}),
                record_review_result_call=effect('record_review', {'state': 'REVIEW_PASS'}),
                record_github_event_call=effect('github_event'),
                record_result_call=effect('record_result'),
                publish_git_runner=git, publish_gh_runner=gh, merge_gh_runner=gh,
                **options)
        return result, calls, store

    def plan(self, record, **options):
        """Plan once and prove it changed nothing and called no action."""
        before = json.dumps(record, sort_keys=True).encode('utf-8')
        result, calls, store = self.run_one(task_advance.plan_advance, record, **options)
        self.assertEqual(json.dumps(store.record, sort_keys=True).encode('utf-8'), before)
        # Local git object reads are the only calls a plan may make on a runner.
        self.assertEqual([item for item in calls
                          if not (type(item) is tuple and item[0] == 'git' and
                                  item[1] in ('cat-file', 'rev-parse'))], [])
        self.assertEqual(set(result), {'task_id', 'plan', 'advisory', 'step', 'codes'})
        self.assertEqual(result['task_id'], record['task_id'])
        self.assertIs(result['plan'], True)
        self.assertIs(result['advisory'], True)
        return result

    def both(self, record, **options):
        planned = self.plan(record, **options)
        real, calls, _store = self.run_one(task_advance.advance, record, **options)
        return planned, real, calls

    def assert_same(self, record, step, *, action=None, codes=None, **options):
        planned, real, calls = self.both(record, **options)
        self.assertEqual(planned['step'], step)
        self.assertEqual(real['step'], step)
        self.assertEqual(planned['codes'], real['codes'])
        if codes is not None:
            self.assertEqual(planned['codes'], codes)
        if action is not None:
            self.assertIn(action, calls)
        return planned, real, calls


class PlanMainStepTests(PlanCase):
    def test_publish(self):
        planned, real, calls = self.both(base_record(), snapshot=d6(clean=False))
        self.assertEqual(planned['step'], 'PUBLISH')
        self.assertEqual(planned['codes'], [])
        # The real publish result names no step: its action is the evidence.
        self.assertIn('publish', calls)
        self.assertIn('store.record_published_pr', calls)
        self.assertEqual((real['pr'], real['head']), (17, HEAD))

    def test_remote_test(self):
        self.assert_same(base_record(remote_test_outcomes=[]), 'RUN_REMOTE_TEST',
                         action='remote_test', codes=[])

    def test_review_dispatch(self):
        self.assert_same(base_record(), 'DISPATCH_REVIEW', action='dispatch', codes=[])

    def test_review_result_recording(self):
        self.assert_same(reviewed_record(), 'RECORD_REVIEW_RESULT',
                         action='record_review', codes=[])

    def test_review_repair(self):
        self.assert_same(reviewed_record('REVIEW_FAIL'), 'REPAIR_REVIEW',
                         action='repair', codes=[])

    def test_ci_failure_repair(self):
        self.assert_same(
            base_record(), 'CI_FAILED', action='repair', codes=[],
            github_get=github(runs=[check_run(conclusion='failure')]))

    def test_pending_ci_waits(self):
        self.assert_same(
            base_record(), 'WAITING_CI', codes=['LINUX_CI_PENDING'],
            github_get=github(runs=[check_run(status='in_progress', conclusion=None)]))

    def test_task_completion(self):
        self.assert_same(
            reviewed_record('REVIEW_PASS', state='COMPLETED'), 'RUN_TASK_COMPLETE',
            action='complete', codes=[])

    def test_ready_for_integration_waits(self):
        self.assert_same(ready_record(), 'READY_FOR_INTEGRATION',
                         codes=['WAITING_INTEGRATION'])

    def test_merged_pr_closes(self):
        self.assert_same(ready_record(), 'CLOSED', action='github_event', codes=[],
                         github_get=github(merged=True))

    def test_recorded_merge_closes_the_lineage_member(self):
        record = base_record(lineage=lineage('OPEN'),
                             published_pr={'pr': 17, 'head_sha': HEAD})
        with patch.object(task_submission_cli, 'recorded_github_merge',
                          return_value=(17, MERGE_SHA)):
            self.assert_same(record, 'CLOSED', action='lineage_close',
                             github_get=github(merged=True))


class PlanMergeStepTests(PlanCase):
    def test_merge(self):
        _planned, _real, calls = self.assert_same(
            ready_record(), 'MERGED', action='store.compare_and_update', codes=[],
            merge=True)
        self.assertIn(('gh', 'pr', 'merge'), calls)

    def test_merge_of_a_lineage_member_does_not_close_it_in_the_plan(self):
        self.assert_same(ready_record(lineage=lineage('OPEN')), 'MERGED',
                         action='lineage_close', merge=True)

    def test_installed_checkout_update_runs_after_the_lineage_closed(self):
        # #1019: the merge closes a lineage member first, and the Task's I4 guard
        # then refuses any external action. The fast-forward acts on the
        # canonical checkout, not the Task, so its fetch must not be guarded.
        closed = []
        fetched = []

        def check(_store, _task_id):
            if closed:
                error = RuntimeError('TASK_LINEAGE_ENDED')
                error.task_store_error_code = 'TASK_LINEAGE_ENDED'
                raise error

        def fast_forward(result, _d6, git_runner):
            closed.append(True)
            git_runner('/repo/canonical', ['ls-remote', '--heads', 'origin', 'refs/heads/main'])
            fetched.append(True)
            return result

        with patch.object(Store, 'check_external_action', autospec=True, side_effect=check), \
                patch.object(task_advance, '_fast_forward_after_merge',
                             side_effect=fast_forward):
            result, calls, _store = self.run_one(
                task_advance.advance, ready_record(lineage=lineage('OPEN')), merge=True)
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(fetched, [True])
        self.assertIn(('git', 'ls-remote', '--heads'), calls)

    def test_merge_adds_the_mac_label_first(self):
        _planned, _real, calls = self.assert_same(
            ready_record(), 'WAITING_CI', codes=[], merge=True,
            github_get=github(files=('tools/llmtool/llmtool/module.py',)))
        self.assertIn(('gh', 'pr', 'edit'), calls)
        self.assertNotIn(('gh', 'pr', 'merge'), calls)


class PlanRefusalTests(PlanCase):
    def test_merge_without_a_review_pass(self):
        record = reviewed_record('REVIEW_FAIL', state='COMPLETED', verdict='FIX')
        self.assert_same(record, 'MERGE_REFUSED', codes=['MERGE_REVIEW_NOT_PASS'],
                         merge=True)

    def test_merge_of_a_dirty_d6(self):
        self.assert_same(ready_record(), 'MERGE_REFUSED', codes=['MERGE_D6_NOT_CLEAN'],
                         merge=True, snapshot=d6(clean=False))

    def test_needs_attention(self):
        record = base_record()
        record['remote_test_receipts'] = [receipt(record, 'SHA_MISMATCH')]
        self.assert_same(record, 'NEEDS_ATTENTION', codes=['REMOTE_TEST_SHA_MISMATCH'])

    def test_developer_attention(self):
        self.assert_same(base_record(developer={'state': 'DEVELOPER_OUTCOME_UNKNOWN'}),
                         'DEVELOPER_ATTENTION', codes=['DEVELOPER_ATTENTION'])

    def test_pending_lineage(self):
        record = base_record(lineage=lineage('PENDING'))
        for merge, step in ((False, 'REFUSED'), (True, 'MERGE_REFUSED')):
            with self.subTest(merge=merge):
                self.assert_same(record, step, merge=merge)

    def test_closed_lineage_refuses_every_external_action(self):
        closed = lineage('CLOSED')
        cases = (
            ('review dispatch', base_record(lineage=closed), {}),
            ('remote test', base_record(lineage=closed, remote_test_outcomes=[]), {}),
            ('review repair', reviewed_record('REVIEW_FAIL', lineage=closed), {}),
            ('ci repair', base_record(lineage=closed),
             {'github_get': github(runs=[check_run(conclusion='failure')])}),
        )
        for name, record, options in cases:
            with self.subTest(name):
                _planned, _real, calls = self.assert_same(record, 'REFUSED', **options)
                for action in ('dispatch', 'remote_test', 'repair'):
                    self.assertNotIn(action, calls)

    def test_merge_of_a_closed_lineage_member(self):
        self.assert_same(ready_record(lineage=lineage('CLOSED')), 'MERGE_REFUSED',
                         merge=True)

    def test_unreadable_latest_repair_on_a_dirty_d6(self):
        record = base_record(review_repair_claims=[
            {'head_sha': HEAD, 'state': 'DISPATCHED', 'repair_task_id': REPAIR_TASK}])
        self.assert_same(record, 'REFUSED', codes=['DEVELOPER_ARTIFACT_CHAIN_INVALID'],
                         snapshot=d6(clean=False))

    def test_merge_only_options_without_merge(self):
        cases = (
            ({'owner_acceptance': 'reference'}, 'OWNER_ACCEPTANCE_REQUIRES_MERGE'),
            ({'owner_exception': 'reference'}, 'OWNER_EXCEPTION_REQUIRES_MERGE'),
            ({'executor_task': 'executor-1'},
             'OWNER_EXCEPTION_EXECUTOR_REQUIRES_EXCEPTION'),
        )
        for options, code in cases:
            with self.subTest(code):
                self.assert_same(base_record(), 'REFUSED', codes=[code], **options)


class PlanChainPrecheckTests(PlanCase):
    def moved_repair(self):
        return base_record(review_repair_claims=[
            {'head_sha': OLD_HEAD, 'state': 'DISPATCHED', 'repair_task_id': REPAIR_TASK}])

    def test_local_main_commit_runs_the_same_precheck_without_fetching(self):
        error = RuntimeError('chain')
        error.completion_code = 'DEVELOPER_ARTIFACT_CHAIN_INVALID'
        with patch.object(task_completion, 'read_authenticated_main_sha',
                          return_value=MAIN_SHA), \
             patch.object(task_completion, '_reject_legacy_grafts'), \
             patch.object(task_submission_cli, '_completion_repair_artifact_segments',
                          side_effect=error) as segments:
            with patch.object(task_completion, 'ensure_main_commit',
                              side_effect=AssertionError('a plan never fetches')):
                planned = self.plan(self.moved_repair(), git_code=0)
            with patch.object(task_completion, 'ensure_main_commit', return_value=True):
                real, _calls, _store = self.run_one(
                    task_advance.advance, self.moved_repair(), git_code=0)
        self.assertEqual(segments.call_count, 2)
        self.assertEqual((planned['step'], planned['codes']),
                         (real['step'], real['codes']))
        self.assertEqual(planned['codes'], ['DEVELOPER_ARTIFACT_CHAIN_INVALID'])

    def test_missing_main_commit_is_unknown(self):
        with patch.object(task_completion, 'read_authenticated_main_sha',
                          return_value=MAIN_SHA), \
             patch.object(task_completion, 'ensure_main_commit',
                          side_effect=AssertionError('a plan never fetches')):
            planned = self.plan(self.moved_repair())
        self.assertEqual((planned['step'], planned['codes']),
                         ('PLAN_UNKNOWN', ['PLAN_REQUIRES_GIT_FETCH']))

    def test_integration_proof_that_needs_a_fetch_is_unknown(self):
        integration = {'number': 541, 'merged': True, 'head': {'sha': 'c' * 40},
                       'merge_commit_sha': MAIN_SHA}
        planned = self.plan(ready_record(), integration_pr=541,
                            github_get=github(others={'pulls/541': integration}))
        self.assertEqual((planned['step'], planned['codes']),
                         ('PLAN_UNKNOWN', ['PLAN_REQUIRES_GIT_FETCH']))

    def test_plan_runners_refuse_every_mutation(self):
        reached = []
        cases = (
            (False, ['push', 'origin', 'HEAD'], 'PLAN_ACTION_BLOCKED'),
            (False, ['commit', '-m', 'title'], 'PLAN_ACTION_BLOCKED'),
            (False, ['fetch', 'origin', 'main'], 'PLAN_REQUIRES_GIT_FETCH'),
            (True, ['pr', 'merge', '17'], 'PLAN_ACTION_BLOCKED'),
            (True, ['pr', 'comment', '17'], 'PLAN_ACTION_BLOCKED'),
            (True, ['pr', 'edit', '17'], 'PLAN_ACTION_BLOCKED'),
        )
        for gh, args, code in cases:
            with self.subTest(args=args):
                run = task_advance._plan_runner(lambda *a: reached.append(a), gh=gh)
                with self.assertRaises(task_advance._PlanStop) as stopped:
                    run('/repo', args)
                self.assertEqual(stopped.exception.code, code)
        self.assertEqual(reached, [])


class PlanCliTests(unittest.TestCase):
    NATIVE = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'

    def test_flag_defaults_off(self):
        parser = parser_for_cli()
        self.assertFalse(parser.parse_args(['task', 'advance', TASK]).plan)
        self.assertTrue(parser.parse_args(['task', 'advance', TASK, '--plan']).plan)

    def run_cli(self, planned, *, session=None):
        owner = 'pm-' + self.NATIVE
        store = type('Store', (), {'get': lambda self, _id: {'pm_session_id': owner}})()
        args = parser_for_cli().parse_args([
            'task', 'advance', TASK, '--plan', '--merge',
            '--pm-session', session or self.NATIVE])
        output = io.StringIO()
        with patch.object(task_advance, 'plan_advance', return_value=planned) as plan, \
             patch.object(task_advance, 'advance') as advance, \
             patch.object(gw_agent_sessions, 'sweep_quietly') as sweep, \
             patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': '',
                                     'CODEX_THREAD_ID': ''}), \
             redirect_stdout(output):
            code = task_submission_cli.run_task_advance(args, store=store)
        advance.assert_not_called()
        sweep.assert_not_called()
        return code, json.loads(output.getvalue()), plan

    def test_plan_prints_the_step_and_runs_no_advance(self):
        planned = {'task_id': TASK, 'plan': True, 'advisory': True, 'step': 'CLOSED',
                   'codes': []}
        code, printed, plan = self.run_cli(planned)
        self.assertEqual(code, 0)
        self.assertEqual(printed, planned)
        self.assertIs(plan.call_args.kwargs['merge'], True)

    def test_plan_with_codes_exits_one(self):
        planned = {'task_id': TASK, 'plan': True, 'advisory': True,
                   'step': 'PLAN_UNKNOWN', 'codes': ['PLAN_REQUIRES_GIT_FETCH']}
        code, printed, _plan = self.run_cli(planned)
        self.assertEqual(code, 1)
        self.assertEqual(printed, planned)

    def test_plan_keeps_the_caller_check(self):
        code, _printed, plan = self.run_cli(
            {'codes': []}, session='00000000-0000-4000-8000-000000000000')
        self.assertEqual(code, 1)
        plan.assert_not_called()


if __name__ == '__main__':
    unittest.main()
