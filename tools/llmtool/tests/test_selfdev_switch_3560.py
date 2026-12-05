"""Issue #3560 slice S1 (R1, R3): EC2 unreachable/busy stop and explicit switch instruction."""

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
OTHER_HEAD = 'b' * 40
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
            'read_paths': ['tools/llmtool/tests/test_selfdev_switch_3560.py'],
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


def _outcome(code, *, sha=HEAD, result='UNAVAILABLE', executor_task=EXECUTOR_TASK):
    return {
        'executor_task': executor_task,
        'sha': sha,
        'result': result,
        'code': code,
    }


def _receipt(result_value, *, sha=HEAD, **changes):
    value = {
        'task_id': TASK,
        'run_id': RUN,
        'executor_task': EXECUTOR_TASK,
        'source_sha': sha,
        'result': result_value,
        'modules': ['test_selfdev_switch_3560'],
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


def _run_advance(store, *, config_path, head=HEAD, repair_review_call=None):
    runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6(head)), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
         redirect_stdout(io.StringIO()):
        return task_advance.advance(
            task_id=TASK,
            store=store,
            pr_number=PR_NUMBER,
            cwd='/repo/task',
            github_get=_github(head),
            publish_git_runner=runner,
            publish_gh_runner=runner,
            merge_gh_runner=runner,
            repair_review_call=repair_review_call,
        )


def _assert_has_switch_instruction(testcase, advance_result, config_path):
    instruction = (advance_result.get('result') or {}).get('instruction', '')
    testcase.assertIn('github-hosted', instruction)
    testcase.assertIn(str(config_path), instruction)
    testcase.assertEqual(advance_result.get('next'), instruction)


def _assert_no_switch_instruction(testcase, advance_result):
    result_dict = advance_result.get('result')
    if isinstance(result_dict, dict):
        testcase.assertNotIn('instruction', result_dict)
    next_val = advance_result.get('next')
    if isinstance(next_val, str):
        testcase.assertNotIn('github-hosted', next_val)


class SelfdevSwitch3560Tests(unittest.TestCase):
    def test_ec2_unreachable_run_keeps_code_and_carries_switch_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            for code in ('SSH_UNAVAILABLE', 'SSH_FAILED'):
                with self.subTest(code=code):
                    store = _FakeStore(_base_record())

                    def fake_remote_test(args, *, store):
                        store.append_remote_test_outcome(
                            args.task_id, _outcome(code, sha=args.sha))
                        return {'result': 'UNAVAILABLE', 'code': code}

                    with patch.object(task_submission_cli, 'run_task_remote_test',
                                      side_effect=fake_remote_test):
                        res = _run_advance(store, config_path=cfg_path)

                    self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
                    self.assertEqual(res['codes'], [code])
                    _assert_has_switch_instruction(self, res, cfg_path)

    def test_ec2_repeated_unreachable_wait_keeps_codes_and_carries_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            record = _base_record(remote_test_outcomes=[
                _outcome('SSH_UNAVAILABLE'),
                _outcome('SSH_UNAVAILABLE'),
            ])
            store = _FakeStore(record)
            with patch.object(
                task_submission_cli,
                'run_task_remote_test',
                side_effect=AssertionError('must not run on second unreachable'),
            ):
                res = _run_advance(store, config_path=cfg_path)

            self.assertEqual(res['step'], 'WAITING_OWNER')
            self.assertEqual(res['codes'], ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
            # Issue #3560: owner_notice now also names the backend that ran the attempt.
            self.assertEqual(res['result']['owner_notice'], {
                'task_id': TASK,
                'pr': PR_NUMBER,
                'head': HEAD,
                'reason': 'REMOTE_TEST_UNREACHABLE',
                'backend': 'EC2',
            })
            _assert_has_switch_instruction(self, res, cfg_path)

    def test_no_switch_instruction_on_failure_timeout_or_head_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'

            # 1. Test failure (RUN_REMOTE_TEST returning FAIL receipt)
            store_fail = _FakeStore(_base_record())

            def fake_fail(args, *, store):
                store.append_remote_test_receipt(
                    args.task_id,
                    _receipt('FAIL', sha=args.sha, failure_excerpt='AssertionError'),
                )
                return {'result': 'FAIL', 'code': 1}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_fail):
                res_fail = _run_advance(store_fail, config_path=cfg_path)
            _assert_no_switch_instruction(self, res_fail)

            # 2. Timeout during RUN_REMOTE_TEST
            store_timeout_run = _FakeStore(_base_record())

            def fake_timeout(args, *, store):
                store.append_remote_test_outcome(
                    args.task_id,
                    _outcome('SSH_TIMEOUT', sha=args.sha, result='TIMEOUT'),
                )
                return {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_timeout):
                res_timeout_run = _run_advance(store_timeout_run, config_path=cfg_path)
            self.assertEqual(res_timeout_run['codes'], ['SSH_TIMEOUT'])
            _assert_no_switch_instruction(self, res_timeout_run)

            # 3. Repeated timeout -> WAITING_OWNER
            store_timeout_wait = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('SSH_TIMEOUT', result='TIMEOUT'),
                _outcome('SSH_TIMEOUT', result='TIMEOUT'),
            ]))
            res_timeout_wait = _run_advance(store_timeout_wait, config_path=cfg_path)
            self.assertEqual(res_timeout_wait['step'], 'WAITING_OWNER')
            self.assertEqual(res_timeout_wait['codes'], ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])
            _assert_no_switch_instruction(self, res_timeout_wait)

            # 4. Head mismatch (SHA_MISMATCH)
            store_mismatch = _FakeStore(_base_record(remote_test_receipts=[
                _receipt('SHA_MISMATCH'),
            ]))
            res_mismatch = _run_advance(store_mismatch, config_path=cfg_path)
            self.assertEqual(res_mismatch['step'], 'NEEDS_ATTENTION')
            self.assertEqual(res_mismatch['codes'], ['REMOTE_TEST_SHA_MISMATCH'])
            _assert_no_switch_instruction(self, res_mismatch)

    def test_ec2_busy_below_bound_retries_as_before_without_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            cfg_path.write_text(json.dumps({'backend': 'ec2', 'ec2_busy_limit': 3}),
                                encoding='utf-8')
            record = _base_record(remote_test_outcomes=[
                _outcome('REMOTE_BUSY'),
            ])
            store = _FakeStore(record)
            calls = []

            def fake_busy(args, *, store):
                calls.append(args.sha)
                store.append_remote_test_outcome(
                    args.task_id, _outcome('REMOTE_BUSY', sha=args.sha))
                return {'result': 'UNAVAILABLE', 'code': 'REMOTE_BUSY'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_busy):
                res = _run_advance(store, config_path=cfg_path)

            self.assertEqual(calls, [HEAD])
            self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res['codes'], ['REMOTE_BUSY'])
            _assert_no_switch_instruction(self, res)

    def test_ec2_busy_reaching_bound_stops_with_fixed_code_and_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            cfg_path.write_text(json.dumps({'backend': 'ec2', 'ec2_busy_limit': 2}),
                                encoding='utf-8')

            # Already at bound: stops without calling run_task_remote_test
            store_at_bound = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('REMOTE_BUSY'),
                _outcome('REMOTE_BUSY'),
            ]))
            with patch.object(
                task_submission_cli,
                'run_task_remote_test',
                side_effect=AssertionError('must not retry once busy bound is reached'),
            ):
                res = _run_advance(store_at_bound, config_path=cfg_path)

            self.assertEqual(res['step'], 'STOPPED')
            self.assertEqual(res['codes'], [task_advance.REMOTE_TEST_BUSY_LIMIT])
            self.assertEqual(res['result']['busy_count'], 2)
            self.assertEqual(res['result']['busy_limit'], 2)
            _assert_has_switch_instruction(self, res, cfg_path)

            # Reaching the bound on the 2nd attempt during RUN_REMOTE_TEST
            store_hitting = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('REMOTE_BUSY'),
            ]))

            def fake_busy(args, *, store):
                store.append_remote_test_outcome(
                    args.task_id, _outcome('REMOTE_BUSY', sha=args.sha))
                return {'result': 'UNAVAILABLE', 'code': 'REMOTE_BUSY'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_busy):
                res2 = _run_advance(store_hitting, config_path=cfg_path)

            self.assertEqual(res2['step'], 'STOPPED')
            self.assertEqual(res2['codes'], [task_advance.REMOTE_TEST_BUSY_LIMIT])
            _assert_has_switch_instruction(self, res2, cfg_path)

    def test_head_change_and_non_consecutive_outcomes_reset_busy_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            cfg_path.write_text(json.dumps({'backend': 'ec2', 'ec2_busy_limit': 2}),
                                encoding='utf-8')

            # HEAD has 2 consecutive busy outcomes, OTHER_HEAD has 0 -> runs test for OTHER_HEAD
            record_other_head = _base_record(
                remote_test_outcomes=[
                    _outcome('REMOTE_BUSY', sha=HEAD),
                    _outcome('REMOTE_BUSY', sha=HEAD),
                ],
                published_pr={'pr': PR_NUMBER, 'head_sha': OTHER_HEAD},
            )
            store_other = _FakeStore(record_other_head)
            calls = []

            def fake_pass(args, *, store):
                calls.append(args.sha)
                return {'result': 'PASS', 'code': 0}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_pass):
                res = _run_advance(store_other, config_path=cfg_path, head=OTHER_HEAD)

            self.assertEqual(calls, [OTHER_HEAD])
            self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
            _assert_no_switch_instruction(self, res)

            # Non-consecutive: [REMOTE_BUSY, TIMEOUT, REMOTE_BUSY] -> consecutive count is 1 < 2
            store_non_consec = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('REMOTE_BUSY'),
                _outcome('SSH_TIMEOUT', result='TIMEOUT'),
                _outcome('REMOTE_BUSY'),
            ]))
            calls.clear()
            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_pass):
                res_nc = _run_advance(store_non_consec, config_path=cfg_path)

            self.assertEqual(calls, [HEAD])
            self.assertEqual(res_nc['step'], 'RUN_REMOTE_TEST')

    def test_github_hosted_keeps_existing_handling_and_no_automatic_failover(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            cfg_path.write_text(
                json.dumps({'backend': 'github-hosted', 'ec2_busy_limit': 2}),
                encoding='utf-8',
            )

            # Even with prior busy outcomes, hosted backend runs hosted without busy stop
            store = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('REMOTE_BUSY'),
                _outcome('REMOTE_BUSY'),
            ]))
            hosted_flags = []

            def fake_hosted(args, *, store):
                hosted_flags.append(bool(getattr(args, 'hosted', False)))
                return {'result': 'UNAVAILABLE', 'code': 'HOSTED_PENDING'}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_hosted):
                res = _run_advance(store, config_path=cfg_path)

            self.assertEqual(hosted_flags, [True])
            self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res['codes'], ['HOSTED_PENDING'])
            # Issue #3560: hosted unavailable now carries the explicit switch-to-EC2 instruction.
            instruction = res['result'].get('instruction', '')
            self.assertIn('"ec2"', instruction)
            self.assertNotIn('github-hosted', instruction)

            # Issue #3560: prior EC2 unreachable outcomes do not block github-hosted
            # when explicitly selected, and repeated hosted unavailables do not emit
            # a switch-to-hosted instruction.
            store_ec2_unreach = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('SSH_UNAVAILABLE'),
                _outcome('SSH_UNAVAILABLE'),
            ]))
            hosted_flags.clear()
            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_hosted):
                res_switched = _run_advance(store_ec2_unreach, config_path=cfg_path)
            self.assertEqual(hosted_flags, [True])
            self.assertEqual(res_switched['step'], 'RUN_REMOTE_TEST')

            store_hosted_unreach = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('HOSTED_PENDING'),
                _outcome('HOSTED_PENDING'),
            ]))
            res_unreach = _run_advance(store_hosted_unreach, config_path=cfg_path)
            self.assertEqual(res_unreach['step'], 'WAITING_OWNER')
            self.assertEqual(res_unreach['codes'], ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
            # Issue #3560: repeated hosted unavailables emit the explicit
            # switch-to-EC2 instruction (never a switch-to-hosted instruction).
            unreach_instruction = res_unreach['result'].get('instruction', '')
            self.assertIn('"ec2"', unreach_instruction)
            self.assertIn(str(cfg_path), unreach_instruction)
            self.assertNotIn('github-hosted', unreach_instruction)
            self.assertEqual(res_unreach.get('next'), unreach_instruction)


if __name__ == '__main__':
    unittest.main()
