"""Tests for the platform component in `llmtool doctor --json` (issue #3094)."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from llmtool import cli, doctor


class DoctorPlatformTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / 'home'
        self.project = self.base / 'project'
        self.state = self.base / 'state'
        self.home.mkdir()
        self.project.mkdir()
        config_path = self.home / '.config/llmtool/config.yaml'
        config_path.parent.mkdir(parents=True)
        config_path.write_text(
            'providers:\n  default:\n    type: codex-cli\n',
            encoding='utf-8',
        )

    def component(self, system, machine):
        with patch.object(doctor.platform, 'system', return_value=system), \
                patch.object(doctor.platform, 'machine', return_value=machine):
            return doctor._check_platform()

    def invoke_json(self):
        out = io.StringIO()
        err = io.StringIO()
        env = {'LLMTOOL_HOME': str(self.state)}
        with patch('llmtool.config.Path.home', return_value=self.home), \
                patch('llmtool.config.Path.cwd', return_value=self.project), \
                patch.dict(os.environ, env, clear=True), \
                redirect_stdout(out), redirect_stderr(err):
            status = cli.main(['doctor', '--json'])
        self.assertEqual((status, err.getvalue()), (0, ''))
        return json.loads(out.getvalue())

    def test_macos_is_a_targeted_platform(self):
        result = self.component('Darwin', 'arm64')
        self.assertEqual(
            (result['name'], result['code'], result['status']),
            ('platform', 'PLATFORM_SUPPORTED', 'PASS'),
        )
        self.assertEqual(result['details'], {'os': 'Darwin', 'machine': 'arm64'})

    def test_linux_is_a_targeted_platform(self):
        result = self.component('Linux', 'x86_64')
        self.assertEqual(
            (result['name'], result['code'], result['status']),
            ('platform', 'PLATFORM_SUPPORTED', 'PASS'),
        )
        self.assertEqual(result['details'], {'os': 'Linux', 'machine': 'x86_64'})

    def test_other_operating_system_is_a_failing_component(self):
        result = self.component('Windows', 'AMD64')
        self.assertEqual(
            (result['name'], result['code'], result['status']),
            ('platform', 'PLATFORM_UNSUPPORTED', 'FAIL'),
        )
        self.assertEqual(result['details'], {'os': 'Windows', 'machine': 'AMD64'})
        serialized = json.dumps(result).lower()
        self.assertNotIn('verified', serialized)
        self.assertNotIn('certified', serialized)

    def test_unusual_architecture_is_reported_as_observed(self):
        result = self.component('Linux', 'riscv64-unknown')
        self.assertEqual(
            (result['code'], result['status']),
            ('PLATFORM_SUPPORTED', 'PASS'),
        )
        self.assertEqual(result['details']['machine'], 'riscv64-unknown')
        serialized = json.dumps(result).lower()
        self.assertNotIn('verified', serialized)
        self.assertNotIn('certified', serialized)

    def test_json_report_carries_the_platform_component_and_counts(self):
        with patch.object(doctor.platform, 'system', return_value='Linux'), \
                patch.object(doctor.platform, 'machine', return_value='aarch64'):
            payload = self.invoke_json()
        by_name = {item['name']: item for item in payload['components']}
        self.assertIn('platform', by_name)
        self.assertEqual(
            (by_name['platform']['code'], by_name['platform']['status']),
            ('PLATFORM_SUPPORTED', 'PASS'),
        )
        self.assertEqual(
            by_name['platform']['details'],
            {'os': 'Linux', 'machine': 'aarch64'},
        )
        self.assertEqual(sum(payload['summary'].values()), len(payload['components']))

    def test_json_report_counts_an_unsupported_platform_as_a_failure(self):
        with patch.object(doctor.platform, 'system', return_value='Windows'), \
                patch.object(doctor.platform, 'machine', return_value='AMD64'):
            payload = self.invoke_json()
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(by_name['platform']['status'], 'FAIL')
        self.assertEqual(by_name['platform']['code'], 'PLATFORM_UNSUPPORTED')
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertGreaterEqual(payload['summary']['fail'], 1)
        self.assertEqual(sum(payload['summary'].values()), len(payload['components']))


if __name__ == '__main__':
    unittest.main()
