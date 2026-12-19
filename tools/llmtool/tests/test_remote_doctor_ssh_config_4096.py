"""#4096: the remote doctor probe follows each entry's SSH configuration.

Every host call goes through an injected transport: no SSH, network or host
access happens. Files are written only inside a temporary directory.
"""

from __future__ import annotations

import base64
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from llmtool import doctor

HOST = 'doctor-host.example'
USER = 'runner'
EXECUTABLE = '/opt/claude/bin/claude'
CONFIG_DIRS = {'main': '/srv/claude-config/main'}
# The probe's fixed SSH options and command, unchanged on main except for the
# one line that either shuts the user's SSH configuration out or keeps it.
_FIXED_SSH_OPTIONS = (
    '-T',
    '-o', 'BatchMode=yes',
    '-o', 'ForwardAgent=no',
    '-o', 'ForwardX11=no',
    '-o', 'ClearAllForwardings=yes',
    '-o', 'PermitLocalCommand=no',
    '-o', 'ConnectTimeout=10',
    '-o', 'ServerAliveInterval=15',
    '-o', 'ServerAliveCountMax=3',
)
_FIXED_COMMAND = ('python3', '-I', '-X', 'utf8', '-')


def _expected_ssh_argv(host, *, shut_out):
    argv = ['ssh']
    if shut_out:
        argv.extend(['-F', '/dev/null'])
    argv.extend(_FIXED_SSH_OPTIONS)
    argv.extend([f'{USER}@{host}', *_FIXED_COMMAND])
    return tuple(argv)


def _host_entry(**overrides):
    entry = {'host': HOST, 'user': USER, 'repo_path': '/srv/repo',
             'executable': EXECUTABLE, 'config_dirs': dict(CONFIG_DIRS)}
    entry.update(overrides)
    return entry


def _reply():
    return json.dumps({'v': 1, 'present': True, 'version': '2.1.3',
                       'status_exit': 0, 'logged_in': True},
                      separators=(',', ':'), sort_keys=True).encode('ascii')


def _payload(script):
    match = re.search(r"b64decode\('([A-Za-z0-9+/=]+)'\)", script)
    if match is None:
        raise AssertionError('the host script carries no payload')
    return json.loads(base64.b64decode(match.group(1)).decode('ascii'))


class FakeTransport:
    """Records each (argv, script, timeout) call and answers with a fixed result."""

    def __init__(self, stdout=b''):
        self.calls = []
        self.stdout = stdout

    def __call__(self, argv, script, timeout):
        self.calls.append((tuple(argv), script, timeout))
        return SimpleNamespace(stdout=self.stdout, stderr=b'', returncode=0)


class RemoteDoctorSshConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.setting = Path(self.temp.name).resolve() / 'deployment.json'

    def write_setting(self, data):
        from test_settings_migration import write_routes
        write_routes(self.setting.parent, claude=data)

    def remote_line(self, transport):
        return doctor.remote_claude_line(
            self.setting, transport=transport, account_resolver=lambda: 'main')

    def test_probe_uses_or_shuts_out_the_user_ssh_config_as_the_run_does(self):
        for ssh_config in (True, False, None):
            with self.subTest(ssh_config=ssh_config):
                entry = _host_entry()
                if ssh_config is not None:
                    entry['ssh_config'] = ssh_config
                self.write_setting({'route': 'remote', 'host_entry': entry})
                transport = FakeTransport(stdout=_reply())
                line = self.remote_line(transport)
                self.assertIn('code=REMOTE_CLI_PRESENT', line)
                self.assertEqual(len(transport.calls), 1)
                argv = transport.calls[0][0]
                # The whole line is fixed; only the isolation of the user's
                # SSH configuration follows this entry's setting.
                self.assertEqual(
                    argv, _expected_ssh_argv(HOST, shut_out=ssh_config is not True))
                self.assertEqual(argv[-len(_FIXED_COMMAND):], _FIXED_COMMAND)
                if ssh_config is True:
                    self.assertNotIn('-F', argv)
                    self.assertNotIn('/dev/null', argv)
                else:
                    self.assertIn('-F', argv)
                    self.assertIn('/dev/null', argv)

    def test_each_named_entry_is_probed_by_its_own_entry_and_labeled_by_host(self):
        entries = [
            _host_entry(host='first.example', executable='/opt/first/claude',
                        config_dirs={'main': '/srv/first'}, ssh_config=False),
            _host_entry(host='second.example', executable='/opt/second/claude',
                        config_dirs={'main': '/srv/second'}, ssh_config=True),
        ]
        self.write_setting({'route': 'remote', 'host_entries': entries})
        transport = FakeTransport(stdout=_reply())
        line = self.remote_line(transport)

        lines = line.split('\n')
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].endswith(' host=' + entries[0]['host']), line)
        self.assertTrue(lines[1].endswith(' host=' + entries[1]['host']), line)
        for index, entry in enumerate(entries):
            self.assertIn(entry['host'], lines[index])
            other = lines[1 - index]
            self.assertNotIn(entry['host'], other)

        self.assertEqual(len(transport.calls), 2)
        for call, entry in zip(transport.calls, entries):
            payload = _payload(call[1])
            self.assertEqual(payload['executable'], entry['executable'])
            self.assertEqual(payload['config_dir'], entry['config_dirs']['main'])
        # Each entry keeps its own connection rule, in the setting's order.
        self.assertEqual(
            transport.calls[0][0],
            _expected_ssh_argv(entries[0]['host'], shut_out=True))
        self.assertIn('-F', transport.calls[0][0])
        self.assertIn('/dev/null', transport.calls[0][0])
        self.assertEqual(
            transport.calls[1][0],
            _expected_ssh_argv(entries[1]['host'], shut_out=False))
        self.assertNotIn('-F', transport.calls[1][0])
        self.assertNotIn('/dev/null', transport.calls[1][0])


if __name__ == '__main__':
    unittest.main()
