"""#3987: a remote run may start an OpenCode CLI in the same host sandbox.

No SSH, network or host access happens: the host script runs locally with a
recording stand-in sandbox tool, so the built plan is pinned exactly. Every
file lives in a temporary directory; no credential-shaped data is used.
"""

from __future__ import annotations

import base64
import functools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_remote_launch_state_3897 as sbx
from llmtool import remote_developer_run as rdr
from llmtool import remote_run_process as rrp
from llmtool.developer_routes.base import RouteError

STARTED = b'LLMTOOL_RUN_V1:STARTED\n'
# The scripted directory transport in the shared test helper reports this
# commit; prepare refuses a different one.
SHA = sbx.SHA
REF = 'refs/heads/task-3987'
OPENCODE_CONFIG_DIR = '/tmp/llmtool-opencode-config'
OPENCODE_CONFIG = OPENCODE_CONFIG_DIR + '/opencode.json'
OPENCODE_DATA_HOME = '/tmp/llmtool-opencode-data'
OPENCODE_SIGNIN_DIR = OPENCODE_DATA_HOME + '/opencode'


def _make_tool(directory: Path, log_path: Path) -> Path:
    """A stand-in sandbox tool that records argv and read-only bind sources."""
    lines = [
        'import json, os, sys',
        '_a = sys.argv[1:]',
        '_sources = {}',
        '_i = 0',
        'while _i < len(_a) and _a[_i] != "--":',
        '    if _a[_i] in ("--ro-bind", "--ro-bind-try", "--bind", "--bind-try"):',
        '        if _a[_i] == "--ro-bind":',
        '            _s = _a[_i + 1]',
        '            if os.path.islink(_s):',
        '                _sources[_s] = ["link", None]',
        '            elif os.path.isdir(_s):',
        '                _entries = {}',
        '                for _name in sorted(os.listdir(_s)):',
        '                    _p = os.path.join(_s, _name)',
        '                    if os.path.isfile(_p):',
        '                        _entries[_name] = open(_p, "rb").read().decode("latin-1")',
        '                _sources[_s] = ["dir", _entries]',
        '            elif os.path.isfile(_s):',
        '                _sources[_s] = ["file", open(_s, "rb").read().decode("latin-1")]',
        '            else:',
        '                _sources[_s] = ["missing", None]',
        '        _i += 3',
        '    elif _a[_i] in ("--proc", "--dev", "--tmpfs", "--chdir"):',
        '        _i += 2',
        '    else:',
        '        _i += 1',
        f'with open({str(log_path)!r}, "a", encoding="utf-8") as fh:',
        '    fh.write(json.dumps({"argv": sys.argv, "sources": _sources}) + "\\n")',
    ]
    tool = directory / 'bwrap'
    tool.write_text(
        f'#!{sys.executable} -IS\n' + '\n'.join(lines) + '\n' + sbx._STANDIN_SANDBOX_TAIL,
        encoding='utf-8',
    )
    tool.chmod(0o755)
    return tool


def _make_cli(directory: Path, marker: Path, *, output: bytes = b'{"ok":true}\n') -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    cli = directory / 'opencode'
    cli.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'incoming = sys.stdin.buffer.read().decode("utf-8")\n'
        'data = {"argv": sys.argv[1:], "env": dict(os.environ), "stdin": incoming}\n'
        f'open({str(marker)!r}, "w", encoding="utf-8").write(json.dumps(data))\n'
        f'sys.stdout.buffer.write({output!r})\n'
        'sys.stdout.buffer.flush()\n',
        encoding='utf-8',
    )
    cli.chmod(0o755)
    return cli


def _settings_bytes(settings) -> bytes:
    return json.dumps(
        settings, ensure_ascii=True, sort_keys=True, separators=(',', ':')
    ).encode('ascii')


def _payload(script: str) -> dict:
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


def _host_entry(**overrides):
    entry = {
        'host': 'opencode-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/opencode',
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }
    entry.update(overrides)
    return entry


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        raise AssertionError('transport must not be called')


class _OpenCodeCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.run_dir = self.tmp / 'host' / 'llmtool-run-dir.0123' / 'files'
        self.run_dir.mkdir(parents=True)
        self.signin_dir = self.tmp / 'opencode'
        self.signin_dir.mkdir()
        self.marker = self.tmp / 'cli_report.json'
        self.log = self.tmp / 'sandbox_calls.jsonl'
        tools = self.tmp / 'tools'
        tools.mkdir()
        self.tool = _make_tool(tools, self.log)
        self.cli = _make_cli(self.tmp / 'install', self.marker)
        self.settings = {
            'model': 'opencode/test-free',
            'permissions': [
                {'action': 'read', 'resource': 'target.txt', 'effect': 'allow'},
                {'action': 'edit', 'resource': 'target.txt', 'effect': 'allow'},
            ],
        }

    def _runner(self, **overrides):
        kwargs = {
            'host': 'opencode-host.example',
            'user': 'runner',
            'remote_executable': str(self.cli),
            'remote_dir': str(self.run_dir),
            'expected_executable': '/local/opencode',
            'opencode_data_dir': str(self.signin_dir),
            'opencode_settings': self.settings,
            'prompt': 'do the task\n',
            'sandbox_executable': str(self.tool),
            'transport': sbx._run_host_script_locally,
        }
        kwargs.update(overrides)
        return rrp.build_remote_runner(**kwargs)

    def _run(self, **overrides):
        self.log.unlink(missing_ok=True)
        self.marker.unlink(missing_ok=True)
        runner = self._runner(**overrides)
        code, out, err = runner(
            ['/local/opencode', 'run', '--format', 'json'], '/local/d6', {}, 30)
        return runner, code, out, err, sbx._read_log(self.log)

    def _report(self) -> dict:
        return json.loads(self.marker.read_text(encoding='utf-8'))


class StartAndInputTests(_OpenCodeCase):
    """Acceptance 1: the CLI starts with the Task settings and prompt."""

    def test_starts_with_settings_and_prompt_and_returns_output(self):
        _runner, code, out, err, calls = self._run()

        self.assertEqual((code, out, err), (0, b'{"ok":true}\n', b''))
        report = self._report()
        self.assertEqual(report['stdin'], 'do the task\n')
        self.assertEqual(report['env'].get('OPENCODE_CONFIG'), OPENCODE_CONFIG)
        self.assertEqual(report['env'].get('OPENCODE_CONFIG_DIR'), OPENCODE_CONFIG_DIR)
        self.assertEqual(report['env'].get('XDG_DATA_HOME'), OPENCODE_DATA_HOME)
        # OpenCode resolves $XDG_DATA_HOME/opencode, which is exactly the
        # fixed path the host entry's sign-in directory is bound at.
        self.assertEqual(
            os.path.join(report['env']['XDG_DATA_HOME'], 'opencode'),
            OPENCODE_SIGNIN_DIR,
        )
        self.assertNotIn('CLAUDE_CONFIG_DIR', report['env'])

        self.assertEqual(len(calls), 2)
        run = calls[-1]
        options, binds, command = sbx._split_sandbox_argv(run['argv'])
        run_real = os.path.realpath(self.run_dir)
        signin_real = os.path.realpath(self.signin_dir)
        self.assertEqual(
            [src for opt, src, _dest in binds if opt in ('--bind', '--bind-try')],
            [run_real, signin_real],
        )
        self.assertIn(('--bind', signin_real, OPENCODE_SIGNIN_DIR), binds)
        self.assertNotIn(
            ('--bind-try', signin_real, signin_real), binds)
        self.assertIn('--dir', options)
        self.assertEqual(options[options.index('--dir') + 1], OPENCODE_DATA_HOME)
        settings_binds = [
            (opt, src, dest) for opt, src, dest in binds if dest == OPENCODE_CONFIG_DIR
        ]
        self.assertEqual(len(settings_binds), 1)
        opt, settings_src, _dest = settings_binds[0]
        self.assertEqual(opt, '--ro-bind')
        self.assertLess(options.index('--tmpfs'), options.index(settings_src))
        self.assertEqual(run['sources'][settings_src], ['dir', {
            'opencode.json': _settings_bytes(self.settings).decode('latin-1'),
        }])

        self.assertIn(command[0], ('/usr/bin/python3', '/bin/python3'))
        self.assertEqual(command[1:4], ['-I', '-S', '-c'])
        self.assertEqual(command[4], rrp.SANDBOX_LAUNCH_STEP)
        launch_env = json.loads(command[6])
        self.assertEqual(launch_env.get('OPENCODE_CONFIG'), OPENCODE_CONFIG)
        self.assertEqual(launch_env.get('OPENCODE_CONFIG_DIR'), OPENCODE_CONFIG_DIR)
        self.assertEqual(
            command[7:], [os.path.realpath(self.cli), 'run', '--format', 'json'])


class VisiblePathsTests(_OpenCodeCase):
    """Acceptance 2: only the CLI, the run directory and the sign-in directory."""

    def test_sandbox_shows_only_cli_run_and_signin_from_login_home(self):
        home = self.tmp / 'login-home'
        (home / '.ssh').mkdir(parents=True)
        (home / '.config' / 'opencode').mkdir(parents=True)
        (home / '.config' / 'opencode' / 'opencode.json').write_text(
            json.dumps({'host': 'settings'}), encoding='utf-8')
        signin = home / '.local' / 'share' / 'opencode'
        signin.mkdir(parents=True)
        (signin / 'state.json').write_text('{}', encoding='utf-8')
        transport = functools.partial(
            sbx._run_host_script_locally, pw_dir=str(home), env_home=str(home))

        _runner, code, out, _err, calls = self._run(
            opencode_data_dir=str(signin), transport=transport)

        self.assertEqual((code, out), (0, b'{"ok":true}\n'))
        options, binds, _command = sbx._split_sandbox_argv(calls[-1]['argv'])
        run_real = os.path.realpath(self.run_dir)
        signin_real = os.path.realpath(signin)
        cli_real = os.path.realpath(self.cli)
        self.assertEqual(
            [src for opt, src, _dest in binds if opt in ('--bind', '--bind-try')],
            [run_real, signin_real],
        )
        self.assertIn(('--bind', signin_real, OPENCODE_SIGNIN_DIR), binds)
        self.assertIn(('--ro-bind', cli_real, cli_real), binds)
        # The named sign-in directory is never bound at its host path, and its
        # parent (the data home) is never exported.
        self.assertNotIn(('--bind-try', signin_real, signin_real), binds)
        self.assertNotIn(('--bind', str(signin.parent), str(signin.parent)), binds)
        for _opt, src, _dest in binds:
            self.assertNotEqual(src, '/')
            self.assertNotEqual(src, str(home))
            self.assertNotEqual(src, str(signin.parent))
            if sbx._within(src, str(home)):
                self.assertTrue(
                    src == signin_real or sbx._within(src, signin_real), src)
            self.assertFalse(sbx._within(str(home / '.ssh'), src))
            self.assertFalse(sbx._within(src, str(home / '.ssh')))
            self.assertFalse(sbx._within(str(home / '.config'), src))
        self.assertIn('--tmpfs', options)
        self.assertEqual(options[options.index('--tmpfs') + 1], '/tmp')
        # The private settings staging source is removed when the host ends.
        settings_src = next(src for opt, src, dest in binds
                            if opt == '--ro-bind' and dest == OPENCODE_CONFIG_DIR)
        self.assertFalse(os.path.exists(settings_src))


class SettingsProtectionTests(_OpenCodeCase):
    """Acceptance 3: Task settings are read-only; other settings are ignored."""

    def test_settings_are_read_only_and_project_and_host_settings_ignored(self):
        project_file = self.run_dir / 'opencode.json'
        project_file.write_text(json.dumps({'project': 'settings'}), encoding='utf-8')
        home = self.tmp / 'login-home'
        (home / '.config' / 'opencode').mkdir(parents=True)
        host_file = home / '.config' / 'opencode' / 'opencode.json'
        host_file.write_text(json.dumps({'host': 'settings'}), encoding='utf-8')
        transport = functools.partial(
            sbx._run_host_script_locally, pw_dir=str(home), env_home=str(home))

        _runner, code, out, _err, calls = self._run(transport=transport)

        self.assertEqual((code, out), (0, b'{"ok":true}\n'))
        run = calls[-1]
        _options, binds, command = sbx._split_sandbox_argv(run['argv'])
        settings_binds = [
            (opt, src, dest) for opt, src, dest in binds if dest == OPENCODE_CONFIG_DIR
        ]
        self.assertEqual(len(settings_binds), 1)
        opt, settings_src, _dest = settings_binds[0]
        self.assertEqual(opt, '--ro-bind')
        self.assertFalse(
            [dest for bind_opt, _src, dest in binds
             if bind_opt in ('--bind', '--bind-try') and dest == OPENCODE_CONFIG_DIR])
        self.assertEqual(run['sources'][settings_src], ['dir', {
            'opencode.json': _settings_bytes(self.settings).decode('latin-1'),
        }])
        self.assertNotEqual(settings_src, str(project_file))
        self.assertFalse(sbx._within(settings_src, os.path.realpath(self.run_dir)))
        self.assertFalse(sbx._within(settings_src, os.path.realpath(self.signin_dir)))
        for _bind_opt, src, dest in binds:
            self.assertNotEqual(src, str(host_file))
            self.assertNotEqual(dest, str(host_file))

        launch_env = json.loads(command[6])
        self.assertEqual(launch_env.get('OPENCODE_CONFIG'), OPENCODE_CONFIG)
        self.assertEqual(launch_env.get('OPENCODE_CONFIG_PROJECT_DISABLE'), '1')
        self.assertEqual(launch_env.get('OPENCODE_DISABLE_CLAUDE_CODE'), '1')
        self.assertEqual(launch_env.get('OPENCODE_CONFIG_DIR'), OPENCODE_CONFIG_DIR)


class ClaudeUnchangedTests(unittest.TestCase):
    """Acceptance 4: an ordinary Claude run is unchanged."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.run_dir = self.tmp / 'host' / 'llmtool-run-dir.0456' / 'files'
        self.run_dir.mkdir(parents=True)
        self.config_dir = self.tmp / 'claude-config'
        self.config_dir.mkdir()
        self.marker = self.tmp / 'claude_report.json'
        self.log = self.tmp / 'sandbox_calls.jsonl'
        tools = self.tmp / 'tools'
        tools.mkdir()
        self.tool = _make_tool(tools, self.log)
        self.cli = _make_cli(self.tmp / 'install', self.marker, output=b'ok\n')

    def test_claude_run_gets_no_input_and_the_original_payload(self):
        runner = rrp.build_remote_runner(
            host='claude-host.example',
            user='runner',
            remote_executable=str(self.cli),
            remote_dir=str(self.run_dir),
            expected_executable='/local/claude',
            config_dir=str(self.config_dir),
            sandbox_executable=str(self.tool),
            transport=sbx._run_host_script_locally,
        )
        code, out, err = runner(
            ['/local/claude', '-p', '--', 'hello'], '/local/d6', {}, 30)

        self.assertEqual((code, out, err), (0, b'ok\n', b''))
        report = json.loads(self.marker.read_text(encoding='utf-8'))
        self.assertEqual(report['stdin'], '')
        self.assertEqual(
            report['env'].get('CLAUDE_CONFIG_DIR'), os.path.realpath(self.config_dir))
        self.assertNotIn('OPENCODE_CONFIG', report['env'])
        _options, binds, _command = sbx._split_sandbox_argv(sbx._read_log(self.log)[-1]['argv'])
        self.assertEqual(
            [src for opt, src, _dest in binds if opt in ('--bind', '--bind-try')],
            [os.path.realpath(self.run_dir), os.path.realpath(self.config_dir)],
        )

        captured = []

        def process_transport(argv, script, _timeout):
            captured.append(script)
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'S\nO 2\nokE 0\nX 0\n', b'')

        d6 = self.tmp / 'd6'
        d6.mkdir()
        result = rdr.run_remote_developer(
            host_entry=_host_entry(host='claude-run.example'),
            d6_root=d6,
            head_sha=SHA,
            ref=REF,
            write_paths=(),
            account_name='acct-alpha',
            run_fn=lambda runner, _mapper: runner(
                ['/usr/local/bin/opencode', '-p', 'hi'], str(d6), {}, 30),
            dir_transport=sbx._DirTransport(),
            process_transport=process_transport,
        )
        self.assertTrue(result['ok'], result)
        payload = _payload(captured[0])
        # #3484: a Claude host run keeps only the bounded Mac stream, so its
        # payload gains exactly one key. Nothing of an OpenCode run appears.
        self.assertEqual(set(payload), {
            'executable', 'dir', 'args', 'timeout', 'max_stdout_bytes',
            'max_stderr_bytes', 'sandbox_executable', 'config_dir',
            'claude_stream', 'launch_record_path',
        })
        self.assertIs(payload['claude_stream'], True)
        self.assertNotIn('opencode_data_dir', payload)
        self.assertNotIn('opencode_settings_b64', payload)
        self.assertNotIn('stdin_b64', payload)


class RefusalTests(unittest.TestCase):
    """Acceptance 5: a wrong or incomplete OpenCode request is refused early."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.d6 = self.tmp / 'd6'
        self.d6.mkdir()
        self.settings = {'permissions': []}

    def _run(self, *, host_entry, **kwargs):
        dir_t = _Recorder()
        proc_t = _Recorder()
        result = rdr.run_remote_developer(
            host_entry=host_entry,
            d6_root=self.d6,
            head_sha=SHA,
            ref=REF,
            write_paths=(),
            account_name='acct-alpha',
            run_fn=kwargs.pop('run_fn', lambda _r, _m: AssertionError('must not run')),
            dir_transport=dir_t,
            process_transport=proc_t,
            **kwargs,
        )
        self.assertEqual(dir_t.calls, [])
        self.assertEqual(proc_t.calls, [])
        return result

    def test_incomplete_or_wrong_host_entry_refused_before_connection(self):
        cases = (
            (_host_entry(), {'cli': 'opencode', 'opencode_settings': self.settings,
                             'prompt': 'hi'}, rdr.REMOTE_HOST_ENTRY_INVALID),
            (_host_entry(opencode_data_dir='relative/data'), {
                'cli': 'opencode', 'opencode_settings': self.settings, 'prompt': 'hi',
            }, rdr.REMOTE_HOST_ENTRY_INVALID),
            (_host_entry(opencode_data_dir='/'), {
                'cli': 'opencode', 'opencode_settings': self.settings, 'prompt': 'hi',
            }, rdr.REMOTE_HOST_ENTRY_INVALID),
            # The sign-in directory is OpenCode's `opencode` child; naming a
            # wider data home would export unrelated data.
            (_host_entry(opencode_data_dir='/srv/data'), {
                'cli': 'opencode', 'opencode_settings': self.settings, 'prompt': 'hi',
            }, rdr.REMOTE_HOST_ENTRY_INVALID),
        )
        for entry, kwargs, code in cases:
            with self.subTest(code=code, entry=entry.get('opencode_data_dir')):
                result = self._run(host_entry=entry, **kwargs)
                self.assertFalse(result['ok'])
                self.assertEqual(result['code'], code)

    def test_wrong_or_incomplete_request_refused_before_connection(self):
        entry = _host_entry(opencode_data_dir='/srv/opencode')
        cases = (
            ({'cli': 'opencode', 'prompt': 'hi'}, rdr.REMOTE_ARGUMENT_INVALID),
            ({'cli': 'opencode', 'opencode_settings': {}, 'prompt': 'hi'},
             rdr.REMOTE_ARGUMENT_INVALID),
            ({'cli': 'opencode', 'opencode_settings': self.settings}, rdr.REMOTE_ARGUMENT_INVALID),
            ({'cli': 'opencode', 'opencode_settings': self.settings, 'prompt': ''},
             rdr.REMOTE_ARGUMENT_INVALID),
            ({'cli': 'claude', 'prompt': 'hi'}, rdr.REMOTE_ARGUMENT_INVALID),
            ({'cli': 'claude', 'opencode_settings': self.settings},
             rdr.REMOTE_ARGUMENT_INVALID),
            ({'cli': 'other'}, rdr.REMOTE_ARGUMENT_INVALID),
        )
        for kwargs, code in cases:
            with self.subTest(kwargs=sorted(kwargs)):
                result = self._run(host_entry=entry, **kwargs)
                self.assertFalse(result['ok'])
                self.assertEqual(result['code'], code)

    def test_partial_builder_request_is_refused(self):
        base = {
            'host': 'opencode-host.example',
            'user': 'runner',
            'remote_executable': '/usr/local/bin/opencode',
            'remote_dir': '/srv/work',
            'expected_executable': '/local/opencode',
        }
        cases = (
            {'opencode_data_dir': '/srv/opencode'},
            {'opencode_settings': self.settings, 'prompt': 'hi'},
            {'opencode_data_dir': '/srv/opencode',
             'opencode_settings': self.settings},
            {'opencode_data_dir': '/srv/opencode', 'prompt': 'hi'},
            {'opencode_data_dir': '/srv/opencode',
             'opencode_settings': self.settings, 'prompt': 'hi',
             'config_dir': '/srv/claude'},
            {'opencode_data_dir': '/srv/data',
             'opencode_settings': self.settings, 'prompt': 'hi'},
        )
        for kwargs in cases:
            with self.subTest(kwargs=sorted(kwargs)):
                with self.assertRaises(RouteError) as ctx:
                    rrp.build_remote_runner(**base, **kwargs)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_RUN_INVALID)


class RemoteDeveloperWiringTests(unittest.TestCase):
    """The remote run accepts an OpenCode request and keeps it in one sandbox."""

    def test_remote_run_developer_requests_opencode_run(self):
        settings = {'model': 'opencode/test-free', 'permissions': []}
        captured = []

        def process_transport(argv, script, _timeout):
            captured.append(script)
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'S\nO 2\nokE 0\nX 0\n', b'')

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = sbx._DirTransport()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(
                    host='opencode-wiring.example',
                    opencode_data_dir='/srv/opencode'),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='opencode',
                opencode_settings=settings,
                prompt='do the task',
                run_fn=lambda runner, _mapper: runner(
                    ['/usr/local/bin/opencode', 'run'], str(d6), {}, 30),
                dir_transport=dir_t,
                process_transport=process_transport,
            )

        self.assertTrue(result['ok'], result)
        self.assertEqual(result['result'][:2], (0, b'ok'))
        self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
        self.assertEqual(len(captured), 1)
        payload = _payload(captured[0])
        self.assertEqual(payload['opencode_data_dir'], '/srv/opencode')
        self.assertNotIn('config_dir', payload)
        self.assertEqual(
            base64.b64decode(payload['opencode_settings_b64']),
            _settings_bytes(settings),
        )
        self.assertEqual(base64.b64decode(payload['stdin_b64']), b'do the task')


if __name__ == '__main__':
    unittest.main()
