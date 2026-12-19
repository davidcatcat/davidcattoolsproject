"""#4070: a hosted receipt is never appended after a newer same-head receipt.

Every test writes only under a temporary directory and injects the GitHub
calls; no network call is made and no credential-shaped value is used.
"""

import hashlib
import tempfile
import unittest
from pathlib import Path

from llmtool import github_identity
from llmtool import remote_test
from llmtool.errors import LLMToolError
from llmtool.task_store import (
    REMOTE_TEST_RECEIPT_STALE, TaskStore, _json_bytes)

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
NONCE = finish_fixtures.NONCE
WORKFLOW_SHA = finish_fixtures.WORKFLOW_SHA
REF = finish_fixtures.REF
MODULES = finish_fixtures.MODULES
EXECUTOR_TASK = finish_fixtures.EXECUTOR_TASK
RUN_ID_INT = finish_fixtures.RUN_ID_INT
CHECK_RUN_ID_INT = finish_fixtures.CHECK_RUN_ID_INT
STALE_ENDED_AT = '2026-11-09T10:01:00Z'
LATER_RECORDED_AT = '2026-11-09T10:05:00.000000Z'


class _InjectingStore:
    """A store that records a newer receipt on the first read of the record."""

    def __init__(self, store, receipt):
        self._store = store
        self._receipt = receipt
        self._injected = False

    def __getattr__(self, name):
        return getattr(self._store, name)

    def get(self, task_id):
        current = self._store.get(task_id)
        if not self._injected:
            self._injected = True
            self._store.append_remote_test_receipt(task_id, self._receipt)
        return current


class RemoteTestReceiptOrderTests(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = TaskStore(Path(self.temp_dir.name).resolve() / 'tasks')
        self.store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        self.task = self.store.get(TASK_ID)

    def _append_dispatch(self):
        entry = {
            'nonce': NONCE,
            'sha': SHA,
            'executor_task': EXECUTOR_TASK,
            'modules': list(MODULES),
            'dispatched_at': '2026-11-09T09:00:00Z',
            'run_id': None,
            'state': 'DISPATCHED',
        }
        self.store.append_remote_test_dispatch(TASK_ID, entry)
        self.store.update_remote_test_dispatch(
            TASK_ID, NONCE, state='RUN_FOUND', run_id=RUN_ID_INT)
        self.task = self.store.get(TASK_ID)

    def _actions(self):
        run = finish_fixtures._make_run(RUN_ID_INT, NONCE)
        job = finish_fixtures._make_job()
        block = remote_test._hosted_actions_block(run, job, NONCE)
        self.assertIsNotNone(block)
        return block

    def _receipt(self, *, ended_at, actions=None, host=None, recorded_at=None):
        receipt = finish_fixtures._make_receipt_dict('PASS')
        receipt.update(task_id=TASK_ID, run_id=RUN_ID,
                       executor_task=EXECUTOR_TASK, pm_session=PM_SESSION_ID,
                       command_digest='e' * 64, ended_at=ended_at)
        if actions is not None:
            receipt['actions'] = actions
        if host is not None:
            receipt['host'] = host
            receipt['recorded_at'] = recorded_at
        receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
        return receipt

    def _artifact_zip(self):
        receipt = finish_fixtures._make_receipt_dict('PASS')
        receipt['ended_at'] = STALE_ENDED_AT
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
                     'name': remote_test._HOSTED_ARTIFACT_PREFIX + NONCE,
                     'expired': False, 'size_in_bytes': len(zip_bytes)}
                ]}
            raise AssertionError(f'Unexpected GET path: {path}')
        return fake_get

    def _finish_get_bytes(self, zip_bytes):
        def fake_get_bytes(path):
            self.assertEqual(path, 'actions/artifacts/777/zip')
            return zip_bytes
        return fake_get_bytes

    def test_store_refuses_an_older_hosted_receipt_after_a_newer_receipt(self):
        later = self._receipt(
            ended_at='2026-11-09T09:00:00Z', host='ec2-1',
            recorded_at=LATER_RECORDED_AT)
        self.store.append_remote_test_receipt(TASK_ID, later)
        stale = self._receipt(ended_at=STALE_ENDED_AT, actions=self._actions())

        with self.assertRaises(LLMToolError) as caught:
            self.store.append_remote_test_receipt(TASK_ID, stale)

        self.assertEqual(getattr(caught.exception, 'task_store_error_code', None),
                         REMOTE_TEST_RECEIPT_STALE)
        self.assertEqual(self.store.get(TASK_ID)['remote_test_receipts'], [later])

    def test_receipt_recorded_between_the_read_and_append_keeps_the_old_run_out(self):
        later = self._receipt(
            ended_at='2026-11-09T09:00:00Z', host='ec2-1',
            recorded_at=LATER_RECORDED_AT)
        self._append_dispatch()
        run = finish_fixtures._make_run(RUN_ID_INT, NONCE)
        zip_bytes = self._artifact_zip()
        store = _InjectingStore(self.store, later)

        outcome = remote_test._hosted_finish(
            store, TASK_ID, self.task, run, NONCE,
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=self._finish_get(zip_bytes),
            get_bytes=self._finish_get_bytes(zip_bytes),
        )

        self.assertEqual(outcome['result'], 'UNKNOWN')
        self.assertEqual(outcome['code'], remote_test.HOSTED_STALE_PENDING)
        stored = self.store.get(TASK_ID)
        self.assertEqual(stored['remote_test_receipts'], [later])
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'RECORDED')


if __name__ == '__main__':
    unittest.main()
