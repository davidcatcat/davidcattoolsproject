"""#3662 P3: a run named for this request but failing a check is reported, not absent.

Synthetic values only; GitHub calls are injected, no network call is made and
no credential-shaped string is used.
"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from llmtool import github_identity
from llmtool import remote_test as rt
from llmtool import selfdev_test_backend
from llmtool import task_advance
from llmtool.task_store import TaskStore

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
REF = finish_fixtures.REF
MODULES = finish_fixtures.MODULES
EXECUTOR_TASK = finish_fixtures.EXECUTOR_TASK
RUN_ID_INT = finish_fixtures.RUN_ID_INT
LISTING_RUN_ID = RUN_ID_INT + 1
BASE_TIME = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
RUNS_PREFIX = 'actions/workflows/llmtool-remote-test.yml/runs'


def _listing_path():
    return (f'{RUNS_PREFIX}?event=workflow_dispatch&branch=main'
            '&per_page=100&page=1')


def _make_run(run_id, nonce, **changes):
    run = {
        'id': run_id,
        'event': 'workflow_dispatch',
        'display_title': rt._HOSTED_TITLE_PREFIX + nonce,
        'head_branch': 'main',
        'path': rt._HOSTED_WORKFLOW_PATH,
        'actor': {'login': rt._hosted_actors()[0]},
        'triggering_actor': {'login': rt._hosted_actors()[0]},
    }
    run.update(changes)
    return run


class HostedUntrustedMatchTests(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def _store_with_old_dispatch(self, name, nonce):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        store.append_remote_test_dispatch(TASK_ID, {
            'nonce': nonce,
            'sha': SHA,
            'executor_task': EXECUTOR_TASK,
            'modules': list(MODULES),
            'dispatched_at': '2026-11-09T11:00:00Z',
            'run_id': None,
            'state': 'DISPATCHED',
        })
        return store

    def test_each_failed_check_is_unknown_and_never_given_up(self):
        cases = (
            ('branch', {'head_branch': 'feature/other'}),
            ('workflow path', {'path': '.github/workflows/other.yml'}),
            ('actor', {'actor': {'login': 'other-login'}}),
            ('triggering actor', {'triggering_actor': {'login': 'other-login'}}),
        )
        for index, (label, changes) in enumerate(cases):
            with self.subTest(check=label):
                nonce = f'{index + 1:032x}'
                store = self._store_with_old_dispatch(f'tasks-{index}', nonce)
                paths = []

                def fake_get(path, nonce=nonce, changes=changes, paths=paths):
                    paths.append(path)
                    if path == rt._HOSTED_WORKFLOW_API_PATH:
                        return {'state': 'active'}
                    if path == _listing_path():
                        return {'total_count': 1, 'workflow_runs': [
                            _make_run(RUN_ID_INT, nonce, **changes)]}
                    raise AssertionError(f'Unexpected GET path: {path}')

                def forbidden_post(path, body):
                    raise AssertionError('POST must not be called')

                result = rt._run_hosted(
                    store, TASK_ID, store.get(TASK_ID),
                    executor_task=EXECUTOR_TASK, sha=SHA, ref=REF,
                    modules=MODULES, get=fake_get, post=forbidden_post,
                    now=BASE_TIME)
                self.assertEqual(
                    (result['result'], result['code']),
                    ('UNKNOWN', rt.HOSTED_RUN_UNTRUSTED_MATCH))
                self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH, _listing_path()])
                stored = store.get(TASK_ID)
                entry = stored['remote_test_dispatches'][0]
                self.assertEqual(entry['state'], 'DISPATCHED')
                self.assertIsNone(entry['run_id'])
                self.assertEqual(
                    [item['code'] for item in stored['remote_test_outcomes']],
                    [rt.HOSTED_RUN_UNTRUSTED_MATCH])
                self.assertNotIn(rt.HOSTED_RUN_UNTRUSTED_MATCH,
                                 selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)
                record = {
                    'completion': {'executor_task_id': EXECUTOR_TASK},
                    'remote_test_outcomes': stored['remote_test_outcomes'],
                }
                self.assertEqual(
                    task_advance._remote_test_hosted_unavailable_count(
                        record, {'result_head': SHA}),
                    0)

    def test_passing_run_in_same_listing_is_still_taken(self):
        nonce = 'f' * 32
        store = self._store_with_old_dispatch('tasks-passing', nonce)
        untrusted = _make_run(RUN_ID_INT, nonce, head_branch='feature/other')
        valid = _make_run(LISTING_RUN_ID, nonce)

        def fake_get(path, untrusted=untrusted, valid=valid):
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path == _listing_path():
                return {'total_count': 2, 'workflow_runs': [untrusted, valid]}
            raise AssertionError(f'Unexpected GET path: {path}')

        def forbidden_post(path, body):
            raise AssertionError('POST must not be called')

        tag, run, returned_nonce = rt._hosted_start(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=forbidden_post, now=BASE_TIME)
        self.assertEqual((tag, run), ('RUN', valid))
        self.assertEqual(returned_nonce, nonce)
        stored = store.get(TASK_ID)['remote_test_dispatches'][0]
        self.assertEqual(stored['state'], 'RUN_FOUND')
        self.assertEqual(stored['run_id'], LISTING_RUN_ID)


if __name__ == '__main__':
    unittest.main()
