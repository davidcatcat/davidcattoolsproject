"""Issue #3560 slice S1 (R3): hosted unavailable wait, EC2 switch instruction, backend names.

#4203: hosted is chosen in the deployment setting and EC2 is the default place;
the old test backend file is not read here.
"""

import contextlib
import copy
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox
from llmtool import merge_train_store
from llmtool import selfdev_test_backend
from llmtool import task_advance
from llmtool import task_submission_cli
from llmtool.task_store import _json_bytes, external_action_refusal

try:
    from tests.test_selfdev_test_backend_3560 import write_place_setting
except ImportError:
    from test_selfdev_test_backend_3560 import write_place_setting


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
PR_NUMBER = 17
EXECUTOR_TASK = 'executor-1'
MODULE = 'test_selfdev_hosted_unavailable_3560'


def _base_record(**changes):
    record = {
        'task_id': TASK,
        'run_id': RUN,
        'pm_session_id': 'pm-' + '3' * 32,
        'record_sha256': 'f' * 64,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': [f'tools/llmtool/tests/{MODULE}.py'],
            'write_paths': [],
        },
        'completion': {
            'executor_task_id': EXECUTOR_TASK,
            'state': 'WAITING_REVIEW',
            'evidence': {
                'common_dir': '/repo/.git',
                'result': {'result_head': HEAD},
            },
        },
        'review_dispatch_claim': [],
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_receipts': [],
        'remote_test_outcomes': [],
        'published_pr': {'pr': PR_NUMBER, 'head_sha': HEAD},
    }
    record.update(changes)
    return record


def _d6():
    return {
        'root': '/repo/task',
        'task_id': EXECUTOR_TASK,
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
    }


def _github():
    runs = [{'id': 1, 'head_sha': HEAD, 'name': 'check (Linux 3.14)',
             'status': 'completed', 'conclusion': 'success'}]
    pr = {
        'number': PR_NUMBER,
        'head': {'sha': HEAD},
        'state': 'open',
        'merged': False,
        'mergeable': True,
        'labels': [],
    }

    def get(path):
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path.startswith('compare/'):
            return {'status': 'ahead'}
        if path.startswith('commits/'):
            return {'total_count': len(runs), 'check_runs': copy.deepcopy(runs)}
        if path.endswith('/files?per_page=100'):
            return [{'filename': 'tools/llmtool/llmtool/selfdev_test_backend.py'}]
        if path.startswith('issues/'):
            return []
        if path == f'pulls/{PR_NUMBER}':
            return copy.deepcopy(pr)
        return []

    return get


def _outcome(code, *, result='UNAVAILABLE', sha=HEAD):
    return {'executor_task': EXECUTOR_TASK, 'sha': sha, 'result': result, 'code': code}


def _receipt(result_value, **changes):
    value = {
        'task_id': TASK,
        'run_id': RUN,
        'executor_task': EXECUTOR_TASK,
        'source_sha': HEAD,
        'result': result_value,
        'modules': [MODULE],
        'ran_total': 1,
        'elapsed_s': 1.0,
    }
    value.update(changes)
    value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
    return value


class _FakeStore:
    def __init__(self, record):
        self.record = copy.deepcopy(record)

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def task_ids(self):
        return [self.record['task_id']]

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        code = external_action_refusal(self.record)
        if code is not None:
            error = RuntimeError(code)
            error.task_store_error_code = code
            raise error

    def record_published_pr(self, _task_id, pr, head_sha):
        self.record['published_pr'] = {'pr': pr, 'head_sha': head_sha}
        return self.record['published_pr']

    def append_remote_test_receipt(self, _task_id, receipt):
        self.record['remote_test_receipts'].append(receipt)
        return receipt

    def append_remote_test_outcome(self, _task_id, outcome):
        counter = len(self.record['remote_test_outcomes'])
        self.record['remote_test_outcomes'].append(outcome)
        return {'outcome': outcome, 'counter': counter, 'created': True}

    def record_completion_event(self, task_id, **event):
        saved = dict(event, task_id=task_id, pm_session_id=self.record['pm_session_id'],
                     state='PENDING')
        self.record['completion_events'].append(saved)
        return {'event': saved, 'created': True}


def _write_config(tmp, backend, **_former_keys):
    """#4203: the place in the deployment setting (EC2: the default), in a new
    directory under tmp. Keys only the old file carried have no place there."""
    return write_place_setting(tempfile.mkdtemp(dir=tmp), backend)


def _run_advance(store, *, config_path, remote_test=None):
    runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
    if remote_test is None:
        remote_test = AssertionError('no exact-head test may start here')
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
         patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test), \
         redirect_stdout(io.StringIO()):
        return task_advance.advance(
            task_id=TASK,
            store=store,
            pr_number=PR_NUMBER,
            cwd='/repo/task',
            github_get=_github(),
            publish_git_runner=runner,
            publish_gh_runner=runner,
            merge_gh_runner=runner,
        )


def _limit_refusal(**_kwargs):
    """Injected repair_review that refuses at the repair limit (no repair runs)."""
    error = RuntimeError('bounded attempt limit')
    error.review_repair_code = 'REPAIR_LIMIT_REACHED'
    raise error


def _run_repair_advance(store, *, config_path, family_used_up=False, repair_call=None):
    """Advance on a stored exact-head FAIL receipt with the repair step injected."""
    runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(task_advance, '_same_out_of_write_remote_failure', return_value=None), \
         patch.object(task_advance, '_test_family_used_up', return_value=family_used_up), \
         patch.object(task_advance, '_remote_test_failure_details', return_value=({}, [])), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
         patch.object(task_submission_cli, 'run_task_remote_test',
                      side_effect=AssertionError('no exact-head test may start here')), \
         redirect_stdout(io.StringIO()):
        return task_advance.advance(
            task_id=TASK,
            store=store,
            pr_number=PR_NUMBER,
            cwd='/repo/task',
            github_get=_github(),
            repair_review_call=_limit_refusal if repair_call is None else repair_call,
            publish_git_runner=runner,
            publish_gh_runner=runner,
            merge_gh_runner=runner,
        )


def _recording_run(calls, outcome=None, receipt=None, reply=None):
    """Fake run_task_remote_test that records the backend flag and stores one attempt."""
    def fake(args, *, store):
        calls.append(bool(getattr(args, 'hosted', False)))
        if outcome is not None:
            store.append_remote_test_outcome(args.task_id, dict(outcome))
        if receipt is not None:
            store.append_remote_test_receipt(args.task_id, dict(receipt))
        if reply is not None:
            return dict(reply)
        source = outcome if outcome is not None else receipt
        return {'result': source['result'], 'code': source.get('code', 0)}
    return fake


class HostedUnavailableTests(unittest.TestCase):
    def assert_ec2_instruction(self, res, config_path):
        instruction = (res.get('result') or {}).get('instruction')
        self.assertIsInstance(instruction, str)
        # #4203: hosted is chosen in the deployment setting, so the instruction
        # names it and never the old file.
        self.assertEqual(instruction,
                         selfdev_test_backend.switch_to_ec2_instruction(config_path))
        self.assertIn('deployment.json tests.exact_head', instruction)
        self.assertNotIn(str(config_path), instruction)
        self.assertNotIn('github-hosted', instruction)
        self.assertEqual(res.get('next'), instruction)

    def assert_no_instruction(self, res):
        result = res.get('result')
        if isinstance(result, dict):
            self.assertNotIn('instruction', result)
            notice = result.get('owner_notice')
            if isinstance(notice, dict):
                self.assertNotIn('instruction', notice)
        nxt = res.get('next')
        if isinstance(nxt, str):
            self.assertNotIn('"backend"', nxt)

    def test_hosted_unavailable_once_reruns_and_twice_waits_with_ec2_instruction(self):
        for first, second in (('HOSTED_PENDING', 'HOSTED_DISPATCH_UNCONFIRMED'),
                              ('HOSTED_DISPATCH_UNCONFIRMED', 'HOSTED_PENDING'),
                              ('HOSTED_PENDING', 'HOSTED_PENDING')):
            with self.subTest(first=first, second=second), \
                    tempfile.TemporaryDirectory() as tmp:
                cfg = _write_config(tmp, 'github-hosted')
                store = _FakeStore(_base_record())
                calls = []

                # First attempt: could not start or stayed pending; reported, no instruction.
                res1 = _run_advance(store, config_path=cfg,
                                    remote_test=_recording_run(calls, _outcome(first)))
                self.assertEqual(res1['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(res1['codes'], [first])
                self.assertEqual(res1['result']['backend'], 'github-hosted')
                self.assert_no_instruction(res1)

                # The one rerun on the same commit; the second such attempt names
                # the explicit switch back to EC2.
                res2 = _run_advance(store, config_path=cfg,
                                    remote_test=_recording_run(calls, _outcome(second)))
                self.assertEqual(res2['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(res2['codes'], [second])
                self.assertEqual(res2['result']['backend'], 'github-hosted')
                self.assert_ec2_instruction(res2, cfg)

                # Then advance waits: no third run, an Owner notice and the instruction.
                res3 = _run_advance(store, config_path=cfg)
                self.assertEqual(res3['step'], 'WAITING_OWNER')
                self.assertEqual(res3['codes'],
                                 [task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE, 'OWNER_NOTICE'])
                self.assertEqual(res3['result']['owner_notice'], {
                    'task_id': TASK, 'pr': PR_NUMBER, 'head': HEAD,
                    'reason': task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE,
                    'backend': 'github-hosted',
                })
                self.assertEqual(res3['result']['backend'], 'github-hosted')
                self.assert_ec2_instruction(res3, cfg)

                # Nothing switched by itself: both runs were hosted, the setting is unchanged.
                self.assertEqual(calls, [True, True])
                self.assertEqual(selfdev_test_backend.read_backend(cfg), 'github-hosted')

    def test_hosted_wait_decision_from_stored_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}
            with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
                once = _base_record(remote_test_outcomes=[_outcome('HOSTED_PENDING')])
                self.assertEqual(task_advance._pre_review_action(once, _d6(), pr, {}, HEAD),
                                 'RUN_REMOTE_TEST')
                twice = _base_record(remote_test_outcomes=[
                    _outcome('HOSTED_PENDING'), _outcome('HOSTED_DISPATCH_UNCONFIRMED')])
                self.assertEqual(task_advance._pre_review_action(twice, _d6(), pr, {}, HEAD),
                                 'WAITING_OWNER')
                # Another head's attempts do not count.
                other = _base_record(remote_test_outcomes=[
                    _outcome('HOSTED_PENDING', sha='b' * 40),
                    _outcome('HOSTED_PENDING', sha='b' * 40),
                    _outcome('HOSTED_PENDING')])
                self.assertEqual(task_advance._pre_review_action(other, _d6(), pr, {}, HEAD),
                                 'RUN_REMOTE_TEST')

    def test_timeout_then_hosted_unavailable_twice_waits_with_ec2_instruction(self):
        # Review finding F1: an older timeout on the head must not keep advance
        # rerunning once two later hosted attempts could not start or stayed pending.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            store = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('HOSTED_TIMEOUT', result='TIMEOUT')]))
            calls = []

            # The timeout is rerun once; that rerun stays pending (no instruction yet).
            res1 = _run_advance(store, config_path=cfg,
                                remote_test=_recording_run(calls, _outcome('HOSTED_PENDING')))
            self.assertEqual(res1['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res1['codes'], ['HOSTED_PENDING'])
            self.assertEqual(res1['result']['backend'], 'github-hosted')
            self.assert_no_instruction(res1)

            # The one hosted rerun; the second pending attempt names the EC2 switch.
            res2 = _run_advance(store, config_path=cfg,
                                remote_test=_recording_run(calls, _outcome('HOSTED_PENDING')))
            self.assertEqual(res2['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res2['codes'], ['HOSTED_PENDING'])
            self.assert_ec2_instruction(res2, cfg)

            # Then advance waits instead of running again for the older timeout.
            res3 = _run_advance(store, config_path=cfg)
            self.assertEqual(res3['step'], 'WAITING_OWNER')
            self.assertEqual(res3['codes'],
                             [task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE, 'OWNER_NOTICE'])
            self.assertEqual(res3['result']['owner_notice']['reason'],
                             task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE)
            self.assertEqual(res3['result']['owner_notice']['backend'], 'github-hosted')
            self.assert_ec2_instruction(res3, cfg)
            self.assertEqual(calls, [True, True])
            self.assertEqual(selfdev_test_backend.read_backend(cfg), 'github-hosted')

    def test_older_unreachable_or_timeout_does_not_hide_hosted_wait(self):
        pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
                for older in (_outcome('SSH_UNAVAILABLE'),
                              _outcome('HOSTED_TIMEOUT', result='TIMEOUT')):
                    with self.subTest(older=older['code']):
                        once = _base_record(remote_test_outcomes=[
                            older, _outcome('HOSTED_PENDING')])
                        self.assertEqual(
                            task_advance._pre_review_action(once, _d6(), pr, {}, HEAD),
                            'RUN_REMOTE_TEST')
                        twice = _base_record(remote_test_outcomes=[
                            older, _outcome('HOSTED_PENDING'),
                            _outcome('HOSTED_DISPATCH_UNCONFIRMED')])
                        self.assertEqual(
                            task_advance._pre_review_action(twice, _d6(), pr, {}, HEAD),
                            'WAITING_OWNER')

    def test_timeout_receipt_order_decides_hosted_wait(self):
        pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}
        receipt = _receipt('TIMEOUT', actions={'run_id': 5},
                           started_at='2026-12-06T10:00:00Z', ended_at='2026-12-06T10:30:00Z')

        def pending(at):
            return dict(_outcome('HOSTED_PENDING'), at=at)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
                # Both pending attempts ended after the timeout receipt: wait.
                later = _base_record(remote_test_receipts=[receipt], remote_test_outcomes=[
                    pending('2026-12-06T11:00:00Z'), pending('2026-12-06T11:10:00Z')])
                self.assertEqual(task_advance._pre_review_action(later, _d6(), pr, {}, HEAD),
                                 'WAITING_OWNER')
                # The timeout receipt is the latest attempt: the timeout rerun as before.
                earlier = _base_record(remote_test_receipts=[receipt], remote_test_outcomes=[
                    pending('2026-12-06T09:00:00Z'), pending('2026-12-06T09:10:00Z')])
                self.assertEqual(task_advance._pre_review_action(earlier, _d6(), pr, {}, HEAD),
                                 'RUN_REMOTE_TEST')
                # Unstamped outcomes cannot be ordered: the receipt handling applies.
                unstamped = _base_record(remote_test_receipts=[receipt], remote_test_outcomes=[
                    _outcome('HOSTED_PENDING'), _outcome('HOSTED_PENDING')])
                self.assertEqual(
                    task_advance._pre_review_action(unstamped, _d6(), pr, {}, HEAD),
                    'RUN_REMOTE_TEST')

    def test_timeout_receipt_then_hosted_unavailable_results_name_ec2_switch(self):
        # Review finding F1 (repair 2): an older exact-head TIMEOUT receipt must not
        # stand in for a later hosted could-not-start or pending attempt's result.
        receipt = _receipt('TIMEOUT', actions={'run_id': 5},
                           started_at='2026-12-06T10:00:00Z', ended_at='2026-12-06T10:30:00Z')

        def unavailable(code, at):
            return dict(_outcome(code), at=at)

        for first, second in (('HOSTED_PENDING', 'HOSTED_DISPATCH_UNCONFIRMED'),
                              ('HOSTED_DISPATCH_UNCONFIRMED', 'HOSTED_PENDING')):
            with self.subTest(first=first, second=second), \
                    tempfile.TemporaryDirectory() as tmp:
                cfg = _write_config(tmp, 'github-hosted')
                store = _FakeStore(_base_record(remote_test_receipts=[receipt]))
                calls = []

                # The timeout is rerun once; that hosted attempt could not start.
                res1 = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                    calls, unavailable(first, '2026-12-06T11:00:00Z')))
                self.assertEqual(res1['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(res1['codes'], [first])
                self.assertEqual(res1['result']['backend'], 'github-hosted')
                self.assertNotIn('remote_test', res1['result'])
                self.assert_no_instruction(res1)

                # The second such attempt reports itself, not the older receipt,
                # and names the explicit switch back to EC2.
                res2 = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                    calls, unavailable(second, '2026-12-06T11:10:00Z')))
                self.assertEqual(res2['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(res2['codes'], [second])
                self.assertEqual(res2['result']['backend'], 'github-hosted')
                self.assertNotIn('remote_test', res2['result'])
                self.assert_ec2_instruction(res2, cfg)

                # Then advance waits instead of running again for the older timeout.
                res3 = _run_advance(store, config_path=cfg)
                self.assertEqual(res3['step'], 'WAITING_OWNER')
                self.assertEqual(res3['codes'],
                                 [task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE, 'OWNER_NOTICE'])
                self.assert_ec2_instruction(res3, cfg)
                self.assertEqual(calls, [True, True])
                self.assertEqual(selfdev_test_backend.read_backend(cfg), 'github-hosted')

    def test_ec2_selected_after_hosted_wait_runs_ec2_without_waiting(self):
        # After the explicit switch back to EC2, stored hosted attempts do not hold the Task.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'ec2')
            store = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('HOSTED_PENDING'), _outcome('HOSTED_PENDING')]))
            calls = []
            res = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                calls, reply={'result': 'PASS', 'code': 0}))
            self.assertEqual(calls, [False])
            self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
            self.assertNotIn('backend', res['result'])
            self.assert_no_instruction(res)

    def test_no_ec2_instruction_for_hosted_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            store = _FakeStore(_base_record(remote_test_outcomes=[_outcome('HOSTED_PENDING')]))
            receipt = _receipt('FAIL', failure_excerpt='AssertionError', actions={'run_id': 41})
            res = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                [], receipt=receipt, reply={'result': 'FAIL', 'code': 1}))
            self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res['result']['backend'], 'github-hosted')
            self.assertEqual(res['result']['remote_test']['hosted_run_id'], 41)
            self.assert_no_instruction(res)

    def test_no_ec2_instruction_for_hosted_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            store = _FakeStore(_base_record(remote_test_outcomes=[_outcome('HOSTED_PENDING')]))
            res = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                [], _outcome('HOSTED_TIMEOUT', result='TIMEOUT')))
            self.assertEqual(res['codes'], ['HOSTED_TIMEOUT'])
            self.assertEqual(res['result']['backend'], 'github-hosted')
            self.assert_no_instruction(res)

            # Repeated hosted timeouts keep the existing timeout wait, naming the backend.
            wait_store = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('HOSTED_PENDING'),
                _outcome('HOSTED_TIMEOUT', result='TIMEOUT'),
                _outcome('HOSTED_TIMEOUT', result='TIMEOUT'),
            ]))
            waited = _run_advance(wait_store, config_path=cfg)
            self.assertEqual(waited['step'], 'WAITING_OWNER')
            self.assertEqual(waited['codes'], ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])
            self.assertEqual(waited['result']['owner_notice']['reason'], 'REMOTE_TEST_TIMEOUT')
            self.assertEqual(waited['result']['owner_notice']['backend'], 'github-hosted')
            self.assert_no_instruction(waited)

    def test_no_ec2_instruction_for_unknown_or_untrusted_hosted_run(self):
        for code in ('HOSTED_RUN_UNKNOWN', 'HOSTED_RUNNER_UNTRUSTED',
                     'HOSTED_RUN_AMBIGUOUS', 'HOSTED_RUN_UNTRUSTED_MATCH'):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as tmp:
                cfg = _write_config(tmp, 'github-hosted')
                # Two earlier pending attempts are followed by an unknown/untrusted run,
                # so the latest attempt is not an unavailable one.
                store = _FakeStore(_base_record(remote_test_outcomes=[
                    _outcome('HOSTED_PENDING'), _outcome('HOSTED_PENDING'),
                    _outcome(code, result='UNKNOWN')]))
                calls = []
                res = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                    calls, _outcome(code, result='UNKNOWN')))
                self.assertEqual(calls, [True])
                self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(res['codes'], [code])
                self.assertEqual(res['result']['backend'], 'github-hosted')
                self.assert_no_instruction(res)

    def test_no_ec2_instruction_for_head_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            store = _FakeStore(_base_record(
                remote_test_receipts=[_receipt('SHA_MISMATCH', actions={'run_id': 9})],
                remote_test_outcomes=[_outcome('HOSTED_PENDING'), _outcome('HOSTED_PENDING')]))
            res = _run_advance(store, config_path=cfg)
            self.assertEqual(res['step'], 'NEEDS_ATTENTION')
            self.assertEqual(res['codes'], ['REMOTE_TEST_SHA_MISMATCH'])
            self.assert_no_instruction(res)


class AttemptBackendNameTests(unittest.TestCase):
    def test_attempt_backend_names(self):
        name = selfdev_test_backend.attempt_backend
        # Attempts recorded before this change carry no backend: reported as EC2.
        self.assertEqual(name(_outcome('SSH_UNAVAILABLE')), 'ec2')
        self.assertEqual(name(_outcome('REMOTE_BUSY')), 'ec2')
        self.assertEqual(name(_receipt('PASS')), 'ec2')
        self.assertEqual(name(None), 'ec2')
        self.assertEqual(name('not-a-dict'), 'ec2')
        # Hosted marks.
        self.assertEqual(name(_outcome('HOSTED_PENDING')), 'github-hosted')
        self.assertEqual(name(_receipt('PASS', actions={'run_id': 7})), 'github-hosted')
        for bad in ('x', {}, {'run_id': 0}, {'run_id': -1}, {'run_id': True},
                    {'run_id': '7'}, {'run_id': 3.5}):
            with self.subTest(actions=bad):
                self.assertEqual(name(_receipt('PASS', actions=bad)), 'ec2')
        # An explicit known backend is used; an unknown one is ignored.
        self.assertEqual(name({'backend': 'github-hosted'}), 'github-hosted')
        self.assertEqual(name({'backend': 'ec2', 'code': 'HOSTED_PENDING'}), 'ec2')
        self.assertEqual(name({'backend': 'local'}), 'ec2')

    def test_ec2_busy_outcome_reruns_on_ec2_without_a_stop(self):
        # #3657: the busy stop is removed; a file still carrying the former
        # busy-limit key runs the EC2 test again with no switch instruction.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'ec2', ec2_busy_limit=1)
            store = _FakeStore(_base_record(remote_test_outcomes=[_outcome('REMOTE_BUSY')]))
            calls = []
            res = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                calls, reply={'result': 'PASS', 'code': 0}))
            self.assertEqual(calls, [False])
            self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
            self.assertNotIn('REMOTE_TEST_BUSY_LIMIT', res['codes'])
            self.assertNotIn('instruction', res['result'])
            self.assertEqual(selfdev_test_backend.attempt_backend(_outcome('REMOTE_BUSY')),
                             'ec2')

    def test_default_ec2_run_and_wait_results_keep_their_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'absent.json'
            store = _FakeStore(_base_record())
            calls = []
            res = _run_advance(store, config_path=cfg, remote_test=_recording_run(
                calls, reply={'result': 'PASS', 'code': 0}))
            self.assertEqual(calls, [False])
            self.assertEqual(set(res['result']), {'task_id', 'executor_task', 'head'})

            codes, result = task_advance._remote_test_waiting_result(
                TASK, PR_NUMBER, _d6(), 'UNREACHABLE')
            self.assertEqual(codes, ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
            self.assertEqual(set(result), {'owner_notice', 'instruction'})
            self.assertEqual(result['owner_notice'], {
                'task_id': TASK, 'pr': PR_NUMBER, 'head': HEAD,
                'reason': 'REMOTE_TEST_UNREACHABLE'})

    def test_legacy_ec2_attempts_with_hosted_selected_are_reported_as_ec2(self):
        # Legacy EC2 attempts carry no backend: judged as before (unreachable wait,
        # no instruction) and reported as EC2 because the hosted backend is selected.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            store = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('SSH_UNAVAILABLE'), _outcome('SSH_UNAVAILABLE')]))
            res = _run_advance(store, config_path=cfg)
            self.assertEqual(res['step'], 'WAITING_OWNER')
            self.assertEqual(res['codes'], ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
            self.assertEqual(res['result']['owner_notice'], {
                'task_id': TASK, 'pr': PR_NUMBER, 'head': HEAD,
                'reason': 'REMOTE_TEST_UNREACHABLE', 'backend': 'ec2'})
            self.assertEqual(res['result']['backend'], 'ec2')
            self.assertNotIn('instruction', res['result'])

    def test_hosted_repair_limit_failure_stop_names_backend(self):
        # Review finding F2: the repair-limit stop on a hosted FAIL receipt names
        # its backend; on an EC2 FAIL receipt the stop keeps its previous shape.
        for family_used_up in (False, True):
            with self.subTest(family_used_up=family_used_up), \
                    tempfile.TemporaryDirectory() as tmp:
                cfg = _write_config(tmp, 'github-hosted')
                hosted = _FakeStore(_base_record(remote_test_receipts=[
                    _receipt('FAIL', failure_excerpt='AssertionError', actions={'run_id': 41})]))
                res = _run_repair_advance(hosted, config_path=cfg,
                                          family_used_up=family_used_up)
                self.assertEqual(res['step'], 'STOPPED')
                self.assertEqual(res['codes'], ['TEST_FAIL_LIMIT_REACHED'])
                self.assertEqual(res['result']['backend'], 'github-hosted')
                self.assertNotIn('instruction', res['result'])

                ec2_cfg = _write_config(tmp, 'ec2')
                ec2 = _FakeStore(_base_record(remote_test_receipts=[
                    _receipt('FAIL', failure_excerpt='AssertionError')]))
                res_ec2 = _run_repair_advance(ec2, config_path=ec2_cfg,
                                              family_used_up=family_used_up)
                self.assertEqual(res_ec2['step'], 'STOPPED')
                self.assertEqual(res_ec2['codes'], ['TEST_FAIL_LIMIT_REACHED'])
                result = res_ec2.get('result')
                self.assertFalse(isinstance(result, dict) and 'backend' in result)

    def test_with_hosted_failure_backend_keeps_ec2_results(self):
        add = task_advance._with_hosted_failure_backend
        hosted = _receipt('FAIL', actions={'run_id': 41})
        legacy = _receipt('FAIL')
        self.assertIsNone(add(None, legacy))
        self.assertEqual(add({'a': 1}, legacy), {'a': 1})
        self.assertEqual(add(None, hosted), {'backend': 'github-hosted'})
        self.assertEqual(add({'a': 1}, hosted), {'a': 1, 'backend': 'github-hosted'})

    def test_hosted_attempt_named_even_with_ec2_selected(self):
        codes, result = task_advance._remote_test_waiting_result(
            TASK, PR_NUMBER, _d6(), 'TIMEOUT', backend='ec2',
            attempt_backend='github-hosted')
        self.assertEqual(codes, ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])
        self.assertEqual(result['owner_notice']['backend'], 'github-hosted')
        self.assertEqual(result['backend'], 'github-hosted')
        self.assertNotIn('instruction', result)


if __name__ == '__main__':
    unittest.main()
