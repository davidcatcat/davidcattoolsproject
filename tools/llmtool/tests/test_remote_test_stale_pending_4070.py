"""#4070: a stale pending hosted run is closed, then a fresh run starts.

Every test writes only under a temporary directory and injects the GitHub
calls; no network call is made and no credential-shaped value is used.
"""

import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from llmtool import github_identity
from llmtool import remote_test
from llmtool.task_store import TaskStore, _json_bytes

try:
    import review_trust_fixture
    import test_remote_test_hosted_finish as finish_fixtures
except ImportError:
    from tests import review_trust_fixture
    from tests import test_remote_test_hosted_finish as finish_fixtures


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


SHA = finish_fixtures.SHA
TASK_ID = finish_fixtures.TASK_ID
RUN_ID = finish_fixtures.RUN_ID
PM_SESSION_ID = finish_fixtures.PM_SESSION_ID
OLD_NONCE = finish_fixtures.NONCE
WORKFLOW_SHA = finish_fixtures.WORKFLOW_SHA
REF = finish_fixtures.REF
MODULES = finish_fixtures.MODULES
EXECUTOR_TASK = finish_fixtures.EXECUTOR_TASK
RUN_ID_INT = finish_fixtures.RUN_ID_INT
CHECK_RUN_ID_INT = finish_fixtures.CHECK_RUN_ID_INT
LATER_ENDED_AT = '2026-11-09T10:05:00Z'
STALE_ENDED_AT = '2026-11-09T10:01:00Z'
EC2_RECORDED_AT = '2026-11-09T10:05:00.000000Z'


class StalePendingHostedTests(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = TaskStore(Path(self.temp_dir.name).resolve() / 'tasks')
        self.store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        self.task = self.store.get(TASK_ID)

    def _append_dispatch(self, nonce=OLD_NONCE):
        entry = {
            'nonce': nonce,
            'sha': SHA,
            'executor_task': EXECUTOR_TASK,
            'modules': list(MODULES),
            'dispatched_at': '2026-11-09T09:00:00Z',
            'run_id': None,
            'state': 'DISPATCHED',
        }
        self.store.append_remote_test_dispatch(TASK_ID, entry)
        self.store.update_remote_test_dispatch(
            TASK_ID, nonce, state='RUN_FOUND', run_id=RUN_ID_INT)
        self.task = self.store.get(TASK_ID)

    def _actions(self):
        run = finish_fixtures._make_run(7001, '9' * 32)
        job = finish_fixtures._make_job()
        block = remote_test._hosted_actions_block(run, job, '9' * 32)
        self.assertIsNotNone(block)
        return block

    def _store_receipt(self, *, ended_at=None, host=None, recorded_at=None,
                       actions=None):
        receipt = finish_fixtures._make_receipt_dict('PASS')
        receipt.update(task_id=TASK_ID, run_id=RUN_ID,
                       executor_task=EXECUTOR_TASK, pm_session=PM_SESSION_ID,
                       command_digest='e' * 64)
        if ended_at is not None:
            receipt['ended_at'] = ended_at
        if host is not None:
            receipt['host'] = host
            receipt['recorded_at'] = recorded_at
        if actions is not None:
            receipt['actions'] = actions
        receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
        saved = self.store.append_remote_test_receipt(TASK_ID, receipt)
        self.task = self.store.get(TASK_ID)
        return saved

    def _artifact_zip(self, ended_at=STALE_ENDED_AT):
        receipt = finish_fixtures._make_receipt_dict('PASS')
        receipt['ended_at'] = ended_at
        return finish_fixtures._make_artifact_zip(receipt)

    def _finish_get(self, zip_bytes):
        def fake_get(path):
            if path == f'actions/runs/{RUN_ID_INT}/jobs':
                return {'jobs': [finish_fixtures._make_job()]}
            if path == f'check-runs/{CHECK_RUN_ID_INT}':
                return {'app': {'id': remote_test._HOSTED_APP_ID},
                        'head_sha': WORKFLOW_SHA}
            if path.startswith(f'actions/runs/{RUN_ID_INT}/artifacts'):
                return {'total_count': 1, 'artifacts': [
                    {'id': 777,
                     'name': remote_test._HOSTED_ARTIFACT_PREFIX + OLD_NONCE,
                     'expired': False, 'size_in_bytes': len(zip_bytes)}
                ]}
            raise AssertionError(f'Unexpected GET path: {path}')
        return fake_get

    def _finish_get_bytes(self, zip_bytes):
        def fake_get_bytes(path):
            self.assertEqual(path, 'actions/artifacts/777/zip')
            return zip_bytes
        return fake_get_bytes

    def test_stale_pending_receipt_is_closed_without_replacing_later_receipt(self):
        later = self._store_receipt(ended_at=LATER_ENDED_AT,
                                    actions=self._actions())
        self._append_dispatch()
        run = finish_fixtures._make_run(RUN_ID_INT, OLD_NONCE)
        zip_bytes = self._artifact_zip()

        outcome = remote_test._hosted_finish(
            self.store, TASK_ID, self.task, run, OLD_NONCE,
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=self._finish_get(zip_bytes),
            get_bytes=self._finish_get_bytes(zip_bytes),
        )

        self.assertEqual(outcome['result'], 'UNKNOWN')
        self.assertEqual(outcome['code'], remote_test.HOSTED_STALE_PENDING)
        stored = self.store.get(TASK_ID)
        self.assertEqual(stored['remote_test_receipts'], [later])
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'RECORDED')
        self.assertEqual(stored['remote_test_outcomes'][-1]['code'],
                         remote_test.HOSTED_STALE_PENDING)

    def test_stale_run_is_ordered_by_the_ec2_receipt_stamp(self):
        later = self._store_receipt(host='ec2-1', recorded_at=EC2_RECORDED_AT,
                                    ended_at='2026-11-09T09:00:00Z')
        self._append_dispatch()
        run = finish_fixtures._make_run(
            RUN_ID_INT, OLD_NONCE, conclusion='timed_out')
        run['updated_at'] = STALE_ENDED_AT

        def fake_get(path):
            if path == f'actions/runs/{RUN_ID_INT}/jobs':
                return {'jobs': [finish_fixtures._make_job(conclusion='timed_out')]}
            if path == f'check-runs/{CHECK_RUN_ID_INT}':
                return {'app': {'id': remote_test._HOSTED_APP_ID},
                        'head_sha': WORKFLOW_SHA}
            if path.startswith(f'actions/runs/{RUN_ID_INT}/artifacts'):
                return {'total_count': 0, 'artifacts': []}
            raise AssertionError(f'Unexpected GET path: {path}')

        outcome = remote_test._hosted_finish(
            self.store, TASK_ID, self.task, run, OLD_NONCE,
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get,
        )

        self.assertEqual(outcome['code'], remote_test.HOSTED_STALE_PENDING)
        stored = self.store.get(TASK_ID)
        self.assertEqual(stored['remote_test_receipts'], [later])
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'RECORDED')

    def test_stale_pending_dispatch_is_closed_and_a_fresh_run_is_started(self):
        later = self._store_receipt(ended_at=LATER_ENDED_AT,
                                    actions=self._actions())
        self._append_dispatch()
        old_run = finish_fixtures._make_run(RUN_ID_INT, OLD_NONCE)
        zip_bytes = self._artifact_zip()
        post_calls = []

        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith('actions/workflows/llmtool-remote-test.yml/runs'):
                current = self.store.get(TASK_ID)
                if any(item['state'] == 'RUN_FOUND'
                       for item in current.get('remote_test_dispatches', [])):
                    return {'workflow_runs': [old_run]}
                return {'workflow_runs': []}
            if path == f'actions/runs/{RUN_ID_INT}/jobs':
                return {'jobs': [finish_fixtures._make_job()]}
            if path == f'check-runs/{CHECK_RUN_ID_INT}':
                return {'app': {'id': remote_test._HOSTED_APP_ID},
                        'head_sha': WORKFLOW_SHA}
            if path.startswith(f'actions/runs/{RUN_ID_INT}/artifacts'):
                return {'total_count': 1, 'artifacts': [
                    {'id': 777,
                     'name': remote_test._HOSTED_ARTIFACT_PREFIX + OLD_NONCE,
                     'expired': False, 'size_in_bytes': len(zip_bytes)}
                ]}
            raise AssertionError(f'Unexpected GET path: {path}')

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        base_time = datetime(2026, 11, 9, 12, 0, 0, tzinfo=timezone.utc)
        result = remote_test._run_hosted(
            self.store, TASK_ID, self.task,
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=fake_post,
            get_bytes=self._finish_get_bytes(zip_bytes), now=base_time,
        )

        self.assertEqual((result['result'], result['code']),
                         ('UNAVAILABLE', 'HOSTED_PENDING'))
        self.assertEqual(len(post_calls), 1)
        stored = self.store.get(TASK_ID)
        self.assertEqual(stored['remote_test_receipts'], [later])
        self.assertEqual(len(stored['remote_test_dispatches']), 2)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'RECORDED')
        fresh = stored['remote_test_dispatches'][1]
        self.assertEqual(fresh['state'], 'DISPATCHED')
        self.assertNotEqual(fresh['nonce'], OLD_NONCE)
        self.assertEqual(post_calls[0][0], remote_test._HOSTED_DISPATCH_PATH)
        self.assertEqual(post_calls[0][1]['inputs']['nonce'], fresh['nonce'])
        self.assertEqual(post_calls[0][1]['inputs']['sha'], SHA)
        self.assertEqual(post_calls[0][1]['inputs']['ref'], REF)


if __name__ == '__main__':
    unittest.main()
