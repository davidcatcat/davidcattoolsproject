"""Issue #3560 slice S1 (R1, R3): EC2 unreachable stop and explicit switch instruction.

Issue #3657: EC2 busy outcomes no longer stop a head; they are handled like a
head with no exact-head result, so the next advance runs the test again.

#4203: the place is the default (EC2) or chosen in the deployment setting, never
in the old test backend file, and the switch instruction names the deployment
setting.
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
    # #4203: the instruction names the deployment setting, never the old file.
    testcase.assertEqual(instruction, selfdev_test_backend.switch_to_hosted_instruction())
    testcase.assertIn('deployment.json tests.exact_head', instruction)
    testcase.assertNotIn(str(config_path), instruction)
    testcase.assertEqual(advance_result.get('next'), instruction)


def _assert_no_switch_instruction(testcase, advance_result):
    result_dict = advance_result.get('result')
    if isinstance(result_dict, dict):
        testcase.assertNotIn('instruction', result_dict)
    next_val = advance_result.get('next')
    if isinstance(next_val, str):
        testcase.assertNotIn('github-hosted', next_val)
        testcase.assertNotEqual(next_val, selfdev_test_backend.switch_to_hosted_instruction())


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
            self.assertEqual(res['result']['owner_notice'], {
                'task_id': TASK,
                'pr': PR_NUMBER,
                'head': HEAD,
                'reason': 'REMOTE_TEST_UNREACHABLE',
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

    def test_ec2_busy_run_records_outcome_and_reports_it_without_a_stop(self):
        # #3657: a busy outcome is recorded and reported as before; the run
        # that just found EC2 busy never stops the head, whatever the count.
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'selfdev-test-backend.json'
            for prior in (0, 1, 2, 9):
                with self.subTest(prior_busy=prior):
                    store = _FakeStore(_base_record(remote_test_outcomes=[
                        _outcome('REMOTE_BUSY') for _ in range(prior)]))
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
                    self.assertEqual(res['result'], {
                        'task_id': TASK, 'executor_task': EXECUTOR_TASK, 'head': HEAD})
                    self.assertEqual(res['next'], 'RUN_REMOTE_TEST')
                    self.assertEqual(len(store.record['remote_test_outcomes']), prior + 1)
                    self.assertEqual(store.record['remote_test_outcomes'][-1],
                                     _outcome('REMOTE_BUSY'))
                    _assert_no_switch_instruction(self, res)

    def test_trailing_ec2_busy_outcomes_get_the_same_test_step_as_no_outcome(self):
        # #3657: one, three or ten trailing busy outcomes on the head, with
        # the EC2 backend selected (absent or explicit setting), give the
        # exact-head test step; the test runs, and its PASS or FAIL is handled
        # exactly as for a head with no outcome.
        with tempfile.TemporaryDirectory() as tmp:
            absent = Path(tmp) / 'absent.json'
            # #4203: EC2 is the default place; no old file chooses it.
            (Path(tmp) / 'ec2').mkdir()
            explicit = write_place_setting(Path(tmp) / 'ec2', 'ec2')

            def run_with(result_value):
                calls = []

                def fake(args, *, store):
                    calls.append((args.sha, bool(getattr(args, 'hosted', False))))
                    changes = ({'failure_excerpt': 'AssertionError'}
                               if result_value == 'FAIL' else {})
                    store.append_remote_test_receipt(
                        args.task_id, _receipt(result_value, sha=args.sha, **changes))
                    return {'result': result_value,
                            'code': 0 if result_value == 'PASS' else 1}
                return calls, fake

            pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open',
                  'merged': False}

            def decide(record, cfg_path):
                with patch.object(selfdev_test_backend, 'default_config_path',
                                  return_value=cfg_path):
                    return task_advance.decide(record, _d6(), pr, {})

            for cfg_path in (absent, explicit):
                for result_value in ('PASS', 'FAIL'):
                    clean_calls, clean_fake = run_with(result_value)
                    clean = _FakeStore(_base_record())
                    self.assertEqual(decide(clean.record, cfg_path), 'RUN_REMOTE_TEST')
                    with patch.object(task_submission_cli, 'run_task_remote_test',
                                      side_effect=clean_fake):
                        clean_res = _run_advance(clean, config_path=cfg_path)
                    self.assertEqual(clean_calls, [(HEAD, False)])
                    self.assertEqual(clean_res['step'], 'RUN_REMOTE_TEST')
                    clean_next = decide(clean.record, cfg_path)
                    if result_value == 'FAIL':
                        # A FAIL receipt moves the head on to the failure handling.
                        self.assertNotEqual(clean_next, 'RUN_REMOTE_TEST')
                    for busy in (1, 3, 10):
                        with self.subTest(config=str(cfg_path), result=result_value,
                                          busy=busy):
                            outcomes = [_outcome('REMOTE_BUSY') for _ in range(busy)]
                            store = _FakeStore(_base_record(
                                remote_test_outcomes=copy.deepcopy(outcomes)))
                            self.assertEqual(decide(store.record, cfg_path),
                                             'RUN_REMOTE_TEST')
                            calls, fake = run_with(result_value)
                            with patch.object(task_submission_cli, 'run_task_remote_test',
                                              side_effect=fake):
                                res = _run_advance(store, config_path=cfg_path)
                            self.assertEqual(calls, [(HEAD, False)])
                            self.assertEqual(res, clean_res)
                            self.assertNotIn('REMOTE_TEST_BUSY_LIMIT', res['codes'])
                            _assert_no_switch_instruction(self, res)
                            # The busy outcomes stay recorded; the receipt is added.
                            self.assertEqual(store.record['remote_test_outcomes'], outcomes)
                            self.assertEqual(store.record['remote_test_receipts'],
                                             clean.record['remote_test_receipts'])
                            # The test result is then handled as before.
                            self.assertEqual(decide(store.record, cfg_path), clean_next)

    def test_plan_gives_the_test_step_for_trailing_ec2_busy_outcomes(self):
        # #3657: the planning step never plans a busy stop either.
        with tempfile.TemporaryDirectory() as tmp:
            # #4203: the default place; the old file is not read.
            cfg_path = write_place_setting(tmp, 'ec2')
            runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')

            def plan(record):
                with patch.object(selfdev_test_backend, 'default_config_path',
                                  return_value=cfg_path), \
                     patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
                     patch.object(task_advance, '_review_outcomes', return_value=[]), \
                     patch.object(merge_train_store, 'find_by_pr', return_value=None), \
                     patch.object(task_submission_cli, 'run_task_remote_test',
                                  side_effect=AssertionError('a plan runs no test')), \
                     redirect_stdout(io.StringIO()):
                    return task_advance.plan_advance(
                        task_id=TASK, store=_FakeStore(record), pr_number=PR_NUMBER,
                        cwd='/repo/task', github_get=_github(),
                        publish_git_runner=runner, publish_gh_runner=runner,
                        merge_gh_runner=runner)

            clean = plan(_base_record())
            self.assertEqual(clean['step'], 'RUN_REMOTE_TEST')
            for busy in (1, 3, 10):
                with self.subTest(busy=busy):
                    planned = plan(_base_record(remote_test_outcomes=[
                        _outcome('REMOTE_BUSY') for _ in range(busy)]))
                    self.assertEqual(planned, clean)
                    self.assertNotIn('REMOTE_TEST_BUSY_LIMIT', planned['codes'])
                    self.assertNotIn('next', planned)

    def test_task_stopped_at_the_former_busy_limit_advances_to_the_test(self):
        # #3657: a record stopped with REMOTE_TEST_BUSY_LIMIT before this change
        # (three trailing busy outcomes, the former default limit, and a settings
        # file with the former key) runs the test on its next advance, with no
        # manual command in between.
        with tempfile.TemporaryDirectory() as tmp:
            # #4203: the default place; the old file is not read.
            cfg_path = write_place_setting(tmp, 'ec2')
            store = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('REMOTE_BUSY'), _outcome('REMOTE_BUSY'), _outcome('REMOTE_BUSY')]))
            calls = []

            def fake_pass(args, *, store):
                calls.append(args.sha)
                return {'result': 'PASS', 'code': 0}

            with patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_pass):
                res = _run_advance(store, config_path=cfg_path)

            self.assertEqual(calls, [HEAD])
            self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
            self.assertNotIn('REMOTE_TEST_BUSY_LIMIT', res['codes'])
            _assert_no_switch_instruction(self, res)

    def test_head_change_and_mixed_outcomes_run_the_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            # #4203: the default place; the old file is not read.
            cfg_path = write_place_setting(tmp, 'ec2')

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

            # Mixed: [REMOTE_BUSY, TIMEOUT, REMOTE_BUSY] -> the test runs on HEAD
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
            # #4203: hosted is chosen in the deployment setting.
            cfg_path = write_place_setting(tmp, 'github-hosted')

            # Even with prior busy outcomes, hosted backend runs hosted with no stop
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
            _assert_no_switch_instruction(self, res)

            # Repeated unreachable outcomes with hosted selected do not emit switch instruction
            store_unreach = _FakeStore(_base_record(remote_test_outcomes=[
                _outcome('SSH_UNAVAILABLE'),
                _outcome('SSH_UNAVAILABLE'),
            ]))
            res_unreach = _run_advance(store_unreach, config_path=cfg_path)
            self.assertEqual(res_unreach['step'], 'WAITING_OWNER')
            self.assertEqual(res_unreach['codes'], ['REMOTE_TEST_UNREACHABLE', 'OWNER_NOTICE'])
            _assert_no_switch_instruction(self, res_unreach)


if __name__ == '__main__':
    unittest.main()
