"""#3920: a second EC2 host for llmtool remote tests.

Hosts carry short numbered names (ec2-1, ec2-2, ...); the single-host config
is read as the one host ec2-1. Every test writes only under a temporary
directory (the remote-test config and a temporary ``XDG_STATE_HOME`` for the
Mac-side line) and injects the SSH transport; nothing reaches EC2, SSH, Git,
GitHub or CI. No test data is credential-shaped.
"""

import copy
import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import ec2_test_line, high_debug, remote_test
from llmtool import main_incident_store as incident_store
from llmtool.errors import LLMToolError
from llmtool.task_store import (
    _json_bytes, _remote_test_outcome_shape_ok, _remote_test_receipt_shape_ok,
    _validate_remote_test_outcomes, _validate_remote_test_receipts)

SHA = 'a' * 40
REF = 'refs/pull/425/head'
INCIDENT = 'mi-' + 'c' * 40
MODULE_TIMEOUT, TOTAL_TIMEOUT, SSH_TIMEOUT = 180, 540, 1800

SINGLE = {'host': 'ec2.example.org', 'user': 'runner',
          'repo_path': '/home/runner/project', 'python': '/usr/bin/python3'}
FIRST = dict(SINGLE, name='ec2-1')
SECOND = {'name': 'ec2-2', 'host': 'second-ec2', 'user': 'runner',
          'repo_path': '/home/runner/project', 'python': '/usr/bin/python3',
          'connect_timeout': 45, 'server_alive_interval': 30,
          'server_alive_count_max': 6}
MULTI = {'hosts': [FIRST, SECOND], 'default': 'ec2-1'}

# The exact pre-#3920 SSH command for the single-host config.
PRE_3920_ARGV = [
    'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
    'runner@ec2.example.org', 'python3', '-', SHA, REF,
    '/home/runner/project', '/usr/bin/python3', '180', '540', 'test_remote_test']
SECOND_ARGV = [
    'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=45',
    '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=6',
    'runner@second-ec2', 'python3', '-', SHA, REF,
    '/home/runner/project', '/usr/bin/python3', '180', '540', 'test_remote_test']
PRE_3920_RECEIPT_KEYS = {
    'result', 'exit_code', 'source_sha', 'tree', 'fetch_head', 'modules',
    'identity', 'started_at', 'ended_at', 'elapsed_s', 'ran_total', 'final',
    'failures', 'log_bytes', 'log_sha256', 'remote_log_path', 'task_id',
    'run_id', 'executor_task', 'pm_session', 'command_digest', 'receipt_digest'}
PRE_3920_OUTCOME_KEYS = {'result', 'code', 'executor_task', 'sha', 'modules', 'at'}
# The reply to a no-receipt outcome keeps its pre-#3920 keys; the host name
# is on the outcome itself.
OUTCOME_REPLY_KEYS = {'result', 'code', 'outcome', 'persisted', 'event_id'}


class Store:
    """In-memory Task store with the remote-test methods run_remote_test uses."""

    def __init__(self, task_id='1' * 32):
        self.task = {
            'task_id': task_id, 'run_id': '2' * 32, 'pm_session_id': 'pm-' + '3' * 32,
            'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
            'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
            'completion': {'evidence': {
                'common_dir': '/repo/.git', 'result': {'result_head': SHA}}},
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
        }
        self.lock = threading.Lock()

    def get(self, task_id):
        if task_id != self.task['task_id']:
            raise KeyError(task_id)
        return self.task

    def append_remote_test_receipt(self, task_id, receipt):
        with self.lock:
            self.task['remote_test_receipts'].append(receipt)
        return receipt

    def record_published_pr(self, task_id, pr, head_sha):
        self.task['published_pr'] = {'pr': pr, 'head_sha': head_sha,
                                     'recorded_at': '2026-12-09T00:00:00Z'}
        return self.task['published_pr']

    def append_remote_test_outcome(self, task_id, outcome):
        with self.lock:
            outcomes = self.task['remote_test_outcomes']
            if outcome in outcomes:
                return {'outcome': outcome, 'counter': outcomes.index(outcome),
                        'created': False}
            outcomes.append(outcome)
            return {'outcome': outcome, 'counter': len(outcomes) - 1, 'created': True}

    def record_completion_event(self, task_id, **event):
        saved = dict(event, task_id=task_id, pm_session_id=self.task['pm_session_id'],
                     state='PENDING')
        with self.lock:
            self.task['completion_events'].append(saved)
        return {'event': saved, 'created': True}


def receipt_bytes(result='PASS', module='test_remote_test'):
    receipt = {
        'result': result, 'exit_code': 0 if result == 'PASS' else 1, 'source_sha': SHA,
        'tree': 'c' * 40, 'fetch_head': SHA, 'modules': [module],
        'identity': {'uid': 65534}, 'started_at': '2026-12-09T00:00:00Z',
        'ended_at': '2026-12-09T00:00:01Z', 'elapsed_s': 1.0,
        'ran_total': 1, 'final': ['OK'] if result == 'PASS' else ['FAILED (failures=1)'],
        'failures': [] if result == 'PASS' else [module],
        'log_bytes': 0, 'log_sha256': 'd' * 64,
        'remote_log_path': '/tmp/llmtool-remote-log.Abc123/remote-test.log',
    }
    return json.dumps(receipt, separators=(',', ':')).encode()


class Transport:
    """Record every send; answer with a receipt, an exit code or an exception."""

    def __init__(self, stdout=None, returncode=0, error=None):
        self.sent = []
        self.stdout, self.returncode, self.error = stdout, returncode, error

    def __call__(self, argv, script, timeout):
        self.sent.append((argv, script, timeout))
        if self.error is not None:
            raise self.error
        stdout = receipt_bytes() if self.stdout is None else self.stdout
        return SimpleNamespace(stdout=stdout, stderr=b'', returncode=self.returncode)


class HostCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.config = self.base / 'remote-test.json'
        env = patch.dict(os.environ, {'XDG_STATE_HOME': str(self.base / 'state')})
        env.start()
        self.addCleanup(env.stop)
        for name, value in (('_ssh_timeout', SSH_TIMEOUT),
                            ('_remote_test_timeouts', (MODULE_TIMEOUT, TOTAL_TIMEOUT))):
            patcher = patch.object(remote_test, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        registration = patch.object(remote_test, 'read_d6_registration',
                                    return_value=SimpleNamespace(result_sha=SHA))
        registration.start()
        self.addCleanup(registration.stop)

    def write_config(self, value):
        self.config.write_text(json.dumps(value), encoding='utf-8')
        self.config.chmod(0o600)

    def run_task(self, store, transport, **kwargs):
        return remote_test.run_remote_test(
            store.task['task_id'], executor_task='d6-task', sha=SHA, ref=REF,
            modules=('test_remote_test',), store=store, config_path=self.config,
            transport=transport, **kwargs)

    def line_calls(self):
        """Wrap the real line and keep each call's keyword arguments."""
        calls = []
        real = ec2_test_line.run_in_line

        def wrapper(session, **kwargs):
            calls.append(kwargs)
            return real(session, **kwargs)
        patcher = patch.object(ec2_test_line, 'run_in_line', side_effect=wrapper)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls


class SingleHostUnchangedTests(HostCase):
    """The single-host config needs no edit, keeps its behaviour and is host ec2-1."""

    def setUp(self):
        super().setUp()
        self.write_config(SINGLE)

    def test_single_host_config_is_read_unchanged_as_ec2_1(self):
        config = remote_test._config(self.config)
        self.assertEqual(config, SINGLE)
        self.assertEqual(remote_test._select_host(config), ('ec2-1', FIRST))
        self.assertEqual(remote_test._select_host(config, 'ec2-1'), ('ec2-1', FIRST))

    def test_single_host_ssh_command_and_line_are_unchanged_and_receipt_names_ec2_1(self):
        calls = self.line_calls()
        store = Store()
        transport = Transport()
        result = self.run_task(store, transport)
        [(argv, script, timeout)] = transport.sent
        self.assertEqual(argv, PRE_3920_ARGV)
        self.assertIs(script, remote_test._REMOTE_SCRIPT)
        self.assertEqual(timeout, SSH_TIMEOUT)
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(result['host'], 'ec2-1')
        self.assertEqual(set(result), PRE_3920_RECEIPT_KEYS | {'host'})
        self.assertEqual(result['command_digest'], remote_test._command_digest(PRE_3920_ARGV))
        _validate_remote_test_receipts(store.task)
        # The #3657 line: its default directory, no line_dir passed.
        [kwargs] = calls
        self.assertNotIn('line_dir', kwargs)

    def test_single_host_outcome_names_ec2_1_and_the_reply_keys_are_unchanged(self):
        store = Store()
        result = self.run_task(store, Transport(error=OSError('offline')))
        self.assertEqual((result['result'], result['code']), ('UNAVAILABLE', 'SSH_UNAVAILABLE'))
        self.assertEqual(set(result), OUTCOME_REPLY_KEYS)
        self.assertEqual(result['outcome']['host'], 'ec2-1')
        self.assertEqual(set(result['outcome']), PRE_3920_OUTCOME_KEYS | {'host'})
        _validate_remote_test_outcomes(store.task)

    def test_stored_receipt_without_a_host_is_still_reused(self):
        # A receipt stored before #3920 has the same command digest, so the
        # cached PASS is reused as before and nothing is sent.
        stored = json.loads(receipt_bytes())
        stored.update(task_id='1' * 32, run_id='2' * 32, executor_task='d6-task',
                      pm_session='pm-' + '3' * 32,
                      command_digest=remote_test._command_digest(PRE_3920_ARGV))
        stored['receipt_digest'] = hashlib.sha256(_json_bytes(stored)).hexdigest()
        store = Store()
        store.task['remote_test_receipts'].append(stored)
        before = copy.deepcopy(stored)
        transport = Transport()
        result = self.run_task(store, transport)
        self.assertEqual(transport.sent, [])
        # Security v92 F1: the PM-visible reply names ec2-1; the stored
        # receipt and its digest are unchanged.
        self.assertEqual(result, dict(before, host='ec2-1'))
        self.assertEqual(store.task['remote_test_receipts'], [before])
        self.assertNotIn('host', store.task['remote_test_receipts'][0])
        _validate_remote_test_receipts(store.task)

    def test_cached_receipt_that_names_its_host_is_returned_unchanged(self):
        store = Store()
        self.run_task(store, Transport())
        [known] = store.task['remote_test_receipts']
        self.assertEqual(known['host'], 'ec2-1')
        again = Transport()
        self.assertEqual(self.run_task(store, again), known)
        self.assertEqual(again.sent, [])

    def test_single_host_config_has_no_second_host_to_request(self):
        transport = Transport()
        result = self.run_task(Store(), transport, host='ec2-2')
        self.assertEqual((result['result'], result['code']), ('ADMISSION_DENIED', 'HOST_UNKNOWN'))
        self.assertNotIn('host', result['outcome'])
        self.assertEqual(transport.sent, [])

    def test_single_host_may_set_its_own_ssh_values(self):
        self.write_config(dict(SINGLE, connect_timeout=40))
        transport = Transport()
        self.run_task(Store(), transport)
        [(argv, _, _)] = transport.sent
        self.assertEqual(argv[:5], ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=40'])
        self.assertEqual(argv[5], 'runner@ec2.example.org')


class MultiHostConfigTests(HostCase):
    def test_multi_host_config_is_accepted(self):
        self.write_config(MULTI)
        self.assertEqual(remote_test._config(self.config), MULTI)
        third = dict(SECOND, name='ec2-3')
        # A retired number stays unused: ec2-1 and ec2-3 without ec2-2 is valid.
        self.write_config({'hosts': [FIRST, third], 'default': 'ec2-3'})
        self.assertEqual(remote_test._select_host(remote_test._config(self.config)),
                         ('ec2-3', third))

    def test_every_new_field_has_a_refused_value(self):
        def multi(**second):
            entry = dict(SECOND)
            for key, value in second.items():
                if value is None:
                    entry.pop(key, None)
                else:
                    entry[key] = value
            return {'hosts': [FIRST, entry], 'default': 'ec2-1'}
        no_interval = multi(server_alive_interval=None)
        refused = [
            multi(connect_timeout=0), multi(connect_timeout=60),
            multi(connect_timeout='45'), multi(connect_timeout=True),
            multi(connect_timeout=45.0),
            multi(server_alive_interval=0), multi(server_alive_interval=301),
            multi(server_alive_interval='30'),
            multi(server_alive_count_max=0), multi(server_alive_count_max=11),
            multi(server_alive_count_max=False),
            no_interval,  # a count without an interval
            multi(name='EC2-2'), multi(name='ec2-0'), multi(name='ec2-02'),
            multi(name='ec2-'), multi(name=''), multi(name='second'),
            multi(name='ec2-12345'), multi(name='-ec2-2'), multi(name=2),
            multi(name='ec2-1'),  # duplicate name
            multi(host='second ec2'), multi(host='second;ec2'),
            multi(user='-runner'), multi(repo_path='/home/../etc'),
            multi(python='python3'), multi(port=22),
            {'hosts': [FIRST, SECOND], 'default': 'ec2-3'},
            {'hosts': [FIRST, SECOND], 'default': 1},
            {'hosts': [FIRST, SECOND], 'default': 'ec2-1', 'spread': 'by_place'},
            {'hosts': [FIRST, SECOND], 'default': 'ec2-1', 'extra': 'x'},
            {'hosts': [FIRST, SECOND]},
            {'hosts': [], 'default': 'ec2-1'},
            {'hosts': FIRST, 'default': 'ec2-1'},
            {'hosts': [dict(FIRST, name='ec2-%d' % number) for number in range(1, 10)],
             'default': 'ec2-1'},
            {'hosts': [SINGLE], 'default': 'ec2-1'},  # an entry without a name
            dict(SINGLE, name='ec2-1'),  # the single-host form names no host
            dict(SINGLE, connect_timeout=0),
            dict(SINGLE, server_alive_count_max=3),
        ]
        for value in refused:
            with self.subTest(value=value):
                self.write_config(value)
                with self.assertRaises(LLMToolError):
                    remote_test._config(self.config)
                transport = Transport()
                result = self.run_task(Store(), transport)
                self.assertEqual((result['result'], result['code']),
                                 ('ADMISSION_DENIED', 'CONFIG_INVALID'))
                self.assertNotIn('host', result['outcome'])
                self.assertEqual(transport.sent, [])

    def test_ssh_argv_rechecks_every_new_value(self):
        for key, value in (('connect_timeout', 0), ('connect_timeout', '45'),
                           ('server_alive_interval', 301), ('server_alive_count_max', 11)):
            with self.subTest(key=key, value=value), self.assertRaises(LLMToolError):
                remote_test._ssh_argv(dict(SECOND, **{key: value}), SHA, REF,
                                      ('test_remote_test',), 180, 540)
        without_interval = dict(SECOND)
        del without_interval['server_alive_interval']
        with self.assertRaises(LLMToolError):
            remote_test._ssh_argv(without_interval, SHA, REF, ('test_remote_test',), 180, 540)

    def test_connect_wait_fits_inside_the_ssh_timeout_margin(self):
        self.assertLess(remote_test._CONNECT_TIMEOUT_MAX,
                        remote_test._REMOTE_SSH_TIMEOUT_MARGIN_SECONDS)

    def test_host_without_new_values_gets_the_pre_3920_command(self):
        argv = remote_test._ssh_argv(FIRST, SHA, REF, ('test_remote_test',), 180, 540)
        self.assertEqual(argv, PRE_3920_ARGV)

    def test_connect_wait_and_keep_alive_are_per_host(self):
        argv = remote_test._ssh_argv(SECOND, SHA, REF, ('test_remote_test',), 180, 540)
        self.assertEqual(argv, SECOND_ARGV)
        only_wait = {key: value for key, value in SECOND.items()
                     if not key.startswith('server_alive')}
        argv = remote_test._ssh_argv(only_wait, SHA, REF, ('test_remote_test',), 180, 540)
        self.assertEqual(argv[:6], ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=45',
                                    'runner@second-ec2'])
        self.assertFalse(any(word.startswith('ServerAlive') for word in argv))
        only_interval = dict(only_wait, server_alive_interval=30)
        argv = remote_test._ssh_argv(only_interval, SHA, REF, ('test_remote_test',), 180, 540)
        self.assertEqual(argv[5:8], ['-o', 'ServerAliveInterval=30', 'runner@second-ec2'])

    def test_keep_alive_interval_is_well_inside_a_whole_run(self):
        # A keep-alive is sent while a run is idle on the tunnel; the largest
        # interval is far below the whole-run limit, and the SSH timeout the
        # transport gets stays the unchanged remote-test SSH timeout.
        self.assertLess(remote_test._SERVER_ALIVE_INTERVAL_MAX, TOTAL_TIMEOUT)

    def test_host_choice_is_deterministic(self):
        self.write_config(MULTI)
        config = remote_test._config(self.config)
        for _ in range(2):
            self.assertEqual(remote_test._select_host(config), ('ec2-1', FIRST))
            self.assertEqual(remote_test._select_host(config, 'ec2-2'), ('ec2-2', SECOND))
        self.assertEqual(remote_test._select_host(dict(MULTI, default='ec2-2')),
                         ('ec2-2', SECOND))
        # The PM's explicit choice wins over the config default.
        self.assertEqual(remote_test._select_host(dict(MULTI, default='ec2-2'), 'ec2-1'),
                         ('ec2-1', FIRST))
        for requested in ('ec2-3', 'EC2-2', 'second-ec2', '', 7):
            with self.subTest(requested=requested), self.assertRaises(LLMToolError):
                remote_test._select_host(config, requested)


class MultiHostRunTests(HostCase):
    def setUp(self):
        super().setUp()
        self.write_config(MULTI)

    def test_receipt_and_result_name_the_host(self):
        store = Store()
        transport = Transport()
        result = self.run_task(store, transport, host='ec2-2')
        [(argv, script, timeout)] = transport.sent
        self.assertEqual(argv, SECOND_ARGV)
        self.assertIs(script, remote_test._REMOTE_SCRIPT)
        self.assertEqual(timeout, SSH_TIMEOUT)
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(result['host'], 'ec2-2')
        self.assertEqual(set(result), PRE_3920_RECEIPT_KEYS | {'host'})
        self.assertEqual(store.task['remote_test_receipts'], [result])
        digest_input = dict(result)
        claimed = digest_input.pop('receipt_digest')
        self.assertEqual(claimed, hashlib.sha256(_json_bytes(digest_input)).hexdigest())
        _validate_remote_test_receipts(store.task)
        # Names, not addresses, are recorded.
        self.assertNotIn('second-ec2', json.dumps({k: v for k, v in result.items()
                                                   if k != 'command_digest'}))

    def test_default_host_runs_when_none_is_requested(self):
        transport = Transport()
        result = self.run_task(Store(), transport)
        self.assertEqual(transport.sent[0][0], PRE_3920_ARGV)
        self.assertEqual(result['host'], 'ec2-1')

    def test_unknown_requested_host_is_refused_before_ssh(self):
        transport = Transport()
        result = self.run_task(Store(), transport, host='ec2-3')
        self.assertEqual((result['result'], result['code']), ('ADMISSION_DENIED', 'HOST_UNKNOWN'))
        self.assertEqual(transport.sent, [])

    def test_a_host_is_only_for_the_ec2_backend(self):
        with patch.object(remote_test, '_run_hosted', side_effect=AssertionError('hosted')), \
                patch.object(remote_test, '_run_local', side_effect=AssertionError('local')):
            for backend in ({'hosted': True}, {'local': True}):
                with self.subTest(backend=backend):
                    result = self.run_task(Store(), Transport(), host='ec2-2', **backend)
                    self.assertEqual((result['result'], result['code']),
                                     ('ADMISSION_DENIED', 'ARGUMENT_INVALID'))

    def test_failure_on_one_host_is_that_hosts_result_and_never_retried(self):
        cases = (
            (Transport(error=OSError('offline')), 'UNAVAILABLE', 'SSH_UNAVAILABLE'),
            (Transport(error=subprocess.TimeoutExpired(['ssh'], SSH_TIMEOUT)),
             'TIMEOUT', 'SSH_TIMEOUT'),
            (Transport(stdout=b'', returncode=255), 'UNAVAILABLE', 'SSH_FAILED'),
            (Transport(stdout=b'', returncode=75), 'UNAVAILABLE', 'REMOTE_BUSY'),
            (Transport(stdout=b'', returncode=76), 'UNAVAILABLE', 'REMOTE_LOCK_UNSAFE'),
            (Transport(stdout=b'not a receipt'), 'UNKNOWN', 'RECEIPT_INVALID'),
        )
        for transport, result_word, code in cases:
            with self.subTest(code=code):
                store = Store()
                # A busy host is retried on the same host only (the #3657 busy
                # bound); end that wait at once so the outcome is recorded.
                with patch.object(ec2_test_line, '_monotonic', side_effect=[0.0] + [1e9] * 8):
                    result = self.run_task(store, transport, host='ec2-2')
                self.assertEqual((result['result'], result['code']), (result_word, code))
                self.assertEqual(result['outcome']['host'], 'ec2-2')
                self.assertEqual(set(result['outcome']), PRE_3920_OUTCOME_KEYS | {'host'})
                # Every send went to the chosen host only.
                self.assertTrue(transport.sent)
                self.assertTrue(all(argv == SECOND_ARGV for argv, _, _ in transport.sent))
                self.assertEqual(store.task['remote_test_receipts'], [])
                _validate_remote_test_outcomes(store.task)

    def test_fail_receipt_with_host_is_found_by_high_debug(self):
        for host in ('ec2-1', 'ec2-2'):
            with self.subTest(host=host):
                store = Store()
                result = self.run_task(store, Transport(stdout=receipt_bytes('FAIL')),
                                       host=host)
                self.assertEqual((result['result'], result['host']), ('FAIL', host))
                self.assertTrue(high_debug._remote_test_fail_at_head(store.task, SHA, 'd6-task'))
                self.assertFalse(high_debug._remote_test_fail_at_head(
                    store.task, 'b' * 40, 'd6-task'))

    def test_cached_receipt_is_reused_only_for_the_host_that_ran_it(self):
        # Two hosts with the same SSH endpoint and options give the same
        # command digest; the cache still binds each receipt to its host.
        twin = dict(FIRST, name='ec2-2')
        self.write_config({'hosts': [FIRST, twin], 'default': 'ec2-1'})
        store = Store()
        first = Transport()
        ran_first = self.run_task(store, first, host='ec2-1')
        self.assertEqual((ran_first['result'], ran_first['host']), ('PASS', 'ec2-1'))
        self.assertEqual(len(first.sent), 1)
        second = Transport()
        ran_second = self.run_task(store, second, host='ec2-2')
        self.assertEqual((ran_second['result'], ran_second['host']), ('PASS', 'ec2-2'))
        self.assertEqual(ran_second['command_digest'], ran_first['command_digest'])
        self.assertEqual(len(second.sent), 1)
        # The same host again reuses its own receipt and sends nothing.
        again = Transport()
        self.assertEqual(self.run_task(store, again, host='ec2-2'), ran_second)
        self.assertEqual(again.sent, [])

    def test_stored_receipt_without_a_host_is_not_reused_for_another_host(self):
        twin = dict(FIRST, name='ec2-2')
        self.write_config({'hosts': [FIRST, twin], 'default': 'ec2-1'})
        stored = json.loads(receipt_bytes())
        stored.update(task_id='1' * 32, run_id='2' * 32, executor_task='d6-task',
                      pm_session='pm-' + '3' * 32,
                      command_digest=remote_test._command_digest(PRE_3920_ARGV))
        stored['receipt_digest'] = hashlib.sha256(_json_bytes(stored)).hexdigest()
        store = Store()
        store.task['remote_test_receipts'].append(stored)
        transport = Transport()
        result = self.run_task(store, transport, host='ec2-2')
        self.assertEqual(result['host'], 'ec2-2')
        self.assertEqual(len(transport.sent), 1)

    def test_waiting_line_recheck_binds_the_cache_to_the_host(self):
        store = Store()
        self.run_task(store, Transport(), host='ec2-1')
        [known] = store.task['remote_test_receipts']
        digest = known['command_digest']

        def denied(code):
            return {'denied': code}
        args = (store, store.task['task_id'], 'd6-task', SHA, ('test_remote_test',),
                digest, '/repo/.git', denied)
        self.assertIsNone(remote_test._ec2_recheck(*args, host='ec2-2'))
        self.assertEqual(remote_test._ec2_recheck(*args, host='ec2-1'), known)
        self.assertIsNone(remote_test._known_receipt(
            store, store.task['task_id'], store.task, 'd6-task', SHA,
            ('test_remote_test',), digest, 'ec2-2'))

    def test_each_host_waits_in_its_own_line(self):
        calls = self.line_calls()
        self.run_task(Store(), Transport(), host='ec2-1')
        self.run_task(Store('4' * 32), Transport(), host='ec2-2')
        default = ec2_test_line.default_line_dir()
        # ec2-1 keeps the #3657 line; ec2-2 has its own.
        self.assertEqual([kwargs.get('line_dir') for kwargs in calls],
                         [None, default + '-ec2-2'])

    def test_two_hosts_run_at_once_but_each_host_one_at_a_time(self):
        first_line = ec2_test_line.default_line_dir()
        holder = ec2_test_line._enter(first_line, 'holder', SHA)
        self.addCleanup(holder.leave)
        # ec2-2 goes ahead while a call holds ec2-1's line.
        second = Transport()
        result = self.run_task(Store(), second, host='ec2-2')
        self.assertEqual((result['result'], result['host']), ('PASS', 'ec2-2'))
        self.assertEqual(len(second.sent), 1)
        self.assertEqual(ec2_test_line.places(first_line + '-ec2-2'), [])

        # A call for ec2-1 waits behind the holder instead of sending.
        class Waited(Exception):
            pass
        first = Transport()
        with patch.object(ec2_test_line, '_wait', side_effect=Waited):
            with self.assertRaises(Waited):
                self.run_task(Store('4' * 32), first, host='ec2-1')
        self.assertEqual(first.sent, [])

    def test_unresolvable_line_is_that_hosts_refusal(self):
        transport = Transport()
        with patch.object(ec2_test_line, 'default_line_dir',
                          side_effect=ec2_test_line.LineUnsafe):
            result = self.run_task(Store(), transport, host='ec2-2')
        self.assertEqual((result['result'], result['code'], result['outcome']['host']),
                         ('ADMISSION_DENIED', ec2_test_line.LINE_UNSAFE, 'ec2-2'))
        self.assertEqual(transport.sent, [])

    def test_each_host_keeps_its_own_remote_run_lock_and_no_new_sudo(self):
        script = remote_test._REMOTE_SCRIPT
        # The fixed remote program takes its lock in the SSH user's own home
        # on the host it runs on; both hosts get the same program.
        self.assertIn('open_lock(os.path.expanduser("~")+"/.llmtool-remote-test.lock")', script)
        self.assertEqual(script.count('"sudo"'), 2)
        self.assertEqual(script.count('"sudo","-n","-u","nobody"'), 2)
        for argv in (SECOND_ARGV, PRE_3920_ARGV):
            self.assertFalse(any('sudo' in word for word in argv))


class StoredHostFieldTests(unittest.TestCase):
    def stored(self, **extra):
        receipt = json.loads(receipt_bytes())
        receipt.update(task_id='1' * 32, run_id='2' * 32, executor_task='d6-task',
                       pm_session='pm-' + '3' * 32, command_digest='e' * 64, **extra)
        receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
        return receipt

    def record(self, *receipts, outcomes=None):
        value = {'task_id': '1' * 32, 'run_id': '2' * 32, 'pm_session_id': 'pm-' + '3' * 32,
                 'remote_test_receipts': list(receipts)}
        if outcomes is not None:
            value['remote_test_outcomes'] = outcomes
        return value

    def test_receipt_without_host_is_read_as_before(self):
        receipt = self.stored()
        self.assertEqual(set(receipt), PRE_3920_RECEIPT_KEYS)
        _validate_remote_test_receipts(self.record(receipt))

    def test_receipt_host_field_is_validated(self):
        _validate_remote_test_receipts(self.record(self.stored(host='ec2-1')))
        _validate_remote_test_receipts(self.record(self.stored(host='ec2-2')))
        for bad in ('EC2-2', '', 'ec2-0', 'ec2-02', 'second', 'ec2-2 ', 'ec2-12345', 7, None):
            with self.subTest(host=bad), self.assertRaises(LLMToolError) as caught:
                _validate_remote_test_receipts(self.record(self.stored(host=bad)))
            self.assertEqual(caught.exception.task_store_error_code,
                             'REMOTE_TEST_RECEIPT_INVALID')
        hosted = dict(self.stored(), actions={})
        hosted['host'] = 'ec2-2'
        self.assertFalse(_remote_test_receipt_shape_ok(hosted))

    def test_outcome_host_field_is_optional_and_validated(self):
        outcome = {'result': 'UNAVAILABLE', 'code': 'SSH_UNAVAILABLE',
                   'executor_task': 'd6-task', 'sha': SHA, 'modules': ['test_remote_test'],
                   'at': '2026-12-09T00:00:00.000000Z'}
        self.assertTrue(_remote_test_outcome_shape_ok(outcome))
        self.assertTrue(_remote_test_outcome_shape_ok(dict(outcome, host='ec2-2')))
        _validate_remote_test_outcomes(self.record(outcomes=[outcome, dict(outcome, host='ec2-1')]))
        for bad in ('EC2-2', '', 'second', 7):
            with self.subTest(host=bad):
                self.assertFalse(_remote_test_outcome_shape_ok(dict(outcome, host=bad)))
                with self.assertRaises(LLMToolError):
                    _validate_remote_test_outcomes(
                        self.record(outcomes=[dict(outcome, host=bad)]))

    def test_store_and_config_accept_the_same_host_names(self):
        for name in ('ec2-1', 'ec2-2', 'ec2-10', 'ec2-9999', 'ec2-0', 'ec2-01', 'second'):
            with self.subTest(name=name):
                self.assertEqual(remote_test._HOST_NAME.fullmatch(name) is not None,
                                 _remote_test_outcome_shape_ok({
                                     'result': 'UNAVAILABLE', 'code': 'SSH_UNAVAILABLE',
                                     'executor_task': 'd6-task', 'sha': SHA,
                                     'modules': [], 'at': 'x', 'host': name}))


class IncidentHostTests(HostCase):
    def run_incident(self, transport, **kwargs):
        record = {'outcome': incident_store.OPEN, 'record_sha256': 'f' * 64}
        appended = []

        def append(incident, expected, entry, root=None):
            appended.append(entry)
            return {'record_sha256': 'e' * 64}
        with patch.object(incident_store, 'get', return_value=record), \
                patch.object(incident_store, 'admitted_shas', return_value={SHA}), \
                patch.object(incident_store, 'failing_modules', return_value={'test_example'}), \
                patch.object(incident_store, 'append_remote_test', side_effect=append):
            result = remote_test.run_incident_remote_test(
                INCIDENT, sha=SHA, modules=('test_example',), config_path=self.config,
                transport=transport, **kwargs)
        return result, appended

    def test_single_host_incident_run_is_unchanged_and_names_ec2_1(self):
        self.write_config(SINGLE)
        calls = self.line_calls()
        transport = Transport(error=OSError('offline'))
        result, appended = self.run_incident(transport)
        self.assertEqual((result['result'], result['code'], result['host']),
                         ('UNAVAILABLE', 'SSH_UNAVAILABLE', 'ec2-1'))
        [(argv, _, _)] = transport.sent
        self.assertEqual(argv[:6], PRE_3920_ARGV[:6])
        # PM_SPEC_CORRECTION 5: the stored entry names the host for ec2-1 too.
        self.assertEqual(set(appended[0]), incident_store.REMOTE_TEST_FIELDS | {'host'})
        self.assertEqual(appended[0]['host'], 'ec2-1')
        self.assertNotIn('line_dir', calls[0])

    def test_multi_host_incident_run_names_the_host(self):
        self.write_config(MULTI)
        calls = self.line_calls()
        transport = Transport(stdout=receipt_bytes(module='test_example'))
        result, appended = self.run_incident(transport, host='ec2-2')
        self.assertEqual((result['result'], result['host']), ('PASS', 'ec2-2'))
        [(argv, _, _)] = transport.sent
        self.assertEqual(argv[:10], SECOND_ARGV[:10])
        # PM_SPEC_CORRECTION 5: the stored entry and its receipt name the host;
        # every other entry and receipt field is unchanged.
        [entry] = appended
        self.assertEqual(set(entry), incident_store.REMOTE_TEST_FIELDS | {'host'})
        self.assertEqual((entry['host'], entry['receipt']['host']), ('ec2-2', 'ec2-2'))
        self.assertEqual(set(entry['receipt']) - {'host'}, incident_store.REMOTE_RECEIPT_FIELDS)
        self.assertTrue(incident_store.receipt_fields_allowed(entry['receipt']))
        self.assertEqual(entry['receipt']['receipt_digest'],
                         incident_store.remote_test_digest(entry['receipt']))
        self.assertEqual(entry['receipt']['command_digest'], remote_test._command_digest(argv))
        self.assertEqual(calls[0]['line_dir'], ec2_test_line.default_line_dir() + '-ec2-2')

    def test_multi_host_incident_failure_is_that_hosts_result(self):
        self.write_config(MULTI)
        transport = Transport(error=OSError('offline'))
        result, _ = self.run_incident(transport)
        self.assertEqual((result['result'], result['code'], result['host']),
                         ('UNAVAILABLE', 'SSH_UNAVAILABLE', 'ec2-1'))
        self.assertEqual(len(transport.sent), 1)

    def test_unknown_incident_host_is_refused_before_ssh(self):
        self.write_config(MULTI)
        transport = Transport()
        result, appended = self.run_incident(transport, host='ec2-3')
        self.assertEqual((result['result'], result['code']),
                         ('ADMISSION_DENIED', remote_test.INCIDENT_HOST_UNKNOWN))
        self.assertNotIn('host', result)
        self.assertEqual((transport.sent, appended), ([], []))


def parser():
    import argparse
    from llmtool import task_submission_cli
    root = argparse.ArgumentParser()
    task_submission_cli.add_task_submission_parsers(root.add_subparsers(dest='action'))
    return root


class PmHostChoiceTests(HostCase):
    """#3920 PM_SPEC_CORRECTION 4: the PM chooses the host per run with --host."""

    def setUp(self):
        super().setUp()
        self.write_config(MULTI)
        from llmtool import task_advance, task_submission_cli
        self.cli, self.advance = task_submission_cli, task_advance

    def test_remote_test_advance_and_drive_accept_an_optional_host(self):
        root = parser()
        remote = ['remote-test', '1' * 32, '--executor-task', 'd6-task', '--sha', SHA,
                  '--ref', REF]
        self.assertIsNone(root.parse_args(remote).host)
        self.assertEqual(root.parse_args(remote + ['--host', 'ec2-2']).host, 'ec2-2')
        for action in ('advance', 'drive'):
            with self.subTest(action=action):
                self.assertIsNone(root.parse_args([action, '1' * 32]).host)
                self.assertEqual(
                    root.parse_args([action, '1' * 32, '--host', 'ec2-2']).host, 'ec2-2')

    def test_task_remote_test_cli_runs_on_the_chosen_host(self):
        from argparse import Namespace
        store = Store()
        transport = Transport()
        real = remote_test.run_remote_test
        seen = []

        def run(*args, **kwargs):
            seen.append(dict(kwargs))
            return real(*args, config_path=self.config, transport=transport, **kwargs)
        args = Namespace(task_id=store.task['task_id'], executor_task='d6-task', sha=SHA,
                         ref=REF, module=['test_remote_test'], pr=None, hosted=False,
                         host='ec2-2')
        out = io.StringIO()
        with patch.object(remote_test, 'run_remote_test', side_effect=run):
            self.cli.run_task_remote_test(args, store=store, stdout=out)
        self.assertEqual(seen[0]['host'], 'ec2-2')
        self.assertEqual(transport.sent[0][0], SECOND_ARGV)
        self.assertEqual(json.loads(out.getvalue())['host'], 'ec2-2')
        # Without --host the call is the pre-#3920 call: no host keyword, and
        # the configured default host (ec2-1) runs it.
        del args.host
        seen.clear()
        out = io.StringIO()
        with patch.object(remote_test, 'run_remote_test', side_effect=run):
            self.cli.run_task_remote_test(args, store=store, stdout=out)
        self.assertNotIn('host', seen[0])
        self.assertEqual(transport.sent[-1][0], PRE_3920_ARGV)
        self.assertEqual(json.loads(out.getvalue())['host'], 'ec2-1')

    def test_unknown_cli_host_is_refused_before_ssh(self):
        from argparse import Namespace
        store = Store()
        transport = Transport()
        real = remote_test.run_remote_test
        args = Namespace(task_id=store.task['task_id'], executor_task='d6-task', sha=SHA,
                         ref=REF, module=['test_remote_test'], pr=None, hosted=False,
                         host='ec2-9')
        out = io.StringIO()
        with patch.object(remote_test, 'run_remote_test', side_effect=lambda *a, **k: real(
                *a, config_path=self.config, transport=transport, **k)):
            self.cli.run_task_remote_test(args, store=store, stdout=out)
        reply = json.loads(out.getvalue())
        self.assertEqual((reply['result'], reply['code']), ('ADMISSION_DENIED', 'HOST_UNKNOWN'))
        self.assertEqual(transport.sent, [])

    def test_host_refusal_checks_the_configured_names(self):
        refuse = self.cli._remote_test_host_refusal
        self.assertIsNone(refuse('t', None, self.config))
        self.assertIsNone(refuse('t', 'ec2-1', self.config))
        self.assertIsNone(refuse('t', 'ec2-2', self.config))
        for name in ('ec2-3', 'EC2-2', 'second-ec2', ''):
            with self.subTest(name=name):
                self.assertEqual(refuse('t', name, self.config)['codes'], ['HOST_UNKNOWN'])
        self.write_config(SINGLE)
        self.assertIsNone(refuse('t', 'ec2-1', self.config))
        self.assertEqual(refuse('t', 'ec2-2', self.config)['codes'], ['HOST_UNKNOWN'])
        missing = self.base / 'missing.json'
        self.assertEqual(refuse('t', 'ec2-1', missing)['codes'], ['CONFIG_INVALID'])

    def advance_args(self, **extra):
        from argparse import Namespace
        return Namespace(task_id='1' * 32, pr=17, merge=False, owner_acceptance=None,
                         owner_exception=None, executor_task=None, integration_pr=None,
                         reviewer_session_done=False, plan=False, pm_session=None, **extra)

    def cli_gates(self):
        from llmtool import pm_caller
        for target, name, value in (
                (pm_caller, 'check_caller', 'pm-' + '3' * 32),
                (self.cli, '_pending_split_refusal', None),
                (self.cli, '_repair_root_task_refusal', None),
                (self.cli, '_attach_advance_no_change_reply', None),
                (remote_test, '_config', MULTI)):
            patcher = patch.object(target, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_task_advance_passes_the_host_to_its_remote_test_step(self):
        self.cli_gates()
        calls = []
        with patch.object(self.advance, 'advance',
                          side_effect=lambda **kwargs: calls.append(kwargs) or
                          {'step': 'RUN_REMOTE_TEST', 'codes': []}), \
                patch.object(self.cli, '_print'):
            self.cli.run_task_advance(self.advance_args(host='ec2-2'), store=Store())
            self.cli.run_task_advance(self.advance_args(), store=Store())
        self.assertEqual(calls[0]['remote_test_host'], 'ec2-2')
        self.assertNotIn('remote_test_host', calls[1])

    def test_task_advance_refuses_an_unknown_host_before_any_step(self):
        self.cli_gates()
        printed = []
        with patch.object(self.advance, 'advance',
                          side_effect=AssertionError('advance ran')), \
                patch.object(self.cli, '_print', side_effect=printed.append):
            self.assertEqual(
                self.cli.run_task_advance(self.advance_args(host='ec2-3'), store=Store()), 1)
        self.assertEqual(printed[0]['codes'], ['HOST_UNKNOWN'])

    def test_task_drive_passes_the_host_to_every_advance(self):
        from argparse import Namespace
        from llmtool import task_drive
        self.cli_gates()
        seen = []
        with patch.object(task_drive, 'drive',
                          side_effect=lambda **kwargs: seen.append(kwargs) or
                          {'step': 'CLOSED', 'codes': ['X']}), \
                patch('llmtool.gw_agent_sessions.sweep_quietly'):
            for host in ('ec2-2', None):
                args = Namespace(task_id='1' * 32, merge=False, max_steps=3,
                                 poll_seconds=0, pr=17, integration_pr=None,
                                 reviewer_session_done=False, host=host)
                self.cli._run_task_drive_leased(args, Store(), 'pm-' + '3' * 32,
                                                None, None, {})
        self.assertEqual(seen[0]['remote_test_host'], 'ec2-2')
        self.assertNotIn('remote_test_host', seen[1])

    def test_task_drive_refuses_an_unknown_host_before_any_step(self):
        from argparse import Namespace
        self.cli_gates()
        printed = []
        args = Namespace(task_id='1' * 32, merge=False, max_steps=3, poll_seconds=0,
                         pr=17, integration_pr=None, reviewer_session_done=False,
                         host='ec2-3', restart_on_source_change=False, pm_session=None)
        with patch.object(self.cli, '_run_task_drive_leased',
                          side_effect=AssertionError('drive ran')), \
                patch.object(self.cli, '_print', side_effect=printed.append):
            self.assertEqual(self.cli.run_task_drive(args, store=Store()), 1)
        self.assertEqual(printed[0]['codes'], ['HOST_UNKNOWN'])

    def test_advance_remote_test_step_sends_the_host(self):
        seen = []

        def cli_run(args, *, store):
            seen.append(vars(args))
            return 0
        with patch.object(self.cli, 'run_task_remote_test', side_effect=cli_run):
            self.advance._run_remote_test(Store(), '1' * 32, 'd6-task', SHA, REF, 17,
                                          host='ec2-2')
            self.advance._run_remote_test(Store(), '1' * 32, 'd6-task', SHA, REF, 17)
        self.assertEqual(seen[0]['host'], 'ec2-2')
        self.assertNotIn('host', seen[1])
        local = []
        with patch.object(remote_test, 'run_remote_test',
                          side_effect=lambda *a, **k: local.append(k) or {}):
            self.advance._run_remote_test(Store(), '1' * 32, 'd6-task', SHA, REF, 17,
                                          local=True, host='ec2-2')
        # A local attempt gets the host too, so run_remote_test refuses it.
        self.assertEqual(local[0]['host'], 'ec2-2')

    def test_attempt_host_reads_a_receipt_or_an_outcome(self):
        attempt = self.advance._attempt_host
        self.assertEqual(attempt({'host': 'ec2-2'}), 'ec2-2')
        self.assertEqual(attempt({'outcome': {'host': 'ec2-1'}}), 'ec2-1')
        for value in ({}, {'host': 'second-ec2'}, {'outcome': {'host': 7}}, None, 'x'):
            with self.subTest(value=value):
                self.assertIsNone(attempt(value))


class PmVisibleHostTests(unittest.TestCase):
    """#3920: the advance summary and PR comment name the host."""

    def receipt(self, **extra):
        value = {'task_id': '1' * 32, 'source_sha': SHA, 'result': 'FAIL',
                 'modules': ['test_remote_test'], 'ran_total': 1, 'elapsed_s': 1.0,
                 'failures': ['test_remote_test'], 'final': ['FAILED (failures=1)']}
        value.update(extra)
        value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
        return value

    def summary(self, receipt):
        from llmtool import task_advance
        return task_advance._remote_test_receipt_summary(
            {'remote_test_receipts': [receipt]}, SHA)

    def comment(self, summary):
        from llmtool import task_advance
        calls = []
        task_advance._post_remote_test_comment(
            lambda _root, argv: calls.append(argv) or SimpleNamespace(returncode=0),
            '/repo', 17, '1' * 32, {'task_id': 'd6-task'}, SHA, summary)
        return calls[0][calls[0].index('--body') + 1].split('\n', 1)[1]

    def test_summary_and_comment_name_the_host(self):
        for extra, host in (({}, 'ec2-1'), ({'host': 'ec2-1'}, 'ec2-1'),
                            ({'host': 'ec2-2'}, 'ec2-2')):
            with self.subTest(extra=extra):
                summary = self.summary(self.receipt(**extra))
                self.assertEqual(summary['host'], host)
                self.assertTrue(self.comment(summary).startswith(
                    f'EC2 remote-test, host={host}, result=FAIL, modules=test_remote_test, '))

    def test_summary_with_an_invalid_host_is_not_shown(self):
        for bad in ('second-ec2', 'EC2-2', 7, None):
            with self.subTest(host=bad):
                self.assertIsNone(self.summary(self.receipt(host=bad)))

    def test_hosted_summary_names_no_host(self):
        summary = self.summary(self.receipt(actions={'run_id': 41}))
        self.assertNotIn('host', summary)
        self.assertTrue(self.comment(summary).startswith(
            'remote-test (GitHub-hosted run 41), result=FAIL, '))


class AttemptOnAnotherHostTests(unittest.TestCase):
    """Security v91 F1: a later attempt on another host that wrote no receipt
    is the head's result; an older receipt from the other host never stands in
    for it. With one host nothing changes."""

    RECEIPT_ENDED = '2026-12-09T00:00:01Z'
    LATER = '2026-12-09T00:05:00.000000Z'
    EARLIER = '2026-12-08T23:59:00.000000Z'

    def setUp(self):
        from llmtool import task_advance, task_submission_cli
        self.advance, self.cli = task_advance, task_submission_cli
        # The required modules come from the Task's TestProfile; pin them so
        # only the receipt and outcome order decides the state.
        patcher = patch.object(remote_test, 'remote_required_modules',
                               return_value=frozenset({'test_remote_test'}))
        patcher.start()
        self.addCleanup(patcher.stop)

    def receipt(self, result='PASS', **extra):
        receipt = json.loads(receipt_bytes(result))
        receipt.update(task_id='1' * 32, run_id='2' * 32, executor_task='d6-task',
                       pm_session='pm-' + '3' * 32, command_digest='e' * 64, **extra)
        receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
        return receipt

    def outcome(self, result='TIMEOUT', code='SSH_TIMEOUT', at=LATER, **extra):
        return dict({'result': result, 'code': code, 'executor_task': 'd6-task',
                     'sha': SHA, 'modules': ['test_remote_test'], 'at': at}, **extra)

    def record(self, receipts, outcomes=()):
        return {'task_id': '1' * 32, 'run_id': '2' * 32,
                'completion': {'executor_task_id': 'd6-task'},
                'remote_test_receipts': list(receipts),
                'remote_test_outcomes': list(outcomes)}

    def status(self, record):
        return self.advance._remote_test_status(record, {'result_head': SHA})

    def test_later_other_host_timeout_replaces_an_older_pass(self):
        receipt = self.receipt(host='ec2-1')
        self.assertEqual(self.status(self.record([receipt]))[0], 'PASS')
        record = self.record([receipt], [self.outcome(host='ec2-2')])
        self.assertEqual(self.status(record), ('TIMEOUT', None, None))
        # The review EC2 line no longer shows the older ec2-1 PASS as accepted.
        self.assertEqual(self.cli._review_ec2_line(record, SHA), self.cli._REVIEW_EC2_NONE)

    def test_later_other_host_unreachable_replaces_an_older_pass(self):
        for code in sorted(self.advance._UNREACHABLE_OUTCOME_CODES):
            with self.subTest(code=code):
                record = self.record([self.receipt(host='ec2-1')], [
                    self.outcome('UNAVAILABLE', code, host='ec2-2')])
                self.assertEqual(self.status(record), ('UNREACHABLE', None, None))

    def test_later_other_host_busy_leaves_the_head_to_run_again(self):
        record = self.record([self.receipt(host='ec2-2')], [
            self.outcome('UNAVAILABLE', 'REMOTE_BUSY', host='ec2-1')])
        self.assertEqual(self.status(record), (None, None, None))

    def test_pre_3920_receipt_counts_as_ec2_1(self):
        record = self.record([self.receipt()], [self.outcome(host='ec2-2')])
        self.assertEqual(self.status(record), ('TIMEOUT', None, None))
        record = self.record([self.receipt()], [self.outcome(host='ec2-1')])
        self.assertEqual(self.status(record)[0], 'PASS')

    def test_same_host_and_single_host_records_are_unchanged(self):
        for receipt_extra, outcome_extra in (({'host': 'ec2-1'}, {'host': 'ec2-1'}),
                                             ({}, {}), ({}, {'host': 'ec2-1'}),
                                             ({'host': 'ec2-2'}, {'host': 'ec2-2'})):
            with self.subTest(receipt=receipt_extra, outcome=outcome_extra):
                record = self.record([self.receipt(**receipt_extra)],
                                     [self.outcome(**outcome_extra)])
                self.assertEqual(self.status(record)[0], 'PASS')

    def test_an_earlier_other_host_outcome_keeps_the_newer_receipt(self):
        for at in (self.EARLIER, self.RECEIPT_ENDED.replace('Z', '.000000Z'), 'not-a-stamp'):
            with self.subTest(at=at):
                record = self.record([self.receipt(host='ec2-1')],
                                     [self.outcome(at=at, host='ec2-2')])
                self.assertEqual(self.status(record)[0], 'PASS')

    def test_other_host_outcome_also_replaces_an_older_fail(self):
        record = self.record([self.receipt('FAIL', host='ec2-1')],
                             [self.outcome(host='ec2-2')])
        self.assertEqual(self.status(record), ('TIMEOUT', None, None))

    def test_advance_never_reports_an_older_receipt_from_another_host(self):
        older = self.advance._older_receipt_from_other_host
        ec2_1 = {'result': 'PASS', 'host': 'ec2-1'}
        pre_3920 = {'result': 'PASS'}
        timed_out_on_2 = {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT',
                          'outcome': self.outcome(host='ec2-2')}
        # The ec2-2 attempt wrote no receipt: the ec2-1 PASS is not its result.
        self.assertTrue(older(ec2_1, timed_out_on_2, 'ec2-2'))
        self.assertTrue(older(ec2_1, timed_out_on_2, None))
        self.assertTrue(older(pre_3920, timed_out_on_2, None))
        # A refusal that names no host is read as the PM's chosen host.
        self.assertTrue(older(ec2_1, {'result': 'ADMISSION_DENIED',
                                      'code': 'CONFIG_INVALID'}, 'ec2-2'))
        # Unchanged: the same host, an unknown host, a new receipt, no summary.
        self.assertFalse(older(ec2_1, {'outcome': self.outcome(host='ec2-1')}, None))
        self.assertFalse(older(pre_3920, {'outcome': self.outcome(host='ec2-1')}, None))
        self.assertFalse(older(ec2_1, {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT'}, None))
        self.assertFalse(older(ec2_1, {'result': 'TIMEOUT'}, 'second-ec2'))
        self.assertFalse(older(ec2_1, self.receipt(host='ec2-2'), 'ec2-2'))
        self.assertFalse(older(None, timed_out_on_2, 'ec2-2'))


if __name__ == '__main__':
    unittest.main()
