"""#3662 P2: hosted start uses a dispatch answer's run identity and disabled refusal.

Synthetic values only; GitHub calls are injected, no network call is made and
no credential-shaped string is used.
"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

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


def _answer(kind, reason=None, run_id=None):
    return rt._HostedAnswer(kind, reason=reason, run_id=run_id)


def _dispatch_post(status, answer):
    def post(path, body):
        if path != rt._HOSTED_DISPATCH_PATH:
            raise AssertionError(f'Unexpected POST path: {path}')
        return status, answer
    return post


def _make_run(run_id, nonce, **changes):
    run = {
        'id': run_id,
        'event': 'workflow_dispatch',
        'display_title': rt._HOSTED_TITLE_PREFIX + nonce,
        'head_branch': 'main',
        'path': rt._HOSTED_WORKFLOW_PATH,
        'actor': {'login': rt._HOSTED_ACTORS[0]},
        'triggering_actor': {'login': rt._HOSTED_ACTORS[0]},
    }
    run.update(changes)
    return run


class HostedStartAnswerUsedTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def _new_store(self, name):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        return store

    def _start(self, store, get, post):
        return rt._hosted_start(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=get, post=post, now=BASE_TIME)

    def test_accepted_run_identity_uses_that_run_without_listing(self):
        store = self._new_store('tasks-accepted')
        paths = []

        def fake_get(path):
            paths.append(path)
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path == f'actions/runs/{RUN_ID_INT}':
                nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
                return _make_run(RUN_ID_INT, nonce)
            raise AssertionError(f'Unexpected GET path: {path}')

        post = _dispatch_post('DISPATCHED', _answer('ACCEPTED', run_id=RUN_ID_INT))
        tag, run, nonce = self._start(store, fake_get, post)

        self.assertEqual(tag, 'RUN')
        self.assertEqual(run['id'], RUN_ID_INT)
        self.assertEqual(nonce,
                         store.get(TASK_ID)['remote_test_dispatches'][0]['nonce'])
        self.assertEqual(paths, [
            rt._HOSTED_WORKFLOW_API_PATH,
            f'actions/runs/{RUN_ID_INT}',
        ])
        stored = store.get(TASK_ID)['remote_test_dispatches'][0]
        self.assertEqual(stored['state'], 'RUN_FOUND')
        self.assertEqual(stored['run_id'], RUN_ID_INT)

    def test_invalid_answer_run_identity_never_reads_a_run(self):
        for index, bad_id in enumerate((0, -1, True, str(RUN_ID_INT))):
            with self.subTest(run_id=bad_id):
                store = self._new_store(f'tasks-bad-id-{index}')
                paths = []

                def fake_get(path, store=store, paths=paths):
                    paths.append(path)
                    if path == rt._HOSTED_WORKFLOW_API_PATH:
                        return {'state': 'active'}
                    if path.startswith(RUNS_PREFIX):
                        nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
                        return {'total_count': 1,
                                'workflow_runs': [_make_run(LISTING_RUN_ID, nonce)]}
                    raise AssertionError(f'Unexpected GET path: {path}')

                post = _dispatch_post('DISPATCHED',
                                      _answer('ACCEPTED', run_id=bad_id))
                tag, run, _nonce = self._start(store, fake_get, post)
                self.assertEqual(tag, 'RUN')
                self.assertEqual(run['id'], LISTING_RUN_ID)
                self.assertEqual(paths, [
                    rt._HOSTED_WORKFLOW_API_PATH,
                    f'{RUNS_PREFIX}?event=workflow_dispatch&branch=main'
                    '&per_page=100&page=1',
                ])

    def test_untrusted_run_identity_falls_back_to_listing(self):
        def unreadable(nonce):
            raise OSError('run unreadable')

        def changed(**changes):
            def make(nonce):
                return _make_run(RUN_ID_INT, nonce, **changes)
            return make

        def other_request(nonce):
            return _make_run(RUN_ID_INT, 'c' * 32)

        cases = (
            ('unreadable', unreadable),
            ('not a dict', lambda nonce: None),
            ('wrong id', changed(id=RUN_ID_INT + 1)),
            ('id not an int', changed(id=str(RUN_ID_INT))),
            ('another request', other_request),
            ('another workflow', changed(path='.github/workflows/other.yml')),
            ('another branch', changed(head_branch='feature/other')),
            ('not manually started', changed(event='push')),
            ('missing event', changed(event=None)),
            ('actor not accepted', changed(actor={'login': 'other-login'})),
            ('actor missing', changed(actor=None)),
            ('triggering actor not accepted',
             changed(triggering_actor={'login': 'other-login'})),
            ('triggering actor missing', changed(triggering_actor=None)),
        )
        for index, (label, make_run) in enumerate(cases):
            with self.subTest(label=label):
                store = self._new_store(f'tasks-{index}')
                paths = []

                def fake_get(path, store=store, make_run=make_run):
                    paths.append(path)
                    if path == rt._HOSTED_WORKFLOW_API_PATH:
                        return {'state': 'active'}
                    nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
                    if path == f'actions/runs/{RUN_ID_INT}':
                        return make_run(nonce)
                    if path.startswith(RUNS_PREFIX):
                        return {'total_count': 1,
                                'workflow_runs': [_make_run(LISTING_RUN_ID, nonce)]}
                    raise AssertionError(f'Unexpected GET path: {path}')

                post = _dispatch_post('DISPATCHED',
                                      _answer('ACCEPTED', run_id=RUN_ID_INT))
                tag, run, nonce = self._start(store, fake_get, post)

                self.assertEqual(tag, 'RUN')
                self.assertEqual(run['id'], LISTING_RUN_ID)
                self.assertEqual(nonce,
                                 store.get(TASK_ID)['remote_test_dispatches'][0]['nonce'])
                self.assertEqual(paths, [
                    rt._HOSTED_WORKFLOW_API_PATH,
                    f'actions/runs/{RUN_ID_INT}',
                    f'{RUNS_PREFIX}?event=workflow_dispatch&branch=main'
                    '&per_page=100&page=1',
                ])
                stored = store.get(TASK_ID)['remote_test_dispatches'][0]
                self.assertEqual(stored['state'], 'RUN_FOUND')
                self.assertEqual(stored['run_id'], LISTING_RUN_ID)

    def test_untrusted_answer_identity_is_reported_by_the_listing(self):
        store = self._new_store('tasks-untrusted-answer')
        paths = []

        def fake_get(path):
            paths.append(path)
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
            if path == f'actions/runs/{RUN_ID_INT}':
                return _make_run(RUN_ID_INT, nonce, head_branch='feature/other')
            if path.startswith(RUNS_PREFIX):
                return {'total_count': 1, 'workflow_runs': [
                    _make_run(RUN_ID_INT, nonce, head_branch='feature/other')]}
            raise AssertionError(f'Unexpected GET path: {path}')

        post = _dispatch_post('DISPATCHED', _answer('ACCEPTED', run_id=RUN_ID_INT))
        result = self._start(store, fake_get, post)
        nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
        self.assertEqual(
            result, ('OUTCOME', 'UNKNOWN', rt.HOSTED_RUN_UNTRUSTED_MATCH, nonce))
        self.assertEqual(paths, [
            rt._HOSTED_WORKFLOW_API_PATH,
            f'actions/runs/{RUN_ID_INT}',
            f'{RUNS_PREFIX}?event=workflow_dispatch&branch=main'
            '&per_page=100&page=1',
        ])
        stored = store.get(TASK_ID)['remote_test_dispatches'][0]
        self.assertEqual(stored['state'], 'DISPATCHED')
        self.assertIsNone(stored['run_id'])

    def test_disabled_refusal_stops_like_pre_send_disabled_and_leaves_no_start(self):
        store = self._new_store('tasks-disabled')

        def refusal_get(path):
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            raise AssertionError(f'Unexpected GET path: {path}')

        post = _dispatch_post('UNCONFIRMED',
                              _answer('REFUSED', reason='WORKFLOW_DISABLED'))
        result = self._start(store, refusal_get, post)
        self.assertEqual(
            result, ('OUTCOME', 'UNAVAILABLE', rt.HOSTED_WORKFLOW_DISABLED, None))
        stored = store.get(TASK_ID)
        self.assertEqual(stored['remote_test_dispatches'][0]['state'], 'ABANDONED')
        self.assertEqual(
            [item for item in stored['remote_test_dispatches']
             if item['state'] in ('DISPATCHED', 'RUN_FOUND')],
            [],
        )

        main_store = self._new_store('tasks-disabled-main')

        def disabled_get(path):
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'disabled_manually'}
            raise AssertionError(f'Unexpected GET path: {path}')

        def forbidden_post(path, body):
            raise AssertionError('POST must not be called when workflow is disabled')

        main_result = self._start(main_store, disabled_get, forbidden_post)
        self.assertEqual(result, main_result)
        self.assertEqual(main_store.get(TASK_ID).get('remote_test_dispatches', []), [])

        outcome_store = self._new_store('tasks-disabled-outcome')

        def outcome_get(path):
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            raise AssertionError(f'Unexpected GET path: {path}')

        outcome = rt._run_hosted(
            outcome_store, TASK_ID, outcome_store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=outcome_get, post=post, now=BASE_TIME)
        self.assertEqual(
            (outcome['result'], outcome['code']),
            ('UNAVAILABLE', rt.HOSTED_WORKFLOW_DISABLED),
        )
        self.assertNotIn(rt.HOSTED_WORKFLOW_DISABLED,
                         selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)
        record = {
            'completion': {'executor_task_id': EXECUTOR_TASK},
            'remote_test_outcomes': outcome_store.get(TASK_ID)['remote_test_outcomes'],
        }
        self.assertEqual(
            task_advance._remote_test_hosted_unavailable_count(
                record, {'result_head': SHA}),
            0,
        )

    def test_accepted_without_identity_uses_listing_as_on_main(self):
        store = self._new_store('tasks-accepted-no-id')
        paths = []

        def fake_get(path):
            paths.append(path)
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            if path.startswith(RUNS_PREFIX):
                nonce = store.get(TASK_ID)['remote_test_dispatches'][0]['nonce']
                return {'total_count': 1,
                        'workflow_runs': [_make_run(RUN_ID_INT, nonce)]}
            raise AssertionError(f'Unexpected GET path: {path}')

        post = _dispatch_post('DISPATCHED', _answer('ACCEPTED'))
        tag, run, nonce = self._start(store, fake_get, post)
        self.assertEqual(tag, 'RUN')
        self.assertEqual(run['id'], RUN_ID_INT)
        self.assertEqual(nonce,
                         store.get(TASK_ID)['remote_test_dispatches'][0]['nonce'])
        self.assertEqual(paths, [
            rt._HOSTED_WORKFLOW_API_PATH,
            f'{RUNS_PREFIX}?event=workflow_dispatch&branch=main&per_page=100&page=1',
        ])
        stored = store.get(TASK_ID)['remote_test_dispatches'][0]
        self.assertEqual(stored['state'], 'RUN_FOUND')
        self.assertEqual(stored['run_id'], RUN_ID_INT)

    def test_no_answer_stays_unconfirmed_without_lookup(self):
        store = self._new_store('tasks-no-answer')
        paths = []

        def fake_get(path):
            paths.append(path)
            if path == rt._HOSTED_WORKFLOW_API_PATH:
                return {'state': 'active'}
            raise AssertionError(f'Unexpected GET path: {path}')

        post = _dispatch_post('UNCONFIRMED', _answer('NO_ANSWER'))
        result = self._start(store, fake_get, post)
        stored = store.get(TASK_ID)['remote_test_dispatches'][0]
        self.assertEqual(result[0], 'OUTCOME')
        self.assertEqual(result[1], 'UNAVAILABLE')
        self.assertEqual(result[2], 'HOSTED_DISPATCH_UNCONFIRMED')
        self.assertEqual(result[3], stored['nonce'])
        self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
        self.assertEqual(stored['state'], 'DISPATCHED')

    def test_other_refusals_stay_unconfirmed_without_lookup(self):
        expected_codes = {
            'WORKFLOW_NOT_FOUND': rt.HOSTED_WORKFLOW_NOT_FOUND,
            'INPUT_REFUSED': rt.HOSTED_INPUT_REFUSED,
        }
        for index, reason in enumerate(('WORKFLOW_NOT_FOUND', 'INPUT_REFUSED', 'OTHER')):
            with self.subTest(reason=reason):
                store = self._new_store(f'tasks-refused-{index}')
                paths = []

                def fake_get(path, store=store, paths=paths):
                    paths.append(path)
                    if path == rt._HOSTED_WORKFLOW_API_PATH:
                        return {'state': 'active'}
                    raise AssertionError(f'Unexpected GET path: {path}')

                post = _dispatch_post('UNCONFIRMED',
                                      _answer('REFUSED', reason=reason))
                result = self._start(store, fake_get, post)
                stored = store.get(TASK_ID)['remote_test_dispatches'][0]
                self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
                if reason in expected_codes:
                    code = expected_codes[reason]
                    self.assertEqual(result, ('OUTCOME', 'UNAVAILABLE', code, None))
                    self.assertEqual(stored['state'], 'ABANDONED')
                else:
                    self.assertEqual(result[0], 'OUTCOME')
                    self.assertEqual(result[1], 'UNAVAILABLE')
                    self.assertEqual(result[2], 'HOSTED_DISPATCH_UNCONFIRMED')
                    self.assertEqual(result[3], stored['nonce'])
                    self.assertEqual(stored['state'], 'DISPATCHED')


if __name__ == '__main__':
    unittest.main()
