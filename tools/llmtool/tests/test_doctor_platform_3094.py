"""Tests for the platform component of `llmtool doctor --json` (issue #3094)."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import cli, doctor


class DoctorPlatformComponentTests(unittest.TestCase):
    def check(self, system, machine):
        with patch.object(doctor.sys, 'platform', system), \
                patch.object(doctor.os, 'uname',
                             return_value=SimpleNamespace(machine=machine), create=True), \
                patch.object(doctor.platform, 'machine', return_value=machine):
            return doctor._check_platform()

    def assert_targeted(self, result, family, machine):
        self.assertEqual(result, {
            'name': 'platform',
            'code': 'PLATFORM_TARGETED',
            'status': 'PASS',
            'details': {'os_family': family, 'architecture': machine},
        })
        serialized = json.dumps(result)
        self.assertNotIn('verified', serialized)
        self.assertNotIn('certified', serialized)

    def test_macos_is_a_targeted_platform(self):
        self.assert_targeted(self.check('darwin', 'arm64'), 'macOS', 'arm64')

    def test_linux_is_a_targeted_platform(self):
        self.assert_targeted(self.check('linux', 'x86_64'), 'Linux', 'x86_64')

    def test_unusual_architecture_is_reported_as_observed(self):
        self.assert_targeted(self.check('linux', 'mips64'), 'Linux', 'mips64')

    def test_windows_is_an_unsupported_platform(self):
        result = self.check('win32', 'AMD64')
        self.assertEqual(result, {
            'name': 'platform',
            'code': 'PLATFORM_UNSUPPORTED',
            'status': 'FAIL',
            'details': {'os_family': 'Windows', 'architecture': 'AMD64'},
        })
        self.assertNotIn('verified', json.dumps(result))
        self.assertNotIn('certified', json.dumps(result))

    def test_json_report_carries_platform_and_counts(self):
        targeted = self.check('darwin', 'arm64')
        unsupported = self.check('win32', 'AMD64')
        passing = [
            doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
            targeted,
            doctor._component('gh', 'GH_CLI_MISSING', 'SKIPPED'),
        ]
        with patch.object(doctor, 'doctor_output', return_value=('', False, 'ready')), \
                patch.object(doctor, 'collect_doctor_components', return_value=passing):
            text, degraded, overall, any_fail, store_error = doctor._doctor_json_report()
        payload = json.loads(text)
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(by_name['platform'], targeted)
        self.assertEqual(payload['summary'],
                         {'pass': 2, 'fail': 0, 'not_run': 0, 'skipped': 1})
        self.assertEqual(payload['overall'], 'ready')
        self.assertFalse(degraded)
        self.assertFalse(any_fail)
        self.assertFalse(store_error)

        failing = [
            doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
            unsupported,
        ]
        with patch.object(doctor, 'doctor_output', return_value=('', False, 'ready')), \
                patch.object(doctor, 'collect_doctor_components', return_value=failing):
            text, degraded, overall, any_fail, store_error = doctor._doctor_json_report()
        payload = json.loads(text)
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(by_name['platform'], unsupported)
        self.assertEqual(payload['summary'],
                         {'pass': 1, 'fail': 1, 'not_run': 0, 'skipped': 0})
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertFalse(degraded)
        self.assertTrue(any_fail)
        self.assertFalse(store_error)

    @staticmethod
    def tree(root):
        result = {}
        for item in [root, *root.rglob('*')]:
            info = item.lstat()
            raw = item.read_bytes() if item.is_file() else None
            result[str(item.relative_to(root))] = (
                info.st_mode, info.st_size, info.st_mtime_ns, raw,
            )
        return result

    def test_json_run_with_platform_component_writes_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            user = base / 'user'
            project = base / 'project'
            state = base / 'state'
            project.mkdir()
            config_path = user / '.config' / 'llmtool' / 'config.yaml'
            config_path.parent.mkdir(parents=True)
            config_path.write_text(
                'providers:\n  default:\n    type: codex-cli\n', encoding='utf-8')
            before = self.tree(base)
            components = [
                doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
                self.check('linux', 'x86_64'),
            ]
            out = io.StringIO()
            err = io.StringIO()
            with patch('llmtool.config.Path.home', return_value=user), \
                    patch('llmtool.config.Path.cwd', return_value=project), \
                    patch('llmtool.doctor.Path.home', return_value=user), \
                    patch.dict(os.environ, {'LLMTOOL_HOME': str(state)}, clear=True), \
                    patch.object(doctor, 'collect_doctor_components',
                                 return_value=components), \
                    redirect_stdout(out), redirect_stderr(err):
                status = cli.main(['doctor', '--json'])
            self.assertEqual((status, err.getvalue()), (0, ''))
            payload = json.loads(out.getvalue())
            self.assertIn('platform',
                          {item['name'] for item in payload['components']})
            self.assertEqual(self.tree(base), before)
            self.assertFalse((base / '.local').exists())


if __name__ == '__main__':
    unittest.main()
