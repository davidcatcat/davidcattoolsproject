"""#3920: llmtool remote tests on either of two EC2 hosts.

Every test writes only under a temporary directory (config files, the EC2
line under a temporary ``XDG_STATE_HOME``, Task and incident stores), injects
the SSH transport, and makes no network or SSH call. Host addresses are
synthetic example names; no credential-shaped value is used.
"""
import contextlib
import io
import json
import stat
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import ec2_test_line as line
from llmtool import high_debug, main_incident_cli, remote_test, task_advance, task_submission_cli
from llmtool import main_incident_store as incident_store
from llmtool import task_store as task_store_module
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, read_legacy_remote_test_hosts
from test_settings_migration import write_hosts

try:
    from tests import review_trust_fixture
    from tests import test_ec2_test_line_3657 as line_fixtures
    from tests import test_remote_test_incident as incident_fixtures
    from tests import test_task_store_hosted_receipt as hosted_fixtures
    from tests.test_task_advance import HEAD, PR, base_record, d6, remote_receipt
except ImportError:
    import review_trust_fixture
    import test_ec2_test_line_3657 as line_fixtures
    import test_remote_test_incident as incident_fixtures
    import test_task_store_hosted_receipt as hosted_fixtures
    from test_task_advance import HEAD, PR, base_record, d6, remote_receipt


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


SHA = line_fixtures.SHA
REF = 'refs/pull/425/head'
STAMP_RE = r'\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z'
FIRST_ADDRESS = 'ec2.example.org'
SECOND_ADDRESS = 'claude-agent'   # the SSH alias of the second host
OTHER_ADDRESS = 'other.example.org'   # a further, synthetic machine
LEGACY = {'host': FIRST_ADDRESS, 'user': 'runner', 'repo_path': '/srv/project',
          'python': '/usr/bin/python3'}
SECOND = {'name': 'ec2-2', 'host': SECOND_ADDRESS, 'user': 'ubuntu',
          'repo_path': '/home/ubuntu/project', 'python': '/usr/bin/python3',
          'connect_timeout': 60, 'keepalive_interval': 30}
SECOND_ENTRY = {key: value for key, value in SECOND.items() if key != 'name'}

# Local (Mac clock) stamps, in order.
T_BEFORE = '2026-12-10T00:59:00.000000Z'
T_PASS = '2026-12-10T01:00:00.000001Z'
T_LATER = '2026-12-10T01:00:05.000000Z'
# EC2-clock stamps far in the future: they never order a receipt.
FUTURE_EC2 = {'started_at': '2099-01-01T00:00:00Z', 'ended_at': '2099-01-01T00:00:01Z'}
MODULE_PATH = 'tools/llmtool/tests/test_task_advance.py'


def two_hosts(default='ec2-1', second=None, first=None):
    return {'hosts': [dict(LEGACY, name='ec2-1', **(first or {})),
                      dict(SECOND, **(second or {}))],
            'default': default}


def write_config(path, value):
    return write_hosts(path, value)


def write_legacy(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path


def timeouts():
    return remote_test._remote_test_timeouts(remote_test._ssh_timeout(), module_count=1)


def bad_configs():
    """Configs each refused with the existing config refusal (label, value)."""
    cases = []
    for key, values in (('connect_timeout', (0, 121, -1, '30', True, 1.5, None)),
                        ('keepalive_interval', (4, 301, 0, 'x', True, 30.0, None))):
        for value in values:
            cases.append((f'{key}={value!r}', two_hosts(second={key: value})))
    cases += [
        ('unknown key', two_hosts(second={'proxy_command': 'x'})),
        ('bad address', two_hosts(second={'host': 'claude agent'})),
        ('bad user', two_hosts(second={'user': 'ubuntu;x'})),
        ('relative repo', two_hosts(second={'repo_path': 'home/ubuntu/project'})),
        ('dotdot repo', two_hosts(second={'repo_path': '/home/../etc'})),
        ('relative python', two_hosts(second={'python': 'python3'})),
        ('empty value', two_hosts(second={'user': ''})),
        ('non-string value', two_hosts(second={'host': 7})),
        ('name ec2-0', two_hosts(second={'name': 'ec2-0'})),
        ('name ec2-02', two_hosts(second={'name': 'ec2-02'})),
        ('name EC2-2', two_hosts(second={'name': 'EC2-2'})),
        ('name host-2', two_hosts(second={'name': 'host-2'})),
        ('name int', two_hosts(second={'name': 2})),
        ('duplicate name', two_hosts(second={'name': 'ec2-1'})),
        ('names out of order', {'hosts': [SECOND, dict(LEGACY, name='ec2-1')],
                                'default': 'ec2-2'}),
        ('duplicate address', two_hosts(second={'host': FIRST_ADDRESS, 'user': 'runner'})),
        ('option on first host', two_hosts(first={'connect_timeout': 0})),
        ('unknown default', two_hosts(default='ec2-3')),
        ('default not a string', two_hosts(default=2)),
        ('missing default', {'hosts': two_hosts()['hosts']}),
        ('extra top-level key', dict(two_hosts(), extra=1)),
        ('no hosts', {'hosts': [], 'default': 'ec2-1'}),
        ('hosts not a list', {'hosts': {'ec2-1': LEGACY}, 'default': 'ec2-1'}),
        ('too many hosts', {'hosts': [
            {'name': f'ec2-{n}', 'host': f'h{n}', 'user': 'u', 'repo_path': '/r',
             'python': '/p'} for n in range(1, 18)], 'default': 'ec2-1'}),
        ('missing name', {'hosts': [LEGACY], 'default': 'ec2-1'}),
        ('legacy file with an extra key', dict(LEGACY, extra='x')),
    ]
    return cases


class HostConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'remote-test.json'

    def legacy_host(self, name=None):
        default, hosts = read_legacy_remote_test_hosts(self.path)
        if name is None:
            name = default
        return name, hosts[name]

    def test_single_host_file_is_read_as_ec2_1_unedited(self):
        path = self.path.with_name('places.json')
        write_config(path, LEGACY)
        self.assertEqual(remote_test._hosts_config(path), ('ec2-1', {'ec2-1': LEGACY}))
        self.assertEqual(remote_test._select_host(path), ('ec2-1', LEGACY))
        self.assertEqual(remote_test._select_host(path, 'ec2-1'), ('ec2-1', LEGACY))
        self.assertEqual(remote_test._config(path), LEGACY)
        with self.assertRaises(remote_test.RemoteHostUnknown):
            remote_test._select_host(path, 'ec2-2')

    def test_two_host_file_selects_by_name_or_default(self):
        path = self.path.with_name('places.json')
        write_config(path, two_hosts())
        self.assertEqual(remote_test._select_host(path), ('ec2-1', LEGACY))
        self.assertEqual(remote_test._select_host(path, 'ec2-2'),
                         ('ec2-2', SECOND_ENTRY))
        self.assertEqual(remote_test._config(path), LEGACY)
        for name in ('ec2-3', 'ec2-0', 'EC2-2', SECOND_ADDRESS, '', 2):
            with self.subTest(name=name), self.assertRaises(remote_test.RemoteHostUnknown) as caught:
                remote_test._select_host(path, name)
            self.assertEqual(str(caught.exception), remote_test.REMOTE_HOST_UNKNOWN)
        write_config(path, two_hosts(default='ec2-2'))
        self.assertEqual(remote_test._select_host(path), ('ec2-2', SECOND_ENTRY))

    def test_every_new_value_is_refused_with_the_existing_config_refusal(self):
        for label, value in bad_configs():
            with self.subTest(label):
                write_legacy(self.path, value)
                with self.assertRaises(LLMToolError) as caught:
                    read_legacy_remote_test_hosts(self.path)
                self.assertNotIsInstance(caught.exception, remote_test.RemoteHostUnknown)
                self.assertRegex(str(caught.exception),
                                 r'\AADMISSION_DENIED: remote test config is (missing or )?invalid\Z')

    def test_the_argv_builder_checks_the_entry_again(self):
        for change in ({'connect_timeout': 0}, {'keepalive_interval': True},
                       {'user': 'a b'}, {'extra': 1}):
            with self.subTest(change), self.assertRaises(LLMToolError):
                remote_test._ssh_argv(dict(SECOND_ENTRY, **change), SHA, REF,
                                      ('test_remote_test',), *timeouts())

    def test_host_names(self):
        for name in ('ec2-1', 'ec2-2', 'ec2-10', 'ec2-999'):
            self.assertTrue(remote_test.valid_host_name(name), name)
        for name in ('ec2-0', 'ec2-01', 'ec2-1000', 'EC2-1', 'ec2-1 ', 'ec2-', None, 1):
            self.assertFalse(remote_test.valid_host_name(name), name)

    # PR 3945 security v91 F1: a name never comes to mean another machine.

    def history(self):
        return json.loads(remote_test.host_history_path(self.path).read_text())

    def assert_refused(self, value):
        write_legacy(self.path, value)
        with self.assertRaises(LLMToolError) as caught:
            read_legacy_remote_test_hosts(self.path)
        self.assertNotIsInstance(caught.exception, remote_test.RemoteHostUnknown)
        self.assertEqual(str(caught.exception), 'ADMISSION_DENIED: remote test config is invalid')
        for address in (OTHER_ADDRESS, FIRST_ADDRESS, SECOND_ADDRESS):
            self.assertNotIn(address, str(caught.exception))

    def test_the_single_host_file_writes_no_history(self):
        write_legacy(self.path, LEGACY)
        self.assertEqual(read_legacy_remote_test_hosts(self.path), ('ec2-1', {'ec2-1': LEGACY}))
        self.assertEqual([item.name for item in self.path.parent.iterdir()], [self.path.name])

    def test_a_name_keeps_its_machine_across_config_edits(self):
        write_legacy(self.path, two_hosts())
        read_legacy_remote_test_hosts(self.path)
        recorded = {'ec2-1': ['runner', FIRST_ADDRESS], 'ec2-2': ['ubuntu', SECOND_ADDRESS]}
        self.assertEqual(self.history(), {'format': 1, 'hosts': recorded})
        history = remote_test.host_history_path(self.path)
        self.assertEqual(history.parent, self.path.parent)
        self.assertEqual(stat.S_IMODE(history.stat().st_mode), 0o600)
        cases = {
            'ec2-2 given another machine': two_hosts(second={'host': OTHER_ADDRESS}),
            'ec2-2 given another user': two_hosts(second={'user': 'other'}),
            'ec2-1 given another machine': two_hosts(first={'host': OTHER_ADDRESS}),
            'a recorded machine renamed': {
                'hosts': [dict(LEGACY, name='ec2-1'), dict(SECOND, name='ec2-3')],
                'default': 'ec2-1'},
            'single-host file moved to another machine': dict(LEGACY, host=OTHER_ADDRESS),
            'single-host file moved to the ec2-2 machine': dict(
                LEGACY, host=SECOND_ADDRESS, user='ubuntu'),
        }
        for label, value in cases.items():
            with self.subTest(label):
                self.assert_refused(value)
                self.assertEqual(self.history()['hosts'], recorded)
        # Removing ec2-2 does not free its name: a new machine takes ec2-3.
        write_legacy(self.path, {'hosts': [dict(LEGACY, name='ec2-1')], 'default': 'ec2-1'})
        self.assertEqual(self.legacy_host(), ('ec2-1', LEGACY))
        self.assert_refused(two_hosts(second={'host': OTHER_ADDRESS}))
        third = dict(SECOND, name='ec2-3', host=OTHER_ADDRESS)
        write_legacy(self.path, {'hosts': [dict(LEGACY, name='ec2-1'), third],
                                 'default': 'ec2-3'})
        self.assertEqual(self.legacy_host(),
                         ('ec2-3', dict(SECOND_ENTRY, host=OTHER_ADDRESS)))
        self.assertEqual(self.history()['hosts'],
                         dict(recorded, **{'ec2-3': ['ubuntu', OTHER_ADDRESS]}))
        # The recorded hosts, and the unedited single-host file, still read.
        write_legacy(self.path, two_hosts())
        self.assertEqual(self.legacy_host('ec2-2'), ('ec2-2', SECOND_ENTRY))
        write_legacy(self.path, LEGACY)
        self.assertEqual(self.legacy_host(), ('ec2-1', LEGACY))

    def test_a_further_host_never_takes_an_earlier_unused_number(self):
        first = dict(LEGACY, name='ec2-1')
        write_legacy(self.path, {'hosts': [first, dict(SECOND, name='ec2-3')],
                                 'default': 'ec2-1'})
        read_legacy_remote_test_hosts(self.path)
        self.assert_refused({'hosts': [first, dict(SECOND, name='ec2-2', host=OTHER_ADDRESS),
                                       dict(SECOND, name='ec2-3')], 'default': 'ec2-1'})
        write_legacy(self.path, {'hosts': [first, dict(SECOND, name='ec2-3'),
                                           dict(SECOND, name='ec2-4', host=OTHER_ADDRESS)],
                                 'default': 'ec2-4'})
        self.assertEqual(self.legacy_host()[0], 'ec2-4')
        self.assertEqual(sorted(self.history()['hosts']), ['ec2-1', 'ec2-3', 'ec2-4'])

    def test_an_unsafe_or_malformed_history_is_refused(self):
        history = remote_test.host_history_path(self.path)
        cases = (
            ('not JSON', 'x', 0o600),
            ('empty', '', 0o600),
            ('wrong format', json.dumps({'format': 2, 'hosts': {}}), 0o600),
            ('format true', json.dumps({'format': True, 'hosts': {}}), 0o600),
            ('old version key', json.dumps({'version': 1, 'hosts': {}}), 0o600),
            ('extra key', json.dumps({'format': 1, 'hosts': {}, 'x': 1}), 0o600),
            ('address as a name', json.dumps({'format': 1, 'hosts': {
                SECOND_ADDRESS: ['ubuntu', SECOND_ADDRESS]}}), 0o600),
            ('bad endpoint', json.dumps({'format': 1, 'hosts': {'ec2-1': ['runner']}}), 0o600),
            ('one machine under two names', json.dumps({'format': 1, 'hosts': {
                'ec2-1': ['runner', FIRST_ADDRESS], 'ec2-2': ['runner', FIRST_ADDRESS]}}),
             0o600),
            ('group readable', json.dumps({'format': 1, 'hosts': {}}), 0o640),
        )
        for label, content, mode in cases:
            for value in (two_hosts(), LEGACY):
                with self.subTest(label, single_host=value is LEGACY):
                    history.write_text(content)
                    history.chmod(mode)
                    self.assert_refused(value)
                    self.assertEqual(history.read_text(), content)
        history.unlink()
        history.symlink_to(self.path)
        for value in (two_hosts(), LEGACY):
            with self.subTest('symlink', single_host=value is LEGACY):
                self.assert_refused(value)


class RemoteRunHostTests(line_fixtures.LineCase):
    def setUp(self):
        super().setUp()
        self.config = self.base / 'places.json'
        write_config(self.config, two_hosts())
        registration = patch.object(
            remote_test, 'read_d6_registration',
            side_effect=lambda *args, **kwargs: SimpleNamespace(result_sha=SHA))
        registration.start()
        self.addCleanup(registration.stop)

    def run_task(self, store, transport, results=None, key=None, **kwargs):
        result = remote_test.run_remote_test(
            store.task['task_id'], executor_task='d6-task', sha=SHA, ref=REF,
            modules=('test_remote_test',), store=store, config_path=self.config,
            transport=transport, **kwargs)
        if results is not None:
            results[key] = result
        return result

    def counting(self, error=None):
        sent = []

        def transport(argv, script, timeout):
            sent.append((argv, script, timeout))
            if error is not None:
                raise error
            return line_fixtures.reply(line_fixtures.receipt_bytes())
        transport.sent = sent
        return transport

    def first_argv(self):
        _, total_timeout = timeouts()
        return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                'runner@' + FIRST_ADDRESS, 'python3', '-', SHA, REF, '/srv/project',
                '/usr/bin/python3', str(total_timeout),
                'test_remote_test']

    def test_single_host_file_runs_unchanged_on_ec2_1(self):
        write_config(self.config, LEGACY)
        store = line_fixtures.Store()
        transport = self.counting()
        result = self.run_task(store, transport)
        [(argv, script, timeout)] = transport.sent
        self.assertEqual(argv, self.first_argv())
        self.assertIs(script, remote_test._REMOTE_SCRIPT)
        self.assertEqual(timeout, remote_test._ssh_timeout())
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(result['host'], 'ec2-1')
        self.assertRegex(result['recorded_at'], STAMP_RE)
        self.assertEqual(result['command_digest'], remote_test._command_digest(argv))
        # The same host in a two-host file sends the same command (same digest).
        write_config(self.config, two_hosts())
        again = self.counting()
        other = self.run_task(line_fixtures.Store(), again)
        self.assertEqual(again.sent[0][0], argv)
        self.assertEqual(again.sent[0][2], timeout)
        self.assertEqual(other['command_digest'], result['command_digest'])

    def test_second_host_argv_keepalive_and_cold_start_timeout(self):
        store = line_fixtures.Store()
        transport = self.counting()
        result = self.run_task(store, transport, host='ec2-2')
        [(argv, script, timeout)] = transport.sent
        _, total_timeout = timeouts()
        self.assertEqual(argv, [
            'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=60',
            '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=3',
            'ubuntu@' + SECOND_ADDRESS, 'python3', '-', SHA, REF, '/home/ubuntu/project',
            '/usr/bin/python3', str(total_timeout), 'test_remote_test'])
        self.assertNotIn('sudo', argv)
        self.assertIs(script, remote_test._REMOTE_SCRIPT)
        # The transport waits the cold start (connect timeout) on top of the run.
        self.assertEqual(timeout, remote_test._ssh_timeout() + 60)
        self.assertEqual((result['result'], result['host']), ('PASS', 'ec2-2'))
        self.assertRegex(result['recorded_at'], STAMP_RE)
        self.assertEqual(store.task['remote_test_receipts'], [result])
        self.assertEqual(store.task['remote_test_outcomes'], [])

    def test_second_host_without_options_keeps_the_original_options(self):
        value = two_hosts()
        for key in ('connect_timeout', 'keepalive_interval'):
            value['hosts'][1].pop(key)
        write_config(self.config, value)
        transport = self.counting()
        self.run_task(line_fixtures.Store(), transport, host='ec2-2')
        [(argv, _, timeout)] = transport.sent
        self.assertEqual(argv[:6], ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                                    'ubuntu@' + SECOND_ADDRESS])
        self.assertEqual(timeout, remote_test._ssh_timeout())

    def test_a_second_host_timeout_is_its_own_result_and_is_not_retried(self):
        store = line_fixtures.Store()
        transport = self.counting(error=subprocess.TimeoutExpired('ssh', 1))
        result = self.run_task(store, transport, host='ec2-2')
        self.assertEqual((result['result'], result['code']), ('TIMEOUT', 'SSH_TIMEOUT'))
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(transport.sent[0][0][9], 'ubuntu@' + SECOND_ADDRESS)
        self.assertEqual(result['outcome']['host'], 'ec2-2')
        self.assertRegex(result['outcome']['at'], STAMP_RE)
        self.assertEqual(store.task['remote_test_outcomes'], [result['outcome']])
        self.assertEqual(store.task['remote_test_receipts'], [])

    def test_a_second_host_unavailable_is_its_own_result_and_is_not_retried(self):
        store = line_fixtures.Store()
        transport = self.counting(error=OSError('offline'))
        result = self.run_task(store, transport, host='ec2-2')
        self.assertEqual((result['result'], result['code']), ('UNAVAILABLE', 'SSH_UNAVAILABLE'))
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(result['outcome']['host'], 'ec2-2')

    def test_an_unknown_host_is_refused_before_ssh_without_any_address(self):
        for name in ('ec2-3', 'ec2-0', 'EC2-2', SECOND_ADDRESS, 'ec2-1;x', 7):
            with self.subTest(name=name):
                store = line_fixtures.Store()
                transport = self.counting()
                result = self.run_task(store, transport, host=name)
                self.assertEqual((result['result'], result['code']),
                                 ('ADMISSION_DENIED', remote_test.REMOTE_HOST_UNKNOWN))
                self.assertEqual(transport.sent, [])
                self.assertEqual(store.task['remote_test_receipts'], [])
                self.assertNotIn('host', result['outcome'])
                text = json.dumps(result)
                self.assertNotIn(FIRST_ADDRESS, text)
                self.assertNotIn(SECOND_ADDRESS, text)
        write_config(self.config, LEGACY)
        transport = self.counting()
        result = self.run_task(line_fixtures.Store(), transport, host='ec2-2')
        self.assertEqual(result['code'], remote_test.REMOTE_HOST_UNKNOWN)
        self.assertEqual(transport.sent, [])

    def test_a_host_with_a_non_ec2_backend_is_refused(self):
        self.config = self.base / 'unconfigured' / 'places.json'
        with patch.object(remote_test, '_run_hosted', side_effect=AssertionError('hosted')), \
                patch.object(remote_test, '_run_local', side_effect=AssertionError('local')):
            for backend in ({'hosted': True}, {'local': True}):
                with self.subTest(backend):
                    transport = self.counting()
                    result = self.run_task(line_fixtures.Store(), transport, host='ec2-2',
                                           **backend)
                    self.assertEqual((result['result'], result['code']),
                                     ('ADMISSION_DENIED', remote_test.REMOTE_HOST_NOT_SSH))
                    if 'hosted' in backend:
                        self.assertEqual(result['code'], 'REMOTE_HOST_NOT_SSH')
                    self.assertEqual(transport.sent, [])

    def test_an_invalid_config_is_refused_before_ssh(self):
        self.config = self.base / 'unconfigured' / 'places.json'
        legacy = self.base / 'remote-test.json'
        for label, value in bad_configs():
            with self.subTest(label):
                write_legacy(legacy, value)
                store = line_fixtures.Store()
                transport = self.counting()
                with patch.object(remote_test, '_select_host',
                                  side_effect=lambda *_: read_legacy_remote_test_hosts(legacy)):
                    result = self.run_task(store, transport, host='ec2-2')
                self.assertEqual((result['result'], result['code']),
                                 ('ADMISSION_DENIED', 'CONFIG_INVALID'))
                self.assertEqual(transport.sent, [])
                self.assertEqual(store.task['remote_test_receipts'], [])
                self.assertNotIn(SECOND_ADDRESS, json.dumps(result))

    def test_a_reused_name_is_refused_before_ssh(self):
        first = self.run_task(line_fixtures.Store(), self.counting(), host='ec2-2')
        self.assertEqual((first['result'], first['host']), ('PASS', 'ec2-2'))
        legacy = self.base / 'remote-test.json'
        write_legacy(legacy, two_hosts())
        read_legacy_remote_test_hosts(legacy)
        write_legacy(legacy, two_hosts(second={'host': OTHER_ADDRESS}))
        self.config = self.base / 'unconfigured' / 'places.json'
        store = line_fixtures.Store()
        transport = self.counting()
        with patch.object(remote_test, '_select_host',
                          side_effect=lambda *_: read_legacy_remote_test_hosts(legacy)):
            result = self.run_task(store, transport, host='ec2-2')
        self.assertEqual((result['result'], result['code']), ('ADMISSION_DENIED', 'CONFIG_INVALID'))
        self.assertEqual(transport.sent, [])
        self.assertEqual(store.task['remote_test_receipts'], [])
        self.assertNotIn(OTHER_ADDRESS, json.dumps(result))

    def test_each_host_has_its_own_line(self):
        self.assertIsNone(remote_test._host_line_dir('ec2-1'))
        second_dir = remote_test._host_line_dir('ec2-2')
        self.assertEqual(second_dir, line.default_line_dir() + '-ec2-2')
        self.assertNotEqual(second_dir, self.dir)
        # ec2-1's line is held: an ec2-2 run does not wait for it.
        self.hold()
        transport = self.counting()
        results = {}
        self.join_all([self.thread(lambda: results.setdefault('second', self.run_task(
            line_fixtures.Store(), transport, host='ec2-2')))])
        self.assertEqual(results['second']['result'], 'PASS')
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(line.places(second_dir), [])

    def test_a_held_second_line_does_not_block_the_first_host(self):
        second_dir = remote_test._host_line_dir('ec2-2')
        held = line._enter(second_dir, 'holder', SHA)
        self.addCleanup(held.leave)
        held.wait_turn()
        transport = self.counting()
        results = {}
        self.join_all([self.thread(self.run_task, line_fixtures.Store(), transport,
                                   results, 'first')])
        self.assertEqual((results['first']['result'], results['first']['host']),
                         ('PASS', 'ec2-1'))
        self.assertEqual(len(transport.sent), 1)

    def test_a_cached_pass_is_not_reused_after_a_later_host_outcome(self):
        store = line_fixtures.Store()
        transport = self.counting()
        first = self.run_task(store, transport)
        self.assertEqual(first['result'], 'PASS')
        self.assertEqual(self.run_task(store, transport), first)
        self.assertEqual(len(transport.sent), 1)   # reused, no second EC2 run
        store.task['remote_test_outcomes'].append({
            'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT', 'executor_task': 'd6-task',
            'sha': SHA, 'modules': ['test_remote_test'],
            'at': '2999-01-01T00:00:00.000000Z', 'host': 'ec2-2'})
        again = self.run_task(store, transport)
        self.assertEqual(len(transport.sent), 2)   # the later timeout made it run again
        self.assertEqual(again['result'], 'PASS')
        self.assertNotEqual(again['receipt_digest'], first['receipt_digest'])


def gate_record(*, outcomes=(), **receipt_changes):
    """A Task with one exact-head PASS receipt covering its declared module."""
    record = base_record(remote_test_outcomes=list(outcomes))
    record['developer'] = dict(record['developer'], read_paths=[MODULE_PATH], write_paths=[])
    record['remote_test_receipts'] = [remote_receipt(record, **receipt_changes)]
    return record


def host_outcome(result='TIMEOUT', code='SSH_TIMEOUT', at=T_LATER, host='ec2-2', **changes):
    value = {'result': result, 'code': code, 'executor_task': 'executor-1', 'sha': HEAD,
             'modules': ['test_task_advance'], 'at': at}
    if host is not None:
        value['host'] = host
    value.update(changes)
    return value


FIRST_PASS = dict(FUTURE_EC2, host='ec2-1', recorded_at=T_PASS)


class OrderGateTests(unittest.TestCase):
    def status(self, record):
        return task_advance._remote_test_status(record, d6())

    def review(self, record):
        return task_submission_cli._review_ec2_line(record, HEAD)

    def matching(self, record):
        return task_submission_cli._matching_remote_test_receipt(
            record, executor_task='executor-1', source_sha=HEAD, paths=[MODULE_PATH])

    def assert_pass(self, record):
        status, _, receipt = self.status(record)
        self.assertEqual(status, 'PASS')
        self.assertIs(receipt, record['remote_test_receipts'][-1])
        self.assertTrue(self.review(record).startswith('EC2 remote-test (host '))
        self.assertIs(self.matching(record)[0], record['remote_test_receipts'][-1])

    def assert_no_pass(self, record, status=None):
        self.assertEqual(self.status(record), (status, None, None))
        self.assertEqual(self.review(record), task_submission_cli._REVIEW_EC2_NONE)
        self.assertEqual(self.matching(record), (None, 'REMOTE_TEST_RECEIPT_MISSING'))

    def test_an_ec2_1_pass_alone_passes_and_names_its_host(self):
        record = gate_record(**FIRST_PASS)
        self.assert_pass(record)
        self.assertTrue(self.review(record).startswith(
            'EC2 remote-test (host ec2-1): result=PASS, modules=test_task_advance'))

    def test_a_later_ec2_2_timeout_invalidates_an_earlier_ec2_1_pass(self):
        # The receipt's EC2 stamps are in the future; only local stamps order.
        self.assert_no_pass(gate_record(outcomes=[host_outcome()], **FIRST_PASS), 'TIMEOUT')

    def test_a_later_ec2_2_unavailable_invalidates_an_earlier_ec2_1_pass(self):
        for code in ('SSH_UNAVAILABLE', 'SSH_FAILED'):
            with self.subTest(code):
                self.assert_no_pass(gate_record(
                    outcomes=[host_outcome('UNAVAILABLE', code)], **FIRST_PASS), 'UNREACHABLE')
        for result, code in (('UNAVAILABLE', 'REMOTE_BUSY'), ('UNKNOWN', 'RECEIPT_INVALID')):
            with self.subTest(code):
                self.assert_no_pass(gate_record(
                    outcomes=[host_outcome(result, code)], **FIRST_PASS))

    def test_an_order_that_cannot_be_established_fails_closed(self):
        cases = {
            'equal stamps': gate_record(outcomes=[host_outcome(at=T_PASS)], **FIRST_PASS),
            'outcome stamp without microseconds': gate_record(
                outcomes=[host_outcome(at='2026-12-10T01:00:05Z')], **FIRST_PASS),
            'outcome stamp missing': gate_record(
                outcomes=[host_outcome(at=None)], **FIRST_PASS),
            'receipt from before host names': gate_record(outcomes=[host_outcome(at=T_BEFORE)]),
        }
        for label, record in cases.items():
            with self.subTest(label):
                self.assertNotEqual(self.status(record)[0], 'PASS')
                self.assertEqual(self.review(record), task_submission_cli._REVIEW_EC2_NONE)
                self.assertIsNone(self.matching(record)[0])

    def test_a_pass_recorded_after_the_host_outcome_passes(self):
        self.assert_pass(gate_record(outcomes=[host_outcome(at=T_BEFORE)], **FIRST_PASS))
        second = dict(FUTURE_EC2, host='ec2-2', recorded_at=T_LATER)
        record = gate_record(outcomes=[host_outcome(host='ec2-1', at=T_PASS)], **second)
        self.assert_pass(record)
        self.assertTrue(self.review(record).startswith('EC2 remote-test (host ec2-2): result=PASS'))

    def test_a_hosted_or_local_pass_after_an_ec2_failure_passes(self):
        # The documented fallback for an unreachable EC2 host. These receipts
        # carry no host or local stamp; their own end stamp orders them.
        kinds = {
            'hosted': {'actions': hosted_fixtures.actions_block()},
            'local': {'command_digest': remote_test.local_command_digest(
                HEAD, ['test_task_advance'])},
        }
        failed = host_outcome('UNAVAILABLE', 'SSH_FAILED', at=T_PASS)
        for label, marks in kinds.items():
            with self.subTest(label):
                after = gate_record(outcomes=[failed], ended_at='2026-12-10T01:00:05Z', **marks)
                self.assertEqual(self.status(after)[0], 'PASS')
                before = gate_record(outcomes=[failed], ended_at='2026-12-10T00:59:00Z', **marks)
                self.assertEqual(self.status(before)[0], 'UNREACHABLE')
        # An EC2 receipt is never ordered by the EC2 host's own clock.
        self.assertEqual(self.status(gate_record(outcomes=[failed], **FUTURE_EC2))[0],
                         'UNREACHABLE')

    def test_records_from_before_host_names_keep_their_handling(self):
        legacy = host_outcome(host=None, at='2026-12-10T02:00:00Z')
        record = gate_record(outcomes=[legacy])
        self.assert_pass(record)
        # An older receipt is shown as host ec2-1.
        self.assertTrue(self.review(record).startswith('EC2 remote-test (host ec2-1): result=PASS'))
        self.assertEqual(task_advance._remote_test_receipt_summary(record, HEAD)['host'], 'ec2-1')

    def test_outcomes_for_another_executor_head_or_admission_are_ignored(self):
        for label, outcome in (
                ('other executor', host_outcome(executor_task='executor-2')),
                ('other head', host_outcome(sha='f' * 40)),
                ('admission denial', host_outcome('ADMISSION_DENIED', 'MODULE_NOT_ADMITTED'))):
            with self.subTest(label):
                self.assert_pass(gate_record(outcomes=[outcome], **FIRST_PASS))

    def test_the_newest_host_outcome_decides(self):
        record = gate_record(outcomes=[host_outcome(at=T_BEFORE), host_outcome(at=T_LATER)],
                             **FIRST_PASS)
        self.assert_no_pass(record, 'TIMEOUT')

    def test_the_ordering_helper_directly(self):
        receipt = {'recorded_at': T_PASS}
        later = host_outcome()
        record = {'remote_test_outcomes': [host_outcome(at=T_BEFORE), later]}
        self.assertIs(remote_test.later_host_outcome(
            record, receipt, executor_task='executor-1', sha=HEAD), later)
        self.assertIsNone(remote_test.later_host_outcome(
            record, {'recorded_at': '2026-12-10T01:00:06.000000Z'},
            executor_task='executor-1', sha=HEAD))
        self.assertIsNone(remote_test.later_host_outcome(
            {'remote_test_outcomes': [host_outcome(host=None)]}, receipt,
            executor_task='executor-1', sha=HEAD))
        self.assertIs(remote_test.later_host_outcome(
            record, {}, executor_task='executor-1', sha=HEAD), later)

    def test_summary_and_pr_comment_name_the_host(self):
        record = gate_record(**dict(FUTURE_EC2, host='ec2-2', recorded_at=T_PASS))
        summary = task_advance._remote_test_receipt_summary(record, HEAD)
        self.assertEqual(summary['host'], 'ec2-2')
        bodies = []

        def gh(root, argv):
            bodies.append(argv[-1])
            return SimpleNamespace(returncode=0)
        task_advance._post_remote_test_comment(gh, '/repo/task', 17, record['task_id'],
                                               d6(), HEAD, summary)
        self.assertIn('EC2 remote-test (host ec2-2), result=PASS', bodies[0])

    def test_host_name_helpers(self):
        self.assertEqual(task_advance._attempt_host({'host': 'ec2-2'}), 'ec2-2')
        self.assertEqual(task_advance._attempt_host({'outcome': {'host': 'ec2-2'}}), 'ec2-2')
        for value in ({}, {'host': SECOND_ADDRESS}, {'outcome': {}}, None):
            self.assertIsNone(task_advance._attempt_host(value))
        self.assertEqual(task_advance.remote_test_host_name({'host': 'ec2-2'}), 'ec2-2')
        for value in ({}, {'host': SECOND_ADDRESS}, None):
            self.assertEqual(task_advance.remote_test_host_name(value), 'ec2-1')


class HighDebugHostReceiptTests(unittest.TestCase):
    def fail_receipt(self, **bookkeeping):
        receipt = json.loads(line_fixtures.receipt_bytes('FAIL'))
        receipt.update(task_id='1' * 32, run_id='2' * 32, executor_task='d6-task',
                       pm_session='pm-' + '3' * 32, command_digest='e' * 64,
                       receipt_digest='f' * 64, **bookkeeping)
        return receipt

    def test_a_fail_receipt_naming_its_host_is_found(self):
        for bookkeeping in ({'host': 'ec2-2', 'recorded_at': T_PASS}, {}):
            with self.subTest(bookkeeping):
                task = {'remote_test_receipts': [self.fail_receipt(**bookkeeping)]}
                self.assertTrue(high_debug._remote_test_fail_at_head(task, SHA, 'd6-task'))
                self.assertFalse(high_debug._remote_test_fail_at_head(task, 'b' * 40, 'd6-task'))


class AdvanceAndCliHostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / 'places.json'
        # The advance step reads the self-dev test backend setting and user state;
        # both stay under the temporary directory (no file: the EC2 backend).
        env = patch.dict('os.environ', {'XDG_STATE_HOME': str(Path(temp.name) / 'state')})
        env.start()
        self.addCleanup(env.stop)
        for target, value in (('llmtool.source_freshness.code_tree', 'd' * 64),
                              ('llmtool.task_advance._fast_forward_installed_checkout', None),
                              ('llmtool.selfdev_test_backend.default_config_path',
                               Path(temp.name) / 'selfdev-test-backend.json')):
            started = patch(target, return_value=value)
            started.start()
            self.addCleanup(started.stop)

    def test_cli_flags_parse(self):
        parsed = parser_for_cli().parse_args([
            'task', 'remote-test', '1' * 32, '--executor-task', 'd6-task', '--sha', SHA,
            '--ref', REF, '--host', 'ec2-2'])
        self.assertEqual(parsed.host, 'ec2-2')
        parsed = parser_for_cli().parse_args([
            'task', 'remote-test', '1' * 32, '--executor-task', 'd6-task', '--sha', SHA,
            '--ref', REF])
        self.assertIsNone(parsed.host)
        for action in ('advance', 'drive'):
            with self.subTest(action):
                parsed = parser_for_cli().parse_args(
                    ['task', action, '1' * 32, '--remote-test-host', 'ec2-2'])
                self.assertEqual(parsed.remote_test_host, 'ec2-2')
                self.assertIsNone(parser_for_cli().parse_args(
                    ['task', action, '1' * 32]).remote_test_host)

    def test_the_cli_passes_the_host_only_when_given(self):
        for host in ('ec2-2', None):
            with self.subTest(host=host), patch.object(
                    remote_test, 'run_remote_test', return_value={'result': 'PASS'}) as run:
                args = Namespace(task_id='1' * 32, executor_task='d6-task', sha=SHA, ref=REF,
                                 module=[], pr=None, hosted=False, host=host)
                task_submission_cli.run_task_remote_test(args, store=object(),
                                                         stdout=io.StringIO())
                if host is None:
                    self.assertNotIn('host', run.call_args.kwargs)
                else:
                    self.assertEqual(run.call_args.kwargs['host'], host)

    def test_advance_run_passes_the_host(self):
        for kwargs in ({}, {'local': True}):
            for host in ('ec2-2', None):
                with self.subTest(kwargs=kwargs, host=host), patch.object(
                        remote_test, 'run_remote_test', return_value={'result': 'PASS'}) as run:
                    with contextlib.redirect_stdout(io.StringIO()):
                        task_advance._run_remote_test(
                            object(), '1' * 32, 'executor-1', HEAD, 'refs/pull/17/head', 17,
                            host=host, **kwargs)
                    if host is None:
                        self.assertNotIn('host', run.call_args.kwargs)
                    else:
                        self.assertEqual(run.call_args.kwargs['host'], host)

    def test_host_refusal_for_advance_and_drive(self):
        write_config(self.config, two_hosts())
        refusal = task_submission_cli._remote_test_host_refusal
        self.assertIsNone(refusal('1' * 32, 'ec2-2', self.config))
        self.assertIsNone(refusal('1' * 32, 'ec2-1', self.config))
        for name in ('ec2-3', SECOND_ADDRESS):
            result = refusal('1' * 32, name, self.config)
            self.assertEqual((result['step'], result['codes']),
                             ('REFUSED', [remote_test.REMOTE_HOST_UNKNOWN]))
            self.assertNotIn(SECOND_ADDRESS, json.dumps(result))
        write_config(self.config, LEGACY)
        self.assertIsNone(refusal('1' * 32, 'ec2-1', self.config))
        self.assertEqual(refusal('1' * 32, 'ec2-2', self.config)['codes'],
                         [remote_test.REMOTE_HOST_UNKNOWN])
        write_config(self.config, two_hosts(second={'connect_timeout': 0}))
        self.assertEqual(refusal('1' * 32, 'ec2-2', self.config)['codes'], ['CONFIG_INVALID'])

    def advance_store(self):
        class Store:
            def __init__(self):
                self.record = base_record(remote_test_outcomes=[])

            def get(self, _task_id):
                return self.record
        return Store()

    def test_advance_preserves_retirement_before_running_the_test(self):
        self.config.with_name('remote-test.json').write_text('{}')
        store = self.advance_store()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                patch.object(task_submission_cli, 'run_task_remote_test') as run:
            result = task_advance.advance(
                task_id=store.record['task_id'], store=store, pr_number=17)
        self.assertEqual((result['step'], result['codes']), ('REFUSED', ['SETTINGS_FILES_RETIRED']))
        run.assert_not_called()

    def test_advance_runs_the_named_host_and_reports_it(self):
        store = self.advance_store()
        hosts = []

        def run(args, *, store):
            hosts.append(getattr(args, 'host', None))
            receipt = remote_receipt(store.record, host='ec2-2', recorded_at=T_PASS)
            store.record.setdefault('remote_test_receipts', []).append(receipt)
            print(json.dumps(receipt))
            return 0
        bodies = []

        def gh(root, argv):
            bodies.append(argv[-1])
            return SimpleNamespace(returncode=0)
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                patch.object(task_submission_cli, 'run_task_remote_test', side_effect=run):
            first = task_advance.advance(
                task_id=store.record['task_id'], store=store, pr_number=17,
                dispatch_review_call=lambda **kwargs: None, publish_gh_runner=gh,
                remote_test_host='ec2-2')
        self.assertEqual(first['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(hosts, ['ec2-2'])
        self.assertEqual(first['result']['host'], 'ec2-2')
        self.assertEqual(first['result']['remote_test']['host'], 'ec2-2')
        self.assertEqual(len(bodies), 1)
        self.assertIn('EC2 remote-test (host ec2-2), result=PASS', bodies[0])

    def test_advance_never_reports_another_hosts_receipt_as_this_attempt(self):
        store = self.advance_store()

        def run(args, *, store):
            store.record.setdefault('remote_test_receipts', []).append(
                remote_receipt(store.record, host='ec2-1', recorded_at=T_PASS))
            outcome = host_outcome()
            store.record['remote_test_outcomes'].append(outcome)
            print(json.dumps({'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT', 'outcome': outcome,
                              'persisted': True, 'event_id': None}))
            return 0
        bodies = []
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                patch.object(task_submission_cli, 'run_task_remote_test', side_effect=run):
            first = task_advance.advance(
                task_id=store.record['task_id'], store=store, pr_number=17,
                dispatch_review_call=lambda **kwargs: None,
                publish_gh_runner=lambda root, argv: bodies.append(argv) or
                SimpleNamespace(returncode=0),
                remote_test_host='ec2-2')
        self.assertEqual(first['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(first['result']['host'], 'ec2-2')
        self.assertNotIn('remote_test', first['result'])
        self.assertEqual(bodies, [])


class IncidentHostTests(unittest.TestCase):
    HEAD = incident_fixtures.HEAD

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        env = patch.dict('os.environ', {'XDG_STATE_HOME': str(base / 'state')})
        env.start()
        self.addCleanup(env.stop)
        self.root = base / 'state' / 'tasks'
        self.config = write_config(base / 'places.json', two_hosts())
        body = incident_store.new_record(
            pm_session_id=incident_fixtures.SESSION,
            observation=incident_fixtures.observation(incident_fixtures.TESTS),
            last_good_head=incident_fixtures.GOOD, created_at=incident_fixtures.STAMP)
        self.incident = incident_store.create(body, self.root)['incident_id']
        self.calls = []

    def receipt_bytes(self, modules=('test_alpha',)):
        return json.dumps({
            'result': 'PASS', 'exit_code': 0, 'source_sha': self.HEAD, 'tree': 'c' * 40,
            'fetch_head': self.HEAD, 'modules': list(modules), 'identity': {'uid': 65534},
            'started_at': '2026-11-13T00:00:00Z', 'ended_at': '2026-11-13T00:00:01Z',
            'elapsed_s': 1.0, 'ran_total': 3, 'final': ['OK'] * len(modules), 'failures': [],
            'log_bytes': 10, 'log_sha256': 'd' * 64,
            'remote_log_path': '/tmp/llmtool-remote-log.Abc123/remote-test.log',
        }, separators=(',', ':')).encode()

    def transport(self, error=None):
        def run(argv, script, timeout):
            self.calls.append((argv, script, timeout))
            if error is not None:
                raise error
            return SimpleNamespace(stdout=self.receipt_bytes(), stderr=b'', returncode=0)
        return run

    def run_it(self, transport=None, **kwargs):
        return remote_test.run_incident_remote_test(
            self.incident, sha=self.HEAD, modules=('test_alpha',), root=self.root,
            config_path=self.config, transport=transport or self.transport(),
            now=incident_fixtures.NOW, **kwargs)

    def stored_entries(self):
        return incident_store.get_stored(self.incident, self.root).get(
            incident_store.REMOTE_TESTS, [])

    def test_a_second_host_run_names_its_host_on_the_entry_and_receipt(self):
        result = self.run_it(host='ec2-2')
        self.assertEqual(result['result'], 'PASS')
        [(argv, script, timeout)] = self.calls
        self.assertEqual(argv[9], 'ubuntu@' + SECOND_ADDRESS)
        self.assertIn('ServerAliveInterval=30', argv)
        self.assertIs(script, remote_test._REMOTE_SCRIPT)
        self.assertEqual(timeout, remote_test._ssh_timeout() + 60)
        [entry] = self.stored_entries()
        self.assertEqual(entry['host'], 'ec2-2')
        self.assertEqual(entry['receipt']['host'], 'ec2-2')
        self.assertEqual(entry['receipt']['command_digest'], remote_test._command_digest(argv))

    def test_a_second_host_timeout_is_recorded_once_with_its_host(self):
        result = self.run_it(self.transport(subprocess.TimeoutExpired('ssh', 1)), host='ec2-2')
        self.assertEqual((result['result'], result['code']), ('TIMEOUT', 'SSH_TIMEOUT'))
        self.assertEqual(len(self.calls), 1)
        [entry] = self.stored_entries()
        self.assertEqual((entry['host'], entry['receipt']), ('ec2-2', None))

    def test_an_unknown_host_or_bad_config_runs_and_records_nothing(self):
        result = self.run_it(host='ec2-3')
        self.assertEqual((result['result'], result['code'], result['persisted']),
                         ('ADMISSION_DENIED', remote_test.REMOTE_HOST_UNKNOWN, False))
        write_config(self.config, two_hosts(second={'keepalive_interval': 4}))
        result = self.run_it(host='ec2-2')
        self.assertEqual(result['code'], remote_test.INCIDENT_CONFIG_INVALID)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.stored_entries(), [])

    # store ---------------------------------------------------------------

    def entry(self, **changes):
        value = {'sha': self.HEAD, 'modules': ['test_alpha'], 'result': 'UNAVAILABLE',
                 'code': 'SSH_FAILED', 'receipt': None, 'where': 'EC2',
                 'recorded_at': incident_fixtures.STAMP}
        value.update(changes)
        return value

    def receipt_entry(self, entry_host='ec2-2', receipt_host='ec2-2'):
        receipt = json.loads(self.receipt_bytes())
        receipt.update(incident_id=self.incident, command_digest='e' * 64)
        if receipt_host is not None:
            receipt['host'] = receipt_host
        receipt['receipt_digest'] = incident_store.remote_test_digest(receipt)
        entry = self.entry(result='PASS', code=None, receipt=receipt)
        if entry_host is not None:
            entry['host'] = entry_host
        return entry

    def append(self, entry):
        current = incident_store.get(self.incident, self.root)
        return incident_store.append_remote_test(
            self.incident, current['record_sha256'], entry, self.root)

    def test_store_accepts_host_entries_and_older_entries(self):
        self.append(self.entry())                       # before #3920: no host
        self.append(self.entry(host='ec2-2'))
        self.append(self.receipt_entry())
        self.append(self.receipt_entry(entry_host=None, receipt_host=None))
        self.assertEqual([item.get('host') for item in self.stored_entries()],
                         [None, 'ec2-2', 'ec2-2', None])

    def test_show_names_ec2_1_for_older_entries_without_changing_the_stored_record(self):
        # PR 3945 security v91 F2.
        self.append(self.entry())                                     # older, no receipt
        self.append(self.receipt_entry(entry_host=None, receipt_host=None))   # older receipt
        self.append(self.receipt_entry())                             # ec2-2
        path = self.root.parent / incident_store.DIRECTORY_NAME / (self.incident + '.json')
        on_disk = path.read_bytes()
        stored = incident_store.get_stored(self.incident, self.root)
        self.assertEqual([item.get('host') for item in stored[incident_store.REMOTE_TESTS]],
                         [None, None, 'ec2-2'])
        self.assertNotIn('host', stored[incident_store.REMOTE_TESTS][1]['receipt'])
        shown, status = main_incident_cli._show(Namespace(incident=self.incident), self.root)
        self.assertEqual(status, 0)
        self.assertEqual(shown, incident_store.get(self.incident, self.root))
        entries = shown[incident_store.REMOTE_TESTS]
        self.assertEqual([item['host'] for item in entries], ['ec2-1', 'ec2-1', 'ec2-2'])
        self.assertIsNone(entries[0]['receipt'])
        self.assertEqual([entries[1]['receipt']['host'], entries[2]['receipt']['host']],
                         ['ec2-1', 'ec2-2'])
        # Only the display name is added; the digests are the stored ones.
        self.assertEqual(shown['record_sha256'], stored['record_sha256'])
        self.assertEqual(entries[1]['receipt']['receipt_digest'],
                         stored[incident_store.REMOTE_TESTS][1]['receipt']['receipt_digest'])
        for index in (0, 1):
            expected = dict(stored[incident_store.REMOTE_TESTS][index], host='ec2-1')
            if expected['receipt'] is not None:
                expected['receipt'] = dict(expected['receipt'], host='ec2-1')
            self.assertEqual(entries[index], expected)
        self.assertEqual(entries[2], stored[incident_store.REMOTE_TESTS][2])
        self.assertEqual(path.read_bytes(), on_disk)
        # An append still binds to the stored record through the shown digest.
        self.append(self.entry(host='ec2-2'))
        self.assertEqual(len(incident_store.get_stored(
            self.incident, self.root)[incident_store.REMOTE_TESTS]), 4)
        # A record without remote tests shows exactly as stored.
        record = incident_store.get_stored(self.incident, self.root)
        bare = {key: value for key, value in record.items()
                if key != incident_store.REMOTE_TESTS}
        self.assertEqual(incident_store.pm_view(bare), bare)

    def test_store_refuses_bad_or_mismatched_hosts(self):
        cases = {
            'bad entry host': self.entry(host=SECOND_ADDRESS),
            'entry host ec2-0': self.entry(host='ec2-0'),
            'entry host not a string': self.entry(host=2),
            'receipt names another host': self.receipt_entry(receipt_host='ec2-1'),
            'receipt host without entry host': self.receipt_entry(entry_host=None),
            'entry host without receipt host': self.receipt_entry(receipt_host=None),
            'bad receipt host': self.receipt_entry(entry_host=SECOND_ADDRESS,
                                                   receipt_host=SECOND_ADDRESS),
        }
        for label, entry in cases.items():
            with self.subTest(label):
                before = incident_store.get(self.incident, self.root)['record_sha256']
                with self.assertRaises(LLMToolError) as caught:
                    self.append(entry)
                self.assertEqual(caught.exception.incident_code,
                                 incident_store.INCIDENT_RECORD_INVALID)
                self.assertEqual(incident_store.get(self.incident, self.root)['record_sha256'],
                                 before)


class TaskStoreHostFieldTests(unittest.TestCase):
    INVALID = 'REMOTE_TEST_RECEIPT_INVALID'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.task = hosted_fixtures.HostedReceiptTests._task()
        self.store.create(self.task)
        self.task_id = self.task['task_id']

    def receipt(self, **changes):
        return hosted_fixtures.receipt(
            self.task, remote_log_path=hosted_fixtures.LEGACY_LOG_PATH, **changes)

    def test_host_receipts_and_older_receipts_are_accepted(self):
        for receipt in (self.receipt(),
                        self.receipt(host='ec2-2', recorded_at=T_PASS),
                        self.receipt(failed=True, excerpt='AssertionError: 1 != 2',
                                     host='ec2-1', recorded_at=T_LATER)):
            self.assertEqual(self.store.append_remote_test_receipt(self.task_id, receipt),
                             receipt)
        saved = self.store.get(self.task_id)['remote_test_receipts']
        self.assertEqual([item.get('host') for item in saved], [None, 'ec2-2', 'ec2-1'])

    def test_bad_host_fields_are_refused_on_append_and_on_read(self):
        cases = {
            'host without stamp': self.receipt(host='ec2-2'),
            'stamp without host': self.receipt(recorded_at=T_PASS),
            'address as host': self.receipt(host=SECOND_ADDRESS, recorded_at=T_PASS),
            'host ec2-0': self.receipt(host='ec2-0', recorded_at=T_PASS),
            'stamp without microseconds': self.receipt(host='ec2-2',
                                                       recorded_at='2026-12-10T01:00:00Z'),
            'stamp not a string': self.receipt(host='ec2-2', recorded_at=1),
            'hosted receipt with a host': self.receipt(
                actions=hosted_fixtures.actions_block(), host='ec2-2', recorded_at=T_PASS),
        }
        for label, bad in cases.items():
            with self.subTest(label):
                before = self.store.get(self.task_id)
                with self.assertRaises(LLMToolError) as caught:
                    self.store.append_remote_test_receipt(self.task_id, bad)
                self.assertEqual(caught.exception.task_store_error_code, self.INVALID)
                self.assertEqual(self.store.get(self.task_id), before)
                with self.assertRaises(LLMToolError) as caught:
                    task_store_module._validate_remote_test_receipts(
                        dict(before, remote_test_receipts=[bad]))
                self.assertEqual(caught.exception.task_store_error_code, self.INVALID)

    def outcome(self, **changes):
        value = {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT', 'executor_task': 'd6-task',
                 'sha': 'a' * 40, 'modules': ['test_task_store'], 'at': T_PASS}
        value.update(changes)
        return value

    def test_outcomes_with_and_without_a_host(self):
        for outcome in (self.outcome(at='2026-12-10T01:00:00Z'), self.outcome(host='ec2-2')):
            self.assertTrue(self.store.append_remote_test_outcome(self.task_id, outcome)['created'])
        saved = self.store.get(self.task_id)['remote_test_outcomes']
        self.assertEqual([item.get('host') for item in saved], [None, 'ec2-2'])
        for bad in (self.outcome(host=SECOND_ADDRESS), self.outcome(host=None),
                    self.outcome(host='ec2-2', where='EC2')):
            with self.subTest(bad), self.assertRaises(LLMToolError) as caught:
                self.store.append_remote_test_outcome(self.task_id, bad)
            self.assertEqual(caught.exception.task_store_error_code,
                             'REMOTE_TEST_OUTCOME_INVALID')

    def test_timeout_diagnostic_is_recorded_and_bounded(self):
        diagnostic = {'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'STARTED',
                      'module_ordinal': 2, 'module_total': 3}
        task = self.store.get(self.task_id)
        with patch.object(remote_test, 'record_remote_test_outcome_event',
                          return_value={'event_id': 'evt-1'}):
            result = remote_test._record_outcome(
                self.store, self.task_id, task, result='TIMEOUT', code='SSH_TIMEOUT',
                executor_task='d6-task', sha='a' * 40, modules=['test_task_store'],
                diagnostic=diagnostic)
        self.assertTrue(result['persisted'])
        saved = self.store.get(self.task_id)['remote_test_outcomes']
        self.assertEqual(saved[-1]['diagnostic'], diagnostic)
        valid = (
            {'phase': 'NONE', 'stage': 'NONE'},
            {'phase': 'PREPARATION', 'stage': 'WORKSPACE'},
            {'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'INVALID'},
        )
        for detail in valid:
            with self.subTest(detail=detail):
                self.store.append_remote_test_outcome(
                    self.task_id, self.outcome(diagnostic=detail))
        bad = (
            self.outcome(diagnostic=dict(diagnostic, extra='x')),
            self.outcome(diagnostic=dict(diagnostic, module_ordinal='2')),
            self.outcome(diagnostic=dict(diagnostic, module_total=0)),
            self.outcome(diagnostic=dict(diagnostic, module_ordinal=4)),
            self.outcome(diagnostic=dict(diagnostic, phase='READY')),
            self.outcome(diagnostic=dict(diagnostic, module_stage='NONE')),
            self.outcome(result='UNAVAILABLE', code='SSH_UNAVAILABLE',
                         diagnostic={'phase': 'NONE', 'stage': 'NONE'}),
            self.outcome(diagnostic=[]),
            self.outcome(diagnostic=None),
        )
        for outcome in bad:
            with self.subTest(outcome=outcome):
                before = self.store.get(self.task_id)
                with self.assertRaises(LLMToolError) as caught:
                    self.store.append_remote_test_outcome(self.task_id, outcome)
                self.assertEqual(caught.exception.task_store_error_code,
                                 'REMOTE_TEST_OUTCOME_INVALID')
                self.assertEqual(self.store.get(self.task_id), before)
                with self.assertRaises(LLMToolError) as caught:
                    task_store_module._validate_remote_test_outcomes(
                        dict(before, remote_test_outcomes=[outcome]))
                self.assertEqual(caught.exception.task_store_error_code,
                                 'REMOTE_TEST_OUTCOME_INVALID')


if __name__ == '__main__':
    unittest.main()
