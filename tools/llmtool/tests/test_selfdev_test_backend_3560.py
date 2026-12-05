"""Issue #3560 slice S1: explicit self-development test backend selection."""

import contextlib
import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox
from llmtool import merge_train_store
from llmtool import remote_test
from llmtool import selfdev_test_backend
from llmtool import task_advance
from llmtool import task_submission_cli
from llmtool.task_store import _json_bytes, external_action_refusal


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
PR_NUMBER = 17
REF = f'refs/pull/{PR_NUMBER}/head'
EXECUTOR_TASK = 'executor-1'


def _base_record(**changes):
    record = {
        'task_id': TASK,
        'run_id': RUN,
        'pm_session_id': 'pm-' + '3' * 32,
        'record_sha256': 'f' * 64,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': ['tools/llmtool/tests/test_selfdev_test_backend_3560.py'],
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


def _run_advance(store, *, config_path):
    runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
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


class SelfdevTestBackendValidationTests(unittest.TestCase):
    def test_absent_config_file_defaults_to_ec2(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_file = Path(tmp) / 'selfdev-test-backend.json'
            backend = selfdev_test_backend.read_backend(missing_file)
            self.assertEqual(backend, selfdev_test_backend.BACKEND_EC2)
            self.assertFalse(selfdev_test_backend.is_hosted_backend(backend))
            self.assertEqual(selfdev_test_backend.backend_label(backend), 'EC2')
            self.assertEqual(
                selfdev_test_backend.backend_label(selfdev_test_backend.BACKEND_GITHUB_HOSTED),
                'GitHub-hosted',
            )
            self.assertIn('"ec2"', selfdev_test_backend.switch_to_ec2_instruction(missing_file))
            setting = selfdev_test_backend.read_setting(missing_file)
            self.assertEqual(setting, {
                'backend': selfdev_test_backend.BACKEND_EC2,
                'ec2_busy_limit': selfdev_test_backend.DEFAULT_EC2_BUSY_LIMIT,
            })

    def test_valid_backends_are_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'selfdev-test-backend.json'
            for value, expected_hosted in (
                (selfdev_test_backend.BACKEND_EC2, False),
                (selfdev_test_backend.BACKEND_GITHUB_HOSTED, True),
            ):
                with self.subTest(backend=value):
                    path.write_text(json.dumps({'backend': value}), encoding='utf-8')
                    got = selfdev_test_backend.read_backend(path)
                    self.assertEqual(got, value)
                    self.assertIs(selfdev_test_backend.is_hosted_backend(got), expected_hosted)
                    setting = selfdev_test_backend.read_setting(path)
                    self.assertEqual(setting, {
                        'backend': value,
                        'ec2_busy_limit': selfdev_test_backend.DEFAULT_EC2_BUSY_LIMIT,
                    })

    def test_valid_ec2_busy_limit_table(self):
        # Issue #3560 slice S1: missing key uses documented default; positive ints are accepted.
        cases = [
            ('missing_key', {'backend': 'ec2'}, selfdev_test_backend.DEFAULT_EC2_BUSY_LIMIT),
            ('limit_one', {'backend': 'ec2', 'ec2_busy_limit': 1}, 1),
            ('limit_five', {'backend': 'github-hosted', 'ec2_busy_limit': 5}, 5),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for name, payload, expected_limit in cases:
                with self.subTest(case=name):
                    path = Path(tmp) / f'{name}.json'
                    path.write_text(json.dumps(payload), encoding='utf-8')
                    setting = selfdev_test_backend.read_setting(path)
                    self.assertEqual(setting['backend'], payload['backend'])
                    self.assertEqual(setting['ec2_busy_limit'], expected_limit)

    def test_invalid_ec2_busy_limit_table_refuses_with_fixed_code(self):
        # Issue #3560 slice S1: null, wrong type, boolean, zero and negative refuse.
        cases = [
            ('null_value', '{"backend": "ec2", "ec2_busy_limit": null}'),
            ('wrong_type_str', '{"backend": "ec2", "ec2_busy_limit": "3"}'),
            ('wrong_type_float', '{"backend": "ec2", "ec2_busy_limit": 2.5}'),
            ('wrong_type_list', '{"backend": "ec2", "ec2_busy_limit": [3]}'),
            ('wrong_type_dict', '{"backend": "ec2", "ec2_busy_limit": {"n": 3}}'),
            ('boolean_true', '{"backend": "ec2", "ec2_busy_limit": true}'),
            ('boolean_false', '{"backend": "ec2", "ec2_busy_limit": false}'),
            ('zero', '{"backend": "ec2", "ec2_busy_limit": 0}'),
            ('negative_one', '{"backend": "ec2", "ec2_busy_limit": -1}'),
            ('negative_large', '{"backend": "ec2", "ec2_busy_limit": -42}'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for name, raw_text in cases:
                with self.subTest(case=name):
                    path = Path(tmp) / f'{name}.json'
                    path.write_text(raw_text, encoding='utf-8')
                    with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                        selfdev_test_backend.read_setting(path)
                    self.assertEqual(
                        ctx.exception.code,
                        selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID,
                    )

                    store = _FakeStore(_base_record())
                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=AssertionError('no test may start on invalid setting'),
                    ):
                        result = _run_advance(store, config_path=path)

                    self.assertEqual(result['step'], 'REFUSED')
                    self.assertEqual(
                        result['codes'],
                        [selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID],
                    )

    def test_invalid_inputs_refuse_with_fixed_code_and_start_no_test(self):
        oversized = '{"backend":"' + ('a' * (selfdev_test_backend.MAX_CONFIG_BYTES + 64)) + '"}'
        cases = [
            ('missing_key', '{}'),
            ('null_value', '{"backend": null}'),
            ('wrong_type_int', '{"backend": 123}'),
            ('wrong_type_list', '{"backend": ["ec2"]}'),
            ('wrong_type_top_array', '["ec2"]'),
            ('unknown_value', '{"backend": "local"}'),
            ('unknown_case', '{"backend": "EC2"}'),
            ('boolean_true', '{"backend": true}'),
            ('boolean_false', '{"backend": false}'),
            ('malformed_json', '{not-json'),
            ('duplicate_key', '{"backend": "ec2", "backend": "ec2"}'),
            ('nan_constant', '{"backend": NaN}'),
            ('extra_key', '{"backend": "ec2", "extra": 1}'),
            ('oversized_input', oversized),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            for name, raw_text in cases:
                with self.subTest(case=name):
                    path = Path(tmp) / f'{name}.json'
                    path.write_text(raw_text, encoding='utf-8')
                    with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                        selfdev_test_backend.read_backend(path)
                    self.assertEqual(
                        ctx.exception.code,
                        selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID,
                    )

                    store = _FakeStore(_base_record())
                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=AssertionError('no test may start on invalid setting'),
                    ):
                        result = _run_advance(store, config_path=path)

                    self.assertEqual(result['step'], 'REFUSED')
                    self.assertEqual(
                        result['codes'],
                        [selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID],
                    )
                    self.assertEqual(store.record['remote_test_outcomes'], [])
                    self.assertEqual(store.record['remote_test_receipts'], [])

    def test_non_regular_or_unowned_file_refuses_with_fixed_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / 'target.json'
            target.write_text('{"backend": "ec2"}', encoding='utf-8')
            symlink_path = root / 'symlink.json'
            symlink_path.symlink_to(target)
            with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                selfdev_test_backend.read_backend(symlink_path)
            self.assertEqual(ctx.exception.code, selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID)

            dir_path = root / 'dir.json'
            dir_path.mkdir()
            with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                selfdev_test_backend.read_backend(dir_path)
            self.assertEqual(ctx.exception.code, selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID)

            fake_stat = SimpleNamespace(
                st_mode=0o100600,
                st_uid=os.getuid() + 1,
                st_size=18,
            )
            with patch.object(Path, 'lstat', return_value=fake_stat):
                with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError) as ctx:
                    selfdev_test_backend.read_backend(target)
                self.assertEqual(
                    ctx.exception.code,
                    selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID,
                )


class TaskAdvanceBackendSelectionTests(unittest.TestCase):
    def test_advance_routes_default_ec2_and_hosted_with_same_head_ref_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            absent_path = Path(tmp) / 'absent.json'
            ec2_path = Path(tmp) / 'ec2.json'
            hosted_path = Path(tmp) / 'hosted.json'
            ec2_path.write_text(json.dumps({'backend': 'ec2'}), encoding='utf-8')
            hosted_path.write_text(json.dumps({'backend': 'github-hosted'}), encoding='utf-8')

            captured_calls = []

            def fake_run_task_remote_test(args, *, store):
                captured_calls.append({
                    'task_id': args.task_id,
                    'executor_task': args.executor_task,
                    'sha': args.sha,
                    'ref': args.ref,
                    'pr': args.pr,
                    'hosted': bool(getattr(args, 'hosted', False)),
                })
                return {'result': 'PASS', 'code': 0}

            for label, cfg_path, expected_hosted in (
                ('default_absent', absent_path, False),
                ('explicit_ec2', ec2_path, False),
                ('github_hosted', hosted_path, True),
            ):
                with self.subTest(mode=label):
                    captured_calls.clear()
                    store = _FakeStore(_base_record())
                    with patch.object(
                        task_submission_cli,
                        'run_task_remote_test',
                        side_effect=fake_run_task_remote_test,
                    ):
                        result = _run_advance(store, config_path=cfg_path)

                    self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
                    self.assertEqual(len(captured_calls), 1)
                    self.assertEqual(
                        captured_calls[0],
                        {
                            'task_id': TASK,
                            'executor_task': EXECUTOR_TASK,
                            'sha': HEAD,
                            'ref': REF,
                            'pr': PR_NUMBER,
                            'hosted': expected_hosted,
                        },
                    )

    def test_advance_hosted_setting_reaches_hosted_runner_and_records_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            hosted_path = Path(tmp) / 'hosted.json'
            hosted_path.write_text(json.dumps({'backend': 'github-hosted'}), encoding='utf-8')

            store = _FakeStore(_base_record())
            hosted_calls = []

            def fake_run_hosted(hosted_store, task_id, _task, *, executor_task, sha, ref,
                                modules, **_kwargs):
                hosted_calls.append((task_id, executor_task, sha, ref, modules))
                receipt = {
                    'result': 'PASS',
                    'exit_code': 0,
                    'source_sha': sha,
                    'tree': 'c' * 40,
                    'fetch_head': sha,
                    'modules': list(modules),
                    'identity': {'uid': 1001},
                    'started_at': '2026-12-05T00:00:00Z',
                    'ended_at': '2026-12-05T00:00:01Z',
                    'elapsed_s': 1.0,
                    'ran_total': 1,
                    'final': ['OK'],
                    'failures': [],
                    'log_bytes': 0,
                    'log_sha256': 'd' * 64,
                    'remote_log_path': None,
                    'task_id': task_id,
                    'run_id': RUN,
                    'executor_task': executor_task,
                    'actions': {'run_id': 99},
                }
                receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
                hosted_store.append_remote_test_receipt(task_id, receipt)
                return receipt

            with patch.object(remote_test, 'read_d6_registration',
                              return_value=SimpleNamespace(result_sha=HEAD)), \
                 patch.object(remote_test, '_github_get',
                              return_value={'number': PR_NUMBER, 'head': {'sha': HEAD}}), \
                 patch.object(remote_test, '_config',
                              side_effect=AssertionError('EC2 _config must not be called')), \
                 patch.object(remote_test, '_run_hosted', side_effect=fake_run_hosted):
                result = _run_advance(store, config_path=hosted_path)

            self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(len(hosted_calls), 1)
            self.assertEqual(
                hosted_calls[0][:4],
                (TASK, EXECUTOR_TASK, HEAD, REF),
            )
            self.assertEqual(len(store.record['remote_test_receipts']), 1)
            self.assertEqual(
                task_advance.decide(store.record, _d6(), {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}, {}),
                'DISPATCH_REVIEW',
            )


if __name__ == '__main__':
    unittest.main()
