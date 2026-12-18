"""#3662 P4: a hosted start that is not listed waits with no clock.

Synthetic values only; GitHub calls are injected, no network call is made and
no credential-shaped string is used.
"""

import argparse
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from llmtool import remote_test as rt
from llmtool import selfdev_test_backend
from llmtool import task_advance
from llmtool import task_submission_cli
from llmtool.task_store import TaskStore

try:
    import review_trust_fixture
    import test_remote_test_hosted_finish as finish_fixtures
    from test_selfdev_test_backend_3560 import write_place_setting
    import test_hosted_workflow_disabled_3662 as disabled_fixtures
except ImportError:
    from tests import review_trust_fixture
    from tests import test_remote_test_hosted_finish as finish_fixtures
    from tests.test_selfdev_test_backend_3560 import write_place_setting
    from tests import test_hosted_workflow_disabled_3662 as disabled_fixtures


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


SHA = finish_fixtures.SHA
TASK_ID = finish_fixtures.TASK_ID
RUN_ID = finish_fixtures.RUN_ID
PM_SESSION_ID = finish_fixtures.PM_SESSION_ID
REF = finish_fixtures.REF
MODULES = finish_fixtures.MODULES
EXECUTOR_TASK = finish_fixtures.EXECUTOR_TASK
NONCE = finish_fixtures.NONCE
BASE_TIME = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
PR = {'number': 17, 'head': {'sha': SHA}, 'state': 'open', 'merged': False}
RUNS_PREFIX = 'actions/workflows/llmtool-remote-test.yml/runs'


def _d6():
    return {'result_head': SHA}


def _base_record(outcomes=()):
    return {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'pm_session_id': PM_SESSION_ID,
        'record_sha256': 'f' * 64,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': ['tools/llmtool/tests/test_hosted_start_waits_no_clock_3662.py'],
            'write_paths': [],
        },
        'completion': {
            'executor_task_id': EXECUTOR_TASK,
            'state': 'WAITING_REVIEW',
            'evidence': {
                'common_dir': '/repo/.git',
                'result': {'result_head': SHA},
            },
        },
        'review_dispatch_claim': [],
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_receipts': [],
        'remote_test_outcomes': list(outcomes),
        'published_pr': {'pr': 17, 'head_sha': SHA},
    }


def _write_config(tmp, backend='github-hosted'):
    """#4203: the place in the deployment setting (EC2: the default), in a new
    directory under tmp; the old test backend file is not written."""
    return write_place_setting(tempfile.mkdtemp(dir=tmp), backend)


def _pre_review_action(record, cfg):
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
        return task_advance._pre_review_action(record, _d6(), PR, {}, SHA)


def _waiting_entry(nonce=NONCE):
    return {
        'nonce': nonce,
        'sha': SHA,
        'executor_task': EXECUTOR_TASK,
        'modules': list(MODULES),
        'dispatched_at': '2026-11-09T11:00:00Z',
        'run_id': None,
        'state': 'DISPATCHED',
    }


def _namespace(**changes):
    values = {
        'task_id': TASK_ID,
        'executor_task': EXECUTOR_TASK,
        'sha': SHA,
        'ref': REF,
        'module': list(MODULES),
        'pr': None,
        'hosted': True,
        'abandon_start': True,
    }
    values.update(changes)
    return argparse.Namespace(**values)


class NoClockWaitTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cfg = _write_config(self.temp_dir.name)

    def _store(self, name='tasks'):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        return store

    def test_many_ages_repeat_wait_once_no_count_no_new_request_names_option(self):
        store = self._store('tasks-wait')
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        def fake_get(path):
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith(RUNS_PREFIX):
                return {'total_count': 0, 'workflow_runs': []}
            raise AssertionError(f'Unexpected GET path: {path}')

        for age in (BASE_TIME, BASE_TIME + timedelta(minutes=30),
                    BASE_TIME + timedelta(days=30)):
            result = rt._run_hosted(
                store, TASK_ID, store.get(TASK_ID),
                executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                get=fake_get, post=fake_post, now=age)
            self.assertEqual((result['result'], result['code']),
                             ('UNAVAILABLE', rt.HOSTED_RUN_NOT_LISTED))
            stored = store.get(TASK_ID)
            self.assertEqual([item['code'] for item in stored['remote_test_outcomes']],
                             [rt.HOSTED_RUN_NOT_LISTED])
            self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'DISPATCHED')
            record = _base_record(stored['remote_test_outcomes'])
            self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
                record, _d6()), 0)
            self.assertEqual(_pre_review_action(record, self.cfg), 'RUN_REMOTE_TEST')

        self.assertEqual(len(post_calls), 1)
        self.assertEqual(len(store.get(TASK_ID)['remote_test_dispatches']), 1)
        self.assertNotIn(rt.HOSTED_RUN_NOT_LISTED,
                         selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)

        # Advance for the not-listed code names the give-up option.
        stored = store.get(TASK_ID)
        fake_store = disabled_fixtures._FakeStore(
            disabled_fixtures._base_advance_record(
                remote_test_outcomes=stored['remote_test_outcomes']))

        def fake_remote_test(args, *, store):
            outcome = disabled_fixtures._outcome(
                rt.HOSTED_RUN_NOT_LISTED, sha=args.sha)
            store.append_remote_test_outcome(args.task_id, outcome)
            return {'result': 'UNAVAILABLE', 'code': rt.HOSTED_RUN_NOT_LISTED}

        res = disabled_fixtures._run_advance(
            fake_store, config_path=self.cfg, remote_test_fn=fake_remote_test)
        self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
        self.assertIn(rt.HOSTED_RUN_NOT_LISTED, res['codes'])
        self.assertIn('--abandon-start', res['next'])
        self.assertIn('--abandon-start', res['result'].get('instruction', ''))
        self.assertIn('--abandon-start', res['result'].get('message', ''))

    def test_waiting_start_workflow_not_active_ends_disabled_and_stops(self):
        store = self._store('tasks-disabled-wait')
        store.append_remote_test_dispatch(TASK_ID, _waiting_entry())
        paths = []

        def fake_get(path):
            paths.append(path)
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'disabled_manually'}
            raise AssertionError(f'Unexpected GET path: {path}')

        def forbidden_post(path, body):
            raise AssertionError('POST must not be called')

        start = rt._hosted_start(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=forbidden_post, now=BASE_TIME)
        self.assertEqual(
            start, ('OUTCOME', 'UNAVAILABLE', rt.HOSTED_WORKFLOW_DISABLED, None))
        self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
        stored = store.get(TASK_ID)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'ABANDONED')

        run_store = self._store('tasks-disabled-run-wait')
        run_store.append_remote_test_dispatch(TASK_ID, _waiting_entry())
        outcome = rt._run_hosted(
            run_store, TASK_ID, run_store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=forbidden_post, now=BASE_TIME)
        self.assertEqual((outcome['result'], outcome['code']),
                         ('UNAVAILABLE', rt.HOSTED_WORKFLOW_DISABLED))
        stored = run_store.get(TASK_ID)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'ABANDONED')
        self.assertEqual([item['code'] for item in stored['remote_test_outcomes']],
                         [rt.HOSTED_WORKFLOW_DISABLED])
        record = _base_record(stored['remote_test_outcomes'])
        self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
            record, _d6()), 0)
        self.assertEqual(_pre_review_action(record, self.cfg), 'WAITING_OWNER')

    def test_option_abandons_waiting_start_sends_nothing_then_one_new_request(self):
        store = self._store('tasks-abandon-option')
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        def fake_get(path):
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith(RUNS_PREFIX):
                return {'total_count': 0, 'workflow_runs': []}
            raise AssertionError(f'Unexpected GET path: {path}')

        first = rt._run_hosted(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=fake_post, now=BASE_TIME)
        self.assertEqual(first['code'], rt.HOSTED_RUN_NOT_LISTED)
        self.assertEqual(len(post_calls), 1)
        old_nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']

        out = io.StringIO()
        with patch.object(selfdev_test_backend, 'default_config_path',
                          return_value=self.cfg):
            task_submission_cli.run_task_remote_test(
                _namespace(hosted=False), store=store, stdout=out)
        abandoned = json.loads(out.getvalue())
        self.assertEqual(abandoned['result'], 'ABANDONED')
        self.assertEqual(abandoned['state'], 'ABANDONED')
        self.assertIn('abandoned', abandoned['message'].lower())
        self.assertEqual(len(post_calls), 1)
        stored = store.get(TASK_ID)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'ABANDONED')
        self.assertEqual(len(stored['remote_test_outcomes']), 1)

        second = rt._run_hosted(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=fake_post, now=BASE_TIME)
        self.assertEqual(second['code'], rt.HOSTED_RUN_NOT_LISTED)
        self.assertEqual(len(post_calls), 2)
        stored = store.get(TASK_ID)
        self.assertEqual(len(stored['remote_test_dispatches']), 2)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'ABANDONED')
        self.assertEqual(stored['remote_test_dispatches'][1]['state'], 'DISPATCHED')
        self.assertNotEqual(old_nonce, stored['remote_test_dispatches'][1]['nonce'])

    def test_option_refused_for_not_hosted_place(self):
        store = self._store('tasks-refused-place')
        store.append_remote_test_dispatch(TASK_ID, _waiting_entry())
        out = io.StringIO()
        ec2_cfg = _write_config(self.temp_dir.name, 'ec2')
        with patch.object(selfdev_test_backend, 'default_config_path',
                          return_value=ec2_cfg):
            task_submission_cli.run_task_remote_test(
                _namespace(hosted=False), store=store, stdout=out)
        refused = json.loads(out.getvalue())
        self.assertEqual(refused['result'], 'ADMISSION_DENIED')
        self.assertIn('hosted', refused['message'].lower())
        self.assertEqual(
            store.get(TASK_ID)['remote_test_dispatches'][0]['state'], 'DISPATCHED')

    def test_option_keeps_retired_and_invalid_setting_codes(self):
        # #4203: a present old file without a deployment choice keeps its own
        # code; an invalid setting keeps SELFDEV_TEST_BACKEND_INVALID.
        old_dir = Path(tempfile.mkdtemp(dir=self.temp_dir.name))
        old_cfg = old_dir / 'selfdev-test-backend.json'
        old_cfg.write_text('{"backend": "github-hosted"}', encoding='utf-8')
        bad_dir = Path(tempfile.mkdtemp(dir=self.temp_dir.name))
        (bad_dir / 'deployment.json').write_text('{}', encoding='utf-8')
        for label, cfg, code in (
                ('retired', old_cfg, selfdev_test_backend.SELFDEV_TEST_BACKEND_FILE_RETIRED),
                ('invalid', bad_dir / 'selfdev-test-backend.json',
                 selfdev_test_backend.SELFDEV_TEST_BACKEND_INVALID)):
            with self.subTest(setting=label):
                store = self._store(f'tasks-{label}')
                store.append_remote_test_dispatch(TASK_ID, _waiting_entry())
                out = io.StringIO()
                with patch.object(selfdev_test_backend, 'default_config_path',
                                  return_value=cfg):
                    task_submission_cli.run_task_remote_test(
                        _namespace(hosted=False), store=store, stdout=out)
                refused = json.loads(out.getvalue())
                self.assertEqual(refused['result'], 'ADMISSION_DENIED')
                self.assertEqual(refused['code'], code)
                self.assertEqual(
                    store.get(TASK_ID)['remote_test_dispatches'][0]['state'], 'DISPATCHED')

    def test_option_refused_when_no_start_is_waiting(self):
        store = self._store('tasks-refused-none')
        out = io.StringIO()
        with patch.object(selfdev_test_backend, 'default_config_path',
                          return_value=self.cfg):
            task_submission_cli.run_task_remote_test(
                _namespace(), store=store, stdout=out)
        refused = json.loads(out.getvalue())
        self.assertEqual(refused['result'], 'ADMISSION_DENIED')
        self.assertIn('no waiting', refused['message'].lower())
        self.assertEqual(store.get(TASK_ID).get('remote_test_dispatches', []), [])

    def test_cli_parser_has_abandon_start_option(self):
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='subcommand')
        task_submission_cli.add_task_submission_parsers(actions)
        remote_test_parser = actions.choices['remote-test']
        self.assertIn('--abandon-start', remote_test_parser.format_help())
        args = parser.parse_args([
            'remote-test', TASK_ID,
            '--executor-task', EXECUTOR_TASK,
            '--sha', SHA,
            '--ref', REF,
            '--hosted',
            '--abandon-start',
        ])
        self.assertTrue(args.abandon_start)


if __name__ == '__main__':
    unittest.main()
