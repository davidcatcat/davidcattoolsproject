"""#3662: a found hosted run still in progress is not a hosted unavailable wait.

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
CHECK_RUN_ID_INT = finish_fixtures.CHECK_RUN_ID_INT
WORKFLOW_SHA = finish_fixtures.WORKFLOW_SHA
PR_NUMBER = 17
BASE_TIME = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
PR = {'number': PR_NUMBER, 'head': {'sha': SHA}, 'state': 'open', 'merged': False}


def _d6():
    return {'result_head': SHA}


def _base_record(outcomes=(), receipts=()):
    return {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'pm_session_id': PM_SESSION_ID,
        'record_sha256': 'f' * 64,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': ['tools/llmtool/tests/test_hosted_run_in_progress_3662.py'],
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
        'remote_test_receipts': list(receipts),
        'remote_test_outcomes': list(outcomes),
        'published_pr': {'pr': PR_NUMBER, 'head_sha': SHA},
    }


def _write_config(tmp):
    """#4203: the place in the deployment setting (EC2: the default), in a new
    directory under tmp; the old test backend file is not written."""
    return write_place_setting(tempfile.mkdtemp(dir=tmp), 'github-hosted')


def _pre_review_action(record, cfg):
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
        return task_advance._pre_review_action(record, _d6(), PR, {}, SHA)


class HostedRunInProgressTests(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cfg = _write_config(self.temp_dir.name)

    def _store(self, name='tasks'):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(TASK_ID, RUN_ID, PM_SESSION_ID))
        return store

    def _stateful_get(self, store, state):
        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith('actions/workflows/llmtool-remote-test.yml/runs'):
                nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
                return {'workflow_runs': [finish_fixtures._make_run(
                    RUN_ID_INT, nonce, status=state['run_status'],
                    conclusion=state['run_conclusion'])]}
            if path == f'actions/runs/{RUN_ID_INT}/jobs':
                return {'jobs': [finish_fixtures._make_job(
                    status=state['job_status'], conclusion=state['job_conclusion'])]}
            if path == f'check-runs/{CHECK_RUN_ID_INT}':
                return {'app': {'id': remote_test._HOSTED_APP_ID},
                        'head_sha': WORKFLOW_SHA}
            if path.startswith(f'actions/runs/{RUN_ID_INT}/artifacts'):
                return {'total_count': 0, 'artifacts': []}
            raise AssertionError(f'Unexpected GET path: {path}')
        return fake_get

    def test_found_running_run_uses_own_code_and_advance_keeps_rereading(self):
        for label, run_status, run_conclusion, job_status, job_conclusion in (
                ('run_queued', 'queued', None, 'queued', None),
                ('run_in_progress', 'in_progress', None, 'queued', None),
                ('job_queued', 'completed', 'success', 'queued', None),
                ('job_in_progress', 'completed', 'success', 'in_progress', None)):
            with self.subTest(label=label):
                store = self._store('tasks-' + label)
                state = {'run_status': run_status, 'run_conclusion': run_conclusion,
                         'job_status': job_status, 'job_conclusion': job_conclusion}
                post_calls = []

                def fake_post(path, body):
                    post_calls.append((path, body))
                    return 'DISPATCHED'

                def run_once():
                    return remote_test._run_hosted(
                        store, TASK_ID, store.get(TASK_ID),
                        executor_task=EXECUTOR_TASK, sha=SHA, ref=REF,
                        modules=MODULES, get=self._stateful_get(store, state),
                        post=fake_post, now=BASE_TIME)

                first = run_once()
                self.assertEqual((first['result'], first['code']),
                                 ('UNAVAILABLE', remote_test.HOSTED_RUN_IN_PROGRESS))
                stored = store.get(TASK_ID)
                self.assertEqual(len(stored['remote_test_outcomes']), 1)
                self.assertEqual(stored['remote_test_outcomes'][0]['code'],
                                 remote_test.HOSTED_RUN_IN_PROGRESS)
                self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'RUN_FOUND')
                self.assertEqual(len(post_calls), 1)
                self.assertNotIn(remote_test.HOSTED_RUN_IN_PROGRESS,
                                 selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)

                for _ in range(3):
                    again = run_once()
                    self.assertEqual((again['result'], again['code']),
                                     ('UNAVAILABLE', remote_test.HOSTED_RUN_IN_PROGRESS))
                    self.assertEqual(len(store.get(TASK_ID)['remote_test_outcomes']), 1)
                    record = _base_record(store.get(TASK_ID)['remote_test_outcomes'])
                    self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
                        record, _d6()), 0)
                    self.assertEqual(_pre_review_action(record, self.cfg),
                                     'RUN_REMOTE_TEST')

                many = _base_record([dict(stored['remote_test_outcomes'][0], at=f'2026-12-09T13:00:{i:02d}Z')
                                     for i in range(MAX_REMOTE_TEST_OUTCOMES)])
                self.assertEqual(_pre_review_action(many, self.cfg), 'RUN_REMOTE_TEST')
                self.assertEqual(len(post_calls), 1)
                self.assertEqual(len(store.get(TASK_ID)['remote_test_dispatches']), 1)

    def test_hosted_outcome_pending_statuses_yield_own_code(self):
        for status in ('queued', 'in_progress'):
            with self.subTest(status=status):
                job = finish_fixtures._make_job(status='completed', conclusion='success')
                run = finish_fixtures._make_run(status=status, conclusion=None)
                self.assertEqual(
                    remote_test._hosted_outcome(run, job, None, sha=SHA, modules=MODULES),
                    ('OUTCOME', 'UNAVAILABLE', remote_test.HOSTED_RUN_IN_PROGRESS))
                run = finish_fixtures._make_run(status='completed', conclusion='success')
                job = finish_fixtures._make_job(status=status, conclusion=None)
                self.assertEqual(
                    remote_test._hosted_outcome(run, job, None, sha=SHA, modules=MODULES),
                    ('OUTCOME', 'UNAVAILABLE', remote_test.HOSTED_RUN_IN_PROGRESS))

    def test_repeated_running_reads_stay_inside_outcome_bound_and_completion_records(self):
        store = self._store('tasks-bound')
        state = {'run_status': 'in_progress', 'run_conclusion': None,
                 'job_status': 'queued', 'job_conclusion': None}
        post_calls = []

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        for _ in range(MAX_REMOTE_TEST_OUTCOMES + 8):
            result = remote_test._run_hosted(
                store, TASK_ID, store.get(TASK_ID),
                executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                get=self._stateful_get(store, state), post=fake_post, now=BASE_TIME)
            self.assertEqual((result['result'], result['code']),
                             ('UNAVAILABLE', remote_test.HOSTED_RUN_IN_PROGRESS))
        self.assertEqual(len(store.get(TASK_ID)['remote_test_outcomes']), 1)
        self.assertEqual(len(post_calls), 1)

        state.update(run_status='completed', run_conclusion='cancelled',
                     job_status='completed', job_conclusion='cancelled')
        completed = remote_test._run_hosted(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=self._stateful_get(store, state), post=fake_post, now=BASE_TIME)
        self.assertEqual((completed['result'], completed['code']),
                         ('UNKNOWN', 'HOSTED_RUN_CANCELLED'))
        stored = store.get(TASK_ID)
        self.assertEqual([item['code'] for item in stored['remote_test_outcomes']],
                         [remote_test.HOSTED_RUN_IN_PROGRESS, 'HOSTED_RUN_CANCELLED'])
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'RECORDED')
        self.assertEqual(len(post_calls), 1)

    def test_unreadable_and_invisible_runs_still_count_and_wait_at_limit(self):
        limit = selfdev_test_backend.HOSTED_UNAVAILABLE_LIMIT
        for mode in ('unreadable', 'invisible'):
            with self.subTest(mode=mode):
                store = self._store('tasks-' + mode)
                post_calls = []

                def fake_post(path, body):
                    post_calls.append((path, body))
                    return 'DISPATCHED'

                def fake_get(path):
                    if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                        return {'state': 'active'}
                    if path.startswith('actions/workflows/llmtool-remote-test.yml/runs'):
                        if mode == 'unreadable':
                            raise OSError('lookup unreadable')
                        return {'workflow_runs': []}
                    raise AssertionError(f'Unexpected GET path: {path}')

                for index in range(limit):
                    result = remote_test._run_hosted(
                        store, TASK_ID, store.get(TASK_ID),
                        executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                        get=fake_get, post=fake_post,
                        now=BASE_TIME + timedelta(minutes=5 * index))
                    self.assertEqual((result['result'], result['code']),
                                     ('UNAVAILABLE', 'HOSTED_PENDING'))
                    stored = store.get(TASK_ID)
                    self.assertEqual(len(stored['remote_test_outcomes']), index + 1)
                    self.assertTrue(all(item['code'] == 'HOSTED_PENDING'
                                        for item in stored['remote_test_outcomes']))
                    self.assertEqual(stored['remote_test_dispatches'][0]['state'],
                                     'DISPATCHED')
                outcomes = store.get(TASK_ID)['remote_test_outcomes']
                self.assertEqual(_pre_review_action(_base_record(outcomes[:1]), self.cfg),
                                 'RUN_REMOTE_TEST')
                record = _base_record(outcomes)
                self.assertEqual(task_advance._remote_test_hosted_unavailable_count(
                    record, _d6()), limit)
                self.assertEqual(_pre_review_action(record, self.cfg), 'WAITING_OWNER')
                self.assertEqual(len(post_calls), 1)

    def test_completed_run_recorded_as_on_main(self):
        store = self._store('tasks-completed')
        run = finish_fixtures._make_run(RUN_ID_INT, finish_fixtures.NONCE,
                                        status='completed', conclusion='success')
        job = finish_fixtures._make_job()
        receipt = finish_fixtures._make_receipt_dict('PASS')
        zip_bytes = finish_fixtures._make_artifact_zip(receipt)

        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith('actions/workflows/llmtool-remote-test.yml/runs'):
                nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
                run['display_title'] = remote_test._HOSTED_TITLE_PREFIX + nonce
                return {'workflow_runs': [run]}
            if path == f'actions/runs/{RUN_ID_INT}/jobs':
                return {'jobs': [job]}
            if path == f'check-runs/{CHECK_RUN_ID_INT}':
                return {'app': {'id': remote_test._HOSTED_APP_ID},
                        'head_sha': WORKFLOW_SHA}
            if path.startswith(f'actions/runs/{RUN_ID_INT}/artifacts'):
                nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
                return {'total_count': 1, 'artifacts': [
                    {'id': 777,
                     'name': remote_test._HOSTED_ARTIFACT_PREFIX + nonce,
                     'expired': False, 'size_in_bytes': len(zip_bytes)}]}
            raise AssertionError(f'Unexpected GET path: {path}')

        saved = remote_test._run_hosted(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=lambda path, body: 'DISPATCHED',
            get_bytes=lambda path: zip_bytes, now=BASE_TIME)
        self.assertEqual(saved['result'], 'PASS')
        stored = store.get(TASK_ID)
        self.assertEqual(len(stored['remote_test_receipts']), 1)
        self.assertEqual(stored.get('remote_test_outcomes', []), [])
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'RECORDED')


if __name__ == '__main__':
    unittest.main()
