"""Tests for tools/llmtool/llmtool/remote_run_process.py (#3718)."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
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
from llmtool.developer_routes.write_boundary import SandboxExecBoundary

# #3897: the host script now runs the CLI only inside the host sandbox tool.
# These R-1 tests run the host script locally, so a stand-in sandbox tool that
# skips the sandbox options and runs the command after "--" keeps their
# outcomes. Confinement itself is pinned in test_remote_launch_state_3897.py.
_STANDIN_SANDBOX_BODY = (
    'import os, sys\n'
    'args = sys.argv[1:]\n'
    'cwd = None\n'
    'i = 0\n'
    'while i < len(args):\n'
    '    a = args[i]\n'
    '    if a == "--":\n'
    '        i += 1\n'
    '        break\n'
    '    if a == "--chdir":\n'
    '        cwd = args[i + 1]\n'
    '    if a in ("--proc", "--dev", "--tmpfs", "--chdir"):\n'
    '        i += 2\n'
    '    elif a in ("--ro-bind", "--ro-bind-try", "--bind", "--bind-try"):\n'
    '        i += 3\n'
    '    else:\n'
    '        i += 1\n'
    'else:\n'
    '    sys.exit(125)\n'
    'cmd = args[i:]\n'
    'if not cmd:\n'
    '    sys.exit(125)\n'
    'if cwd is not None:\n'
    '    os.chdir(cwd)\n'
    'os.execv(cmd[0], cmd)\n'
)
_STANDIN_SANDBOX_DIR: str | None = None
_STANDIN_SANDBOX_PATCH = None


def setUpModule():
    global _STANDIN_SANDBOX_DIR, _STANDIN_SANDBOX_PATCH
    _STANDIN_SANDBOX_DIR = tempfile.mkdtemp(prefix='standin-sandbox-')
    tool = Path(_STANDIN_SANDBOX_DIR) / 'bwrap'
    tool.write_text(f'#!{sys.executable} -IS\n{_STANDIN_SANDBOX_BODY}', encoding='utf-8')
    tool.chmod(0o755)
    _STANDIN_SANDBOX_PATCH = mock.patch.object(rrp, 'SANDBOX_EXECUTABLE', str(tool))
    _STANDIN_SANDBOX_PATCH.start()


def tearDownModule():
    if _STANDIN_SANDBOX_PATCH is not None:
        _STANDIN_SANDBOX_PATCH.stop()
    if _STANDIN_SANDBOX_DIR is not None:
        shutil.rmtree(_STANDIN_SANDBOX_DIR, ignore_errors=True)


def _make_standin_executable(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(f'#!{sys.executable}\n{body}\n', encoding='utf-8')
    path.chmod(0o755)
    return path


def _write_sitecustomize(
    directory: Path,
    *,
    platform_value: str | None,
    prctl_rc: int | None,
) -> None:
    lines = []
    if platform_value is not None:
        lines.extend([
            'import sys',
            f'sys.platform = {platform_value!r}',
        ])
    if prctl_rc is not None:
        lines.extend([
            'import ctypes',
            '_orig_cdll = ctypes.CDLL',
            'class _FakeLibc:',
            '    def __init__(self, real):',
            '        self._real = real',
            '    def __getattr__(self, name):',
            '        return getattr(self._real, name)',
            '    def prctl(self, *_args):',
            f'        return {prctl_rc!r}',
            'def _patched_cdll(name, *args, **kwargs):',
            '    if name is None:',
            '        return _FakeLibc(_orig_cdll(name, *args, **kwargs))',
            '    return _orig_cdll(name, *args, **kwargs)',
            'ctypes.CDLL = _patched_cdll',
        ])
    (directory / 'sitecustomize.py').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def _prepare_standin_env(
    base_env: dict[str, str] | None,
    site_dir: Path,
    *,
    platform_standin: str | None = 'linux',
    subreaper_rc: int | None = 0,
) -> dict[str, str]:
    env = dict(os.environ) if base_env is None else dict(base_env)
    need_platform = platform_standin is not None and (
        platform_standin != 'linux' or not sys.platform.startswith('linux')
    )
    need_prctl = subreaper_rc is not None and (
        subreaper_rc != 0 or not sys.platform.startswith('linux')
    )
    if need_platform or need_prctl:
        _write_sitecustomize(
            site_dir,
            platform_value=platform_standin if need_platform else None,
            prctl_rc=subreaper_rc if need_prctl else None,
        )
        existing_pp = env.get('PYTHONPATH', '')
        env['PYTHONPATH'] = (
            f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
        )
    return env


# The host script gives its sandbox probe at most ten seconds of real time. A
# slow test machine can need longer to start the stand-in sandbox tool, so the
# script started here gets a limit far above every run's own time limit, which
# then alone ends a hanging test. The product's limit itself is pinned in
# test_remote_sandbox_evidence_4139.py.
_PRODUCT_PROBE_LIMIT_LINE = 'SANDBOX_PROBE_LIMIT = 10.0'
_TEST_PROBE_LIMIT_LINE = 'SANDBOX_PROBE_LIMIT = 86400.0'


def _with_test_probe_limit(script: str) -> str:
    """Return the host script with only the sandbox probe's limit raised."""
    found = script.count(f'\n{_PRODUCT_PROBE_LIMIT_LINE}\n')
    if found != 1:
        raise AssertionError(
            f'the host script must hold the line {_PRODUCT_PROBE_LIMIT_LINE!r} exactly once, '
            f'found {found}; the test helper cannot raise the sandbox probe limit'
        )
    return script.replace(
        f'\n{_PRODUCT_PROBE_LIMIT_LINE}\n', f'\n{_TEST_PROBE_LIMIT_LINE}\n')


def _local_script_transport(*, env_override: dict[str, str] | None = None,
                            observed_calls: list[tuple[tuple[str, ...], str, int | float]] | None = None,
                            setup_delay: float = 0.0,
                            platform_standin: str | None = 'linux',
                            subreaper_rc: int | None = 0):
    def transport(argv, script, timeout):
        if observed_calls is not None:
            observed_calls.append((tuple(argv), script, timeout))
        started_script = _with_test_probe_limit(script)
        if setup_delay > 0:
            time.sleep(min(setup_delay, timeout))
            remaining = timeout - setup_delay
            if remaining <= 0:
                raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout, output=b'')
        else:
            remaining = timeout
        with tempfile.TemporaryDirectory() as site_tmp:
            env = _prepare_standin_env(
                env_override,
                Path(site_tmp),
                platform_standin=platform_standin,
                subreaper_rc=subreaper_rc,
            )
            proc = subprocess.Popen(
                [sys.executable, '-'],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                shell=False,
            )
            try:
                out, err = proc.communicate(input=started_script.encode('utf-8'), timeout=remaining)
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


def _platform_added_child_env_keys() -> set[str]:
    raw = subprocess.check_output(
        [sys.executable, '-c', 'import json, os; print(json.dumps(dict(os.environ)))'],
        env={},
        text=True,
    )
    return set(json.loads(raw).keys())


class _FakeBoundary:
    def prepare(self, root, write_paths, state_dirs):
        return (), '0' * 64

    def verify(self, root, write_paths, state_dirs, *, runner=None):
        return {'verified': True, 'policy_sha256': '0' * 64}


REMOTE_RUN_PROCESS_USERS = ['place_catalogue.py', 'remote_developer_run.py']


def _modules_naming_remote_run_process(files):
    """Return the sorted names of modules whose text names remote_run_process."""
    return sorted(
        name for name, text in files
        if name != 'remote_run_process.py' and 'remote_run_process' in text
    )


class RemoteRunProcessTests(unittest.TestCase):
    def _assert_isolated_host_env(
        self,
        observed_env: dict[str, str],
        expected_env: dict[str, str],
        forbidden_keys: tuple[str, ...],
    ) -> None:
        platform_added = _platform_added_child_env_keys()
        for forbidden in forbidden_keys:
            self.assertNotIn(forbidden, observed_env)
        filtered_env = {
            k: v for k, v in observed_env.items()
            if k in expected_env or k not in platform_added
        }
        self.assertEqual(filtered_env, expected_env)

    def test_local_transport_raises_only_the_probe_limit_or_fails(self):
        calls = []
        product_scripts = []
        inner = _local_script_transport(observed_calls=calls)

        def transport(argv, script, timeout):
            product_scripts.append(script)
            return inner(argv, script, timeout)

        runner = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            expected_executable='/local/claude',
            transport=transport,
        )
        # Nothing is started: the stand-in process only takes the script.
        with mock.patch.object(subprocess, 'Popen') as popen:
            popen.return_value.returncode = 1
            popen.return_value.communicate.return_value = (b'', b'')
            with self.assertRaises(routes_base.RouteError):
                runner(['/local/claude'], '/local/d6', {}, 10)
            popen.return_value.communicate.assert_called_once()
            started = popen.return_value.communicate.call_args.kwargs['input'].decode('utf-8')

            [product] = product_scripts
            self.assertEqual([call[1] for call in calls], [product])
            product_lines = product.split('\n')
            started_lines = started.split('\n')
            self.assertEqual(len(started_lines), len(product_lines))
            self.assertEqual(
                [pair for pair in zip(product_lines, started_lines) if pair[0] != pair[1]],
                [('SANDBOX_PROBE_LIMIT = 10.0', 'SANDBOX_PROBE_LIMIT = 86400.0')],
            )

            popen.reset_mock()
            without_limit = product.replace('SANDBOX_PROBE_LIMIT = 10.0\n', '')
            with self.assertRaisesRegex(AssertionError, 'SANDBOX_PROBE_LIMIT = 10.0.*found 0'):
                inner(('ssh',), without_limit, 10)
            popen.assert_not_called()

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
            args_file = tmp_path / 'received_args.json'
            standin = _make_standin_executable(
                tmp_path,
                'fake_claude.py',
                'import json, sys\n'
                f'open({str(args_file)!r}, "w", encoding="utf-8").write(json.dumps(sys.argv[1:]))\n'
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
                expected_executable='/local/bin/claude',
                transport=_local_script_transport(),
            )

            code, out, err = runner(['/local/bin/claude', '-p', '--', 'hello'], '/local/d6', {'X': '1'}, 15)
            self.assertEqual(code, 0)
            self.assertEqual(out, payload_line)
            self.assertEqual(err, b'diag-line\n')
            self.assertEqual(json.loads(args_file.read_text(encoding='utf-8')), ['-p', '--', 'hello'])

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
            self.assertEqual(
                json.loads(args_file.read_text(encoding='utf-8')),
                route.build_argv('/local/bin/claude', request)[1:],
            )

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
                expected_executable='/local/claude',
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
            local_cwd = '/local/mac/d6/worktree'
            local_exe = '/local/mac/bin/claude'
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable=local_exe,
                transport=_local_script_transport(env_override=host_env, observed_calls=calls),
            )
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
            self._assert_isolated_host_env(
                observed['env'],
                {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
                ('UNALLOWLISTED_HOST_VAR', 'HOME', 'CLAUDE_CONFIG_DIR', 'MAC_ONLY_VAR'),
            )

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
                expected_executable='/local/claude',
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
            expected_executable='/local/claude',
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
            expected_executable='/local/claude',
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
                expected_executable='/local/claude',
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
                expected_executable='/local/claude',
                transport=_local_script_transport(observed_calls=calls),
            )
            # The budget must cover the host script, the sandbox probe and the
            # stand-in's own start (several interpreter starts on a slow CI
            # host) so the process tree exists before the timeout kills it;
            # the stand-in sleeps 30 s, so the timeout still decides the run.
            caller_timeout = 3.0
            with self.assertRaises(TimeoutError):
                runner(['/local/claude'], '/local/d6', {}, caller_timeout)

            # #3938: the caller waits for the host's report up to its limit
            # plus the fixed report allowance; the host gets the limit itself.
            self.assertLessEqual(calls[0][2], caller_timeout + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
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
                expected_executable='/local/claude',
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
                expected_executable='/local/claude',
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
            self._assert_isolated_host_env(
                json.loads(out.decode('utf-8')),
                {'PATH': '/usr/bin', 'LC_CTYPE': 'C.UTF-8'},
                ('LANG', 'SSH_AUTH_SOCK'),
            )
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
                    '-o', 'ConnectTimeout=10',
                    '-o', 'ServerAliveInterval=15',
                    '-o', 'ServerAliveCountMax=3',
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
            expected_executable='/local/claude',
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
            expected_executable='/local/claude',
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
                with tempfile.TemporaryDirectory() as site_tmp:
                    env = _prepare_standin_env(None, Path(site_tmp))
                    proc = subprocess.Popen(
                        [sys.executable, '-'],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=env,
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
                expected_executable='/local/claude',
            )
            # Same budget reasoning as the transport timeout test above.
            caller_timeout = 3.0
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
                    '-o', 'ConnectTimeout=10',
                    '-o', 'ServerAliveInterval=15',
                    '-o', 'ServerAliveCountMax=3',
                    'runner@host.example',
                    'python3',
                    '-',
                ],
            )
            # #3938: limit plus the fixed report allowance (see above).
            self.assertLessEqual(observed_runs[0][1], caller_timeout + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
            self.assertGreater(observed_runs[0][1], 0)
            time.sleep(0.05)
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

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
                    with tempfile.TemporaryDirectory() as site_tmp:
                        env = _prepare_standin_env(None, Path(site_tmp))
                        proc = subprocess.Popen(
                            [sys.executable, '-'],
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            env=env,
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
                    expected_executable='/local/claude',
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
            expected_executable='/local/claude',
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
            expected_executable='/local/claude',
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
            {'host': 'bad host', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': '-oProxyCommand=x', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host;id', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host\nname', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'a..b', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'bad user', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u$1', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'root', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'ROOT', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': 'bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/../c', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c;id', 'remote_dir': '/work', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': 'work/dir', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work/../x', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work dir', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work\x00', 'expected_executable': '/local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': 'local/c'},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': ''},
            {'host': 'host.ok', 'user': 'u', 'remote_executable': '/bin/c', 'remote_dir': '/work', 'expected_executable': '/local/c\x00'},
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

        files = [
            (py_file.relative_to(pkg_dir).as_posix(),
             py_file.read_text(encoding='utf-8'))
            for py_file in sorted(pkg_dir.rglob('*.py'))
        ]
        self.assertEqual(
            _modules_naming_remote_run_process(files),
            REMOTE_RUN_PROCESS_USERS)

    def test_importer_pin_still_fails_when_a_third_module_names_it(self):
        files = [
            ('place_catalogue.py', 'from . import remote_run_process\n'),
            ('remote_developer_run.py', 'from . import remote_run_process\n'),
            ('third_module.py', 'from . import remote_run_process\n'),
        ]
        self.assertNotEqual(
            _modules_naming_remote_run_process(files),
            REMOTE_RUN_PROCESS_USERS)

    def test_refuses_wrapped_boundary_probe_and_unrelated_executable_with_zero_transport_calls(self):
        transport_calls = 0

        def never_transport(_argv, _script, _timeout):
            nonlocal transport_calls
            transport_calls += 1
            raise AssertionError('transport should not be called')

        runner = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/srv/work',
            expected_executable='/local/claude',
            transport=never_transport,
        )
        bad_argvs = [
            ['/usr/bin/sandbox-exec', '-p', '(version 1)', '/local/claude', '-p', '--', 'hi'],
            ['/usr/bin/sandbox-exec', '-p', '(version 1)', '/usr/bin/python3', '-c', 'print(1)'],
            ['/bin/sh', '-c', 'echo hi'],
            ['/other/bin/claude', '-p', '--', 'hi'],
            [],
        ]
        for bad_argv in bad_argvs:
            with self.subTest(bad_argv=bad_argv):
                with self.assertRaises(routes_base.RouteError) as ctx:
                    runner(bad_argv, '/local/d6', {}, 10)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_RUN_INVALID)
        self.assertEqual(transport_calls, 0)

    def test_run_route_with_real_local_write_boundary_refused_before_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            local_repo = tmp_path / 'local_d6'
            local_repo.mkdir()
            (local_repo / '.git').mkdir()
            (local_repo / 'target.txt').write_text('before', encoding='utf-8')
            transport_calls = 0

            def never_transport(_argv, _script, _timeout):
                nonlocal transport_calls
                transport_calls += 1
                raise AssertionError('transport should not be called')

            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable='/usr/bin/claude',
                remote_dir='/srv/work',
                expected_executable='/local/bin/claude',
                transport=never_transport,
            )
            route = ClaudeRoute({'executable': '/local/bin/claude'})
            request = {
                'root': str(local_repo),
                'model': 'claude-test-model',
                'effort': 'medium',
                'expected_branch': 'task/test',
                'expected_head': 'a' * 40,
                'read_paths': ('target.txt',),
                'write_paths': ('target.txt',),
                'executable': '/local/bin/claude',
                'prompt': 'hello',
                'timeout': 15,
            }
            boundary = SandboxExecBoundary(executable=sys.executable)
            git_snap = mock.Mock(branch='task/test', head='a' * 40, clean=True)
            tree_snap = {'files': {'target.txt': (0o644, 'h1')}, 'git_state': {'head': 'a' * 40}}
            with mock.patch.object(routes_base.task_completion, 'collect_git_snapshot', return_value=git_snap), \
                 mock.patch.object(routes_base, '_git_status_paths', return_value=()), \
                 mock.patch('subprocess.check_output', return_value=str(local_repo / '.git').encode()):
                with self.assertRaises(routes_base.RouteError) as ctx:
                    routes_base.run_route(
                        route,
                        request,
                        gate=lambda: True,
                        runner=runner,
                        boundary=boundary,
                        snapshot=lambda _root: tree_snap,
                    )
                self.assertEqual(ctx.exception.code, 'BLOCKED_WRITE_ISOLATION')
                self.assertEqual(ctx.exception.blocked_reason, 'BOUNDARY_UNVERIFIED')
                self.assertEqual(transport_calls, 0)

                def ok_verify(_root, _write_paths, _state_dirs=(), *, runner=None):
                    del runner
                    assert boundary._prepared is not None
                    return {'verified': True, 'policy_sha256': boundary._prepared[6]}

                with mock.patch.object(boundary, 'verify', side_effect=ok_verify):
                    with self.assertRaises(routes_base.RouteError) as ctx2:
                        routes_base.run_route(
                            route,
                            request,
                            gate=lambda: True,
                            runner=runner,
                            boundary=boundary,
                            snapshot=lambda _root: tree_snap,
                        )
                    self.assertEqual(ctx2.exception.code, rrp.REMOTE_RUN_INVALID)
                    self.assertEqual(transport_calls, 0)

    def test_non_linux_platform_refused_before_cli_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            marker = tmp_path / 'cli_started'
            standin = _make_standin_executable(
                tmp_path,
                'should_not_run.py',
                f'open({str(marker)!r}, "w", encoding="utf-8").write("started")\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_local_script_transport(platform_standin='darwin'),
            )
            with self.assertRaises(routes_base.RouteError) as ctx:
                runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_HOST_UNSUPPORTED)
            self.assertFalse(marker.exists())

    def test_failed_subreaper_activation_refused_before_cli_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            marker = tmp_path / 'cli_started'
            standin = _make_standin_executable(
                tmp_path,
                'should_not_run.py',
                f'open({str(marker)!r}, "w", encoding="utf-8").write("started")\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_local_script_transport(platform_standin='linux', subreaper_rc=-1),
            )
            with self.assertRaises(routes_base.RouteError) as ctx:
                runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_SUBREAPER_FAILED)
            self.assertFalse(marker.exists())

    def test_timeout_kills_orphaned_grandchild(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            pid_file = tmp_path / 'orphan_pids.json'
            standin = _make_standin_executable(
                tmp_path,
                'orphan_grandchild.py',
                'import json, os, subprocess, sys, time\n'
                'grandchild = subprocess.Popen(\n'
                '    [sys.executable, "-c", "import time; time.sleep(30)"],\n'
                '    stdin=subprocess.DEVNULL,\n'
                ')\n'
                f'open({str(pid_file)!r}, "w", encoding="utf-8").write(json.dumps([os.getpid(), grandchild.pid]))\n'
                'sys.exit(0)\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_local_script_transport(),
            )
            # The grandchild holds the output pipes open, so the limit decides
            # the run. The limit is large enough that the stand-in has started
            # and written its pids before it is reached, even on a slow runner.
            with self.assertRaises(TimeoutError):
                runner(['/local/claude'], '/local/d6', {}, 5.0)
            time.sleep(0.05)
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_success_kills_detached_child_after_cli_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            pid_file = tmp_path / 'detached_pids.json'
            standin = _make_standin_executable(
                tmp_path,
                'detached_ok.py',
                'import json, os, subprocess, sys\n'
                'child = subprocess.Popen(\n'
                '    [sys.executable, "-c", "import time; time.sleep(30)"],\n'
                '    stdin=subprocess.DEVNULL,\n'
                '    stdout=subprocess.DEVNULL,\n'
                '    stderr=subprocess.DEVNULL,\n'
                '    start_new_session=sys.platform.startswith("linux"),\n'
                ')\n'
                f'open({str(pid_file)!r}, "w", encoding="utf-8").write(json.dumps([os.getpid(), child.pid]))\n'
                'sys.stdout.buffer.write(b"done\\n")\n'
                'sys.exit(0)\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_local_script_transport(),
            )
            code, out, err = runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(code, 0)
            self.assertEqual(out, b'done\n')
            self.assertEqual(err, b'')
            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_nonzero_exit_kills_detached_child_after_cli_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            pid_file = tmp_path / 'detached_nonzero_pids.json'
            standin = _make_standin_executable(
                tmp_path,
                'detached_nonzero.py',
                'import json, os, subprocess, sys\n'
                'child = subprocess.Popen(\n'
                '    [sys.executable, "-c", "import time; time.sleep(30)"],\n'
                '    stdin=subprocess.DEVNULL,\n'
                '    stdout=subprocess.DEVNULL,\n'
                '    stderr=subprocess.DEVNULL,\n'
                '    start_new_session=sys.platform.startswith("linux"),\n'
                ')\n'
                f'open({str(pid_file)!r}, "w", encoding="utf-8").write(json.dumps([os.getpid(), child.pid]))\n'
                'sys.stderr.buffer.write(b"err\\n")\n'
                'sys.exit(7)\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_local_script_transport(),
            )
            code, out, err = runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(code, 7)
            self.assertEqual(out, b'')
            self.assertEqual(err, b'err\n')
            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_normal_exit_with_unconfirmed_cleanup_reports_unknown_and_no_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'ok_cmd.py',
                'import sys\n'
                'sys.stdout.buffer.write(b"ok\\n")\n',
            )

            def failing_proc_table_transport(argv, script, timeout):
                with tempfile.TemporaryDirectory() as site_tmp:
                    site_dir = Path(site_tmp)
                    env = _prepare_standin_env(None, site_dir)
                    site_file = site_dir / 'sitecustomize.py'
                    existing_site = site_file.read_text(encoding='utf-8') if site_file.exists() else ''
                    site_file.write_text(
                        existing_site
                        + '\nimport os, subprocess\n'
                        '_orig_listdir = os.listdir\n'
                        'def _failing_listdir(path="."):\n'
                        '    if path == "/proc":\n'
                        '        raise PermissionError("proc unavailable")\n'
                        '    return _orig_listdir(path)\n'
                        'os.listdir = _failing_listdir\n'
                        '_orig_popen = subprocess.Popen\n'
                        'class _FailingPsProc:\n'
                        '    pid = -1\n'
                        '    returncode = 1\n'
                        '    def communicate(self, *args, **kwargs):\n'
                        '        return ("", "")\n'
                        '    def poll(self):\n'
                        '        return 1\n'
                        'def _failing_popen(cmd, *args, **kwargs):\n'
                        '    if cmd and os.path.basename(cmd[0]) == "ps":\n'
                        '        return _FailingPsProc()\n'
                        '    return _orig_popen(cmd, *args, **kwargs)\n'
                        'subprocess.Popen = _failing_popen\n',
                        encoding='utf-8',
                    )
                    existing_pp = env.get('PYTHONPATH', '')
                    if str(site_dir) not in existing_pp.split(os.pathsep):
                        env['PYTHONPATH'] = (
                            f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
                        )
                    proc = subprocess.Popen(
                        [sys.executable, '-'],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=env,
                        shell=False,
                    )
                    out, err = proc.communicate(input=script.encode('utf-8'), timeout=timeout)
                    return subprocess.CompletedProcess(
                        args=list(argv),
                        returncode=proc.returncode,
                        stdout=out,
                        stderr=err,
                    )

            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=failing_proc_table_transport,
            )
            with self.assertRaises(routes_base.RouteError) as ctx:
                runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
            self.assertEqual(ctx.exception.facts.get('result_known'), False)
            self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')


class ConfigDirTests(unittest.TestCase):
    def test_config_dir_sets_claude_config_dir_on_host_and_drops_mac_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'env_echo.py',
                'import json, os, sys\n'
                'sys.stdout.buffer.write(json.dumps(dict(os.environ), sort_keys=True).encode("utf-8"))\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                config_dir='/srv/claude-accounts/acct-a',
                transport=_local_script_transport(
                    env_override={'PATH': os.environ.get('PATH', ''), 'MAC_ONLY_VAR': 'mac_val'}
                ),
            )
            code, out, err = runner(
                ['/local/claude'],
                '/local/d6',
                {'CLAUDE_CONFIG_DIR': '/mac/should-not-pass', 'MAC_CALLER_VAR': 'x'},
                10,
            )
            self.assertEqual(code, 0)
            self.assertEqual(err, b'')
            seen_env = json.loads(out.decode('utf-8'))
            # #3915 F1: the resolved form of the configured path.
            self.assertEqual(seen_env.get('CLAUDE_CONFIG_DIR'), os.path.realpath('/srv/claude-accounts/acct-a'))
            self.assertNotIn('MAC_ONLY_VAR', seen_env)
            self.assertNotIn('MAC_CALLER_VAR', seen_env)

    def test_omitted_config_dir_does_not_set_claude_config_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            standin = _make_standin_executable(
                tmp_path,
                'env_echo_none.py',
                'import json, os, sys\n'
                'sys.stdout.buffer.write(json.dumps(dict(os.environ), sort_keys=True).encode("utf-8"))\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_local_script_transport(
                    env_override={'PATH': os.environ.get('PATH', ''), 'CLAUDE_CONFIG_DIR': '/host/leaked'}
                ),
            )
            code, out, _ = runner(['/local/claude'], '/local/d6', {'CLAUDE_CONFIG_DIR': '/mac/leaked'}, 10)
            self.assertEqual(code, 0)
            seen_env = json.loads(out.decode('utf-8'))
            self.assertNotIn('CLAUDE_CONFIG_DIR', seen_env)

    def test_invalid_config_dir_is_refused(self):
        for bad in ('', 'relative/dir', '/', '/srv/acct/', '/srv/../acct', '/srv/a\nb', 123):
            with self.subTest(bad=bad):
                with self.assertRaises(routes_base.RouteError) as ctx:
                    rrp.build_remote_runner(
                        host='host.example',
                        user='runner',
                        remote_executable='/usr/local/bin/claude',
                        remote_dir='/tmp/run',
                        expected_executable='/local/claude',
                        config_dir=bad,
                    )
                self.assertEqual(ctx.exception.code, rrp.REMOTE_TARGET_INVALID)

    def test_boot_id_frame_recorded_on_success_and_timeout(self):
        runner_ok = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/local/bin/claude',
            remote_dir='/tmp/run',
            expected_executable='/local/claude',
            transport=lambda argv, _s, _t: subprocess.CompletedProcess(
                argv, 0, b'LLMTOOL_RUN_V1:STARTED\nB boot-uuid-abc\nO 2\nokE 0\nX 0\n', b''
            ),
        )
        code, out, _ = runner_ok(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(code, 0)
        self.assertEqual(out, b'ok')
        self.assertEqual(runner_ok.last_boot_id, 'boot-uuid-abc')
        self.assertEqual(runner_ok.last_cleanup_status, 'CONFIRMED')

        def timeout_with_boot(argv, _s, _t):
            raise subprocess.TimeoutExpired(
                cmd=list(argv),
                timeout=10,
                output=b'LLMTOOL_RUN_V1:STARTED\nB boot-uuid-xyz\n',
            )

        runner_to = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/local/bin/claude',
            remote_dir='/tmp/run',
            expected_executable='/local/claude',
            transport=timeout_with_boot,
        )
        with self.assertRaises(routes_base.RouteError) as ctx:
            runner_to(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(runner_to.last_boot_id, 'boot-uuid-xyz')
        self.assertEqual(runner_to.last_cleanup_status, 'UNKNOWN')

        runner_bad = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable='/usr/local/bin/claude',
            remote_dir='/tmp/run',
            expected_executable='/local/claude',
            transport=lambda argv, _s, _t: subprocess.CompletedProcess(
                argv, 0, b'LLMTOOL_RUN_V1:STARTED\nB bad boot\nX 0\n', b''
            ),
        )
        with self.assertRaises(routes_base.RouteError) as ctx_bad:
            runner_bad(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx_bad.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertIsNone(runner_bad.last_boot_id)

    def test_launch_record_written_before_cli_and_removed_only_on_confirmed_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            launch_record = tmp_path / 'launch.json'
            observed_file = tmp_path / 'observed_launch.json'
            standin = _make_standin_executable(
                tmp_path,
                'check_launch_record.py',
                'import pathlib, sys\n'
                f'rec = pathlib.Path({str(launch_record)!r})\n'
                f'out = pathlib.Path({str(observed_file)!r})\n'
                'out.write_text(rec.read_text(encoding="utf-8"), encoding="utf-8")\n'
                'sys.stdout.buffer.write(b"ok\\n")\n',
            )

            def boot_id_transport(argv, script, timeout):
                with tempfile.TemporaryDirectory() as site_tmp:
                    site_dir = Path(site_tmp)
                    env = _prepare_standin_env(None, site_dir)
                    site_file = site_dir / 'sitecustomize.py'
                    existing_site = site_file.read_text(encoding='utf-8') if site_file.exists() else ''
                    site_file.write_text(
                        existing_site
                        + '\nimport builtins, io\n'
                        '_orig_open = builtins.open\n'
                        'def _patched_open(file, *args, **kwargs):\n'
                        '    if file == "/proc/sys/kernel/random/boot_id":\n'
                        '        return io.StringIO("boot-local-test-1\\n")\n'
                        '    return _orig_open(file, *args, **kwargs)\n'
                        'builtins.open = _patched_open\n',
                        encoding='utf-8',
                    )
                    existing_pp = env.get('PYTHONPATH', '')
                    if str(site_dir) not in existing_pp.split(os.pathsep):
                        env['PYTHONPATH'] = (
                            f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
                        )
                    proc = subprocess.Popen(
                        [sys.executable, '-'],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=env,
                        shell=False,
                    )
                    out, err = proc.communicate(input=script.encode('utf-8'), timeout=timeout)
                    return subprocess.CompletedProcess(
                        args=list(argv),
                        returncode=proc.returncode,
                        stdout=out,
                        stderr=err,
                    )

            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                launch_record_path=str(launch_record),
                transport=boot_id_transport,
            )
            code, out, _ = runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(code, 0)
            self.assertEqual(out, b'ok\n')
            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            self.assertEqual(
                json.loads(observed_file.read_text(encoding='utf-8')),
                {'decision': 'launch', 'boot_id': 'boot-local-test-1'},
            )
            self.assertTrue(launch_record.exists())
            term_record = Path(str(launch_record) + '.terminated')
            self.assertTrue(term_record.exists())
            self.assertEqual(
                json.loads(term_record.read_text(encoding='utf-8')),
                {'terminated': True, 'boot_id': 'boot-local-test-1'},
            )

    def test_launch_record_refuses_cli_start_when_boot_id_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            launch_record = tmp_path / 'launch.json'
            cli_marker = tmp_path / 'cli_ran'
            standin = _make_standin_executable(
                tmp_path,
                'must_not_run.py',
                f'open({str(cli_marker)!r}, "w", encoding="utf-8").write("ran")\n',
            )

            def no_boot_id_transport(argv, script, timeout):
                with tempfile.TemporaryDirectory() as site_tmp:
                    site_dir = Path(site_tmp)
                    env = _prepare_standin_env(None, site_dir)
                    site_file = site_dir / 'sitecustomize.py'
                    existing_site = site_file.read_text(encoding='utf-8') if site_file.exists() else ''
                    site_file.write_text(
                        existing_site
                        + '\nimport builtins\n'
                        '_orig_open = builtins.open\n'
                        'def _patched_open(file, *args, **kwargs):\n'
                        '    if file == "/proc/sys/kernel/random/boot_id":\n'
                        '        raise FileNotFoundError("no boot_id")\n'
                        '    return _orig_open(file, *args, **kwargs)\n'
                        'builtins.open = _patched_open\n',
                        encoding='utf-8',
                    )
                    existing_pp = env.get('PYTHONPATH', '')
                    if str(site_dir) not in existing_pp.split(os.pathsep):
                        env['PYTHONPATH'] = (
                            f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
                        )
                    proc = subprocess.Popen(
                        [sys.executable, '-'],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=env,
                        shell=False,
                    )
                    out, err = proc.communicate(input=script.encode('utf-8'), timeout=timeout)
                    return subprocess.CompletedProcess(
                        args=list(argv),
                        returncode=proc.returncode,
                        stdout=out,
                        stderr=err,
                    )

            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                launch_record_path=str(launch_record),
                transport=no_boot_id_transport,
            )
            with self.assertRaises(routes_base.RouteError) as ctx:
                runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_FAILED)
            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            self.assertFalse(cli_marker.exists())
            self.assertFalse(launch_record.exists())

    def test_missing_run_directory_refuses_cli_start_without_creating_dir_or_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            missing_dir = tmp_path / 'missing_work'
            launch_record = tmp_path / 'launch.json'
            cli_marker = tmp_path / 'cli_ran'
            standin = _make_standin_executable(
                tmp_path,
                'must_not_run_missing_dir.py',
                f'open({str(cli_marker)!r}, "w", encoding="utf-8").write("ran")\n',
            )
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(missing_dir),
                expected_executable='/local/claude',
                launch_record_path=str(launch_record),
                transport=_local_script_transport(),
            )
            with self.assertRaises(routes_base.RouteError) as ctx:
                runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_DIRECTORY_MISSING)
            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            self.assertFalse(cli_marker.exists())
            self.assertFalse(missing_dir.exists())
            self.assertFalse(launch_record.exists())

    def test_existing_cancel_decision_refuses_cli_start_and_preserves_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            launch_record = tmp_path / 'launch.json'
            launch_record.write_text(json.dumps({'decision': 'cancel'}), encoding='utf-8')
            cli_marker = tmp_path / 'cli_ran'
            standin = _make_standin_executable(
                tmp_path,
                'must_not_run_cancelled.py',
                f'open({str(cli_marker)!r}, "w", encoding="utf-8").write("ran")\n',
            )

            def boot_id_transport(argv, script, timeout):
                with tempfile.TemporaryDirectory() as site_tmp:
                    site_dir = Path(site_tmp)
                    env = _prepare_standin_env(None, site_dir)
                    site_file = site_dir / 'sitecustomize.py'
                    existing_site = site_file.read_text(encoding='utf-8') if site_file.exists() else ''
                    site_file.write_text(
                        existing_site
                        + '\nimport builtins, io\n'
                        '_orig_open = builtins.open\n'
                        'def _patched_open(file, *args, **kwargs):\n'
                        '    if file == "/proc/sys/kernel/random/boot_id":\n'
                        '        return io.StringIO("boot-local-test-1\\n")\n'
                        '    return _orig_open(file, *args, **kwargs)\n'
                        'builtins.open = _patched_open\n',
                        encoding='utf-8',
                    )
                    existing_pp = env.get('PYTHONPATH', '')
                    if str(site_dir) not in existing_pp.split(os.pathsep):
                        env['PYTHONPATH'] = (
                            f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
                        )
                    proc = subprocess.Popen(
                        [sys.executable, '-'],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=env,
                        shell=False,
                    )
                    out, err = proc.communicate(input=script.encode('utf-8'), timeout=timeout)
                    return subprocess.CompletedProcess(
                        args=list(argv),
                        returncode=proc.returncode,
                        stdout=out,
                        stderr=err,
                    )

            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                launch_record_path=str(launch_record),
                transport=boot_id_transport,
            )
            with self.assertRaises(routes_base.RouteError) as ctx:
                runner(['/local/claude'], '/local/d6', {}, 10)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_LAUNCH_DECISION_EXISTS)
            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            self.assertFalse(cli_marker.exists())
            self.assertEqual(json.loads(launch_record.read_text(encoding='utf-8')), {'decision': 'cancel'})
            self.assertFalse(Path(str(launch_record) + '.terminated').exists())


if __name__ == '__main__':
    unittest.main()
