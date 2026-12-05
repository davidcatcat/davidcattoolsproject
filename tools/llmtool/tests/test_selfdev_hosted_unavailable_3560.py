"""Issue #3560 slice S1 (R1, R3): hosted unavailable stop and backend naming."""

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


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
PR_NUMBER = 17
EXECUTOR_TASK = 'executor-1'


def _base_record(**changes):
    record = {
        'task_id': TASK,
        'run_id': RUN,
        'pm_session_id': 'pm-' + '3' * 32,
        'record_sha256': 'f' * 64,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': ['tools/llmtool/tests/test_selfdev_hosted_unavailable_3560.py'],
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


def _d6(head=HEAD):
    return {
        'root': '/repo/task',
        'task_id': EXECUTOR_TASK,
        'result_head': head,
        'recorded_result_head': head,
        'registered_result_head': head,
        'dirty': False,
    }


def _github(head=HEAD):
    runs = [{'id': 1, 'head_sha': head, 'name': 'check (Linux 3.14)',
             'status': 'completed', 'conclusion': 'success'}]
    pr = {
        'number': PR_NUMBER,
        'head': {'sha': head},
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


def _outcome(code=None, *, sha=HEAD, result='UNAVAILABLE', executor_task=EXECUTOR_TASK, **extra):
    value = {
        'executor_task': executor_task,
        'sha': sha,
        'result': result,
    }
    if code is not None:
        value['code'] = code
    value.update(extra)
    return value


def _receipt(result_value, *, sha=HEAD, hosted_run_id=None, **changes):
    value = {
        'task_id': TASK,
        'run_id': RUN,
        'executor_task': EXECUTOR_TASK,
        'source_sha': sha,
        'result': result_value,
        'modules': ['test_selfdev_hosted_unavailable_3560'],
        'ran_total': 1,
        'elapsed_s': 1.0,
    }
    if hosted_run_id is not None:
        value['actions'] = {'run_id': hosted_run_id}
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


def _run_advance(store, *, config_path, head=HEAD, plan=False):
    runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
    fn = task_advance.plan_advance if plan else task_advance.advance
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6(head)), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
         redirect_stdout(io.StringIO()):
        return fn(
            task_id=TASK,
            store=store,
            pr_number=PR_NUMBER,
            cwd='/repo/task',
            github_get=_github(head),
            publish_git_runner=runner,
            publish_gh_runner=runner,
            merge_gh_runner=runner,
        )


def _write_backend(cfg_path, backend, **extra):
    payload = {'backend': backend}
    payload.update(extra)
    cfg_path.write_text(json.dumps(payload), encoding='utf-8')


def _assert_has_ec2_instruction(testcase, advance_result, config_path):
    instruction = (advance_result.get('result') or {}).get('instruction', '')
    testcase.assertIn('"ec2"', instruction)
    testcase.assertIn(str(config_path), instruction)
    testcase.assertEqual(advance_result.get('next'), instruction)


def _assert_no_instruction(testcase, advance_result):
    result_dict = advance_result.get('result')
    if isinstance(result_dict, dict):
        testcase.assertNotIn('instruction', result_dict)
    next_val = advance_result.get('next')
    if isinstance(next_val, str):
        testcase.assertNotIn('"ec2"', next_val)
        testcase.assertNotIn('github-hosted', next_val)


class SelfdevHostedUnavailable3560Tests(unittest.TestCase):
    def test_hosted_unavailable_once_reruns_with_ec2_instruction_and_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            _write_backend(cfg_path, 'github-hosted')
            for code in ('HOSTED_DISPATCH_UNCONFIRMED', 'HOSTED_PENDING'):
                with self.subTest(code=code):
                    store = _FakeStore(_base_record())
                    calls = []

                    def fake_hosted(args, *, store):
                        calls.append(bool(getattr(args, 'hosted', False)))
                        store.append_remote_test_outcome(
                            args.task_id, _outcome(code, sha=args.sha))
                        return {'result': 'UNAVAILABLE', 'code': code}

                    with patch.object(task_submission_cli, 'run_task_remote_test',
                                      side_effect=fake_hosted):
                        first = _run_advance(store, config_path=cfg_path)
                        self.assertEqual(first['step'], 'RUN_REMOTE_TEST')
                        self.assertEqual(first['codes'], [code])
                        self.assertEqual(first['result']['backend'], 'GitHub-hosted')
                        _assert_has_ec2_instruction(self, first, cfg_path)

                        # After one unavailable outcome, advance reruns once on hosted.
                        second = _run_advance(store, config_path=cfg_path)
                        self.assertEqual(second['step'], 'RUN_REMOTE_TEST')
                        self.assertEqual(second['codes'], [code])
                        self.assertEqual(second['result']['backend'], 'GitHub-hosted')
                        _assert_has_ec2_instruction(self, second, cfg_path)

                    self.assertEqual(calls, [True, True])
                    self.assertEqual(selfdev_test_backend.read_backend(cfg_path), 'github-hosted')

    def test_hosted_unavailable_twice_stops_waiting_owner_with_ec2_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            _write_backend(cfg_path, 'github-hosted')
            for code in ('HOSTED_DISPATCH_UNCONFIRMED', 'HOSTED_PENDING'):
                with self.subTest(code=code):
                    record = _base_record(remote_test_outcomes=[
                        _outcome(code),
                        _outcome(code),
                    ])
                    store = _FakeStore(record)
                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=AssertionError('must not run after two hosted unavailables'),
                    ):
                        planned = _run_advance(store, config_path=cfg_path, plan=True)
                        res = _run_advance(store, config_path=cfg_path)

                    for out in (planned, res):
                        self.assertEqual(out['step'], 'WAITING_OWNER')
                        self.assertEqual(out['codes'], ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
                        self.assertEqual(out['result']['backend'], 'GitHub-hosted')
                        self.assertEqual(out['result']['owner_notice'], {
                            'task_id': TASK,
                            'pr': PR_NUMBER,
                            'head': HEAD,
                            'reason': 'REMOTE_TEST_UNREACHABLE',
                            'backend': 'GitHub-hosted',
                        })
                        _assert_has_ec2_instruction(self, out, cfg_path)
                    self.assertEqual(selfdev_test_backend.read_backend(cfg_path), 'github-hosted')

    def test_no_ec2_instruction_on_hosted_failure_timeout_unknown_untrusted_or_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            _write_backend(cfg_path, 'github-hosted')

            # 1. Hosted test failure (FAIL receipt)
            store_fail = _FakeStore(_base_record())

            def fake_fail(args, *, store):
                store.append_remote_test_receipt(
                    args.task_id,
                    _receipt('FAIL', sha=args.sha, hosted_run_id=99,
                             failure_excerpt='AssertionError'),
                )
                return {'result': 'FAIL', 'code': 1}

            with patch.object(task_submission_cli, 'run_task_remote_test', side_effect=fake_fail):
                res_fail = _run_advance(store_fail, config_path=cfg_path)
            self.assertEqual(res_fail['result']['backend'], 'GitHub-hosted')
            _assert_no_instruction(self, res_fail)

            # 2. Hosted timeout during RUN_REMOTE_TEST and repeated TIMEOUT -> WAITING_OWNER
            store_timeout = _FakeStore(_base_record())

            def fake_timeout(args, *, store):
                store.append_remote_test_outcome(
                    args.task_id, _outcome('HOSTED_TIMEOUT', sha=args.sha, result='TIMEOUT'))
                return {'result': 'TIMEOUT', 'code': 'HOSTED_TIMEOUT'}

            with patch.object(task_submission_cli, 'run_task_remote_test', side_effect=fake_timeout):
                res_timeout = _run_advance(store_timeout, config_path=cfg_path)
            self.assertEqual(res_timeout['codes'], ['HOSTED_TIMEOUT'])
            self.assertEqual(res_timeout['result']['backend'], 'GitHub-hosted')
            _assert_no_instruction(self, res_timeout)

            store_timeout_wait = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('HOSTED_TIMEOUT', result='TIMEOUT'),
                _outcome('HOSTED_TIMEOUT', result='TIMEOUT'),
            ]))
            res_timeout_wait = _run_advance(store_timeout_wait, config_path=cfg_path)
            self.assertEqual(res_timeout_wait['step'], 'WAITING_OWNER')
            self.assertEqual(res_timeout_wait['codes'], ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])
            self.assertEqual(res_timeout_wait['result']['backend'], 'GitHub-hosted')
            self.assertEqual(res_timeout_wait['result']['owner_notice']['backend'], 'GitHub-hosted')
            _assert_no_instruction(self, res_timeout_wait)

            # 3. Unknown or untrusted hosted run
            for unknown_code in (
                'HOSTED_RUN_UNKNOWN',
                'HOSTED_RUNNER_UNTRUSTED',
                'HOSTED_RUN_AMBIGUOUS',
                'RECEIPT_INVALID',
                'RECEIPT_CONFLICT',
            ):
                with self.subTest(unknown_code=unknown_code):
                    store_unknown = _FakeStore(_base_record())

                    def fake_unknown(args, *, store):
                        store.append_remote_test_outcome(
                            args.task_id,
                            _outcome(unknown_code, sha=args.sha, result='UNKNOWN'),
                        )
                        return {'result': 'UNKNOWN', 'code': unknown_code}

                    with patch.object(task_submission_cli, 'run_task_remote_test',
                                      side_effect=fake_unknown):
                        res_unknown = _run_advance(store_unknown, config_path=cfg_path)
                    self.assertEqual(res_unknown['codes'], [unknown_code])
                    self.assertEqual(res_unknown['result']['backend'], 'GitHub-hosted')
                    _assert_no_instruction(self, res_unknown)

            # 4. Head mismatch (SHA_MISMATCH receipt and RECEIPT_HEAD_MISMATCH denial)
            store_mismatch = _FakeStore(_base_record(remote_test_receipts=[
                _receipt('SHA_MISMATCH', hosted_run_id=101),
            ]))
            res_mismatch = _run_advance(store_mismatch, config_path=cfg_path)
            self.assertEqual(res_mismatch['step'], 'NEEDS_ATTENTION')
            self.assertEqual(res_mismatch['codes'], ['REMOTE_TEST_SHA_MISMATCH'])
            self.assertEqual(res_mismatch['result']['backend'], 'GitHub-hosted')
            _assert_no_instruction(self, res_mismatch)

            store_denied = _FakeStore(_base_record())

            def fake_head_denied(args, *, store):
                return {'result': 'ADMISSION_DENIED', 'code': 'RECEIPT_HEAD_MISMATCH'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_head_denied):
                res_denied = _run_advance(store_denied, config_path=cfg_path)
            self.assertEqual(res_denied['codes'], ['RECEIPT_HEAD_MISMATCH'])
            self.assertEqual(res_denied['result']['backend'], 'GitHub-hosted')
            _assert_no_instruction(self, res_denied)

    def test_backend_name_on_ec2_hosted_and_legacy_attempt_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            ec2_cfg = Path(tmp) / 'ec2.json'
            _write_backend(ec2_cfg, 'ec2', ec2_busy_limit=2)

            # Legacy timeout outcomes without a backend or code field are reported as EC2.
            store_legacy_timeout = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome(result='TIMEOUT'),
                _outcome(result='TIMEOUT'),
            ]))
            res_legacy = _run_advance(store_legacy_timeout, config_path=ec2_cfg)
            self.assertEqual(res_legacy['step'], 'WAITING_OWNER')
            self.assertEqual(res_legacy['codes'], ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])
            self.assertEqual(res_legacy['result']['backend'], 'EC2')
            self.assertEqual(res_legacy['result']['owner_notice']['backend'], 'EC2')

            # Legacy SHA_MISMATCH receipt without actions or backend is reported as EC2.
            store_legacy_receipt = _FakeStore(_base_record(remote_test_receipts=[
                _receipt('SHA_MISMATCH'),
            ]))
            res_legacy_receipt = _run_advance(store_legacy_receipt, config_path=ec2_cfg)
            self.assertEqual(res_legacy_receipt['step'], 'NEEDS_ATTENTION')
            self.assertEqual(res_legacy_receipt['result']['backend'], 'EC2')

            # EC2 busy-limit stop names EC2.
            store_busy = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('REMOTE_BUSY'),
                _outcome('REMOTE_BUSY'),
            ]))
            res_busy = _run_advance(store_busy, config_path=ec2_cfg)
            self.assertEqual(res_busy['step'], 'STOPPED')
            self.assertEqual(res_busy['codes'], [task_advance.REMOTE_TEST_BUSY_LIMIT])
            self.assertEqual(res_busy['result']['backend'], 'EC2')

            # EC2 FAIL run names EC2.
            store_ec2_fail = _FakeStore(_base_record())

            def fake_ec2_fail(args, *, store):
                store.append_remote_test_receipt(
                    args.task_id,
                    _receipt('FAIL', sha=args.sha, failure_excerpt='AssertionError'),
                )
                return {'result': 'FAIL', 'code': 1}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_ec2_fail):
                res_ec2_fail = _run_advance(store_ec2_fail, config_path=ec2_cfg)
            self.assertEqual(res_ec2_fail['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res_ec2_fail['result']['backend'], 'EC2')

            # Issue #3560: EC2 PASS run names EC2 on the step result.
            store_ec2_pass = _FakeStore(_base_record())

            def fake_ec2_pass(args, *, store):
                store.append_remote_test_receipt(
                    args.task_id,
                    _receipt('PASS', sha=args.sha,
                             final=['test_selfdev_hosted_unavailable_3560 ... OK'],
                             failures=[]),
                )
                return {'result': 'PASS', 'code': 0}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_ec2_pass):
                res_ec2_pass = _run_advance(store_ec2_pass, config_path=ec2_cfg)
            self.assertEqual(res_ec2_pass['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res_ec2_pass['result']['remote_test']['result'], 'PASS')
            self.assertEqual(res_ec2_pass['result']['backend'], 'EC2')

            # Issue #3560: GitHub-hosted PASS run names GitHub-hosted on the step result.
            hosted_cfg = Path(tmp) / 'hosted.json'
            _write_backend(hosted_cfg, 'github-hosted')
            store_hosted_pass = _FakeStore(_base_record())

            def fake_hosted_pass(args, *, store):
                store.append_remote_test_receipt(
                    args.task_id,
                    _receipt('PASS', sha=args.sha, hosted_run_id=102,
                             final=['test_selfdev_hosted_unavailable_3560 ... OK'],
                             failures=[]),
                )
                return {'result': 'PASS', 'code': 0}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_hosted_pass):
                res_hosted_pass = _run_advance(store_hosted_pass, config_path=hosted_cfg)
            self.assertEqual(res_hosted_pass['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res_hosted_pass['result']['remote_test']['result'], 'PASS')
            self.assertEqual(res_hosted_pass['result']['backend'], 'GitHub-hosted')

    def test_switching_backend_after_twice_unavailable_starts_selected_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'

            # Two HOSTED_PENDING outcomes stop at WAITING_OWNER on github-hosted;
            # following the instruction to switch to ec2 starts an EC2 attempt.
            _write_backend(cfg_path, 'github-hosted')
            store = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('HOSTED_PENDING'),
                _outcome('HOSTED_PENDING'),
            ]))
            waiting = _run_advance(store, config_path=cfg_path)
            self.assertEqual(waiting['step'], 'WAITING_OWNER')
            _assert_has_ec2_instruction(self, waiting, cfg_path)

            _write_backend(cfg_path, 'ec2')
            planned_ec2 = _run_advance(store, config_path=cfg_path, plan=True)
            self.assertEqual(planned_ec2['step'], 'RUN_REMOTE_TEST')

            ec2_calls = []

            def fake_ec2_unavailable(args, *, store):
                ec2_calls.append(bool(getattr(args, 'hosted', False)))
                store.append_remote_test_outcome(
                    args.task_id, _outcome('SSH_UNAVAILABLE', sha=args.sha))
                return {'result': 'UNAVAILABLE', 'code': 'SSH_UNAVAILABLE'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_ec2_unavailable):
                first_ec2 = _run_advance(store, config_path=cfg_path)
                self.assertEqual(first_ec2['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(first_ec2['codes'], ['SSH_UNAVAILABLE'])
                self.assertEqual(first_ec2['result']['backend'], 'EC2')

                second_ec2 = _run_advance(store, config_path=cfg_path)
                self.assertEqual(second_ec2['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(second_ec2['codes'], ['SSH_UNAVAILABLE'])
                self.assertEqual(second_ec2['result']['backend'], 'EC2')

            self.assertEqual(ec2_calls, [False, False])

            ec2_waiting = _run_advance(store, config_path=cfg_path)
            self.assertEqual(ec2_waiting['step'], 'WAITING_OWNER')
            self.assertEqual(ec2_waiting['result']['backend'], 'EC2')
            self.assertIn('github-hosted', ec2_waiting['result']['instruction'])

            # Switching back to github-hosted after two EC2 unavailables starts hosted.
            _write_backend(cfg_path, 'github-hosted')
            hosted_calls = []

            def fake_hosted_pass(args, *, store):
                hosted_calls.append(bool(getattr(args, 'hosted', False)))
                store.append_remote_test_receipt(
                    args.task_id,
                    _receipt('PASS', sha=args.sha, hosted_run_id=103,
                             final=['test_selfdev_hosted_unavailable_3560 ... OK'],
                             failures=[]),
                )
                return {'result': 'PASS', 'code': 0}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_hosted_pass):
                res_hosted = _run_advance(store, config_path=cfg_path)
            self.assertEqual(hosted_calls, [True])
            self.assertEqual(res_hosted['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res_hosted['result']['remote_test']['result'], 'PASS')
            self.assertEqual(res_hosted['result']['backend'], 'GitHub-hosted')

    def test_hosted_timeout_receipt_then_hosted_unavailable_reruns_then_stops_with_ec2_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            _write_backend(cfg_path, 'github-hosted')
            for use_timestamps in (False, True):
                with self.subTest(use_timestamps=use_timestamps):
                    receipt_extra = ({'ended_at': '2026-12-05T12:00:00Z'}
                                     if use_timestamps else {})
                    store = _FakeStore(_base_record(remote_test_receipts=[
                        _receipt('TIMEOUT', hosted_run_id=99, **receipt_extra),
                    ]))
                    calls = []

                    def fake_hosted_pending(args, *, store):
                        calls.append(bool(getattr(args, 'hosted', False)))
                        outcome = _outcome('HOSTED_PENDING', sha=args.sha)
                        if use_timestamps:
                            outcome['at'] = f'2026-12-05T12:0{len(calls)}:00.000000Z'
                        store.append_remote_test_outcome(args.task_id, outcome)
                        return {'result': 'UNAVAILABLE', 'code': 'HOSTED_PENDING'}

                    with patch.object(task_submission_cli, 'run_task_remote_test',
                                      side_effect=fake_hosted_pending):
                        first = _run_advance(store, config_path=cfg_path)
                        self.assertEqual(first['step'], 'RUN_REMOTE_TEST')
                        self.assertEqual(first['codes'], ['HOSTED_PENDING'])
                        self.assertEqual(first['result']['backend'], 'GitHub-hosted')
                        self.assertNotIn('remote_test', first['result'])
                        _assert_has_ec2_instruction(self, first, cfg_path)

                        # One HOSTED_PENDING after a TIMEOUT receipt still reruns once.
                        planned_rerun = _run_advance(store, config_path=cfg_path, plan=True)
                        self.assertEqual(planned_rerun['step'], 'RUN_REMOTE_TEST')

                        second = _run_advance(store, config_path=cfg_path)
                        self.assertEqual(second['step'], 'RUN_REMOTE_TEST')
                        self.assertEqual(second['codes'], ['HOSTED_PENDING'])
                        self.assertEqual(second['result']['backend'], 'GitHub-hosted')
                        self.assertNotIn('remote_test', second['result'])
                        _assert_has_ec2_instruction(self, second, cfg_path)

                    self.assertEqual(calls, [True, True])

                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=AssertionError('must not run after two hosted unavailables'),
                    ):
                        planned_wait = _run_advance(store, config_path=cfg_path, plan=True)
                        waiting = _run_advance(store, config_path=cfg_path)

                    for out in (planned_wait, waiting):
                        self.assertEqual(out['step'], 'WAITING_OWNER')
                        self.assertEqual(out['codes'], ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
                        self.assertEqual(out['result']['backend'], 'GitHub-hosted')
                        self.assertEqual(out['result']['owner_notice'], {
                            'task_id': TASK,
                            'pr': PR_NUMBER,
                            'head': HEAD,
                            'reason': 'REMOTE_TEST_UNREACHABLE',
                            'backend': 'GitHub-hosted',
                        })
                        _assert_has_ec2_instruction(self, out, cfg_path)

    def test_mixed_backend_timeouts_do_not_combine_and_name_current_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'

            # EC2 TIMEOUT receipt + outcome, then switch to github-hosted:
            # hosted still gets its own rerun-once-then-wait and names GitHub-hosted.
            _write_backend(cfg_path, 'github-hosted')
            store_hosted = _FakeStore(_base_record(
                remote_test_receipts=[_receipt('TIMEOUT')],
                remote_test_outcomes=[_outcome('SSH_TIMEOUT', result='TIMEOUT')],
            ))
            self.assertEqual(
                _run_advance(store_hosted, config_path=cfg_path, plan=True)['step'],
                'RUN_REMOTE_TEST',
            )
            hosted_calls = []

            def fake_hosted_timeout(args, *, store):
                hosted_calls.append(bool(getattr(args, 'hosted', False)))
                store.append_remote_test_outcome(
                    args.task_id,
                    _outcome('HOSTED_TIMEOUT', sha=args.sha, result='TIMEOUT'),
                )
                return {'result': 'TIMEOUT', 'code': 'HOSTED_TIMEOUT'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_hosted_timeout):
                first_hosted = _run_advance(store_hosted, config_path=cfg_path)
                self.assertEqual(first_hosted['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(first_hosted['codes'], ['HOSTED_TIMEOUT'])
                self.assertEqual(first_hosted['result']['backend'], 'GitHub-hosted')
                _assert_no_instruction(self, first_hosted)

                # One hosted timeout must rerun once (EC2 timeouts do not combine).
                self.assertEqual(
                    _run_advance(store_hosted, config_path=cfg_path, plan=True)['step'],
                    'RUN_REMOTE_TEST',
                )
                second_hosted = _run_advance(store_hosted, config_path=cfg_path)
                self.assertEqual(second_hosted['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(second_hosted['codes'], ['HOSTED_TIMEOUT'])
                self.assertEqual(second_hosted['result']['backend'], 'GitHub-hosted')
                _assert_no_instruction(self, second_hosted)

            self.assertEqual(hosted_calls, [True, True])
            waiting_hosted = _run_advance(store_hosted, config_path=cfg_path)
            self.assertEqual(waiting_hosted['step'], 'WAITING_OWNER')
            self.assertEqual(waiting_hosted['codes'], ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])
            self.assertEqual(waiting_hosted['result']['backend'], 'GitHub-hosted')
            self.assertEqual(waiting_hosted['result']['owner_notice']['backend'], 'GitHub-hosted')
            _assert_no_instruction(self, waiting_hosted)

            # Hosted TIMEOUT receipt + outcome, then switch to ec2:
            # EC2 still gets its own rerun-once-then-wait and names EC2.
            _write_backend(cfg_path, 'ec2')
            store_ec2 = _FakeStore(_base_record(
                remote_test_receipts=[_receipt('TIMEOUT', hosted_run_id=104)],
                remote_test_outcomes=[_outcome('HOSTED_TIMEOUT', result='TIMEOUT')],
            ))
            self.assertEqual(
                _run_advance(store_ec2, config_path=cfg_path, plan=True)['step'],
                'RUN_REMOTE_TEST',
            )
            ec2_calls = []

            def fake_ec2_timeout(args, *, store):
                ec2_calls.append(bool(getattr(args, 'hosted', False)))
                store.append_remote_test_outcome(
                    args.task_id,
                    _outcome('SSH_TIMEOUT', sha=args.sha, result='TIMEOUT'),
                )
                return {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_ec2_timeout):
                first_ec2 = _run_advance(store_ec2, config_path=cfg_path)
                self.assertEqual(first_ec2['result']['backend'], 'EC2')
                self.assertEqual(
                    _run_advance(store_ec2, config_path=cfg_path, plan=True)['step'],
                    'RUN_REMOTE_TEST',
                )
                second_ec2 = _run_advance(store_ec2, config_path=cfg_path)
                self.assertEqual(second_ec2['result']['backend'], 'EC2')

            self.assertEqual(ec2_calls, [False, False])
            waiting_ec2 = _run_advance(store_ec2, config_path=cfg_path)
            self.assertEqual(waiting_ec2['step'], 'WAITING_OWNER')
            self.assertEqual(waiting_ec2['codes'], ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])
            self.assertEqual(waiting_ec2['result']['backend'], 'EC2')
            self.assertEqual(waiting_ec2['result']['owner_notice']['backend'], 'EC2')
            _assert_no_instruction(self, waiting_ec2)

    def test_newer_unknown_or_mismatch_stops_prior_hosted_unavailable_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            _write_backend(cfg_path, 'github-hosted')

            barrier_cases = [
                ('HOSTED_RUN_UNKNOWN', 'UNKNOWN', {}),
                ('HOSTED_RUNNER_UNTRUSTED', 'UNKNOWN', {}),
                ('HOSTED_RUN_AMBIGUOUS', 'UNKNOWN', {}),
                ('RECEIPT_INVALID', 'UNKNOWN', {}),
                ('RECEIPT_CONFLICT', 'UNKNOWN', {}),
                ('RECEIPT_HEAD_MISMATCH', 'ADMISSION_DENIED', {}),
                ('RECEIPT_HEAD_MISMATCH', 'ADMISSION_DENIED', {'backend': 'github-hosted'}),
            ]
            for code, result_kind, extra in barrier_cases:
                with self.subTest(code=code, extra=extra):
                    record = _base_record(remote_test_outcomes=[
                        _outcome('HOSTED_PENDING', at='2026-12-05T12:00:00Z'),
                        _outcome('HOSTED_PENDING', at='2026-12-05T12:01:00Z'),
                        _outcome(code, result=result_kind, at='2026-12-05T12:02:00Z', **extra),
                    ])
                    store = _FakeStore(record)

                    # Newer UNKNOWN or head-mismatch must prevent WAITING_OWNER from the
                    # two older HOSTED_PENDING outcomes and allow a fresh RUN_REMOTE_TEST.
                    planned = _run_advance(store, config_path=cfg_path, plan=True)
                    self.assertEqual(planned['step'], 'RUN_REMOTE_TEST')

                    calls = []

                    def fake_pending(args, *, store):
                        calls.append(bool(getattr(args, 'hosted', False)))
                        store.append_remote_test_outcome(
                            args.task_id,
                            _outcome('HOSTED_PENDING', sha=args.sha,
                                     at=f'2026-12-05T12:0{len(calls) + 2}:00Z'),
                        )
                        return {'result': 'UNAVAILABLE', 'code': 'HOSTED_PENDING'}

                    with patch.object(task_submission_cli, 'run_task_remote_test',
                                      side_effect=fake_pending):
                        first = _run_advance(store, config_path=cfg_path)
                        self.assertEqual(first['step'], 'RUN_REMOTE_TEST')
                        self.assertEqual(first['codes'], ['HOSTED_PENDING'])
                        self.assertEqual(first['result']['backend'], 'GitHub-hosted')
                        _assert_has_ec2_instruction(self, first, cfg_path)

                        # Trailing unavailable count after the barrier is 1, so it reruns once.
                        planned_rerun = _run_advance(store, config_path=cfg_path, plan=True)
                        self.assertEqual(planned_rerun['step'], 'RUN_REMOTE_TEST')

                        second = _run_advance(store, config_path=cfg_path)
                        self.assertEqual(second['step'], 'RUN_REMOTE_TEST')
                        self.assertEqual(second['codes'], ['HOSTED_PENDING'])
                        self.assertEqual(second['result']['backend'], 'GitHub-hosted')
                        _assert_has_ec2_instruction(self, second, cfg_path)

                    self.assertEqual(calls, [True, True])
                    waiting = _run_advance(store, config_path=cfg_path)
                    self.assertEqual(waiting['step'], 'WAITING_OWNER')
                    self.assertEqual(waiting['codes'], ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
                    self.assertEqual(waiting['result']['backend'], 'GitHub-hosted')
                    _assert_has_ec2_instruction(self, waiting, cfg_path)

            # A newer UNKNOWN also supersedes an older TIMEOUT receipt.
            store_timeout_then_unknown = _FakeStore(_base_record(
                remote_test_receipts=[
                    _receipt('TIMEOUT', hosted_run_id=105, ended_at='2026-12-05T12:00:00Z'),
                ],
                remote_test_outcomes=[
                    _outcome('HOSTED_PENDING', at='2026-12-05T12:01:00Z'),
                    _outcome('HOSTED_RUN_UNKNOWN', result='UNKNOWN', at='2026-12-05T12:02:00Z'),
                ],
            ))
            planned_after_timeout = _run_advance(
                store_timeout_then_unknown, config_path=cfg_path, plan=True)
            self.assertEqual(planned_after_timeout['step'], 'RUN_REMOTE_TEST')


if __name__ == '__main__':
    unittest.main()
