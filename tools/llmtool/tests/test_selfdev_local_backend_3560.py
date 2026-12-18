"""Issue #3560 slice S2 part B (ruling R5): the local exact-head test backend.

Advance-level tests replace the part A local check
(selfdev_local_check.run_selfdev_local_check) with a stand-in; the receipt is
still built, validated and stored by the real code. The real part A check and
the real local driver run only in TemporaryRepositoryTests, on temporary
repositories built by the test. No network is used.

#4203: advance takes the local place from the deployment setting; the old test
backend file's own validation is tested through the converter's legacy reader.
"""

import contextlib
import copy
import functools
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox
from llmtool import local_check_runner
from llmtool import merge_train_store
from llmtool import remote_test
from llmtool import selfdev_local_check as slc
from llmtool import selfdev_test_backend
from llmtool import task_advance
from llmtool import task_store
from llmtool import task_submission_cli
from llmtool.task_store import _json_bytes, external_action_refusal

try:
    from tests.test_selfdev_test_backend_3560 import write_place_setting
except ImportError:
    from test_selfdev_test_backend_3560 import write_place_setting


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
TREE = 'c' * 40
MAIN_SHA = 'e' * 40
PR_NUMBER = 17
REF = f'refs/pull/{PR_NUMBER}/head'
EXECUTOR_TASK = 'executor-1'
D6_ROOT = '/repo/task'
MODULE = 'test_selfdev_local_backend_3560'
LOCAL_SETTING = {'backend': 'local', 'local_risk_acknowledged': True}
_GIT_PATH = os.pathsep.join(('/usr/bin', '/bin', '/usr/sbin', '/sbin'))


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
        'root': D6_ROOT,
        'task_id': EXECUTOR_TASK,
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
    }


def _pr():
    return {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}


def _github():
    runs = [{'id': 1, 'head_sha': HEAD, 'name': 'check (Linux 3.14)',
             'status': 'completed', 'conclusion': 'success'}]
    pr = dict(_pr(), mergeable=True, labels=[])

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


def _write_setting(directory, payload):
    path = Path(directory) / 'selfdev-test-backend.json'
    text = payload if type(payload) is str else json.dumps(payload)
    path.write_text(text, encoding='utf-8')
    return path


def _outcome(status=local_check_runner.STATUS_EXITED, exit_code=0):
    digest = local_check_runner.StreamDigest(
        sha256='0' * 64, bytes_seen=0, bytes_read=0, bytes_truncated=0)
    return local_check_runner.LocalCheckResult(
        status=status, exit_code=exit_code, duration_seconds=1.25,
        stdout=digest, stderr=digest)


def _summary(result='PASS', *, ran=3, skipped=0, final='OK'):
    failures = [] if result == 'PASS' else [MODULE]
    return {
        'result': result,
        'ran_total': ran,
        'final': [final],
        'failures': failures,
        'module_results': [{'module': MODULE, 'ran': ran, 'skipped': skipped,
                            'final': final}],
        'log_bytes': 120,
        'log_sha256': 'b' * 64,
    }


def _standin(calls, *, summary=None, status=local_check_runner.STATUS_EXITED,
             exit_code=0, refusal=None):
    """A stand-in for part A: no export and no process, the real summary read."""
    def check(repository, commit, argv, *, timeout_seconds, max_output_bytes,
              runner, **extra):
        calls.append({'repository': repository, 'commit': commit, 'argv': list(argv),
                      'timeout_seconds': timeout_seconds, 'extra': extra})
        if refusal is not None:
            raise slc.SelfdevLocalCheckError(refusal)
        with tempfile.TemporaryDirectory() as scratch:
            if summary is not None:
                Path(scratch, remote_test._LOCAL_SUMMARY_NAME).write_text(
                    json.dumps(summary), encoding='utf-8')
            with patch.object(local_check_runner, 'run_local_check',
                              return_value=_outcome(status, exit_code)):
                result = runner(list(argv), scratch, timeout_seconds,
                                max_output_bytes, {'TMPDIR': scratch})
        return slc.SelfdevLocalCheckResult(backend='local', commit=commit, outcome=result)
    return check


def _run_advance(store, *, config_path, check, comments=None):
    def gh_runner(_root, args):
        if comments is not None and args[:2] == ['pr', 'comment']:
            comments.append(args[-1])
        return SimpleNamespace(returncode=0, stdout=b'')

    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
         patch.object(remote_test, 'read_d6_registration',
                      return_value=SimpleNamespace(result_sha=HEAD, root=D6_ROOT)), \
         patch.object(remote_test, '_github_get',
                      return_value={'number': PR_NUMBER, 'head': {'sha': HEAD}}), \
         patch.object(remote_test, '_select_host',
                      side_effect=AssertionError('EC2 config must not be read')), \
         patch.object(remote_test, '_run_hosted',
                      side_effect=AssertionError('hosted must not run')), \
         patch.object(remote_test, '_local_test_timeouts', return_value=(300, 900)), \
         patch.object(remote_test, '_local_tree', return_value=TREE), \
         patch.object(remote_test, 'record_remote_test_event', return_value={}), \
         patch.object(remote_test, 'record_remote_test_outcome_event',
                      return_value={'event_id': 'e' * 32}), \
         patch.object(slc, 'run_selfdev_local_check', side_effect=check), \
         patch.object(task_submission_cli, 'run_task_remote_test',
                      side_effect=AssertionError('the CLI adapter runs EC2 or hosted only')), \
         redirect_stdout(io.StringIO()):
        return task_advance.advance(
            task_id=TASK,
            store=store,
            pr_number=PR_NUMBER,
            cwd=D6_ROOT,
            github_get=_github(),
            publish_git_runner=gh_runner,
            publish_gh_runner=gh_runner,
            merge_gh_runner=gh_runner,
        )


class LocalSettingTests(unittest.TestCase):
    def test_local_without_acknowledgement_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_setting(tmp, {'backend': 'local'})
            with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                selfdev_test_backend.read_legacy_setting(path)
            self.assertEqual(ctx.exception.code,
                             selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID)

    def test_local_with_acknowledgement_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_setting(tmp, LOCAL_SETTING)
            self.assertEqual(selfdev_test_backend.read_legacy_setting(path), {
                'backend': 'local',
                'local_risk_acknowledged': True,
            })
            # #3657: the former busy-limit key has no effect next to local.
            legacy = _write_setting(tmp, dict(LOCAL_SETTING, ec2_busy_limit=2))
            self.assertEqual(selfdev_test_backend.read_legacy_setting(legacy), {
                'backend': 'local',
                'local_risk_acknowledged': True,
            })
            # #4203: outside the converter, local is chosen in the deployment setting.
            (Path(tmp) / 'paired').mkdir()
            paired = write_place_setting(Path(tmp) / 'paired', 'local')
            self.assertEqual(selfdev_test_backend.read_setting(paired), {
                'backend': 'local',
                'local_risk_acknowledged': True,
            })
            self.assertEqual(selfdev_test_backend.read_backend(paired), 'local')
            self.assertTrue(selfdev_test_backend.is_local_backend('local'))
            self.assertFalse(selfdev_test_backend.is_hosted_backend('local'))

    def test_acknowledgement_with_any_other_value_refuses(self):
        cases = (
            ('false', '{"backend": "local", "local_risk_acknowledged": false}'),
            ('string', '{"backend": "local", "local_risk_acknowledged": "true"}'),
            ('one', '{"backend": "local", "local_risk_acknowledged": 1}'),
            ('null', '{"backend": "local", "local_risk_acknowledged": null}'),
            ('list', '{"backend": "local", "local_risk_acknowledged": [true]}'),
            ('with_ec2', '{"backend": "ec2", "local_risk_acknowledged": true}'),
            ('with_hosted',
             '{"backend": "github-hosted", "local_risk_acknowledged": true}'),
            ('duplicate', '{"backend": "local", "local_risk_acknowledged": true, '
                          '"local_risk_acknowledged": true}'),
        )
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in cases:
                with self.subTest(case=name):
                    path = _write_setting(tmp, text)
                    with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                        selfdev_test_backend.read_legacy_setting(path)
                    self.assertEqual(ctx.exception.code,
                                     selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID)

    def test_wrong_acknowledgement_refuses_advance_and_runs_nothing(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            # #4203: the local place with a wrong acknowledgement in the
            # deployment setting.
            path = write_place_setting(tmp, 'local')
            deployment = Path(tmp) / 'deployment.json'
            doc = json.loads(deployment.read_text(encoding='utf-8'))
            doc['tests']['local_risk_acknowledged'] = 'yes'
            deployment.write_text(json.dumps(doc), encoding='utf-8')
            store = _FakeStore(_base_record())
            result = _run_advance(store, config_path=path, check=_standin(calls))
        self.assertEqual(result['step'], 'REFUSED')
        self.assertEqual(result['codes'], [selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID])
        self.assertEqual(calls, [])
        self.assertEqual(store.record['remote_test_receipts'], [])
        self.assertEqual(store.record['remote_test_outcomes'], [])

    def test_ec2_default_and_existing_settings_read_as_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            absent = Path(tmp) / 'absent.json'
            self.assertEqual(selfdev_test_backend.read_setting(absent), {'backend': 'ec2'})
            # #3657: a file with the former busy-limit key reads as its backend alone.
            for payload in ({'backend': 'ec2'}, {'backend': 'github-hosted'},
                            {'backend': 'ec2', 'ec2_busy_limit': 5}):
                with self.subTest(payload=payload):
                    path = _write_setting(tmp, payload)
                    # #4203: the old file reads as before in the converter's reader.
                    self.assertEqual(selfdev_test_backend.read_legacy_setting(path), {
                        'backend': payload['backend'],
                    })


class LocalAdvanceTests(unittest.TestCase):
    def setUp(self):
        # #4203: local is chosen in the deployment setting, which stays the
        # setting in use for the whole test, so the checks after an advance
        # read the same places.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = write_place_setting(temp.name, 'local')
        setting = patch.object(selfdev_test_backend, 'default_config_path',
                               return_value=self.path)
        setting.start()
        self.addCleanup(setting.stop)

    def _advance(self, check, store=None, comments=None):
        store = store or _FakeStore(_base_record())
        result = _run_advance(store, config_path=self.path, check=check, comments=comments)
        return store, result

    def test_local_pass_records_a_receipt_the_existing_checks_accept(self):
        calls, comments = [], []
        store, result = self._advance(
            _standin(calls, summary=_summary('PASS')), comments=comments)

        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        # The same exact commit and admitted modules, through part A only.
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['repository'], D6_ROOT)
        self.assertEqual(calls[0]['commit'], HEAD)
        self.assertEqual(calls[0]['argv'][:2], [sys.executable, '-I'])
        self.assertEqual(calls[0]['argv'][-1], MODULE)
        self.assertEqual(calls[0]['timeout_seconds'], 900)

        receipts = store.record['remote_test_receipts']
        self.assertEqual(len(receipts), 1)
        receipt = receipts[0]
        self.assertEqual(receipt['result'], 'PASS')
        self.assertEqual(receipt['source_sha'], HEAD)
        self.assertEqual(receipt['fetch_head'], HEAD)
        self.assertEqual(receipt['modules'], [MODULE])
        self.assertIn(set(receipt), task_store._REMOTE_TEST_RECEIPT_SHAPES)
        self.assertNotIn('backend', receipt)
        # The Task store's own receipt validation accepts it.
        task_store._validate_remote_test_receipts(store.record)
        self.assertEqual(selfdev_test_backend.attempt_backend(receipt), 'local')
        self.assertEqual(task_advance._remote_test_status(store.record, _d6())[0], 'PASS')
        self.assertEqual(task_advance.decide(store.record, _d6(), _pr(), {}),
                         'DISPATCH_REVIEW')

        reported = result['result']
        self.assertEqual(reported['backend'], 'local')
        self.assertNotIn('instruction', reported)
        self.assertEqual(reported['remote_test']['backend'], 'local')
        self.assertEqual(reported['remote_test']['result'], 'PASS')
        self.assertEqual(len(comments), 1)
        self.assertIn('local exact-head test', comments[0])
        self.assertNotIn('EC2', comments[0])

    def test_local_pass_counts_exactly_as_an_ec2_pass_with_the_same_content(self):
        store, _ = self._advance(_standin([], summary=_summary('PASS')))
        local = store.record['remote_test_receipts'][0]

        def as_ec2(receipt):
            copy_ = dict(receipt, command_digest='9' * 64)
            copy_.pop('receipt_digest')
            copy_['receipt_digest'] = hashlib.sha256(_json_bytes(copy_)).hexdigest()
            return copy_

        def status(receipt):
            record = _base_record(remote_test_receipts=[receipt])
            return task_advance._remote_test_status(record, _d6())[0]

        ec2 = as_ec2(local)
        self.assertEqual(selfdev_test_backend.attempt_backend(ec2), 'ec2')
        self.assertEqual(status(local), status(ec2))
        self.assertEqual(status(local), 'PASS')
        # Content that does not cover the required module is refused for both.
        for changes in ({'module_results': [{'module': MODULE, 'ran': 0, 'skipped': 0,
                                             'final': 'OK'}], 'ran_total': 0},
                        {'modules': ['test_other_module']}):
            with self.subTest(changes=sorted(changes)):
                weak = dict(local, **changes)
                weak.pop('receipt_digest')
                weak['receipt_digest'] = hashlib.sha256(_json_bytes(weak)).hexdigest()
                self.assertNotEqual(status(weak), 'PASS')
                self.assertEqual(status(weak), status(as_ec2(weak)))

    def test_local_pass_without_coverage_is_not_recorded_as_pass(self):
        store, result = self._advance(_standin(
            [], summary=_summary('PASS', ran=2, skipped=2, final='OK (skipped=2)')))
        self.assertEqual(store.record['remote_test_receipts'], [])
        outcome = store.record['remote_test_outcomes'][-1]
        self.assertEqual((outcome['result'], outcome['code']),
                         ('UNKNOWN', 'SELFDEV_LOCAL_RECEIPT_INVALID'))
        self.assertIn('SELFDEV_LOCAL_RECEIPT_INVALID', result['codes'])
        self.assertEqual(result['result']['backend'], 'local')

    def test_local_fail_records_a_fail_receipt(self):
        store, result = self._advance(_standin(
            [], summary=_summary('FAIL', ran=3, final='FAILED (failures=1)'), exit_code=1))
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual((receipt['result'], receipt['exit_code']), ('FAIL', 1))
        self.assertEqual(receipt['failures'], [MODULE])
        task_store._validate_remote_test_receipts(store.record)
        self.assertEqual(task_advance._remote_test_status(store.record, _d6())[0], 'FAIL')
        self.assertEqual(selfdev_test_backend.attempt_backend(receipt), 'local')
        self.assertEqual(result['result']['backend'], 'local')
        self.assertEqual(result['result']['remote_test']['result'], 'FAIL')
        self.assertNotIn('instruction', result['result'])
        failed = task_advance._with_hosted_failure_backend({'x': 1}, receipt)
        self.assertEqual(failed, {'x': 1, 'backend': 'local'})

    def test_local_fail_repair_details_name_the_local_backend(self):
        # Review F2 (#3560 repair 3): the repair path for a local FAIL receipt
        # names the local backend, never EC2; EC2 and hosted names are unchanged.
        first, _ = self._advance(_standin(
            [], summary=_summary('FAIL', ran=3, final='FAILED (failures=1)'), exit_code=1))
        receipt = first.record['remote_test_receipts'][-1]
        self.assertEqual(selfdev_test_backend.attempt_backend(receipt), 'local')

        repairs = []
        store = _FakeStore(_base_record(remote_test_receipts=[copy.deepcopy(receipt)]))
        runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
        with patch.object(selfdev_test_backend, 'default_config_path',
                          return_value=self.path), \
             patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_same_out_of_write_remote_failure',
                          return_value=None), \
             patch.object(task_advance, '_test_family_used_up', return_value=False), \
             patch.object(merge_train_store, 'find_by_pr', return_value=None), \
             patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
             patch.object(slc, 'run_selfdev_local_check',
                          side_effect=AssertionError('no exact-head test may start here')), \
             patch.object(task_submission_cli, 'run_task_remote_test',
                          side_effect=AssertionError('no exact-head test may start here')), \
             redirect_stdout(io.StringIO()):
            task_advance.advance(
                task_id=TASK, store=store, pr_number=PR_NUMBER, cwd=D6_ROOT,
                github_get=_github(),
                repair_review_call=lambda **kw: repairs.append(kw) or {'repair': 'sent'},
                publish_git_runner=runner, publish_gh_runner=runner,
                merge_gh_runner=runner)
        self.assertEqual(len(repairs), 1)
        details = repairs[0]['remote_test_details']
        self.assertEqual(details['check_name'], 'local exact-head test')
        self.assertIn('backend=local', details['run_identity'])
        self.assertIn(f'executor={EXECUTOR_TASK}', details['run_identity'])
        self.assertNotIn('EC2', details['check_name'] + details['run_identity'])
        self.assertEqual(repairs[0]['remote_test_receipt']['receipt_digest'],
                         receipt['receipt_digest'])

        # The same details builder keeps the EC2 and hosted names as before.
        ec2 = dict(receipt, command_digest='9' * 64)
        self.assertEqual(task_advance._remote_test_failure_details(
            ec2, EXECUTOR_TASK, D6_ROOT)[0]['check_name'], 'EC2 remote-test')
        self.assertNotIn('backend=', task_advance._remote_test_failure_details(
            ec2, EXECUTOR_TASK, D6_ROOT)[0]['run_identity'])
        hosted = dict(ec2, actions={'run_id': 41})
        self.assertEqual(task_advance._remote_test_failure_details(
            hosted, EXECUTOR_TASK, D6_ROOT)[0]['check_name'],
            'remote-test (GitHub-hosted run 41)')
        self.assertEqual(task_advance._remote_test_failure_details(
            None, EXECUTOR_TASK, D6_ROOT)[0]['check_name'], 'EC2 remote-test')

    def test_local_module_timeout_records_a_timeout_receipt(self):
        summary = _summary('TIMEOUT', ran=0, final='NO_FINAL')
        store, result = self._advance(_standin([], summary=summary, exit_code=124))
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual((receipt['result'], receipt['exit_code']), ('TIMEOUT', 124))
        self.assertEqual(task_advance._remote_test_status(store.record, _d6())[0],
                         'TIMEOUT')
        self.assertEqual(result['result']['backend'], 'local')
        self.assertNotIn('instruction', result['result'])

    def test_whole_check_timeout_records_a_timeout_outcome(self):
        store, result = self._advance(_standin(
            [], status=local_check_runner.STATUS_TIMEOUT, exit_code=None))
        self.assertEqual(store.record['remote_test_receipts'], [])
        outcome = store.record['remote_test_outcomes'][-1]
        self.assertEqual((outcome['result'], outcome['code']),
                         ('TIMEOUT', 'SELFDEV_LOCAL_TIMEOUT'))
        self.assertEqual(selfdev_test_backend.attempt_backend(outcome), 'local')
        self.assertEqual(task_advance._remote_test_status(store.record, _d6())[0],
                         'TIMEOUT')
        self.assertIn('SELFDEV_LOCAL_TIMEOUT', result['codes'])
        self.assertEqual(result['result']['backend'], 'local')
        self.assertNotIn('instruction', result['result'])
        self.assertNotIn('remote_test', result['result'])

    def test_part_a_refusals_are_recorded_as_attempts_that_are_not_pass(self):
        # Review F1 (#3560 repair 3): every part A refusal code is covered.
        expected = {
            slc.SELFDEV_LOCAL_INPUT_INVALID: 'ADMISSION_DENIED',
            slc.SELFDEV_LOCAL_REPOSITORY_INVALID: 'ADMISSION_DENIED',
            slc.SELFDEV_LOCAL_RUNNER_FAILED: 'UNKNOWN',
            slc.SELFDEV_LOCAL_INTERNAL: 'UNKNOWN',
            slc.SELFDEV_LOCAL_COMMIT_MISMATCH: 'ADMISSION_DENIED',
            slc.SELFDEV_LOCAL_COMMIT_UNRESOLVED: 'ADMISSION_DENIED',
            slc.SELFDEV_LOCAL_TREE_DIRTY: 'ADMISSION_DENIED',
            slc.SELFDEV_LOCAL_ENV_NOT_ALLOWED: 'ADMISSION_DENIED',
            slc.SELFDEV_LOCAL_TEMP_PLACE_INVALID: 'ADMISSION_DENIED',
            slc.SELFDEV_LOCAL_BUSY: 'UNAVAILABLE',
            slc.SELFDEV_LOCAL_EXPORT_FAILED: 'UNKNOWN',
            slc.SELFDEV_LOCAL_RUNNER_REFUSED: 'UNKNOWN',
            slc.SELFDEV_LOCAL_CLEANUP_FAILED: 'UNKNOWN',
        }
        self.assertEqual(set(expected),
                         {name for name in slc.__all__ if name.startswith('SELFDEV_LOCAL_')})
        for code, result_name in expected.items():
            with self.subTest(code=code):
                calls = []
                store, result = self._advance(_standin(calls, refusal=code))
                self.assertEqual(len(calls), 1)
                self.assertEqual(store.record['remote_test_receipts'], [])
                outcome = store.record['remote_test_outcomes'][-1]
                self.assertEqual((outcome['result'], outcome['code']), (result_name, code))
                self.assertEqual(outcome['sha'], HEAD)
                self.assertEqual(outcome['modules'], [MODULE])
                self.assertEqual(selfdev_test_backend.attempt_backend(outcome), 'local')
                self.assertNotEqual(
                    task_advance._remote_test_status(store.record, _d6())[0], 'PASS')
                self.assertIn(code, result['codes'])
                self.assertEqual(result['result']['backend'], 'local')
                self.assertNotIn('instruction', result['result'])
                self.assertNotIn('remote_test', result['result'])

    def test_refusal_after_an_older_receipt_reports_only_this_attempt(self):
        # One older TIMEOUT receipt on the head: the first repeat reruns.
        first, _ = self._advance(_standin(
            [], summary=_summary('TIMEOUT', ran=0, final='NO_FINAL'), exit_code=124))
        self.assertEqual(len(first.record['remote_test_receipts']), 1)
        calls = []
        store, result = self._advance(
            _standin(calls, refusal=slc.SELFDEV_LOCAL_TREE_DIRTY),
            store=_FakeStore(first.record))
        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(store.record['remote_test_receipts']), 1)
        self.assertNotIn('remote_test', result['result'])
        self.assertIn(slc.SELFDEV_LOCAL_TREE_DIRTY, result['codes'])
        self.assertEqual(result['result']['backend'], 'local')

    def test_repeated_local_timeouts_wait_naming_local_without_switching(self):
        def timed_out(at):
            return {'result': 'TIMEOUT', 'code': 'SELFDEV_LOCAL_TIMEOUT',
                    'executor_task': EXECUTOR_TASK, 'sha': HEAD, 'modules': [MODULE],
                    'at': at}
        record = _base_record(remote_test_outcomes=[
            timed_out('2026-12-06T00:00:00Z'), timed_out('2026-12-06T00:10:00Z')])
        calls = []
        store, result = self._advance(_standin(calls), store=_FakeStore(record))
        self.assertEqual(calls, [])
        self.assertEqual(result['step'], 'WAITING_OWNER')
        self.assertEqual(result['result']['backend'], 'local')
        self.assertEqual(result['result']['owner_notice']['backend'], 'local')
        self.assertNotIn('instruction', result['result'])

    def test_ec2_busy_outcomes_never_stop_a_local_selection(self):
        busy = {'result': 'UNAVAILABLE', 'code': 'REMOTE_BUSY',
                'executor_task': EXECUTOR_TASK, 'sha': HEAD, 'modules': [MODULE],
                'at': '2026-12-06T00:00:00Z'}
        record = _base_record(remote_test_outcomes=[dict(busy) for _ in range(4)])
        calls = []
        _, result = self._advance(_standin(calls, summary=_summary('PASS')),
                                  store=_FakeStore(record))
        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(len(calls), 1)
        self.assertNotIn('instruction', result['result'])


class Ec2DefaultUnchangedTests(unittest.TestCase):
    def test_absent_setting_runs_ec2_and_never_the_local_check(self):
        captured = []

        def fake_cli(args, *, store):
            captured.append((args.sha, args.ref, args.pr, bool(getattr(args, 'hosted', False)),
                             hasattr(args, 'local')))
            return {'result': 'PASS', 'code': 0}

        with tempfile.TemporaryDirectory() as tmp:
            absent = Path(tmp) / 'absent.json'
            store = _FakeStore(_base_record())
            with patch.object(selfdev_test_backend, 'default_config_path',
                              return_value=absent), \
                 patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
                 patch.object(task_advance, '_review_outcomes', return_value=[]), \
                 patch.object(merge_train_store, 'find_by_pr', return_value=None), \
                 patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
                 patch.object(slc, 'run_selfdev_local_check',
                              side_effect=AssertionError('EC2 default must not run locally')), \
                 patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=fake_cli), \
                 redirect_stdout(io.StringIO()):
                runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
                result = task_advance.advance(
                    task_id=TASK, store=store, pr_number=PR_NUMBER, cwd=D6_ROOT,
                    github_get=_github(), publish_git_runner=runner,
                    publish_gh_runner=runner, merge_gh_runner=runner)
        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(captured, [(HEAD, REF, PR_NUMBER, False, False)])
        self.assertNotIn('backend', result['result'])

    def test_receipts_without_the_local_digest_stay_ec2(self):
        receipt = {'source_sha': HEAD, 'modules': [MODULE], 'command_digest': '9' * 64}
        self.assertEqual(selfdev_test_backend.attempt_backend(receipt), 'ec2')
        digest = remote_test.local_command_digest(HEAD, [MODULE])
        self.assertEqual(selfdev_test_backend.attempt_backend(
            dict(receipt, command_digest=digest)), 'local')
        # The digest belongs to its own commit and modules only.
        self.assertEqual(selfdev_test_backend.attempt_backend(
            dict(receipt, command_digest=digest, source_sha='b' * 40)), 'ec2')
        self.assertIsNone(remote_test.local_command_digest('x', [MODULE]))
        self.assertIsNone(remote_test.local_command_digest(HEAD, []))
        self.assertEqual(task_advance._remote_test_waiting_result(
            TASK, PR_NUMBER, _d6(), 'UNREACHABLE', backend='local',
            attempt_backend='ec2')[1].get('instruction'), None)


@unittest.skipIf(shutil.which('git', path=_GIT_PATH) is None, 'git is not installed')
class TemporaryRepositoryTests(unittest.TestCase):
    """The real part A check and the real driver, on a temporary repository."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='llmtool-local-backend-test-')
        self.addCleanup(self._tmp.cleanup)
        base = Path(os.path.realpath(self._tmp.name))
        self.base = base
        self.repo = base / 'repo'
        self.temp_parent = base / 'temp-parent'
        self.git_home = base / 'git-home'
        for directory in (self.repo, self.temp_parent, self.git_home):
            directory.mkdir()
        self._git('init', '--quiet')
        package = self.repo / 'tools' / 'llmtool' / 'llmtool'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text('', encoding='utf-8')
        (self.repo / 'tools' / 'llmtool' / 'tests').mkdir()

    def _git(self, *arguments):
        environment = {
            'PATH': _GIT_PATH,
            'HOME': str(self.git_home),
            'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_AUTHOR_NAME': 'Test',
            'GIT_AUTHOR_EMAIL': 'test@example.invalid',
            'GIT_COMMITTER_NAME': 'Test',
            'GIT_COMMITTER_EMAIL': 'test@example.invalid',
        }
        done = subprocess.run(
            ('git', '-C', str(self.repo)) + arguments, env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            check=True)
        return done.stdout.decode('utf-8')

    def _commit_module(self, body):
        path = self.repo / 'tools' / 'llmtool' / 'tests' / 'test_local_sample.py'
        path.write_text(
            'import unittest\n\n\n'
            'class SampleTests(unittest.TestCase):\n'
            '    def test_sample(self):\n'
            f'        {body}\n', encoding='utf-8')
        self._git('add', '-A')
        self._git('commit', '--quiet', '-m', 'sample')
        return self._git('rev-parse', 'HEAD').strip()

    def _run_local(self, commit, timeouts=(120, 300)):
        record = _base_record()
        store = _FakeStore(record)
        check = functools.partial(slc.run_selfdev_local_check,
                                  temp_parent=str(self.temp_parent))
        with patch.object(remote_test, '_local_test_timeouts', return_value=timeouts), \
             patch.object(remote_test, 'record_remote_test_event', return_value={}), \
             patch.object(remote_test, 'record_remote_test_outcome_event',
                          return_value={'event_id': 'e' * 32}):
            reply = remote_test._run_local(
                store, TASK, store.record, EXECUTOR_TASK, commit, ('test_local_sample',),
                SimpleNamespace(result_sha=commit, root=str(self.repo)), local_check=check)
        return store, reply

    def test_passing_module_records_a_pass_receipt(self):
        commit = self._commit_module('self.assertTrue(True)')
        store, reply = self._run_local(commit)
        self.assertEqual(reply.get('result'), 'PASS', reply)
        self.assertEqual(reply['backend'], 'local')
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual(receipt['source_sha'], commit)
        self.assertEqual(receipt['tree'], self._git('rev-parse', commit + '^{tree}').strip())
        self.assertEqual(receipt['module_results'][0]['ran'], 1)
        self.assertTrue(remote_test.pass_receipt_covers(receipt, ['test_local_sample']))
        self.assertEqual(selfdev_test_backend.attempt_backend(receipt), 'local')
        # Nothing was left in the temporary parent and the repository is unchanged.
        self.assertEqual(os.listdir(self.temp_parent), [])
        self.assertEqual(self._git('status', '--porcelain'), '')

    def test_failing_module_records_a_fail_receipt(self):
        commit = self._commit_module('self.assertTrue(False)')
        store, reply = self._run_local(commit)
        self.assertEqual(reply.get('result'), 'FAIL', reply)
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual(receipt['failures'], ['test_local_sample'])
        self.assertEqual(os.listdir(self.temp_parent), [])

    def test_large_output_is_streamed_and_still_records_a_fail_receipt(self):
        # Review F1 (#3560 repair 1): about 4.5 MB of module output, with long
        # lines (one ending in OK, one unterminated), is streamed through the
        # driver; long lines never become a final line and the FAIL is recorded.
        commit = self._commit_module(
            'out = __import__("sys").stdout; '
            'out.write(("x" * 70000 + "OK\\n") * 60 + "y" * 300000); out.flush(); '
            'self.assertTrue(False)')
        store, reply = self._run_local(commit)
        self.assertEqual(reply.get('result'), 'FAIL', reply)
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual(receipt['failures'], ['test_local_sample'])
        self.assertGreater(receipt['log_bytes'], 4_000_000)
        self.assertEqual(receipt['module_results'][0]['ran'], 1)
        self.assertTrue(receipt['final'][0].startswith('FAILED ('), receipt['final'])
        self.assertEqual(os.listdir(self.temp_parent), [])

    def test_output_past_the_bound_stops_the_module_and_records_a_fail_receipt(self):
        # Review F1 (#3560 repair 1): output past the driver's bound stops the
        # module, which is a failure even though its test would pass.
        driver = remote_test._LOCAL_DRIVER.replace('OUT=16000000', 'OUT=100000')
        self.assertNotEqual(driver, remote_test._LOCAL_DRIVER)
        commit = self._commit_module(
            '__import__("sys").stdout.write("z\\n" * 500000); self.assertTrue(True)')
        with patch.object(remote_test, '_LOCAL_DRIVER', driver):
            store, reply = self._run_local(commit)
        self.assertEqual(reply.get('result'), 'FAIL', reply)
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual(receipt['failures'], ['test_local_sample'])
        self.assertGreater(receipt['log_bytes'], 100000)
        self.assertLessEqual(receipt['log_bytes'], 100000 + 65536)
        self.assertEqual(os.listdir(self.temp_parent), [])

    # Review F1 (#3560 repair 2): every process the module started is stopped
    # with the module. Each sample module starts a long-running child (stdio
    # detached, so it does not hold the driver's pipe open), writes the child's
    # process id to a file outside the check's temporary tree, and then times
    # out, overflows the output bound or passes.

    def _child_module(self, after):
        pid_file = self.base / 'child.pid'
        body = (
            'sp = __import__("subprocess"); '
            'child = sp.Popen([__import__("sys").executable, "-I", "-c", '
            '"import time; time.sleep(120)"], stdin=sp.DEVNULL, '
            'stdout=sp.DEVNULL, stderr=sp.DEVNULL); '
            f'open({str(pid_file)!r}, "w").write(str(child.pid)); ' + after)
        return self._commit_module(body), pid_file

    def _assert_child_stopped(self, pid_file):
        pid = int(pid_file.read_text(encoding='utf-8'))
        deadline = time.monotonic() + 10
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            if time.monotonic() > deadline:
                self.fail('the child process %d started by the module is still running' % pid)
            time.sleep(0.05)

    def test_module_timeout_stops_the_child_the_module_started(self):
        commit, pid_file = self._child_module('__import__("time").sleep(60)')
        store, reply = self._run_local(commit, timeouts=(5, 60))
        self.assertEqual(reply.get('result'), 'TIMEOUT', reply)
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual((receipt['result'], receipt['exit_code']), ('TIMEOUT', 124))
        self._assert_child_stopped(pid_file)
        self.assertEqual(os.listdir(self.temp_parent), [])

    def test_output_overflow_stops_the_child_the_module_started(self):
        driver = remote_test._LOCAL_DRIVER.replace('OUT=16000000', 'OUT=100000')
        self.assertNotEqual(driver, remote_test._LOCAL_DRIVER)
        commit, pid_file = self._child_module(
            '__import__("sys").stdout.write("z\\n" * 500000); '
            '__import__("sys").stdout.flush(); __import__("time").sleep(60)')
        with patch.object(remote_test, '_LOCAL_DRIVER', driver):
            store, reply = self._run_local(commit, timeouts=(30, 60))
        self.assertEqual(reply.get('result'), 'FAIL', reply)
        receipt = store.record['remote_test_receipts'][-1]
        self.assertEqual(receipt['failures'], ['test_local_sample'])
        self._assert_child_stopped(pid_file)
        self.assertEqual(os.listdir(self.temp_parent), [])

    def test_passing_module_still_passes_and_its_leftover_child_is_stopped(self):
        commit, pid_file = self._child_module('self.assertTrue(True)')
        store, reply = self._run_local(commit)
        self.assertEqual(reply.get('result'), 'PASS', reply)
        self._assert_child_stopped(pid_file)
        self.assertEqual(os.listdir(self.temp_parent), [])

    def test_dirty_tree_is_refused_before_anything_runs(self):
        commit = self._commit_module('self.assertTrue(True)')
        (self.repo / 'untracked.txt').write_text('x\n', encoding='utf-8')
        store, reply = self._run_local(commit)
        self.assertEqual((reply['result'], reply['code']),
                         ('ADMISSION_DENIED', slc.SELFDEV_LOCAL_TREE_DIRTY))
        self.assertEqual(store.record['remote_test_receipts'], [])
        self.assertEqual(os.listdir(self.temp_parent), [])


if __name__ == '__main__':
    unittest.main()
