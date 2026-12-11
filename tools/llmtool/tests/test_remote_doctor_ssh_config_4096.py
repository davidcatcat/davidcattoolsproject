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
from llmtool import remote_developer_run

HOST = 'doctor-host.example'
USER = 'runner'
EXECUTABLE = '/opt/claude/bin/claude'
CONFIG_DIRS = {'main': '/srv/claude-config/main'}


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
        self.setting = Path(self.temp.name).resolve() / 'claude-route.json'

    def write_setting(self, data):
        self.setting.write_text(json.dumps(data), encoding='utf-8')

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
                merged = remote_developer_run._build_host_check_ssh_argv(
                    host=HOST, user=USER, port=None,
                    launch_record_path='/tmp/record',
                    use_user_ssh_config=ssh_config is True)
                # The merged host check's argv, without its launch-record word.
                self.assertEqual(argv, merged[:-1])
                if ssh_config is True:
                    self.assertNotIn('-F', argv)
                    self.assertNotIn('/dev/null', argv)
                else:
                    self.assertIn('-F', argv)
                    self.assertIn('/dev/null', argv)

    def test_each_named_entry_is_probed_by_its_own_entry_and_labeled_by_host(self):
        entries = [
            _host_entry(host='first.example', executable='/opt/first/claude',
                        config_dirs={'main': '/srv/first'}),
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
        self.assertIn('-F', transport.calls[0][0])
        self.assertIn('/dev/null', transport.calls[0][0])
        self.assertNotIn('-F', transport.calls[1][0])
        self.assertNotIn('/dev/null', transport.calls[1][0])


if __name__ == '__main__':
    unittest.main()
