"""#3881: AGY quota stops need a parsed structured result, not free text.

The AGY route used to record AGY_QUOTA_EXHAUSTED whenever stderr or the error
field mentioned quota, RESOURCE_EXHAUSTED or a rate limit. That blocked AGY for
the quota window even when the Owner saw tokens remaining. Now only the parsed
RESOURCE_EXHAUSTED status with a valid conversation id is a quota stop. A
free-text match alone is AGY_QUOTA_TEXT_UNCONFIRMED: a transient route-level
unavailable outcome with no quota observation and no stderr text in the refusal.

The fixtures are synthetic and hold no credential-shaped text.
"""

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from llmtool import task_submission_cli as cli
from llmtool import worker_availability, worker_availability_route
from llmtool.developer_routes import base
from llmtool.developer_routes.agy import (
    AGY_QUOTA_TEXT_UNCONFIRMED, AgyRoute)
from llmtool.developer_routes.base import RouteError

HEAD = 'a' * 40
POLICY = 'f' * 64
MODEL = 'agy-model-1'
CONVERSATION = 'conv-0123abcd'
LOG = 'model_resolver: Resolving model %s\n' % MODEL
QUOTA = {'condition': 'QUOTA_EXHAUSTED'}


def _agy_result(**changes):
    value = {'conversation_id': CONVERSATION, 'status': 'SUCCESS',
             'response': 'Edited the file.',
             'usage': {'input_tokens': 50, 'output_tokens': 9}}
    value.update(changes)
    return json.dumps(value).encode('utf-8')


class _Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return [], POLICY

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': POLICY}


def _runner(code, stdout, stderr=b'', log=None):
    def run(argv, cwd, env, timeout):
        if log is not None:
            Path(argv[argv.index('--log-file') + 1]).write_text(log, encoding='utf-8')
        return code, stdout, stderr
    run.last_cleanup_status = 'CONFIRMED'
    return run


class _AgyFixture(AgyRoute):
    def build_env(self, tmpdir):
        return {'PATH': '/usr/bin:/bin', 'TMPDIR': tmpdir}


class _Store:
    def __init__(self):
        self.writes = []

    def record_worker_observation(self, **kwargs):
        self.writes.append(kwargs)

    def get_worker_observations(self):
        return {}


class _CaptureStore:
    """Capture the exact Developer record the AGY refusal writer saves."""

    def __init__(self):
        self.saved_developer = None

    def compare_and_update(self, task_id, *, expected, developer):
        self.saved_developer = json.loads(json.dumps(developer))
        return {'task_id': task_id, 'developer': developer}


def _record(code, *, evidence=None, state='BLOCKED'):
    execution = {'status': 'BLOCKED'}
    if evidence is not None:
        execution['provider_evidence'] = dict(evidence)
    return {'task_id': '1' * 32, 'developer': {
        'provider_profile': 'agy', 'assignment_id': 'a' * 32, 'state': state,
        'error_code': code, 'execution': execution}}


class AgyRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.snapshot = SimpleNamespace(branch='main', head=HEAD, clean=True)
        for patch in (
                mock.patch.object(base.task_completion, 'collect_git_snapshot',
                                  return_value=self.snapshot),
                mock.patch.object(base, '_git_status_paths', return_value=())):
            patch.start()
            self.addCleanup(patch.stop)
        self.route = _AgyFixture({'executable': '/bin/true'})

    def run_route(self, stdout, stderr=b'', code=0):
        request = {'root': self.root, 'effort': 'low', 'expected_branch': 'main',
                   'expected_head': HEAD, 'write_paths': ['x.txt'],
                   'executable': '/bin/true', 'prompt': 'Edit x.txt.',
                   'model': MODEL, 'log_path': 'agy.log'}
        return base.run_route(
            self.route, request, gate=lambda: True,
            runner=_runner(code, stdout, stderr, log=LOG),
            boundary=_Boundary(), snapshot=lambda root: {'files': {}})

    def test_structured_quota_result_is_still_a_quota_stop(self):
        with self.assertRaises(RouteError) as caught:
            self.run_route(_agy_result(status='RESOURCE_EXHAUSTED'),
                           stderr=b'rate limit')
        error = caught.exception
        self.assertEqual(error.code, 'AGY_QUOTA_EXHAUSTED')
        self.assertEqual(error.provider_evidence, QUOTA)

    def test_stderr_quota_text_is_unconfirmed(self):
        for stderr in (b'RESOURCE_EXHAUSTED', b'rate limit reached',
                       b'quota exceeded'):
            with self.subTest(stderr=stderr):
                with self.assertRaises(RouteError) as caught:
                    self.run_route(b'', stderr=stderr)
                error = caught.exception
                self.assertEqual(error.code, AGY_QUOTA_TEXT_UNCONFIRMED)
                self.assertIsNone(error.provider_evidence)
                self.assertEqual(error.facts, {})
                self.assertIsNone(error.blocked_reason)
                self.assertEqual(error.stderr_excerpt, '')

    def test_error_field_quota_text_is_unconfirmed(self):
        with self.assertRaises(RouteError) as caught:
            self.run_route(_agy_result(status='FAILED', error='quota exceeded'))
        error = caught.exception
        self.assertEqual(error.code, AGY_QUOTA_TEXT_UNCONFIRMED)
        self.assertIsNone(error.provider_evidence)
        self.assertEqual(error.facts, {})
        self.assertIsNone(error.blocked_reason)

    def test_status_quota_text_is_unconfirmed(self):
        with self.assertRaises(RouteError) as caught:
            self.run_route(_agy_result(status='rate limit reached'))
        self.assertEqual(caught.exception.code, AGY_QUOTA_TEXT_UNCONFIRMED)
        self.assertIsNone(caught.exception.provider_evidence)

    def test_no_stderr_or_provider_text_reaches_the_refusal(self):
        sentinel = 'UNTRUSTED-STDERR-TEXT-3881'
        with self.assertRaises(RouteError) as caught:
            self.run_route(b'', stderr=('quota ' + sentinel).encode())
        error = caught.exception
        rendered = ' '.join((error.code, repr(error.facts), str(error),
                             repr(error.progress)))
        self.assertNotIn(sentinel, rendered)
        self.assertEqual(error.stderr_excerpt, '')

        with self.assertRaises(RouteError) as caught:
            self.run_route(_agy_result(status='FAILED', error='rate limit ' + sentinel))
        error = caught.exception
        rendered = ' '.join((error.code, repr(error.facts), str(error),
                             repr(error.progress)))
        self.assertNotIn(sentinel, rendered)
        self.assertEqual(error.stderr_excerpt, '')

    def test_free_text_refusal_persists_no_stderr_or_provider_text(self):
        sentinel = 'UNTRUSTED-TEXT-3881'
        cases = (
            ('stderr', b'', ('quota ' + sentinel).encode()),
            ('error field',
             _agy_result(status='FAILED', error='rate limit ' + sentinel), b''),
        )
        for label, stdout, stderr in cases:
            with self.subTest(source=label):
                with self.assertRaises(RouteError) as caught:
                    self.run_route(stdout, stderr=stderr)
                error = caught.exception
                self.assertEqual(error.code, AGY_QUOTA_TEXT_UNCONFIRMED)
                rendered = ' '.join((error.code, repr(error.facts), str(error),
                                     repr(error.progress), error.stderr_excerpt or ''))
                self.assertNotIn(sentinel, rendered)
                store = _CaptureStore()
                cli._persist_agy_route_refusal(
                    store, '1' * 32, {'provider_profile': 'agy'}, error, model=MODEL,
                    result=None, owner_gate_denied=False,
                    expected_developer={'provider_profile': 'agy'})
                saved = store.saved_developer
                self.assertIsNotNone(saved)
                self.assertEqual(saved['error_code'], AGY_QUOTA_TEXT_UNCONFIRMED)
                self.assertNotIn(sentinel, json.dumps(saved, sort_keys=True))
                self.assertNotIn(sentinel, saved.get('stderr_excerpt') or '')
                self.assertNotIn('provider_evidence', saved.get('execution') or {})


class WorkerObservationTests(unittest.TestCase):
    def test_structured_quota_result_records_a_quota_fail(self):
        record = _record('AGY_QUOTA_EXHAUSTED', evidence=QUOTA)
        self.assertEqual(worker_availability.classify(record),
                         worker_availability.QUOTA_EXHAUSTED)
        store = _Store()
        with mock.patch.object(worker_availability, 'route_pause_after',
                               return_value=100):
            result = worker_availability.observe(store, record)
        self.assertEqual(result, worker_availability.QUOTA_EXHAUSTED)
        self.assertEqual([item['layer'] for item in store.writes], ['quota'])
        self.assertEqual(store.writes[0]['status'], 'FAIL')

    def test_unconfirmed_code_records_no_quota_observation(self):
        for code in (AGY_QUOTA_TEXT_UNCONFIRMED,):
            with self.subTest(code=code):
                record = _record(code)
                self.assertIsNone(worker_availability.classify(record))
                store = _Store()
                with mock.patch.object(worker_availability, 'route_pause_after',
                                       return_value=100):
                    result = worker_availability.observe(store, record)
                self.assertEqual(result, 'COUNT')
                self.assertEqual([item['layer'] for item in store.writes],
                                 ['runtime'])


class RouteClassificationTests(unittest.TestCase):
    def test_unconfirmed_code_is_a_route_failure_not_a_provider_result(self):
        record = _record(AGY_QUOTA_TEXT_UNCONFIRMED)
        self.assertTrue(worker_availability_route.route_failure(record))
        self.assertIn(AGY_QUOTA_TEXT_UNCONFIRMED,
                      worker_availability_route._ROUTE_FAILURE_CODES['agy'])
        self.assertNotIn(AGY_QUOTA_TEXT_UNCONFIRMED,
                         worker_availability_route._ROUTE_NEVER_COUNT_CODES)
        self.assertIsNone(worker_availability.classify(record))

    def test_unconfirmed_code_is_not_a_quota_stop_code(self):
        self.assertNotIn(AGY_QUOTA_TEXT_UNCONFIRMED,
                         worker_availability._ROUTE_CODES['agy'])


if __name__ == '__main__':
    unittest.main()
