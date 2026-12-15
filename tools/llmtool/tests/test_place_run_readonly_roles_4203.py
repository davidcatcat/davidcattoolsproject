"""Exercise the five foreground launchers through the real local executor."""
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from llmtool import developer_routes, high_debug, place_run, review_dispatch
from llmtool.errors import LLMToolError


class ReadOnlyRoleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.records = []
        run = place_run.run

        def observe(request, executor):
            record = run(request, executor)
            self.records.append((request, record))
            return record

        for watcher in (patch.object(place_run, 'run', side_effect=observe),
                        patch.object(developer_routes, 'role_timeout', return_value=1234)):
            watcher.start()
            self.addCleanup(watcher.stop)

    def check_record(self, role, process, error, **bounds):
        (request, record), = self.records
        self.assertEqual(request.role, role)
        self.assertEqual(request.route, role.split('-')[0])
        self.assertEqual(request.write_paths, ())
        self.assertEqual(request.d6_root, self.root)
        self.assertEqual(record['role'], role)
        self.assertEqual(record['executor'], place_run.EXECUTOR_LOCAL)
        self.assertEqual(record['bounds'], dict(wall_seconds=1234, **bounds))
        self.assertEqual(record['launch_state'], place_run.LAUNCHED)
        self.assertIs(record['error'], error)
        process.assert_called_once()
        self.assertEqual(process.call_args.kwargs['timeout'], 1234)

    def check_debug(self, launch, role, **kwargs):
        error = subprocess.TimeoutExpired('diagnose', 1234)
        with patch.object(high_debug.subprocess, 'run', side_effect=error) as process:
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                launch(prompt='diagnose', cwd=self.root, output_path='report.md', **kwargs)
        self.assertIs(caught.exception, error)
        bounds = {'stderr_bytes': 65536}
        if role == 'claude-debug':
            bounds['stdout_bytes'] = 1024 * 1024
        self.check_record(role, process, error, **bounds)

    def test_codex_debug(self):
        self.check_debug(high_debug._run_codex, 'codex-debug')

    def test_claude_debug(self):
        self.check_debug(high_debug._run_claude, 'claude-debug', config_dir=self.root)

    def review(self, launch, role, **kwargs):
        error = subprocess.TimeoutExpired('review', 1234, output=b'')
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/provider'), \
             patch.object(review_dispatch.subprocess, 'run', side_effect=error) as process:
            with self.assertRaises(LLMToolError) as caught:
                launch(reviewer_root=self.root, prompt='review', task={}, head='a' * 40,
                       version=1, model=None, **kwargs)
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_TIMEOUT')
        bounds = {}
        if role == 'codex-reviewer':
            bounds['stdout_bytes'] = 16 * 1024 * 1024
        elif role == 'agy-reviewer':
            bounds.update(prompt_bytes=128 * 1024, stdout_bytes=1024 * 1024)
        self.check_record(role, process, error, **bounds)

    def test_codex_reviewer(self):
        self.review(review_dispatch._dispatch_codex, 'codex-reviewer')

    def test_agy_reviewer(self):
        self.review(review_dispatch._dispatch_agy, 'agy-reviewer')

    def test_claude_security_reviewer(self):
        self.review(review_dispatch._dispatch_claude_security, 'claude-reviewer',
                    effort='high', config_dir=self.root)
