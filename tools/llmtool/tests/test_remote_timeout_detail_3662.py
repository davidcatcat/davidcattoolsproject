"""#3662: EC2 SSH timeout progress saved in the Task outcome.

All values are synthetic; no host output text is expected in the record and no
credential-shaped string is used.
"""
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from llmtool import remote_test
from llmtool import task_store as task_store_module
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_submission_cli import _record

SHA = 'a' * 40
MODULES = ('test_a', 'test_b', 'test_c')
INVALID = 'REMOTE_TEST_OUTCOME_INVALID'


def _task_record():
    request = 'Bounded non-sensitive timeout detail task.'
    task_id, run_id = new_id(), new_id()
    task = _record(
        task_id, run_id, 'pm-' + new_id(), 'active-pm-runtime', request,
        state='PM_RESPONDED', provider_type='active-pm-runtime', model=None,
        backend='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        request_sha=hashlib.sha256(request.encode()).hexdigest())
    assignment = {'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                  'goal': 'Produce a proposal diff.',
                  'acceptance': ['the proposal is recorded']}
    task.update(
        pm_route_binding={'type': 'active-pm-runtime', 'model': None,
                          'base_url': None},
        response=json.dumps({'schema_version': 1, 'summary': 'bounded',
                             'developer_assignment': assignment}),
        usage=None, error_code=None, pm_assignment=assignment,
        pm_provenance={'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False,
                       'native_session_id_status': 'UNAVAILABLE',
                       'usage_status': 'UNKNOWN', 'session_restored': False,
                       'automatic_callback': False},
    )
    return task


class SshTimeoutSavedDetailTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.task_id = self.store.create(_task_record())['task_id']

    def _session_timeout(self, stderr):
        task = self.store.get(self.task_id)

        def send():
            raise subprocess.TimeoutExpired(['ssh'], 1800, stderr=stderr)

        return remote_test._ec2_session(
            self.store, self.task_id, task, 'd6-task', SHA, MODULES,
            'b' * 64, send, host_name='ec2-1')

    def test_timeout_saves_the_same_bounded_detail_as_the_reply(self):
        cases = (
            (b'', {'phase': 'NONE', 'stage': 'NONE'}),
            (b'LLMTOOL_REMOTE_PHASE:workspace\n',
             {'phase': 'PREPARATION', 'stage': 'WORKSPACE'}),
            (b'LLMTOOL_REMOTE_PHASE:tests\n',
             {'phase': 'TESTS', 'stage': 'TESTS'}),
            (b'LLMTOOL_REMOTE_PHASE:tests\n'
             b'LLMTOOL_REMOTE_MODULE:1/3\nLLMTOOL_REMOTE_MODULE:2/3\n',
             {'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'STARTED',
              'module_ordinal': 2, 'module_total': 3}),
            (b'LLMTOOL_REMOTE_PHASE:tests\nLLMTOOL_REMOTE_MODULE:2/3\n',
             {'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'INVALID'}),
        )
        for stderr, expected in cases:
            with self.subTest(stderr=stderr):
                # Fresh store per case keeps each outcome at index zero.
                temp = tempfile.TemporaryDirectory()
                self.addCleanup(temp.cleanup)
                self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
                self.task_id = self.store.create(_task_record())['task_id']
                result = self._session_timeout(stderr)
                self.assertEqual((result['result'], result['code']),
                                 ('TIMEOUT', 'SSH_TIMEOUT'))
                self.assertTrue(result['persisted'])
                self.assertEqual(result['diagnostic'], expected)
                self.assertEqual(result['outcome']['diagnostic'], expected)
                saved = self.store.get(self.task_id)['remote_test_outcomes']
                self.assertEqual(saved, [result['outcome']])
                self.assertEqual(saved[-1]['diagnostic'], expected)
                self.assertEqual(saved[-1]['result'], 'TIMEOUT')
                self.assertEqual(saved[-1]['code'], 'SSH_TIMEOUT')

    def test_timeout_does_not_save_host_output_text(self):
        marker = 'synthetic-host-log-line /tmp/private/host.log'
        result = self._session_timeout(
            marker.encode() + b'\nLLMTOOL_REMOTE_PHASE:tests\n')
        self.assertEqual(result['diagnostic'],
                         {'phase': 'TESTS', 'stage': 'TESTS'})
        saved = self.store.get(self.task_id)['remote_test_outcomes']
        self.assertEqual(saved, [result['outcome']])
        serialized = json.dumps(saved, sort_keys=True)
        self.assertNotIn('synthetic-host-log-line', serialized)
        self.assertNotIn('/tmp/private/host.log', serialized)


class SshTimeoutOutcomeStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.task_id = self.store.create(_task_record())['task_id']

    @staticmethod
    def _make_outcome(**changes):
        value = {
            'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT',
            'executor_task': 'd6-task', 'sha': SHA,
            'modules': ['test_a'], 'at': '2026-12-10T01:00:00.000000Z',
        }
        value.update(changes)
        return value

    def test_outcome_without_detail_and_exact_replay_stay_valid(self):
        outcome = self._make_outcome()
        first = self.store.append_remote_test_outcome(self.task_id, outcome)
        replay = self.store.append_remote_test_outcome(self.task_id, outcome)
        self.assertTrue(first['created'])
        self.assertFalse(replay['created'])
        saved = self.store.get(self.task_id)['remote_test_outcomes']
        self.assertEqual(saved, [outcome])
        self.assertNotIn('diagnostic', saved[0])

    def test_store_refuses_an_unbounded_or_misplaced_detail(self):
        good = {'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'STARTED',
                'module_ordinal': 2, 'module_total': 3}
        bad = (
            self._make_outcome(diagnostic=dict(good, extra='x')),
            self._make_outcome(diagnostic=dict(good, module_ordinal='2')),
            self._make_outcome(diagnostic=dict(good, module_total=0)),
            self._make_outcome(diagnostic=dict(good, module_ordinal=4)),
            self._make_outcome(diagnostic=dict(good, phase='READY')),
            self._make_outcome(diagnostic=dict(good, module_stage='NONE')),
            self._make_outcome(diagnostic={'phase': 'NONE', 'stage': 'NONE',
                                           'module_stage': 'INVALID'}),
            self._make_outcome(result='UNAVAILABLE', code='SSH_UNAVAILABLE',
                               diagnostic={'phase': 'NONE', 'stage': 'NONE'}),
            self._make_outcome(diagnostic=[]),
            self._make_outcome(diagnostic=None),
        )
        for outcome in bad:
            with self.subTest(outcome=outcome):
                before = self.store.get(self.task_id)
                with self.assertRaises(LLMToolError) as caught:
                    self.store.append_remote_test_outcome(self.task_id, outcome)
                self.assertEqual(caught.exception.task_store_error_code, INVALID)
                self.assertEqual(self.store.get(self.task_id), before)
                with self.assertRaises(LLMToolError) as caught:
                    task_store_module._validate_remote_test_outcomes(
                        dict(before, remote_test_outcomes=[outcome]))
                self.assertEqual(caught.exception.task_store_error_code, INVALID)

    def test_store_accepts_the_bounded_detail_shapes(self):
        valid = (
            {'phase': 'NONE', 'stage': 'NONE'},
            {'phase': 'PREPARATION', 'stage': 'WORKSPACE'},
            {'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'INVALID'},
            {'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'STARTED',
             'module_ordinal': 1, 'module_total': 1},
        )
        for index, detail in enumerate(valid):
            with self.subTest(detail=detail):
                outcome = self._make_outcome(
                    at='2026-12-10T01:00:0%d.000000Z' % index,
                    diagnostic=detail)
                saved = self.store.append_remote_test_outcome(
                    self.task_id, outcome)
                self.assertTrue(saved['created'])
                self.assertEqual(saved['outcome']['diagnostic'], detail)
        stored = self.store.get(self.task_id)['remote_test_outcomes']
        self.assertEqual([item['diagnostic'] for item in stored], list(valid))


if __name__ == '__main__':
    unittest.main()
