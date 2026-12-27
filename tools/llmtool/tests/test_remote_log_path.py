"""#3340: pin ``is_valid_remote_log_path`` and its three consumers.

``remote_log_path.is_valid_remote_log_path`` is the one check that keeps any
other path out of a stored EC2 receipt. The first class pins the function. The
other three classes drive each consumer through a public entry with a receipt
that is valid except for its ``remote_log_path``: the receipt is refused with
a bad path and accepted with the exact legacy path.

* ``remote_test``: ``run_remote_test`` (the receipt arrives from the transport).
* ``task_store``: ``TaskStore.append_remote_test_receipt``.
* ``main_incident_store``: ``append_remote_test``.

All values are synthetic path shapes; no credential-shaped strings are used.
"""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import main_incident as mi
from llmtool import main_incident_store as incident_store
from llmtool import remote_test
from llmtool.errors import LLMToolError
from llmtool.remote_log_path import is_valid_remote_log_path
from llmtool.task_store import TaskStore, new_id
from llmtool.task_submission_cli import _record

import review_trust_fixture
import worker_policy_fixture


_temp_home_dir = None
_temp_home_env = None


def setUpModule():
    global _temp_home_dir, _temp_home_env
    _temp_home_dir = tempfile.TemporaryDirectory()
    try:
        home = Path(_temp_home_dir.name).resolve()
        state_home = home / 'state'
        config_home = home / 'config'
        state_home.mkdir(mode=0o700)
        config_home.mkdir(mode=0o700)
        _temp_home_env = patch.dict(
            os.environ,
            {
                'HOME': str(home),
                'XDG_STATE_HOME': str(state_home),
                'XDG_CONFIG_HOME': str(config_home),
            },
        )
        _temp_home_env.start()
        try:
            review_trust_fixture.start_module()
        except BaseException:
            _temp_home_env.stop()
            _temp_home_env = None
            raise
    except BaseException:
        _temp_home_dir.cleanup()
        _temp_home_dir = None
        raise


def tearDownModule():
    global _temp_home_dir, _temp_home_env
    try:
        review_trust_fixture.stop_module()
    finally:
        try:
            if _temp_home_env is not None:
                _temp_home_env.stop()
                _temp_home_env = None
        finally:
            if _temp_home_dir is not None:
                _temp_home_dir.cleanup()
                _temp_home_dir = None


VALID = '/tmp/llmtool-remote-log.Abc123/remote-test.log'
SHA = 'a' * 40

# Every shape the function must refuse, as JSON-safe values so each consumer
# can store them in a receipt.
BAD_STRINGS = (
    ('empty string', ''),
    ('empty suffix', '/tmp/llmtool-remote-log./remote-test.log'),
    ('hyphen in suffix', '/tmp/llmtool-remote-log.ab-c/remote-test.log'),
    ('underscore in suffix', '/tmp/llmtool-remote-log.ab_c/remote-test.log'),
    ('space in suffix', '/tmp/llmtool-remote-log.ab c/remote-test.log'),
    ('dot in suffix', '/tmp/llmtool-remote-log.ab.c/remote-test.log'),
    ('dots as suffix', '/tmp/llmtool-remote-log../remote-test.log'),
    ('non-ASCII letter in suffix', '/tmp/llmtool-remote-log.abé/remote-test.log'),
    ('non-ASCII digit in suffix', '/tmp/llmtool-remote-log.٣/remote-test.log'),
    ('extra directory level', '/tmp/llmtool-remote-log.Abc123/extra/remote-test.log'),
    ('directory level before the log directory',
     '/tmp/extra/llmtool-remote-log.Abc123/remote-test.log'),
    ('dot-dot segment', '/tmp/llmtool-remote-log.Abc123/../remote-test.log'),
    ('dot-dot segment before the log directory',
     '/tmp/../tmp/llmtool-remote-log.Abc123/remote-test.log'),
    ('trailing newline', VALID + '\n'),
    ('trailing NUL', VALID + '\x00'),
    ('different file name', '/tmp/llmtool-remote-log.Abc123/other.log'),
    ('file name with another extension', '/tmp/llmtool-remote-log.Abc123/remote-test.txt'),
    ('file name with different case', '/tmp/llmtool-remote-log.Abc123/Remote-test.log'),
    ('no file name', '/tmp/llmtool-remote-log.Abc123/'),
    ('no leading slash', 'tmp/llmtool-remote-log.Abc123/remote-test.log'),
    ('other temp directory', '/var/tmp/llmtool-remote-log.Abc123/remote-test.log'),
    ('other directory name', '/tmp/llmtool-remote-logs.Abc123/remote-test.log'),
    ('no dot after the name', '/tmp/llmtool-remote-logAbc123/remote-test.log'),
    ('prefix text', 'x' + VALID),
    ('leading space', ' ' + VALID),
    ('URL prefix', 'file://' + VALID),
    ('suffix text', VALID + 'x'),
    ('trailing slash', VALID + '/'),
    ('trailing space', VALID + ' '),
    ('second path appended', VALID + VALID),
)
BAD_NON_STRINGS = (
    ('integer', 5),
    ('float', 1.5),
    ('boolean', True),
    ('list holding the path', [VALID]),
    ('dict', {'path': VALID}),
)
BAD_VALUES = BAD_STRINGS + BAD_NON_STRINGS


class StrSubclass(str):
    pass


class RemoteLogPathFunctionTests(unittest.TestCase):
    def test_none_is_valid(self):
        self.assertIs(is_valid_remote_log_path(None), True)

    def test_exact_legacy_form_is_valid(self):
        for value in (VALID,
                      '/tmp/llmtool-remote-log.a/remote-test.log',
                      '/tmp/llmtool-remote-log.0/remote-test.log',
                      '/tmp/llmtool-remote-log.ABCxyz0189/remote-test.log',
                      '/tmp/llmtool-remote-log.' + 'z' * 64 + '/remote-test.log'):
            with self.subTest(value=value):
                self.assertIs(is_valid_remote_log_path(value), True)

    def test_every_other_string_is_refused(self):
        for label, value in BAD_STRINGS:
            with self.subTest(label):
                self.assertIs(is_valid_remote_log_path(value), False)

    def test_every_non_string_is_refused(self):
        for label, value in BAD_NON_STRINGS + (
                ('bytes', VALID.encode()), ('bytearray', bytearray(VALID.encode())),
                ('tuple holding the path', (VALID,)), ('integer zero', 0),
                ('empty list', []), ('empty dict', {})):
            with self.subTest(label):
                self.assertIs(is_valid_remote_log_path(value), False)

    def test_string_subclass_is_refused_even_with_a_valid_path(self):
        self.assertIs(is_valid_remote_log_path(StrSubclass(VALID)), False)

    def test_none_is_the_only_non_path_accepted(self):
        for value in (False, 0, '', b'', [], {}):
            with self.subTest(value=repr(value)):
                self.assertIs(is_valid_remote_log_path(value), False)


def _remote_test_store():
    return SimpleNamespace(task={
        'task_id': '1' * 32, 'run_id': '2' * 32, 'pm_session_id': 'pm-' + '3' * 32,
        'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
        'completion': {'evidence': {
            'common_dir': '/repo/.git',
            'result': {'result_head': SHA},
        }},
        'developer': {
            'read_paths': ['tools/llmtool/tests/test_remote_test.py'],
            'write_paths': [],
            'direct_result_callback': {
                'state': 'PM_EVIDENCE_READY',
                'evidence': {'common_dir': '/repo/.git',
                             'result': {'result_head': SHA},
                             'tests': [{'path': 'tools/llmtool/tests/test_remote_test.py'}]},
            }},
        'remote_test_receipts': [], 'completion_events': [],
        'completion_event_tombstones': [], 'remote_test_outcomes': [],
        'published_pr': None,
    })


class _RemoteTestStore:
    """The store surface ``run_remote_test`` uses; it keeps what it is given."""

    def __init__(self):
        self.task = _remote_test_store().task

    def get(self, task_id):
        if task_id != self.task['task_id']:
            raise KeyError(task_id)
        return self.task

    def append_remote_test_receipt(self, task_id, receipt):
        self.task['remote_test_receipts'].append(receipt)
        return receipt

    def record_published_pr(self, task_id, pr, head_sha):
        self.task['published_pr'] = {
            'pr': pr, 'head_sha': head_sha, 'recorded_at': '2026-10-27T00:00:00Z'}
        return self.task['published_pr']

    def append_remote_test_outcome(self, task_id, outcome):
        counter = len(self.task['remote_test_outcomes'])
        self.task['remote_test_outcomes'].append(outcome)
        return {'outcome': outcome, 'counter': counter, 'created': True}

    def record_completion_event(self, task_id, **event):
        saved = dict(event, task_id=task_id, pm_session_id=self.task['pm_session_id'],
                     state='PENDING')
        self.task['completion_events'].append(saved)
        return {'event': saved, 'created': True}


class RemoteTestConsumerTests(unittest.TestCase):
    """``run_remote_test`` refuses a transport receipt whose path fails the check."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        from test_settings_migration import write_hosts
        self.config = Path(temp.name) / 'places.json'
        write_hosts(self.config, {
            'host': 'ec2.example.org', 'user': 'runner',
            'repo_path': '/home/runner/project', 'python': '/usr/bin/python3',
        })

    @staticmethod
    def receipt(path):
        return json.dumps({
            'result': 'PASS', 'exit_code': 0, 'source_sha': SHA,
            'tree': 'c' * 40, 'fetch_head': SHA, 'modules': ['test_remote_test'],
            'identity': {'uid': 65534}, 'started_at': '2026-10-27T00:00:00Z',
            'ended_at': '2026-10-27T00:00:01Z', 'elapsed_s': 1.0,
            'ran_total': 1, 'final': ['OK'], 'failures': [],
            'log_bytes': 0, 'log_sha256': 'd' * 64, 'remote_log_path': path,
        }, separators=(',', ':')).encode()

    def run_it(self, store, path):
        def transport(argv, script, timeout):
            return SimpleNamespace(stdout=self.receipt(path), stderr=b'', returncode=0)
        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=SHA)):
            return remote_test.run_remote_test(
                store.task['task_id'], executor_task='d6-task', sha=SHA,
                ref='refs/pull/425/head', modules=('test_remote_test',), pr=None,
                store=store, config_path=self.config, transport=transport)

    def test_receipt_with_the_exact_legacy_path_is_accepted(self):
        store = _RemoteTestStore()
        result = self.run_it(store, VALID)
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual([item['remote_log_path'] for item in
                          store.task['remote_test_receipts']], [VALID])

    def test_receipt_with_any_other_path_is_refused_and_not_stored(self):
        for label, path in BAD_VALUES:
            with self.subTest(label):
                store = _RemoteTestStore()
                result = self.run_it(store, path)
                self.assertEqual((result['result'], result['code']),
                                 ('UNKNOWN', 'RECEIPT_INVALID'))
                self.assertEqual(store.task['remote_test_receipts'], [])


def _task_store_receipt(task, **overrides):
    """One valid PASS remote-test receipt for ``task`` with its receipt_digest."""
    receipt = {
        'result': 'PASS', 'exit_code': 0, 'source_sha': 'a' * 40,
        'tree': 'b' * 40, 'fetch_head': 'a' * 40,
        'modules': ['test_task_store'], 'identity': {'uid': 65534},
        'started_at': '2026-10-27T00:00:00Z', 'ended_at': '2026-10-27T00:00:01Z',
        'elapsed_s': 1.0, 'ran_total': 1, 'final': ['OK'], 'failures': [],
        'log_bytes': 0, 'log_sha256': 'c' * 64, 'remote_log_path': None,
        'task_id': task['task_id'], 'run_id': task['run_id'],
        'executor_task': 'd6-task', 'pm_session': task['pm_session_id'],
        'command_digest': 'd' * 64,
    }
    receipt.update(overrides)
    receipt['receipt_digest'] = hashlib.sha256(json.dumps(
        receipt, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
        allow_nan=False).encode() + b'\n').hexdigest()
    return receipt


class TaskStoreConsumerTests(unittest.TestCase):
    """``TaskStore.append_remote_test_receipt`` refuses a receipt with a bad path."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        worker_policy_fixture.install(self)
        request = 'Bounded non-sensitive remote log path task.'
        task_id, run_id = new_id(), new_id()
        self.task = _record(
            task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        self.task.update(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                              'base_url': None},
            response='PM returned a bounded task.', error_code=None,
            pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                           'goal': 'Produce a proposal diff.',
                           'acceptance': ['the proposal is recorded']})
        self.store.create(self.task)

    def test_receipt_with_the_exact_legacy_path_is_accepted(self):
        receipt = _task_store_receipt(self.task, remote_log_path=VALID)
        self.assertEqual(self.store.append_remote_test_receipt(
            self.task['task_id'], receipt), receipt)
        self.assertEqual(self.store.get(self.task['task_id'])['remote_test_receipts'],
                         [receipt])

    def test_receipt_with_any_other_path_is_refused_and_not_stored(self):
        before = self.store.get(self.task['task_id'])
        for label, path in BAD_VALUES:
            with self.subTest(label):
                receipt = _task_store_receipt(self.task, remote_log_path=path)
                with self.assertRaises(LLMToolError) as caught:
                    self.store.append_remote_test_receipt(self.task['task_id'], receipt)
                self.assertEqual(caught.exception.task_store_error_code,
                                 'REMOTE_TEST_RECEIPT_INVALID')
                self.assertEqual(self.store.get(self.task['task_id']), before)


GOOD = '1' * 40
MID = '2' * 40
HEAD = '3' * 40
SESSION = 'pm-incident-test-session'
STAMP = '2026-11-13T00:00:00Z'
TESTS = ('test_alpha.AlphaTests.test_one', 'test_beta.BetaTests.test_two',
         'test_alpha.AlphaTests.test_three')


def _observation(tests, merges=(MID, HEAD)):
    rows = [{'pr': 10 + index} for index, _ in enumerate(merges)]
    return {
        'observed_at': STAMP, 'signal': [mi.LINUX], 'failing_head': merges[-1],
        'failing_runs': [{'kind': mi.LINUX, 'id': 101, 'conclusion': 'failure'}],
        'class': mi.CODE,
        'evidence': [{'code': 'TEST_FAILURE', 'kind': mi.LINUX, 'run': 101,
                      'tests': list(tests)}],
        'range': [{'sha': sha, 'pr': 10 + index} for index, sha in enumerate(merges)],
        'candidate_rows': rows,
        'attribution': {'attribution': mi.BATCH, 'rows': rows},
        'closure_available': False,
    }


class IncidentStoreConsumerTests(unittest.TestCase):
    """``main_incident_store.append_remote_test`` refuses a receipt with a bad path."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'state' / 'tasks'
        body = incident_store.new_record(
            pm_session_id=SESSION, observation=_observation(TESTS),
            last_good_head=GOOD, created_at=STAMP)
        self.incident = incident_store.create(body, self.root)['incident_id']

    def entry(self, path):
        receipt = {
            'result': 'PASS', 'exit_code': 0, 'source_sha': HEAD,
            'tree': 'c' * 40, 'fetch_head': HEAD, 'modules': ['test_alpha'],
            'identity': {'uid': 65534}, 'started_at': STAMP, 'ended_at': STAMP,
            'elapsed_s': 1.0, 'ran_total': 2, 'final': ['OK'], 'failures': [],
            'log_bytes': 10, 'log_sha256': 'd' * 64, 'remote_log_path': path,
            'incident_id': self.incident, 'command_digest': 'e' * 64,
        }
        receipt['receipt_digest'] = incident_store.remote_test_digest(receipt)
        return {'sha': HEAD, 'modules': ['test_alpha'], 'result': 'PASS', 'code': None,
                'receipt': receipt, 'where': 'EC2', 'recorded_at': STAMP}

    def append(self, entry):
        current = incident_store.get(self.incident, self.root)
        return incident_store.append_remote_test(
            self.incident, current['record_sha256'], entry, self.root)

    def test_receipt_with_the_exact_legacy_path_is_accepted(self):
        entry = self.entry(VALID)
        saved = self.append(entry)
        self.assertEqual(saved[incident_store.REMOTE_TESTS], [entry])
        self.assertEqual(incident_store.get_stored(self.incident, self.root)[
            incident_store.REMOTE_TESTS], [entry])

    def test_receipt_with_any_other_path_is_refused_and_not_stored(self):
        before = incident_store.get(self.incident, self.root)
        for label, path in BAD_VALUES:
            with self.subTest(label):
                with self.assertRaises(LLMToolError) as caught:
                    self.append(self.entry(path))
                self.assertEqual(caught.exception.incident_code,
                                 incident_store.INCIDENT_RECORD_INVALID)
                self.assertEqual(incident_store.get(self.incident, self.root), before)
                self.assertNotIn(incident_store.REMOTE_TESTS,
                                 incident_store.get(self.incident, self.root))


if __name__ == '__main__':
    unittest.main()
