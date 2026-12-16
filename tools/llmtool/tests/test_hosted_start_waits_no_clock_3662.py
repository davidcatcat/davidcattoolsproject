"""#3662 P4: a waiting hosted start has no clock; disabled workflow and give-up end it.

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
    import test_hosted_workflow_disabled_3662 as disabled_fixtures
except ImportError:
    from tests import review_trust_fixture
    from tests import test_remote_test_hosted_finish as finish_fixtures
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
RUN_ID_INT = finish_fixtures.RUN_ID_INT
BASE_TIME = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
PR = {'number': 17, 'head': {'sha': SHA}, 'state': 'open', 'merged': False}
RUNS_PREFIX = 'actions/workflows/llmtool-remote-test.yml/runs'


def _d6():
    return {'result_head': SHA}


def _pre_review_action(record, cfg):
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
        return task_advance._pre_review_action(record, _d6(), PR, {}, SHA)


class HostedStartWaitsNoClockTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cfg = disabled_fixtures._write_config(
            self.temp_dir.name, 'github-hosted')

    def _store(self, name='tasks'):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        return store

    def _waiting_store(self, name):
        store = self._store(name)
        store.append_remote_test_dispatch(TASK_ID, {
            'nonce': '9' * 32,
            'sha': SHA,
            'executor_task': EXECUTOR_TASK,
            'modules': list(MODULES),
            'dispatched_at': '2026-11-09T11:00:00Z',
            'run_id': None,
            'state': 'DISPATCHED',
        })
        return store

    def test_readable_miss_waits_at_any_age_and_answer_names_give_up_option(self):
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

        nonce = None
        for index, now in enumerate((
                BASE_TIME,
                BASE_TIME + timedelta(days=30),
                BASE_TIME + timedelta(days=365))):
            result = rt._run_hosted(
                store, TASK_ID, store.get(TASK_ID),
                executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                get=fake_get, post=fake_post, now=now)
            self.assertEqual((result['result'], result['code']),
                             ('UNAVAILABLE', rt.HOSTED_RUN_NOT_LISTED))
            stored = store.get(TASK_ID)
            self.assertEqual(
                [item['code'] for item in stored['remote_test_outcomes']],
                [rt.HOSTED_RUN_NOT_LISTED])
            self.assertEqual(
                [item['state'] for item in stored['remote_test_dispatches']],
                ['DISPATCHED'])
            if nonce is None:
                nonce = stored['remote_test_dispatches'][0]['nonce']
            else:
                self.assertEqual(
                    stored['remote_test_dispatches'][0]['nonce'], nonce)
            record = disabled_fixtures._base_advance_record(
                remote_test_outcomes=stored['remote_test_outcomes'])
            self.assertEqual(
                task_advance._remote_test_hosted_unavailable_count(
                    record, _d6()), 0)
            self.assertEqual(_pre_review_action(record, self.cfg),
                             'RUN_REMOTE_TEST')
            self.assertNotIn(rt.HOSTED_RUN_NOT_LISTED,
                             selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)

        self.assertEqual(len(post_calls), 1)
        self.assertEqual(len(store.get(TASK_ID)['remote_test_dispatches']), 1)

        record = disabled_fixtures._base_advance_record(
            remote_test_outcomes=store.get(TASK_ID)['remote_test_outcomes'])
        advance_store = disabled_fixtures._FakeStore(record)

        def fake_remote_test(args, *, store):
            outcome = disabled_fixtures._outcome(
                rt.HOSTED_RUN_NOT_LISTED, sha=args.sha)
            store.append_remote_test_outcome(args.task_id, outcome)
            return {'result': 'UNAVAILABLE', 'code': rt.HOSTED_RUN_NOT_LISTED}

        res = disabled_fixtures._run_advance(
            advance_store, config_path=self.cfg, remote_test_fn=fake_remote_test)
        self.assertEqual(res['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(res['codes'], [rt.HOSTED_RUN_NOT_LISTED])
        self.assertIn('--abandon-start', res['result']['instruction'])
        self.assertEqual(res['next'], res['result']['instruction'])

    def test_waiting_start_ends_when_workflow_not_active_and_stops(self):
        store = self._waiting_store('tasks-disabled-wait')
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            raise AssertionError('POST must not be called for a waiting start')

        def fake_get(path):
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'disabled_manually'}
            if path.startswith(RUNS_PREFIX):
                return {'total_count': 0, 'workflow_runs': []}
            raise AssertionError(f'Unexpected GET path: {path}')

        result = rt._run_hosted(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=fake_post,
            now=BASE_TIME + timedelta(days=30))
        self.assertEqual((result['result'], result['code']),
                         ('UNAVAILABLE', rt.HOSTED_WORKFLOW_DISABLED))
        self.assertEqual(post_calls, [])
        stored = store.get(TASK_ID)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'ABANDONED')
        self.assertEqual(
            [item['code'] for item in stored['remote_test_outcomes']],
            [rt.HOSTED_WORKFLOW_DISABLED])
        record = disabled_fixtures._base_advance_record(
            remote_test_outcomes=stored['remote_test_outcomes'])
        advance_store = disabled_fixtures._FakeStore(record)
        res = disabled_fixtures._run_advance(advance_store, config_path=self.cfg)
        self.assertEqual(res['step'], 'WAITING_OWNER')
        self.assertEqual(
            res['codes'], [rt.HOSTED_WORKFLOW_DISABLED, 'OWNER_NOTICE'])
        self.assertEqual(
            res['result']['owner_notice']['reason'], rt.HOSTED_WORKFLOW_DISABLED)

    def _parse(self, *extra):
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='subcommand')
        task_submission_cli.add_task_submission_parsers(actions)
        return parser.parse_args([
            'remote-test', TASK_ID,
            '--executor-task', EXECUTOR_TASK,
            '--sha', SHA,
            '--ref', REF,
            '--module', MODULES[0],
            *extra,
        ])

    def _abandon(self, args, store):
        out = io.StringIO()
        with patch.object(rt._places, 'read', return_value=None), \
             patch.object(rt, 'run_remote_test',
                          side_effect=AssertionError('no test may run')):
            returned = task_submission_cli.run_task_remote_test(
                args, store=store, stdout=out)
        self.assertIsNone(returned)
        return json.loads(out.getvalue())

    def test_abandon_option_refused_for_non_hosted_place_and_no_waiting_start(self):
        store = self._waiting_store('tasks-abandon-refused')
        payload = self._abandon(self._parse('--abandon-start'), store)
        self.assertEqual(payload['result'], 'ADMISSION_DENIED')
        self.assertEqual(payload['code'], 'HOSTED_ABANDON_NOT_HOSTED')
        self.assertEqual(
            store.get(TASK_ID)['remote_test_dispatches'][0]['state'], 'DISPATCHED')

        empty = self._store('tasks-abandon-empty')
        payload = self._abandon(
            self._parse('--hosted', '--abandon-start'), empty)
        self.assertEqual(payload['result'], 'ADMISSION_DENIED')
        self.assertEqual(payload['code'], 'HOSTED_ABANDON_NO_WAITING_START')
        self.assertEqual(empty.get(TASK_ID).get('remote_test_dispatches', []), [])

    def test_abandon_option_marks_waiting_start_and_next_advance_sends_one_request(self):
        store = self._waiting_store('tasks-abandon')
        payload = self._abandon(
            self._parse('--hosted', '--abandon-start'), store)
        self.assertEqual(payload['result'], 'ABANDONED')
        self.assertEqual(payload['code'], 'HOSTED_START_ABANDONED')
        self.assertIn('abandoned', payload['message'])
        self.assertIn('no request was sent', payload['message'])
        stored = store.get(TASK_ID)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'ABANDONED')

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

        for now in (BASE_TIME + timedelta(days=1),
                    BASE_TIME + timedelta(days=60)):
            result = rt._run_hosted(
                store, TASK_ID, store.get(TASK_ID),
                executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                get=fake_get, post=fake_post, now=now)
            self.assertEqual((result['result'], result['code']),
                             ('UNAVAILABLE', rt.HOSTED_RUN_NOT_LISTED))
        self.assertEqual(len(post_calls), 1)
        dispatches = store.get(TASK_ID)['remote_test_dispatches']
        self.assertEqual([item['state'] for item in dispatches],
                         ['ABANDONED', 'DISPATCHED'])
        self.assertNotEqual(dispatches[0]['nonce'], dispatches[1]['nonce'])


if __name__ == '__main__':
    unittest.main()
