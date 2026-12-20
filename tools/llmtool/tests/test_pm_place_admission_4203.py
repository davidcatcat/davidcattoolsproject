"""#4203: PM runtime place admission (local-only) for Claude and Codex PMs."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmtool import pm_runtime
from llmtool.errors import LLMToolError


class _FakeChild:
    def __init__(self):
        self.stdin = io.BytesIO()
        self.stdout = iter(())
        self.stderr = None

    def poll(self):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


class PmPlaceAdmissionTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.cwd = self.home / 'repo'
        self.cwd.mkdir()
        self.state = self.home / 'state'
        pm_runtime._ensure_state_dir(self.state)
        self.claude_dir = self.home / 'claude-pm'
        self.codex_dir = self.home / 'codex-pm'
        self.claude_dir.mkdir(mode=0o700)
        self.codex_dir.mkdir(mode=0o700)
        config = self.home / '.config' / 'llmtool' / 'config.yaml'
        config.parent.mkdir(parents=True)
        config.write_text(
            'accounts:\n'
            '  claude-pm:\n'
            '    kind: claude\n'
            f'    config_dir: {self.claude_dir}\n'
            '  codex-pm:\n'
            '    kind: codex\n'
            f'    config_dir: {self.codex_dir}\n'
            'roles:\n'
            '  pm:\n'
            '    account: claude-pm\n',
            encoding='utf-8',
        )
        self.environ = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin'}
        self.calls = []

    def _runner(self, argv, cwd, env):
        self.calls.append((argv, cwd, env))
        return _FakeChild()

    def _write_places(self, places=None):
        routes = {
            'claude': {'executable': '/bin/cli', 'signin': '/srv/claude'},
            'codex': {'executable': '/bin/cli', 'signin': '/srv/codex'},
        }
        if places is None:
            places = [
                {'id': 'desk', 'kind': 'local', 'capacity': 1, 'routes': routes},
                {'id': 'pool', 'kind': 'ssh', 'capacity': 2, 'routes': routes,
                 'host': 'build.example', 'user': 'runner', 'repo_path': '/srv/repo',
                 'python': '/usr/bin/python3'},
            ]
        path = self.home / '.config' / 'llmtool' / 'places.json'
        path.write_text(json.dumps({'places': places}), encoding='utf-8')
        path.chmod(0o600)
        return path

    def _write_deployment(self, data):
        path = self.home / '.config' / 'llmtool' / 'deployment.json'
        path.write_text(json.dumps(data), encoding='utf-8')
        path.chmod(0o600)
        return path

    def _prepare_binding(self, runtime_name):
        if runtime_name == 'codex':
            binding = pm_runtime.create_dedicated_pm(
                str(self.cwd), runtime='codex', account='codex-pm',
                state_root=self.state, environ=self.environ, home=str(self.home))
            return binding['native_session_id']
        binding = pm_runtime.create_dedicated_pm(
            str(self.cwd), runtime='claude-code', account='claude-pm',
            state_root=self.state, environ=self.environ, home=str(self.home))
        return binding['native_session_id']

    def _open_runtime(self, runtime_name, session_id):
        runtime = pm_runtime.PMRuntime(
            session_id, cwd=str(self.cwd), runtime=runtime_name,
            runner=self._runner, state_root=self.state, environ=self.environ)
        with patch.object(pm_runtime.subprocess, 'check_output', return_value=b''):
            runtime.open()
        self.addCleanup(runtime.close, 0)
        return runtime

    def _state_snapshot(self):
        return {
            path.name: path.read_bytes()
            for path in sorted(self.state.iterdir())
            if path.is_file()
        }

    def test_absent_and_local_deployment_settings_open_both_runtimes(self):
        for label, setup in (
            ('absent', lambda: None),
            ('explicit_local', lambda: (
                self._write_places(),
                self._write_deployment({'roles': {'pm': {'places': ['desk']}}}),
            )),
            ('omitted_pm_defaults_to_local', lambda: (
                self._write_places(),
                self._write_deployment({'roles': {}}),
            )),
        ):
            for runtime_name in ('claude-code', 'codex'):
                with self.subTest(label=label, runtime=runtime_name):
                    dep = self.home / '.config' / 'llmtool' / 'deployment.json'
                    places = self.home / '.config' / 'llmtool' / 'places.json'
                    dep.unlink(missing_ok=True)
                    places.unlink(missing_ok=True)
                    setup()
                    self.calls.clear()
                    session_id = self._prepare_binding(runtime_name)
                    runtime = self._open_runtime(runtime_name, session_id)
                    if runtime_name == 'claude-code':
                        self.assertEqual(len(self.calls), 1)
                    else:
                        self.assertIsNotNone(runtime._codex_driver)
                        self.assertEqual(self.calls, [])
                    runtime.close(timeout=0)

    def test_non_local_pm_place_refuses_both_runtimes_without_process_or_state_writes(self):
        self._write_places()
        for roles in (
            {'pm': {'places': ['pool']}},
            {'pm': {'places': ['desk'], 'overflow': 'pool'}},
        ):
            self._write_deployment({'roles': roles})
            for runtime_name in ('claude-code', 'codex'):
                with self.subTest(roles=roles, runtime=runtime_name):
                    self.calls.clear()
                    session_id = self._prepare_binding(runtime_name)
                    before = self._state_snapshot()
                    with patch.object(pm_runtime.subprocess, 'Popen',
                                      side_effect=AssertionError('Popen must not run')):
                        with self.assertRaises(LLMToolError) as raised:
                            self._open_runtime(runtime_name, session_id)
                    self.assertEqual(raised.exception.pm_runtime_code,
                                     pm_runtime.PM_PLACE_NOT_ALLOWED)
                    self.assertEqual(self.calls, [])
                    self.assertEqual(self._state_snapshot(), before)
                    self.assertFalse((self.state / f'pm-{session_id}.lock').exists())
                    self.assertFalse((self.state / f'pm-{session_id}.history.json').exists())

    def test_invalid_deployment_setting_refuses_with_reader_code_and_starts_nothing(self):
        cases = []
        # 1. Malformed JSON
        cases.append(('bad_json', lambda: (
            self._write_places(),
            (self.home / '.config' / 'llmtool' / 'deployment.json').write_text('{', encoding='utf-8'),
            (self.home / '.config' / 'llmtool' / 'deployment.json').chmod(0o600),
        ), 'DEPLOYMENT_JSON_INVALID'))
        # 2. Invalid file mode
        cases.append(('bad_mode', lambda: (
            self._write_places(),
            self._write_deployment({'roles': {'pm': {'places': ['desk']}}}).chmod(0o644),
        ), 'DEPLOYMENT_MODE_INVALID'))
        # 3. Missing places.json
        cases.append(('missing_places', lambda: (
            (self.home / '.config' / 'llmtool' / 'places.json').unlink(missing_ok=True),
            self._write_deployment({'roles': {'pm': {'places': ['desk']}}}),
        ), 'PLACE_CATALOGUE_ABSENT'))
        # 4. Unknown place
        cases.append(('unknown_place', lambda: (
            self._write_places(),
            self._write_deployment({'roles': {'pm': {'places': ['missing']}}}),
        ), 'DEPLOYMENT_UNKNOWN_PLACE'))
        # 5. Omitted pm with ambiguous local places
        routes = {'claude': {'executable': '/bin/cli', 'signin': '/srv/claude'}}
        cases.append(('unresolved_local', lambda: (
            self._write_places([
                {'id': 'desk-a', 'kind': 'local', 'capacity': 1, 'routes': routes},
                {'id': 'desk-b', 'kind': 'local', 'capacity': 1, 'routes': routes},
            ]),
            self._write_deployment({'roles': {}}),
        ), 'DEPLOYMENT_LOCAL_UNRESOLVED'))

        for label, setup, expected_code in cases:
            for runtime_name in ('claude-code', 'codex'):
                with self.subTest(label=label, runtime=runtime_name):
                    self.calls.clear()
                    session_id = self._prepare_binding(runtime_name)
                    before = self._state_snapshot()
                    setup()
                    with self.assertRaises(LLMToolError) as raised:
                        self._open_runtime(runtime_name, session_id)
                    self.assertEqual(raised.exception.pm_runtime_code, expected_code)
                    self.assertEqual(self.calls, [])
                    self.assertEqual(self._state_snapshot(), before)


if __name__ == '__main__':
    unittest.main()
