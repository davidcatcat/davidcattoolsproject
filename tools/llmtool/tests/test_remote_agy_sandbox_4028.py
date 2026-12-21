"""#4028: a remote run may start an AGY CLI in the same host sandbox.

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
SHA = sbx.SHA
REF = 'refs/heads/task-4028'
AGY_PROMPT = 'agy-task-prompt-4028'
AGY_ARGS = [
    '-p', AGY_PROMPT, '--model', 'agy-test-model', '--effort', 'high',
    '--sandbox', '--output-format', 'json', '--print-timeout', '0',
    '--log-file', 'agy.log',
]


def _host_entry(**overrides):
    entry = {
        'host': 'agy-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/agy',
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }
    entry.update(overrides)
    return entry


def _make_agy_cli(directory: Path, marker: Path, log_name: str = 'agy.log') -> Path:
    """A stand-in AGY CLI: records its arguments, writes its log and its output."""
    directory.mkdir(parents=True, exist_ok=True)
    cli = directory / 'agy'
    cli.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'argv = sys.argv[1:]\n'
        f'log_name = {log_name!r}\n'
        'data = {\n'
        '    "argv": argv,\n'
        '    "cwd": os.getcwd(),\n'
        '    "agy_home": os.environ.get("AGY_HOME"),\n'
        '}\n'
        f'open({str(marker)!r}, "w", encoding="utf-8").write(json.dumps(data))\n'
        'with open(log_name, "w", encoding="utf-8") as fh:\n'
        '    fh.write("agy-log-line\\n")\n'
        'sys.stdout.write(json.dumps({"status": "SUCCESS"}) + "\\n")\n',
        encoding='utf-8',
    )
    cli.chmod(0o755)
    return cli


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        raise AssertionError('transport must not be called')


def _payload(script: str) -> dict:
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


class AgyStartAndLogTests(unittest.TestCase):
    """Acceptance 1: the given arguments start the CLI; output and log return."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.run_dir = self.tmp / 'host' / 'llmtool-run-dir.0123' / 'files'
        self.run_dir.mkdir(parents=True)
        self.agy_dir = self.tmp / 'agy-state'
        self.agy_dir.mkdir()
        self.marker = self.tmp / 'agy_report.json'
        self.log = self.tmp / 'sandbox_calls.jsonl'
        tools = self.tmp / 'tools'
        tools.mkdir()
        self.tool = sbx._make_sandbox_tool(tools, log_path=self.log)
        self.cli = _make_agy_cli(self.tmp / 'install', self.marker)

    def test_agy_run_gets_its_arguments_output_and_log(self):
        runner = rrp.build_remote_runner(
            host='agy-host.example',
            user='runner',
            remote_executable=str(self.cli),
            remote_dir=str(self.run_dir),
            expected_executable='/local/agy',
            writable_state_dir=str(self.agy_dir),
            sandbox_executable=str(self.tool),
            transport=sbx._run_host_script_locally,
        )
        code, out, err = runner(
            ['/local/agy', *AGY_ARGS], '/local/d6', {}, 30)

        self.assertEqual((code, err), (0, b''))
        self.assertEqual(json.loads(out.decode('utf-8')), {'status': 'SUCCESS'})
        report = json.loads(self.marker.read_text(encoding='utf-8'))
        self.assertEqual(report['argv'], AGY_ARGS)
        self.assertEqual(
            os.path.realpath(report['cwd']), os.path.realpath(self.run_dir))
        agy_real = os.path.realpath(self.agy_dir)
        self.assertEqual(report['agy_home'], agy_real)
        # The AGY log was told where to write, came back to the caller, and was
        # not left in the run directory as Developer work.
        self.assertEqual(runner.last_log, b'agy-log-line\n')
        self.assertEqual(runner.last_log_relative, 'agy.log')
        self.assertFalse((self.run_dir / 'agy.log').exists())

        calls = sbx._read_log(self.log)
        self.assertEqual(len(calls), 2)
        _options, binds, command = sbx._split_sandbox_argv(calls[-1]['argv'])
        self.assertIn(('--bind', agy_real, agy_real), binds)
        launch_env = json.loads(command[6])
        self.assertEqual(launch_env.get('AGY_HOME'), agy_real)
        self.assertEqual(command[7:], [os.path.realpath(self.cli), *AGY_ARGS])

    def test_remote_run_developer_requests_an_agy_run(self):
        captured = []

        def process_transport(argv, script, _timeout):
            captured.append(script)
            return subprocess.CompletedProcess(
                list(argv), 0,
                STARTED + b'B boot-4028\nS\nO 2\nokE 0\nX 0\n', b'')

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(writable_state_dir='/srv/agy'),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='agy',
                prompt=AGY_PROMPT,
                run_fn=lambda runner, _mapper: runner(
                    ['/usr/local/bin/agy', *AGY_ARGS], str(d6), {}, 30),
                dir_transport=sbx._DirTransport(),
                process_transport=process_transport,
            )

        self.assertTrue(result['ok'], result)
        self.assertEqual(result['result'][:2], (0, b'ok'))
        payload = _payload(captured[0])
        self.assertEqual(payload['writable_state_dir'], '/srv/agy')
        self.assertEqual(payload['agy_log_path'], 'agy.log')
        self.assertEqual(payload['args'], AGY_ARGS)
        self.assertNotIn('config_dir', payload)
        self.assertNotIn('signin_dir', payload)
        self.assertNotIn('opencode_settings_b64', payload)
        self.assertNotIn('stdin_b64', payload)

    def test_remote_run_developer_returns_log_without_collecting_it(self):
        log_entry = {
            'path': 'agy.log',
            'status': 'added',
            'kind': 'file',
            'size': len(b'agy-log-line\n'),
            'executable': False,
            'content_b64': base64.b64encode(b'agy-log-line\n').decode('ascii'),
        }

        class _LogDirTransport:
            def __init__(self):
                self.entries = [log_entry]
                self.ops = []

            def __call__(self, argv, _script, _timeout):
                words = list(argv)[list(argv).index('python3') + 5:]
                op = words[0]
                self.ops.append(op)
                if op == 'prepare':
                    payload = {'ok': True, 'directory': words[3], 'commit': SHA}
                elif op == 'collect':
                    payload = {'ok': True, 'entries': self.entries}
                else:
                    payload = {'ok': True, 'state': 'REMOVED'}
                return subprocess.CompletedProcess(
                    list(argv), 0, json.dumps(payload).encode('utf-8'), b'')

        def process_transport(argv, _script, _timeout):
            frames = (
                STARTED + b'B boot-4028\nS\nO 2\nokG 13\nagy-log-line\nE 0\nX 0\n')
            return subprocess.CompletedProcess(list(argv), 0, frames, b'')

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _LogDirTransport()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(
                    host='agy-log-host.example', writable_state_dir='/srv/agy'),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='agy',
                prompt=AGY_PROMPT,
                run_fn=lambda runner, _mapper: runner(
                    ['/usr/local/bin/agy', *AGY_ARGS], str(d6), {}, 30),
                dir_transport=dir_t,
                process_transport=process_transport,
            )

        self.assertTrue(result['ok'], result)
        self.assertEqual(result['log'], 'agy-log-line\n')
        self.assertEqual(result['applied_paths'], ())
        self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
        self.assertFalse((d6 / 'agy.log').exists())

    def test_absolute_log_path_in_the_agy_directory_is_accepted(self):
        log_path = str(self.agy_dir / 'agy.log')
        value, relative = rrp._validate_agy_log_path(
            log_path, str(self.run_dir), str(self.agy_dir))
        self.assertEqual(value, log_path)
        self.assertIsNone(relative)

    def test_agy_runner_refuses_a_missing_or_unsafe_log_path_before_connection(self):
        calls = _Recorder()
        runner = rrp.build_remote_runner(
            host='agy-host.example',
            user='runner',
            remote_executable='/usr/local/bin/agy',
            remote_dir=str(self.run_dir),
            expected_executable='/local/agy',
            writable_state_dir=str(self.agy_dir),
            sandbox_executable=str(self.tool),
            transport=calls,
        )
        wrong = (
            ['/local/agy', '--sandbox'],
            ['/local/agy', '--log-file', '../agy.log'],
            ['/local/agy', '--log-file', '/etc/passwd'],
            ['/local/agy', '--log-file='],
            ['/local/agy', '--log-file', 'agy.log', '--log-file', 'other.log'],
        )
        for argv in wrong:
            with self.subTest(argv=argv):
                with self.assertRaises(RouteError) as ctx:
                    runner(argv, '/local/d6', {}, 30)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_RUN_INVALID)
        self.assertEqual(calls.calls, [])


class AgyVisiblePathsTests(unittest.TestCase):
    """Acceptance 2: only the CLI, the run directory and the AGY directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.run_dir = self.tmp / 'host' / 'llmtool-run-dir.0456' / 'files'
        self.run_dir.mkdir(parents=True)
        self.home = self.tmp / 'login-home'
        (self.home / '.ssh').mkdir(parents=True)
        (self.home / '.config' / 'agy').mkdir(parents=True)
        (self.home / '.other-state').mkdir()
        self.agy_dir = self.home / '.agy'
        self.agy_dir.mkdir()
        (self.agy_dir / 'state.json').write_text('{}', encoding='utf-8')
        self.marker = self.tmp / 'agy_report.json'
        self.log = self.tmp / 'sandbox_calls.jsonl'
        tools = self.tmp / 'tools'
        tools.mkdir()
        self.tool = sbx._make_sandbox_tool(tools, log_path=self.log)
        self.cli = _make_agy_cli(self.tmp / 'install', self.marker)

    def test_sandbox_shows_only_cli_run_and_agy_directory(self):
        transport = functools.partial(
            sbx._run_host_script_locally, pw_dir=str(self.home),
            env_home=str(self.home))
        runner = rrp.build_remote_runner(
            host='agy-host.example',
            user='runner',
            remote_executable=str(self.cli),
            remote_dir=str(self.run_dir),
            expected_executable='/local/agy',
            writable_state_dir=str(self.agy_dir),
            sandbox_executable=str(self.tool),
            transport=transport,
        )
        code, out, _err = runner(['/local/agy', *AGY_ARGS], '/local/d6', {}, 30)

        self.assertEqual((code, json.loads(out.decode('utf-8'))),
                         (0, {'status': 'SUCCESS'}))
        calls = sbx._read_log(self.log)
        self.assertEqual(len(calls), 2)
        options, binds, _command = sbx._split_sandbox_argv(calls[-1]['argv'])
        run_real = os.path.realpath(self.run_dir)
        agy_real = os.path.realpath(self.agy_dir)
        cli_real = os.path.realpath(self.cli)
        self.assertEqual(
            [src for opt, src, _dest in binds
             if opt in ('--bind', '--bind-try')],
            [run_real, agy_real],
        )
        self.assertIn(('--bind', agy_real, agy_real), binds)
        self.assertIn(('--ro-bind', cli_real, cli_real), binds)
        home_real = os.path.realpath(self.home)
        ssh_real = os.path.realpath(self.home / '.ssh')
        config_real = os.path.realpath(self.home / '.config')
        other_real = os.path.realpath(self.home / '.other-state')
        for _opt, src, _dest in binds:
            self.assertNotEqual(src, '/')
            self.assertNotEqual(src, home_real)
            if sbx._within(src, home_real):
                self.assertTrue(src == agy_real or sbx._within(src, agy_real), src)
            self.assertFalse(sbx._within(ssh_real, src))
            self.assertFalse(sbx._within(src, ssh_real))
            self.assertFalse(sbx._within(config_real, src))
            self.assertFalse(sbx._within(other_real, src))
        # A fresh private /tmp holds everything else the CLI writes.
        self.assertIn('--tmpfs', options)
        self.assertEqual(options[options.index('--tmpfs') + 1], '/tmp')
        self.assertEqual(
            (self.agy_dir / 'state.json').read_text(encoding='utf-8'), '{}')


class OtherRoutesUnchangedTests(unittest.TestCase):
    """Acceptance 3: a Claude run and an OpenCode run start as before."""

    def _launch(self, kind: str):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / 'host' / 'llmtool-run-dir.0789' / 'files'
            run_dir.mkdir(parents=True)
            marker = root / 'cli_report.json'
            log = root / 'sandbox_calls.jsonl'
            tools = root / 'tools'
            tools.mkdir()
            tool = sbx._make_sandbox_tool(tools, log_path=log)
            cli = sbx._make_cli(root / 'install', kind, marker)
            kwargs = {
                'host': f'{kind}-host.example',
                'user': 'runner',
                'remote_executable': str(cli),
                'remote_dir': str(run_dir),
                'expected_executable': f'/local/{kind}',
                'sandbox_executable': str(tool),
                'transport': sbx._run_host_script_locally,
            }
            if kind == 'claude':
                config = root / 'claude-config'
                config.mkdir()
                kwargs['config_dir'] = str(config)
            else:
                signin = root / 'opencode'
                signin.mkdir()
                kwargs['signin_dir'] = str(signin)
                kwargs['opencode_settings'] = {'model': 'opencode/test-free'}
                kwargs['prompt'] = 'do the task'
            runner = rrp.build_remote_runner(**kwargs)
            code, out, _err = runner(
                [f'/local/{kind}', '--version'], '/local/d6', {}, 30)
            self.assertEqual((code, out), (0, b'ok\n'))
            self.assertEqual(runner.last_launch_state,
                             rrp.LAUNCH_STATE_LAUNCHED)
            run = sbx._read_log(log)[-1]
            _options, _binds, command = sbx._split_sandbox_argv(run['argv'])
            launch_env = json.loads(command[6])
            self.assertNotIn('AGY_HOME', launch_env)
            if kind == 'claude':
                self.assertEqual(
                    launch_env.get('CLAUDE_CONFIG_DIR'),
                    os.path.realpath(config))
            else:
                self.assertEqual(
                    launch_env.get('OPENCODE_CONFIG_DIR'),
                    rrp.SANDBOX_OPENCODE_CONFIG_DIR)
            return run

    def test_claude_run_is_unchanged(self):
        self._launch('claude')

    def test_opencode_run_is_unchanged(self):
        self._launch('opencode')


class AgyRefusalTests(unittest.TestCase):
    """Acceptance 4: a wrong or incomplete AGY request is refused early."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.d6 = self.tmp / 'd6'
        self.d6.mkdir()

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

    def test_bad_host_entry_or_request_is_refused_before_connection(self):
        valid_entry = _host_entry(writable_state_dir='/srv/agy')
        cases = (
            (_host_entry(), {'cli': 'agy', 'prompt': AGY_PROMPT},
             rdr.REMOTE_HOST_ENTRY_INVALID),
            (_host_entry(writable_state_dir='relative/agy'),
             {'cli': 'agy', 'prompt': AGY_PROMPT},
             rdr.REMOTE_HOST_ENTRY_INVALID),
            (_host_entry(writable_state_dir='/'), {'cli': 'agy', 'prompt': AGY_PROMPT},
             rdr.REMOTE_HOST_ENTRY_INVALID),
            # An old key name is an unknown key, even beside the new one.
            (dict(valid_entry, agy_data_dir='/srv/agy'),
             {'cli': 'agy', 'prompt': AGY_PROMPT}, rdr.REMOTE_HOST_ENTRY_INVALID),
            (dict(valid_entry, opencode_data_dir='/srv/opencode'),
             {'cli': 'agy', 'prompt': AGY_PROMPT}, rdr.REMOTE_HOST_ENTRY_INVALID),
            (valid_entry, {'cli': 'agy'}, rdr.REMOTE_ARGUMENT_INVALID),
            (valid_entry, {'cli': 'agy', 'prompt': ''},
             rdr.REMOTE_ARGUMENT_INVALID),
            (valid_entry, {'cli': 'agy', 'prompt': AGY_PROMPT,
                           'opencode_settings': {}},
             rdr.REMOTE_ARGUMENT_INVALID),
            (valid_entry, {'cli': 'claude', 'prompt': AGY_PROMPT},
             rdr.REMOTE_ARGUMENT_INVALID),
            (valid_entry, {'cli': 'other'}, rdr.REMOTE_ARGUMENT_INVALID),
        )
        for entry, kwargs, code in cases:
            with self.subTest(entry=sorted(entry), kwargs=sorted(kwargs)):
                result = self._run(host_entry=entry, **kwargs)
                self.assertFalse(result['ok'])
                self.assertEqual(result['code'], code)

    def test_agy_runner_refuses_a_missing_log_before_any_process_connection(self):
        dir_t = sbx._DirTransport()
        proc_t = _Recorder()
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(
                    host='agy-no-log-host.example', writable_state_dir='/srv/agy'),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='agy',
                prompt=AGY_PROMPT,
                run_fn=lambda runner, _mapper: runner(
                    ['/usr/local/bin/agy', '-p', AGY_PROMPT], str(d6), {}, 30),
                dir_transport=dir_t,
                process_transport=proc_t,
            )
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], rrp.REMOTE_RUN_INVALID)
        self.assertEqual(proc_t.calls, [])

    def test_partial_builder_request_is_refused(self):
        base = {
            'host': 'agy-host.example',
            'user': 'runner',
            'remote_executable': '/usr/local/bin/agy',
            'remote_dir': '/srv/work',
            'expected_executable': '/local/agy',
        }
        cases = (
            ({'writable_state_dir': '/srv/agy', 'config_dir': '/srv/claude'},
             rrp.REMOTE_RUN_INVALID),
            ({'writable_state_dir': '/srv/agy', 'signin_dir': '/srv/opencode',
              'opencode_settings': {}, 'prompt': 'do the task'},
             rrp.REMOTE_RUN_INVALID),
            ({'writable_state_dir': '/srv/agy', 'opencode_settings': {},
              'prompt': 'do the task'}, rrp.REMOTE_RUN_INVALID),
            ({'writable_state_dir': '/srv/agy', 'prompt': 'do the task'},
             rrp.REMOTE_RUN_INVALID),
            ({'writable_state_dir': 'relative/agy'}, rrp.REMOTE_TARGET_INVALID),
            ({'writable_state_dir': '/'}, rrp.REMOTE_TARGET_INVALID),
        )
        for kwargs, code in cases:
            with self.subTest(kwargs=sorted(kwargs)):
                with self.assertRaises(RouteError) as ctx:
                    rrp.build_remote_runner(**base, **kwargs)
                self.assertEqual(ctx.exception.code, code)


class AgyPromptSecrecyTests(unittest.TestCase):
    """Acceptance 5: the AGY prompt is in no log line, refusal or record."""

    def test_prompt_is_not_written_to_a_hold_record_or_result(self):
        host = 'agy-secrecy-host.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))
        captured = []

        def timeout_after_start(argv, script, _timeout):
            captured.append(script)
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(
                    list(argv), 0,
                    b'{"boot_id":"boot-4028","ok":true,"state":"LAUNCHED"}', b'')
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=1,
                output=STARTED + b'B boot-4028\nS\n')

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, writable_state_dir='/srv/agy'),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='agy',
                prompt=AGY_PROMPT,
                run_fn=lambda runner, _mapper: runner(
                    ['/usr/local/bin/agy', '-p', AGY_PROMPT,
                     '--log-file', 'agy.log'], str(d6), {}, 10),
                dir_transport=sbx._DirTransport(),
                process_transport=timeout_after_start,
            )

        self.assertEqual(result['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertTrue(hold_path.exists())
        hold_text = hold_path.read_text(encoding='utf-8')
        self.assertNotIn(AGY_PROMPT, hold_text)
        self.assertNotIn(AGY_PROMPT, json.dumps(result, sort_keys=True, default=str))
        for script in captured:
            self.assertNotIn(AGY_PROMPT, script)

    def test_prompt_is_not_in_an_early_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _Recorder()
            proc_t = _Recorder()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='agy',
                prompt=AGY_PROMPT,
                run_fn=lambda _r, _m: AssertionError('must not run'),
                dir_transport=dir_t,
                process_transport=proc_t,
            )
        self.assertEqual(result['code'], rdr.REMOTE_HOST_ENTRY_INVALID)
        self.assertEqual(dir_t.calls, [])
        self.assertEqual(proc_t.calls, [])
        self.assertNotIn(AGY_PROMPT, json.dumps(result, sort_keys=True, default=str))

    def test_prompt_is_removed_from_a_returned_agy_log(self):
        log_line = (AGY_PROMPT + '\n').encode('utf-8')

        def process_transport(argv, _script, _timeout):
            frames = (
                STARTED + b'B boot-4028\nS\nO 2\nokG '
                + str(len(log_line)).encode('ascii') + b'\n' + log_line
                + b'E 0\nX 0\n')
            return subprocess.CompletedProcess(list(argv), 0, frames, b'')

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            seen = {}

            def run_fn(runner, _mapper):
                result = runner(
                    ['/usr/local/bin/agy', *AGY_ARGS], str(d6), {}, 30)
                seen['log'] = runner.last_log
                return result

            result = rdr.run_remote_developer(
                host_entry=_host_entry(
                    host='agy-redact-host.example', writable_state_dir='/srv/agy'),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='agy',
                prompt=AGY_PROMPT,
                run_fn=run_fn,
                dir_transport=sbx._DirTransport(),
                process_transport=process_transport,
            )
        self.assertTrue(result['ok'], result)
        self.assertEqual(seen['log'], b'\n')
        self.assertEqual(result['log'], '\n')
        self.assertNotIn(AGY_PROMPT, json.dumps(result, sort_keys=True, default=str))

    def test_prompt_is_not_in_a_refusal_record_after_a_valid_builder(self):
        # A valid AGY request whose process call is refused before any launch:
        # the fixed refusal reaches the caller without the prompt.
        host = 'agy-refusal-host.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        def refused(argv, _script, _timeout):
            return subprocess.CompletedProcess(
                list(argv), 0, STARTED + b'R SANDBOX_REFUSED\n', b'')

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, writable_state_dir='/srv/agy'),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                cli='agy',
                prompt=AGY_PROMPT,
                run_fn=lambda runner, _mapper: runner(
                    ['/usr/local/bin/agy', '-p', AGY_PROMPT,
                     '--log-file', 'agy.log'], str(d6), {}, 10),
                dir_transport=sbx._DirTransport(),
                process_transport=refused,
            )
        self.assertEqual(result['code'], rrp.REMOTE_SANDBOX_REFUSED)
        self.assertFalse(hold_path.exists())
        self.assertNotIn(AGY_PROMPT, json.dumps(result, sort_keys=True, default=str))


if __name__ == '__main__':
    unittest.main()
