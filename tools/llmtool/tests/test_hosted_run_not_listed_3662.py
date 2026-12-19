"""#3662: an accepted hosted request not yet listed is retried without a wait.

Synthetic values only; GitHub calls are injected, no network call is made and
no credential-shaped string is used.
"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from llmtool import github_identity
from llmtool import remote_test
from llmtool import selfdev_test_backend
from llmtool import task_advance
from llmtool.task_store import TaskStore, MAX_REMOTE_TEST_OUTCOMES

try:
    import review_trust_fixture
    import test_remote_test_hosted_finish as finish_fixtures
    from test_selfdev_test_backend_3560 import write_place_setting
except ImportError:
    from tests import review_trust_fixture
    from tests import test_remote_test_hosted_finish as finish_fixtures
    from tests.test_selfdev_test_backend_3560 import write_place_setting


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
            'read_paths': ['tools/llmtool/tests/test_hosted_run_not_listed_3662.py'],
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


def _write_config(tmp):
    """#4203: the place in the deployment setting (EC2: the default), in a new
    directory under tmp; the old test backend file is not written."""
    return write_place_setting(tempfile.mkdtemp(dir=tmp), 'github-hosted')


def _pre_review_action(record, cfg):
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
        return task_advance._pre_review_action(record, _d6(), PR, {}, SHA)


class HostedRunNotListedTests(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cfg = _write_config(self.temp_dir.name)

    def _store(self, name='tasks'):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        return store

    def test_run_beyond_first_page_is_found_within_page_limit(self):
        run = finish_fixtures._make_run(RUN_ID_INT, NONCE)
        filler = [finish_fixtures._make_run(100 + index, 'b' * 32)
                  for index in range(100)]
        calls = []

        def fake_get(path):
            calls.append(path)
            if path.endswith('page=1'):
                return {'total_count': 101, 'workflow_runs': filler}
            if path.endswith('page=2'):
                return {'total_count': 101, 'workflow_runs': [run]}
            raise AssertionError(f'Unexpected GET path: {path}')

        self.assertEqual(remote_test._hosted_find_run(NONCE, get=fake_get), run)
        self.assertEqual(calls, [
            f'{RUNS_PREFIX}?event=workflow_dispatch&branch=main&per_page=100&page=1',
            f'{RUNS_PREFIX}?event=workflow_dispatch&branch=main&per_page=100&page=2',
        ])

        # A run only beyond the page limit is not read and stays a miss.
        limit_calls = []

        def page_limit_get(path):
            limit_calls.append(path)
            page = int(path.rsplit('page=', 1)[1])
            runs = [finish_fixtures._make_run(page * 1000 + index, 'b' * 32)
                    for index in range(100)]
            return {'total_count': 5000, 'workflow_runs': runs}

        self.assertIsNone(remote_test._hosted_find_run(NONCE, get=page_limit_get))
        self.assertEqual(len(limit_calls), remote_test._HOSTED_PAGE_LIMIT)

    def test_two_matching_runs_across_pages_still_ambiguous(self):
        first = finish_fixtures._make_run(RUN_ID_INT, NONCE)
        second = finish_fixtures._make_run(RUN_ID_INT + 1, NONCE)
        filler = [finish_fixtures._make_run(100 + index, 'b' * 32)
                  for index in range(99)]

        def fake_get(path):
            if path.endswith('page=1'):
                return {'total_count': 101, 'workflow_runs': [first] + filler}
            if path.endswith('page=2'):
                return {'total_count': 101, 'workflow_runs': [second]}
            raise AssertionError(f'Unexpected GET path: {path}')

        self.assertEqual(
            remote_test._hosted_find_run(NONCE, get=fake_get), 'AMBIGUOUS')

    def test_repeated_misses_use_own_code_bound_outcomes_and_advance_rereads(self):
        store = self._store('tasks-misses')
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith(RUNS_PREFIX):
                return {'total_count': 0, 'workflow_runs': []}
            raise AssertionError(f'Unexpected GET path: {path}')

        self.assertNotIn(remote_test.HOSTED_RUN_NOT_LISTED,
                         selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)
        for _ in range(MAX_REMOTE_TEST_OUTCOMES + 8):
            result = remote_test._run_hosted(
                store, TASK_ID, store.get(TASK_ID),
                executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                get=fake_get, post=fake_post, now=BASE_TIME)
            self.assertEqual((result['result'], result['code']),
                             ('UNAVAILABLE', remote_test.HOSTED_RUN_NOT_LISTED))
            stored = store.get(TASK_ID)
            self.assertEqual(len(stored['remote_test_outcomes']), 1)
            self.assertEqual(stored['remote_test_outcomes'][0]['code'],
                             remote_test.HOSTED_RUN_NOT_LISTED)
            self.assertEqual(stored['remote_test_dispatches'][0]['state'],
                             'DISPATCHED')
            record = _base_record(stored['remote_test_outcomes'])
            self.assertEqual(
                task_advance._remote_test_hosted_unavailable_count(record, _d6()), 0)
            self.assertEqual(_pre_review_action(record, self.cfg), 'RUN_REMOTE_TEST')

        self.assertEqual(len(post_calls), 1)
        self.assertEqual(len(store.get(TASK_ID)['remote_test_dispatches']), 1)

        many = _base_record([
            dict(store.get(TASK_ID)['remote_test_outcomes'][0],
                 at=f'2026-12-09T13:00:{index:02d}Z')
            for index in range(MAX_REMOTE_TEST_OUTCOMES)])
        self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
            many, _d6()), 0)
        self.assertEqual(_pre_review_action(many, self.cfg), 'RUN_REMOTE_TEST')

    def test_unreadable_listing_is_still_pending_and_counted(self):
        limit = selfdev_test_backend.HOSTED_UNAVAILABLE_LIMIT
        store = self._store('tasks-unreadable')
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith(RUNS_PREFIX):
                raise OSError('listing unreadable')
            raise AssertionError(f'Unexpected GET path: {path}')

        for index in range(limit):
            result = remote_test._run_hosted(
                store, TASK_ID, store.get(TASK_ID),
                executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                get=fake_get, post=fake_post,
                now=BASE_TIME + timedelta(minutes=5 * index))
            self.assertEqual((result['result'], result['code']),
                             ('UNAVAILABLE', 'HOSTED_PENDING'))
            self.assertIn(result['code'],
                          selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)
        stored = store.get(TASK_ID)
        self.assertEqual(
            [item['code'] for item in stored['remote_test_outcomes']],
            ['HOSTED_PENDING'] * limit)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'DISPATCHED')
        self.assertEqual(len(post_calls), 1)
        record = _base_record(stored['remote_test_outcomes'])
        self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
            record, _d6()), limit)
        self.assertEqual(_pre_review_action(record, self.cfg), 'WAITING_OWNER')

    def test_refused_request_is_still_unconfirmed_and_counted(self):
        store = self._store('tasks-refused')
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'UNCONFIRMED'

        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            raise AssertionError(f'Unexpected GET path: {path}')

        result = remote_test._run_hosted(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=fake_post, now=BASE_TIME)
        self.assertEqual((result['result'], result['code']),
                         ('UNAVAILABLE', 'HOSTED_DISPATCH_UNCONFIRMED'))
        stored = store.get(TASK_ID)
        self.assertEqual(len(stored['remote_test_outcomes']), 1)
        self.assertEqual(stored['remote_test_outcomes'][0]['code'],
                         'HOSTED_DISPATCH_UNCONFIRMED')
        self.assertEqual(len(post_calls), 1)
        record = _base_record(stored['remote_test_outcomes'])
        self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
            record, _d6()), 1)
        self.assertEqual(_pre_review_action(record, self.cfg), 'RUN_REMOTE_TEST')

    def test_old_start_waits_without_give_up(self):
        store = self._store('tasks-give-up')
        entry = {
            'nonce': NONCE,
            'sha': SHA,
            'executor_task': EXECUTOR_TASK,
            'modules': list(MODULES),
            'dispatched_at': '2026-12-09T11:00:00Z',
            'run_id': None,
            'state': 'DISPATCHED',
        }
        store.append_remote_test_dispatch(TASK_ID, entry)
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith(RUNS_PREFIX):
                return {'total_count': 0, 'workflow_runs': []}
            raise AssertionError(f'Unexpected GET path: {path}')

        for age in (BASE_TIME, BASE_TIME + timedelta(days=30)):
            result = remote_test._run_hosted(
                store, TASK_ID, store.get(TASK_ID),
                executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                get=fake_get, post=fake_post, now=age)
            self.assertEqual((result['result'], result['code']),
                             ('UNAVAILABLE', remote_test.HOSTED_RUN_NOT_LISTED))
            self.assertEqual(post_calls, [])
            stored = store.get(TASK_ID)
            self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'DISPATCHED')
            self.assertEqual([item['code'] for item in stored['remote_test_outcomes']],
                             [remote_test.HOSTED_RUN_NOT_LISTED])
            record = _base_record(stored['remote_test_outcomes'])
            self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
                record, _d6()), 0)
            self.assertEqual(_pre_review_action(record, self.cfg), 'RUN_REMOTE_TEST')


if __name__ == '__main__':
    unittest.main()
