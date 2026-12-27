"""#3927: a refused remote-test receipt leaves a fixed, non-sensitive reason.

The four pinned refusal shapes are too large, not JSON, a wrong set of fields
and a field with a wrong value. No test uses a credential-shaped string.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import main_incident as mi
from llmtool import main_incident_store as incident_store
from llmtool import remote_receipt_reason
from llmtool import remote_test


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
    except BaseException:
        _temp_home_dir.cleanup()
        _temp_home_dir = None
        raise


def tearDownModule():
    global _temp_home_dir, _temp_home_env
    try:
        if _temp_home_env is not None:
            _temp_home_env.stop()
            _temp_home_env = None
    finally:
        if _temp_home_dir is not None:
            _temp_home_dir.cleanup()
            _temp_home_dir = None

SHA = 'a' * 40
LAST_GOOD = 'b' * 40
MODULE = 'test_alpha'
STAMP = '2026-12-10T00:00:00Z'
NOW = 1_766_000_000
SESSION = 'pm-receipt-reason-test'
MARKER = b'LEAK_MARKER_3927'
LINE = 'REMOTE_TEST_RECEIPT_REFUSED reason=%s bytes=%d\n'


def receipt(**changes):
    value = {
        'result': 'PASS', 'exit_code': 0, 'source_sha': SHA, 'tree': 'c' * 40,
        'fetch_head': SHA, 'modules': [MODULE], 'identity': {'uid': 65534},
        'started_at': STAMP, 'ended_at': STAMP, 'elapsed_s': 1.0,
        'ran_total': 1, 'final': ['OK'], 'failures': [], 'log_bytes': 10,
        'log_sha256': 'd' * 64,
        'remote_log_path': '/tmp/llmtool-remote-log.Abc123/remote-test.log',
    }
    value.update(changes)
    return json.dumps(value, separators=(',', ':')).encode()


class _Store:
    def __init__(self):
        self.outcomes = []

    def append_remote_test_outcome(self, task_id, outcome):
        saved = dict(outcome)
        self.outcomes.append(saved)
        return {'outcome': saved, 'counter': len(self.outcomes)}

    def append_remote_test_receipt(self, task_id, value):
        return value


def _observation(tests):
    rows = [{'pr': 10}, {'pr': 11}]
    return {
        'observed_at': STAMP, 'signal': [mi.LINUX], 'failing_head': SHA,
        'failing_runs': [{'kind': mi.LINUX, 'id': 101, 'conclusion': 'failure'}],
        'class': mi.CODE,
        'evidence': [{'code': 'TEST_FAILURE', 'kind': mi.LINUX, 'run': 101,
                      'tests': list(tests)}],
        'range': [{'sha': LAST_GOOD, 'pr': 10}, {'sha': SHA, 'pr': 11}],
        'candidate_rows': rows,
        'attribution': {'attribution': mi.BATCH, 'rows': rows},
        'closure_available': False,
    }


class ReceiptRefusalReasonTests(unittest.TestCase):
    def report(self, raw):
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream):
            reason = remote_receipt_reason.report_refusal(
                raw, limit=remote_test._REMOTE_LIMIT,
                shapes=remote_test._RECEIPT_SHAPES)
        return reason, stream.getvalue()

    def test_each_refusal_shape_gives_one_fixed_line_with_its_byte_count(self):
        cases = {
            'TOO_LARGE': b'x' * (remote_test._REMOTE_LIMIT + 1),
            'NOT_JSON': MARKER + b' not json',
            'FIELDS': b'{"result":"PASS"}',
            'VALUE': receipt(exit_code='zero'),
        }
        for reason, raw in cases.items():
            with self.subTest(reason=reason):
                got, text = self.report(raw)
                self.assertEqual(got, reason)
                self.assertEqual(text, LINE % (reason, len(raw)))
                self.assertEqual(text.count('\n'), 1)
                self.assertNotIn(MARKER.decode(), text)
                self.assertNotIn('result', text)
                self.assertNotIn('PASS', text)

    def run_task_refusal(self, raw):
        store = _Store()
        stream = io.StringIO()
        with patch.object(remote_test, 'record_remote_test_outcome_event',
                          return_value={'event_id': 'evt-1'}), \
                contextlib.redirect_stderr(stream):
            result = remote_test._ec2_session(
                store, 'task-1', {'run_id': 'run-1', 'pm_session_id': SESSION},
                'task-1', SHA, (MODULE,), 'digest',
                lambda: SimpleNamespace(stdout=raw, stderr=b'', returncode=0))
        return result, store, stream.getvalue()

    def test_task_refusal_reports_the_line_and_keeps_its_result_and_code(self):
        raw = MARKER + b' not json'
        result, store, text = self.run_task_refusal(raw)

        self.assertEqual((result['result'], result['code']),
                         ('UNKNOWN', 'RECEIPT_INVALID'))
        self.assertEqual([(item['result'], item['code']) for item in store.outcomes],
                         [('UNKNOWN', 'RECEIPT_INVALID')])
        self.assertEqual(text, LINE % ('NOT_JSON', len(raw)))
        self.assertNotIn(MARKER.decode(), json.dumps(result))

    def test_accepted_task_result_still_passes_and_reports_nothing(self):
        store = _Store()
        stream = io.StringIO()
        with patch.object(remote_test, 'record_remote_test_event'), \
                contextlib.redirect_stderr(stream):
            result = remote_test._ec2_session(
                store, 'task-1', {'run_id': 'run-1', 'pm_session_id': SESSION},
                'task-1', SHA, (MODULE,), 'digest',
                lambda: SimpleNamespace(stdout=receipt(), stderr=b'', returncode=0))

        self.assertEqual(result['result'], 'PASS')
        self.assertTrue(remote_test.pass_receipt_covers(result, (MODULE,)))
        self.assertEqual(stream.getvalue(), '')

    def test_incident_refusal_reports_the_line_and_records_no_receipt(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        root = base / 'state' / 'tasks'
        from test_settings_migration import write_hosts
        config = base / 'places.json'
        write_hosts(config, {
            'host': 'ec2.example.org', 'user': 'runner',
            'repo_path': '/home/runner/project', 'python': '/usr/bin/python3',
        })
        body = incident_store.new_record(
            pm_session_id=SESSION,
            observation=_observation(('test_alpha.AlphaTests.test_one',)),
            last_good_head=LAST_GOOD, created_at=STAMP)
        incident = incident_store.create(body, root)['incident_id']
        raw = MARKER + b' not json'
        stream = io.StringIO()

        def transport(argv, script, timeout):
            return SimpleNamespace(stdout=raw, stderr=b'', returncode=0)

        with contextlib.redirect_stderr(stream):
            result = remote_test.run_incident_remote_test(
                incident, sha=SHA, modules=(), root=root, config_path=config,
                transport=transport, now=NOW)

        self.assertEqual((result['result'], result['code']),
                         ('UNKNOWN', 'RECEIPT_INVALID'))
        self.assertIsNone(result['receipt'])
        self.assertTrue(result['persisted'])
        self.assertEqual(stream.getvalue(), LINE % ('NOT_JSON', len(raw)))
        self.assertNotIn(MARKER.decode(), json.dumps(result))
        self.assertNotIn(
            MARKER.decode(),
            (root.parent / incident_store.DIRECTORY_NAME / (incident + '.json')).read_text())


if __name__ == '__main__':
    unittest.main()
