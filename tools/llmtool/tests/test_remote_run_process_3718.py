"""Tests for tools/llmtool/llmtool/remote_run_process.py (#3718)."""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_run_process as rrp
from llmtool.developer_routes import base as routes_base
from llmtool.developer_routes.claude import ClaudeRoute


def _make_standin_executable(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(f'#!{sys.executable}\n{body}\n', encoding='utf-8')
    path.chmod(0o755)
    return path


def _local_script_transport(*, env_override: dict[str, str] | None = None,
                            observed_calls: list[tuple[tuple[str, ...], str, int | float]] | None = None,
                            setup_delay: float = 0.0):
    def transport(argv, script, timeout):
        if observed_calls is not None:
            observed_calls.append((tuple(argv), script, timeout))
        if setup_delay > 0:
            time.sleep(min(setup_delay, timeout))
            remaining = timeout - setup_delay
            if remaining <= 0:
                raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout, output=b'')
        else:
            remaining = timeout
        env = dict(os.environ) if env_override is None else dict(env_override)
        proc = subprocess.Popen(
            [sys.executable, '-'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            shell=False,
        )
        try:
            out, err = proc.communicate(input=script.encode('utf-8'), timeout=remaining)
            return subprocess.CompletedProcess(
                args=list(argv),
                returncode=proc.returncode,
                stdout=out,
                stderr=err,
            )
        except subprocess.TimeoutExpired as exc:
            proc.terminate()
            try:
                out, err = proc.communicate(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = proc.communicate()
            raise subprocess.TimeoutExpired(
                cmd=list(argv),
                timeout=timeout,
                output=out or exc.output,
                stderr=err,
            ) from None

    return transport


class _FakeBoundary:
    def prepare(self, root, write_paths, state_dirs):
        return (), '0' * 64

    def verify(self, root, write_paths, state_dirs, *, runner=None):
        return {'verified': True, 'policy_sha256': '0' * 64}


class RemoteRunProcessTests(unittest.TestCase):
    def test_success_returns_exact_bytes_and_integrates_with_run_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            session_id = '12345678-1234-4123-8123-123456789abc'
            model_id = 'claude-test-model'
            result_obj = {
                'type': 'result',
                'subtype': 'success',
                'is_error': False,
                'session_id': session_id,
                'result': 'remote ok',
                'usage': {'input_tokens': 12, 'output_tokens': 4},
                'modelUsage': {model_id: {'outputTokens': 4}},
            }
            payload_line = json.dumps(result_obj, separators=(',', ':')).encode('utf-8') + b'\n'
            standin = _make_standin_executable(
                tmp_path,
                'fake_claude.py',
                'import sys\n'
                f'sys.stdout.buffer.write({payload_line!r})\n'
                'sys.stdout.buffer.flush()\n'
                'sys.stderr.buffer.write(b"diag-line\\n")\n'
                'sys.stderr.buffer.flush()\n',
            )
            runner = rrp.build_remote_runner(
                host='build-host.internal',
                user='worker',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(),
            )

            code, out, err = runner(['/local/bin/claude', '-p', '--', 'hello'], '/local/d6', {'X': '1'}, 15)
            self.assertEqual(code, 0)
            self.assertEqual(out, payload_line)
            self.assertEqual(err, b'diag-line\n')

            local_repo = tmp_path / 'local_d6'
            local_repo.mkdir()
            (local_repo / 'target.txt').write_text('before', encoding='utf-8')
            route = ClaudeRoute({'executable': '/local/bin/claude'})
            request = {
                'root': str(local_repo),
                'model': model_id,
                'effort': 'medium',
                'expected_branch': 'task/test',
                'expected_head': 'a' * 40,
                'read_paths': ('target.txt',),
                'write_paths': ('target.txt',),
                'executable': '/local/bin/claude',
                'prompt': 'hello',
                'timeout': 15,
            }
            git_snap = mock.Mock(branch='task/test', head='a' * 40, clean=True)
            tree_snap = {'files': {'target.txt': (0o644, 'h1')}, 'git_state': {'head': 'a' * 40}}
            with mock.patch.object(routes_base.task_completion, 'collect_git_snapshot', return_value=git_snap), \
                 mock.patch.object(routes_base, '_git_status_paths', return_value=()):
                result = routes_base.run_route(
                    route,
                    request,
                    gate=lambda: True,
                    runner=runner,
                    boundary=_FakeBoundary(),
                    snapshot=lambda _root: tree_snap,
                )
            self.assertEqual(result.status, 'DONE')
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(result.summary, 'remote ok')
            self.assertEqual(result.session_id, session_id)
            self.assertEqual(result.model, model_id)

    def test_arguments_and_tricky_prompt_reach_remote_process_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'echo_args.py',
                'import json, sys\n'
                'sys.stdout.buffer.write(json.dumps(sys.argv[1:], ensure_ascii=False).encode("utf-8"))\n',
            )
            calls = []
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(observed_calls=calls),
            )
            tricky_prompt = (
                "-leading-dash\n"
                "single 'quotes' and \"double quotes\"\n"
                "shell $(uname -a) `id` ; | && || > /dev/null $HOME * ? [a-z] \\n"
            )
            given_args = ['-p', '--output-format', 'stream-json', '--', tricky_prompt]
            code, out, err = runner(['/local/claude', *given_args], '/local/d6', {}, 10)
            self.assertEqual(code, 0)
            self.assertEqual(err, b'')
            self.assertEqual(json.loads(out.decode('utf-8')), given_args)
            self.assertEqual(len(calls), 1)
            ssh_argv, _script, _timeout = calls[0]
            self.assertEqual(ssh_argv[-2:], ('python3', '-'))
            self.assertNotIn(tricky_prompt, ssh_argv)

    def test_remote_cwd_executable_and_host_env_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'inspect_env.py',
                'import json, os, sys\n'
                'data = {"cwd": os.getcwd(), "argv0": sys.argv[0], "env": dict(os.environ)}\n'
                'sys.stdout.buffer.write(json.dumps(data).encode("utf-8"))\n',
            )
            calls = []
            host_env = {
                'PATH': '/usr/bin:/bin',
                'LANG': 'C.UTF-8',
                'UNALLOWLISTED_HOST_VAR': 'should_not_pass',
            }
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(env_override=host_env, observed_calls=calls),
            )
            local_cwd = '/local/mac/d6/worktree'
            local_exe = '/local/mac/bin/claude'
            mac_env = {
                'HOME': '/local/mac/home',
                'CLAUDE_CONFIG_DIR': '/local/mac/claude-cfg',
                'MAC_ONLY_VAR': 'mac_value',
            }
            code, out, _err = runner([local_exe, '--flag'], local_cwd, mac_env, 10)
            self.assertEqual(code, 0)
            observed = json.loads(out.decode('utf-8'))
            self.assertEqual(os.path.realpath(observed['cwd']), os.path.realpath(str(remote_dir)))
            self.assertEqual(os.path.realpath(observed['argv0']), os.path.realpath(str(standin)))
            self.assertEqual(observed['env'], {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})

            ssh_argv, script, _timeout = calls[0]
            joined = ' '.join(ssh_argv) + '\n' + script
            for local_item in (local_cwd, local_exe, '/local/mac/home', '/local/mac/claude-cfg', 'MAC_ONLY_VAR'):
                self.assertNotIn(local_item, joined)

    def test_nonzero_exit_returns_status_and_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'fail_exit.py',
                'import sys\n'
                'sys.stdout.buffer.write(b"partial-out")\n'
                'sys.stderr.buffer.write(b"partial-err")\n'
                'sys.exit(7)\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(),
            )
            code, out, err = runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(code, 7)
            self.assertEqual(out, b'partial-out')
            self.assertEqual(err, b'partial-err')

    def test_connection_failed_lost_and_output_too_large_codes(self):
        def failing_transport(_argv, _script, _timeout):
            raise ConnectionError('refused')

        runner_fail = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            transport=failing_transport,
        )
        with self.assertRaises(routes_base.RouteError) as ctx:
            runner_fail(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_FAILED)
        self.assertEqual(ctx.exception.facts.get('result_known'), False)

        def lost_transport(_argv, _script, _timeout):
            return subprocess.CompletedProcess(
                args=[],
                returncode=255,
                stdout=b'LLMTOOL_RUN_V1:STARTED\nO 3\nabc',
                stderr=b'Connection closed',
            )

        runner_lost = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            transport=lost_transport,
        )
        with self.assertRaises(routes_base.RouteError) as ctx:
            runner_lost(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(ctx.exception.facts.get('result_known'), False)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'noisy.py',
                'import sys\n'
                'sys.stdout.buffer.write(b"x" * 200)\n',
            )
            runner_big = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                max_stdout_bytes=64,
                transport=_local_script_transport(),
            )
            with self.assertRaises(routes_base.RouteError) as ctx:
                runner_big(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_OUTPUT_TOO_LARGE)
            self.assertEqual(ctx.exception.facts.get('result_known'), False)

    def test_timeout_kills_process_tree_and_uses_caller_limit_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            pid_file = tmp_path / 'pids.json'
            standin = _make_standin_executable(
                tmp_path,
                'spawn_and_sleep.py',
                'import json, os, subprocess, sys, time\n'
                'child = subprocess.Popen(\n'
                '    [sys.executable, "-c", "import time; time.sleep(30)"],\n'
                '    stdin=subprocess.DEVNULL,\n'
                '    stdout=subprocess.DEVNULL,\n'
                '    stderr=subprocess.DEVNULL,\n'
                '    start_new_session=True,\n'
                ')\n'
                f'open({str(pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))\n'
                'time.sleep(30)\n',
            )
            calls = []
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(observed_calls=calls),
            )
            caller_timeout = 0.4
            with self.assertRaises(TimeoutError):
                runner(['/local/claude'], '/local/d6', {}, caller_timeout)

            self.assertLessEqual(calls[0][2], caller_timeout)
            self.assertGreater(calls[0][2], 0)
            match = re.search(r"base64\.b64decode\('([^']+)'\)", calls[0][1])
            self.assertIsNotNone(match)
            sent_payload = json.loads(base64.b64decode(match.group(1)).decode('utf-8'))
            self.assertEqual(sent_payload['timeout'], caller_timeout)
            time.sleep(0.05)
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_setup_delay_consumes_caller_timeout_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'slow_after_setup.py',
                'import sys, time\n'
                'time.sleep(0.35)\n'
                'sys.stdout.buffer.write(b"ok\\n")\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(setup_delay=0.3),
            )
            with self.assertRaises(TimeoutError):
                runner(['/local/claude'], '/local/d6', {}, 0.5)

    def test_ssh_config_and_forwarding_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'echo_env.py',
                'import json, os, sys\n'
                'sys.stdout.buffer.write(json.dumps(dict(os.environ)).encode("utf-8"))\n',
            )
            calls = []
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(
                    env_override={'PATH': '/usr/bin', 'LC_CTYPE': 'C.UTF-8'},
                    observed_calls=calls,
                ),
            )
            mac_env = {
                'LANG': 'en_US.UTF-8',
                'SSH_AUTH_SOCK': '/tmp/local-agent.sock',
            }
            code, out, _err = runner(['/local/claude'], '/local/d6', mac_env, 10)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.decode('utf-8')), {'PATH': '/usr/bin', 'LC_CTYPE': 'C.UTF-8'})
            ssh_argv, script, _timeout = calls[0]
            self.assertEqual(
                ssh_argv,
                (
                    'ssh',
                    '-F', '/dev/null',
                    '-T',
                    '-o', 'BatchMode=yes',
                    '-o', 'ForwardAgent=no',
                    '-o', 'ForwardX11=no',
                    '-o', 'ClearAllForwardings=yes',
                    '-o', 'PermitLocalCommand=no',
                    'runner@host.example',
                    'python3',
                    '-',
                ),
            )
            self.assertNotIn('-n', ssh_argv)
            self.assertNotIn('/tmp/local-agent.sock', script)

    def test_unconfirmed_cleanup_reports_unknown_cleanup_status(self):
        def timeout_unconfirmed(_argv, _script, _timeout):
            return subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=b'LLMTOOL_RUN_V1:STARTED\nT 0\n',
                stderr=b'',
            )

        runner_t = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            transport=timeout_unconfirmed,
        )
        with self.assertRaises(TimeoutError):
            runner_t(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(runner_t.last_cleanup_status, 'UNKNOWN')

        def limit_unconfirmed(_argv, _script, _timeout):
            return subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=b'LLMTOOL_RUN_V1:STARTED\nL stdout 0\n',
                stderr=b'',
            )

        runner_l = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            transport=limit_unconfirmed,
        )
        with self.assertRaises(routes_base.RouteError) as ctx:
            runner_l(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_OUTPUT_TOO_LARGE)
        self.assertEqual(runner_l.last_cleanup_status, 'UNKNOWN')

    def test_default_ssh_transport_timeout_returns_timeout_error_not_connection_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            pid_file = tmp_path / 'pids.json'
            standin = _make_standin_executable(
                tmp_path,
                'hang_until_killed.py',
                'import json, os, subprocess, sys, time\n'
                'child = subprocess.Popen(\n'
                '    [sys.executable, "-c", "import time; time.sleep(30)"],\n'
                '    stdin=subprocess.DEVNULL,\n'
                '    stdout=subprocess.DEVNULL,\n'
                '    stderr=subprocess.DEVNULL,\n'
                '    start_new_session=True,\n'
                ')\n'
                f'open({str(pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))\n'
                'time.sleep(30)\n',
            )
            observed_runs = []

            def fake_ssh_run(argv, *, input, stdout, stderr, timeout, shell, check):
                del stdout, stderr, shell, check
                observed_runs.append((list(argv), timeout))
                proc = subprocess.Popen(
                    [sys.executable, '-'],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    shell=False,
                )
                try:
                    out, err = proc.communicate(input=input, timeout=timeout)
                    return subprocess.CompletedProcess(args=list(argv), returncode=proc.returncode, stdout=out, stderr=err)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        out, err = proc.communicate(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        out, err = proc.communicate()
                    raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout, output=out, stderr=err) from None

            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
            )
            caller_timeout = 0.4
            with mock.patch.object(rrp.subprocess, 'run', side_effect=fake_ssh_run):
                with self.assertRaises(TimeoutError):
                    runner(['/local/claude'], '/local/d6', {}, caller_timeout)

            self.assertEqual(len(observed_runs), 1)
            self.assertEqual(
                observed_runs[0][0],
                [
                    'ssh',
                    '-F', '/dev/null',
                    '-T',
                    '-o', 'BatchMode=yes',
                    '-o', 'ForwardAgent=no',
                    '-o', 'ForwardX11=no',
                    '-o', 'ClearAllForwardings=yes',
                    '-o', 'PermitLocalCommand=no',
                    'runner@host.example',
                    'python3',
                    '-',
                ],
            )
            self.assertLessEqual(observed_runs[0][1], caller_timeout)
            self.assertGreater(observed_runs[0][1], 0)
            time.sleep(0.05)
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_healthy_command_past_eighty_percent_of_timeout_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'almost_timeout.py',
                'import sys, time\n'
                'time.sleep(0.42)\n'
                'sys.stdout.buffer.write(b"ok\\n")\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                transport=_local_script_transport(),
            )
            code, out, err = runner(['/local/claude'], '/local/d6', {}, 0.5)
            self.assertEqual(code, 0)
            self.assertEqual(out, b'ok\n')
            self.assertEqual(err, b'')

    def test_transport_timeout_connection_loss_kills_remote_process_tree(self):
        for mode in ('silent', 'streaming'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                remote_dir = tmp_path / 'remote_work'
                remote_dir.mkdir()
                pid_file = tmp_path / 'pids.json'
                if mode == 'silent':
                    body = (
                        'import json, os, subprocess, sys, time\n'
                        'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\n'
                        f'open({str(pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))\n'
                        'time.sleep(30)\n'
                    )
                else:
                    body = (
                        'import json, os, subprocess, sys, time\n'
                        'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\n'
                        f'open({str(pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))\n'
                        'while True:\n'
                        '    sys.stdout.buffer.write(b"tick\\n")\n'
                        '    sys.stdout.buffer.flush()\n'
                        '    time.sleep(0.05)\n'
                    )
                standin = _make_standin_executable(tmp_path, f'{mode}_child.py', body)
                host_proc_holder = []

                def dropping_transport(argv, script, timeout):
                    proc = subprocess.Popen(
                        [sys.executable, '-'],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        shell=False,
                    )
                    host_proc_holder.append(proc)
                    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
                    proc.stdin.write(script.encode('utf-8'))
                    proc.stdin.close()
                    header = proc.stdout.readline()
                    deadline = time.monotonic() + 2.0
                    while (not pid_file.exists() or pid_file.stat().st_size == 0) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    proc.stdout.close()
                    proc.stderr.close()
                    raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout, output=header)

                runner = rrp.build_remote_runner(
                    host='host.example',
                    user='runner',
                    remote_executable=str(standin),
                    remote_dir=str(remote_dir),
                    transport=dropping_transport,
                )
                try:
                    with self.assertRaises(routes_base.RouteError) as ctx:
                        runner(['/local/claude'], '/local/d6', {}, 10)
                    self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
                    self.assertEqual(ctx.exception.facts.get('result_known'), False)

                    host_proc = host_proc_holder[0]
                    host_proc.wait(timeout=2.0)
                    pids = json.loads(pid_file.read_text(encoding='utf-8'))
                    deadline = time.monotonic() + 2.0
                    for pid in pids:
                        while time.monotonic() < deadline:
                            try:
                                os.kill(pid, 0)
                            except ProcessLookupError:
                                break
                            time.sleep(0.02)
                        with self.assertRaises(ProcessLookupError):
                            os.kill(pid, 0)
                finally:
                    for proc in host_proc_holder:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait(timeout=1.0)

    def test_transport_timeout_without_confirmed_cleanup_reports_unknown_result(self):
        def timeout_after_start(_argv, _script, _timeout):
            raise subprocess.TimeoutExpired(
                cmd=['ssh'],
                timeout=0.4,
                output=b'LLMTOOL_RUN_V1:STARTED\n',
            )

        runner_started = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            transport=timeout_after_start,
        )
        with self.assertRaises(routes_base.RouteError) as ctx:
            runner_started(['/local/claude'], '/local/d6', {}, 0.4)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(ctx.exception.facts.get('result_known'), False)
        self.assertEqual(runner_started.last_cleanup_status, 'UNKNOWN')

        def timeout_before_start(_argv, _script, _timeout):
            raise subprocess.TimeoutExpired(cmd=['ssh'], timeout=0.4, output=b'')

        runner_unstarted = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            transport=timeout_before_start,
        )
        with self.assertRaises(routes_base.RouteError) as ctx:
            runner_unstarted(['/local/claude'], '/local/d6', {}, 0.4)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_FAILED)
        self.assertEqual(ctx.exception.facts.get('result_known'), False)
        self.assertEqual(runner_unstarted.last_cleanup_status, 'UNKNOWN')

    def test_validation_refuses_bad_inputs_before_connection(self):
        called = False

        def never_transport(_argv, _script, _timeout):
            nonlocal called
            called = True
            raise AssertionError('transport should not be called')

        bad_cases = [
            {'host': 'bad host', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': '-oProxyCommand=x', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'host;id', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'host\nname', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'a..b', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'bad user', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'u$1', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'root', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'ROOT', 'remote_executable': '/bin/c', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': 'bin/c', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/../c', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c;id', 'remote_dir': '/work'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': 'work/dir'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work/../x'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work dir'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work\x00'},
        ]
        for kwargs in bad_cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(routes_base.RouteError) as ctx:
                    rrp.build_remote_runner(transport=never_transport, **kwargs)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_TARGET_INVALID)
        self.assertFalse(called)

    def test_no_sudo_su_root_and_no_other_module_imports(self):
        pkg_dir = Path(__file__).resolve().parents[1] / 'llmtool'
        module_text = (pkg_dir / 'remote_run_process.py').read_text(encoding='utf-8')
        for forbidden in ('sudo', 'su '):
            self.assertNotIn(forbidden, module_text.lower())
        for forbidden in ('sudo', 'su ', 'root'):
            self.assertNotIn(forbidden, rrp._REMOTE_SCRIPT_TEMPLATE.lower())

        for py_file in sorted(pkg_dir.rglob('*.py')):
            if py_file.name == 'remote_run_process.py':
                continue
            text = py_file.read_text(encoding='utf-8')
            self.assertNotIn('remote_run_process', text, f'unexpected import in {py_file}')


if __name__ == '__main__':
    unittest.main()
