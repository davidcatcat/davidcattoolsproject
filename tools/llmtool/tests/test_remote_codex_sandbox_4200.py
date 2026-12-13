"""#4200: a remote runner may be built for a Codex CLI in the same host sandbox.

No SSH, network or host access happens: the host script runs locally with a
recording stand-in sandbox tool, so the built plan is pinned exactly (as the
AGY kind's test pins its own). Every file lives in a temporary directory; no
credential-shaped data is used.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import test_remote_launch_state_3897 as sbx
from llmtool import remote_run_process as rrp
from llmtool.developer_routes.base import RouteError

CODEX_PROMPT = 'codex-task-prompt-4200'
CODEX_ARGS = ['exec', '--json', '--skip-git-repo-check', '-']


def _make_codex_cli(directory: Path, marker: Path) -> Path:
    """A stand-in Codex CLI: records its arguments, CODEX_HOME and its input."""
    directory.mkdir(parents=True, exist_ok=True)
    cli = directory / 'codex'
    cli.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'data = {\n'
        '    "argv": sys.argv[1:],\n'
        '    "cwd": os.getcwd(),\n'
        '    "codex_home": os.environ.get("CODEX_HOME"),\n'
        '    "stdin": sys.stdin.read(),\n'
        '}\n'
        f'open({str(marker)!r}, "w", encoding="utf-8").write(json.dumps(data))\n'
        'sys.stdout.write(json.dumps({"type": "done"}) + "\\n")\n',
        encoding='utf-8',
    )
    cli.chmod(0o755)
    return cli


def _payload(script: str) -> dict:
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        raise AssertionError('transport must not be called')


class _CodexCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.run_dir = self.tmp / 'host' / 'llmtool-run-dir.4200' / 'files'
        self.run_dir.mkdir(parents=True)
        self.codex_home = self.tmp / 'codex-home'
        self.codex_home.mkdir()
        self.marker = self.tmp / 'codex_report.json'
        self.log = self.tmp / 'sandbox_calls.jsonl'
        tools = self.tmp / 'tools'
        tools.mkdir()
        self.tool = sbx._make_sandbox_tool(tools, log_path=self.log)
        self.cli = _make_codex_cli(self.tmp / 'install', self.marker)
        self.scripts = []

    def _transport(self, argv, script, timeout):
        self.scripts.append(script)
        return sbx._run_host_script_locally(argv, script, timeout)

    def _runner(self, **overrides):
        kwargs = {
            'host': 'codex-host.example',
            'user': 'runner',
            'remote_executable': str(self.cli),
            'remote_dir': str(self.run_dir),
            'expected_executable': '/local/codex',
            'codex_home': str(self.codex_home),
            'prompt': CODEX_PROMPT,
            'sandbox_executable': str(self.tool),
            'transport': self._transport,
        }
        kwargs.update(overrides)
        return rrp.build_remote_runner(**kwargs)


class CodexRunTests(_CodexCase):
    """Acceptance 1: fixed Codex home path, prompt on standard input."""

    def test_codex_run_binds_home_at_fixed_path_and_reads_prompt_on_input(self):
        runner = self._runner(max_stdout_bytes=4096, max_stderr_bytes=2048)
        code, out, err = runner(['/local/codex', *CODEX_ARGS], '/local/d6', {}, 30)

        self.assertEqual((code, err), (0, b''))
        self.assertEqual(json.loads(out.decode('utf-8')), {'type': 'done'})
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        report = json.loads(self.marker.read_text(encoding='utf-8'))
        self.assertEqual(report['argv'], CODEX_ARGS)
        self.assertEqual(report['stdin'], CODEX_PROMPT)
        self.assertEqual(report['codex_home'], rrp.SANDBOX_CODEX_HOME)
        self.assertEqual(
            os.path.realpath(report['cwd']), os.path.realpath(self.run_dir))

        # Host payload: the Codex home as named, the prompt for the input,
        # the caller's own stream bounds, and no other kind's values.
        payload = _payload(self.scripts[0])
        self.assertEqual(payload['codex_home'], str(self.codex_home))
        self.assertEqual(base64.b64decode(payload['stdin_b64']),
                         CODEX_PROMPT.encode('utf-8'))
        self.assertEqual(payload['args'], CODEX_ARGS)
        self.assertEqual(
            (payload['max_stdout_bytes'], payload['max_stderr_bytes']),
            (4096, 2048))
        for name in ('config_dir', 'claude_stream', 'opencode_data_dir',
                     'opencode_settings_b64', 'agy_data_dir', 'agy_log_path',
                     'max_log_bytes'):
            self.assertNotIn(name, payload)

        # Bind plan: the same probe then run; only the run directory and the
        # Codex home are writable, the home only at the fixed sandbox path.
        calls = sbx._read_log(self.log)
        self.assertEqual(len(calls), 2)
        self.assertIn(calls[0]['argv'][-1], ('/usr/bin/true', '/bin/true'))
        options, binds, command = sbx._split_sandbox_argv(calls[-1]['argv'])
        run_real = os.path.realpath(self.run_dir)
        codex_real = os.path.realpath(self.codex_home)
        self.assertEqual(
            [(opt, src, dest) for opt, src, dest in binds
             if opt in ('--bind', '--bind-try')],
            [('--bind', run_real, run_real),
             ('--bind', codex_real, rrp.SANDBOX_CODEX_HOME)],
        )
        self.assertNotIn(codex_real, [dest for _o, _s, dest in binds])
        self.assertEqual(options[options.index('--tmpfs') + 1], '/tmp')
        launch_env = json.loads(command[6])
        self.assertEqual(launch_env.get('CODEX_HOME'), rrp.SANDBOX_CODEX_HOME)
        self.assertLessEqual(
            set(launch_env), set(rrp.FIXED_HOST_ENV_NAMES) | {'CODEX_HOME'})
        self.assertEqual(command[4], rrp.SANDBOX_LAUNCH_STEP)
        self.assertEqual(command[7:], [os.path.realpath(self.cli), *CODEX_ARGS])
        self.assertEqual(os.listdir(self.codex_home), [])


class CodexExclusiveTests(_CodexCase):
    """Acceptance 2: the Codex kind with another kind is refused before the host."""

    def test_codex_with_another_kind_or_without_prompt_is_refused(self):
        other = self.tmp / 'other'
        cases = (
            {'config_dir': str(other)},
            {'opencode_data_dir': str(other / 'opencode')},
            {'opencode_settings': {'model': 'opencode/test-free'}},
            {'opencode_data_dir': str(other / 'opencode'),
             'opencode_settings': {'model': 'opencode/test-free'}},
            {'agy_data_dir': str(other)},
            {'prompt': None},
        )
        for overrides in cases:
            with self.subTest(overrides=sorted(overrides)):
                calls = _Recorder()
                with self.assertRaises(RouteError) as ctx:
                    self._runner(transport=calls, **overrides)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_RUN_INVALID)
                self.assertEqual(calls.calls, [])
        self.assertEqual(sbx._read_log(self.log), [])


class CodexUnsafeHomeTests(_CodexCase):
    """Acceptance 3: an unsafe Codex home is refused as the other kinds' are."""

    def test_relative_or_control_character_home_is_refused_when_built(self):
        for value in ('relative/codex', '/srv/co\ndex', '/', '/srv/codex/'):
            with self.subTest(value=value):
                with self.assertRaises(RouteError) as ctx:
                    self._runner(codex_home=value, transport=_Recorder())
                self.assertEqual(ctx.exception.code, rrp.REMOTE_TARGET_INVALID)

    def test_home_in_the_run_directory_is_refused_by_the_host_plan(self):
        inside = self.run_dir / 'codex'
        inside.mkdir()
        named_inside = self.run_dir / 'codex-link'
        named_inside.symlink_to(self.codex_home)
        holds_run = self.tmp / 'host'
        for value in (inside, named_inside, holds_run):
            with self.subTest(value=value.name):
                runner = self._runner(codex_home=str(value))
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/codex', *CODEX_ARGS], '/local/d6', {}, 30)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_SANDBOX_REFUSED)
                self.assertEqual(runner.last_launch_state,
                                 rrp.LAUNCH_STATE_NOT_LAUNCHED)
                self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
                # Refused before the probe: the sandbox tool never ran.
                self.assertEqual(sbx._read_log(self.log), [])
                self.assertFalse(self.marker.exists())


if __name__ == '__main__':
    unittest.main()
