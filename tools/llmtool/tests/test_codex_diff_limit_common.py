"""Tests for the Codex route's common post-run cumulative diff limit."""

import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from llmtool import codex_direct_developer, opencode_direct_developer, place_run
from llmtool import task_completion, task_submission_cli
from llmtool.developer_routes import base as route_base
from llmtool.task_store import TaskStore
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture
import worker_policy_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


class CodexDiffLimitCommonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='codex-diff-limit-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.repo = self.base / 'repo'
        self.workspace_root = self.base / 'workspaces'
        self.workspace_root.mkdir()
        self.root = self.workspace_root / 'executor-task-1'
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.store = TaskStore(self.base / 'tasks')
        worker_policy_fixture.install(self, {'codex-developer': 'ALLOWED'})
        self._registered_worktree()

    def _git(self, *args, cwd=None):
        return subprocess.run(
            ['/usr/bin/git', *args],
            cwd=cwd or self.root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    @staticmethod
    def _completion_git(root, args, *, limit=1024 * 1024, allow_exit_1=False,
                        return_exit_code=False):
        env = {
            'PATH': '/usr/bin:/bin',
            'LC_ALL': 'C',
            'HOME': os.environ['HOME'],
            'TMPDIR': os.environ.get('TMPDIR') or tempfile.gettempdir(),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': '/dev/null',
            'GIT_ATTR_NOSYSTEM': '1',
            'GIT_OPTIONAL_LOCKS': '0',
            'GIT_NO_LAZY_FETCH': '1',
            'GIT_TERMINAL_PROMPT': '0',
            'GIT_PAGER': 'cat',
            'PAGER': 'cat',
            'GIT_LITERAL_PATHSPECS': '1',
        }
        safe = (
            '-c', 'core.fsmonitor=false',
            '-c', 'core.hooksPath=/dev/null',
            '-c', 'core.untrackedCache=false',
            '-c', 'core.attributesFile=/dev/null',
            '-c', 'core.pager=cat',
            '-c', 'color.ui=false',
            '-c', 'protocol.allow=never',
        )
        process = subprocess.run(
            ['/usr/bin/git', '--no-pager', *safe, *args],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        allowed_codes = (0, 1) if allow_exit_1 else (0,)
        if process.returncode not in allowed_codes or process.stderr or len(process.stdout) > limit:
            raise AssertionError('fixture Git read failed')
        return (process.stdout, process.returncode) if return_exit_code else process.stdout

    def _registered_worktree(self):
        self.repo.mkdir()
        self._git('init', '-b', 'main', cwd=self.repo)
        self._git('config', 'user.name', 'Fixture', cwd=self.repo)
        self._git('config', 'user.email', 'fixture@example.invalid', cwd=self.repo)
        (self.repo / 'src.py').write_text('VALUE = 1\n', encoding='utf-8')
        (self.repo / '.gitignore').write_text('*.pyc\n__pycache__/\n', encoding='utf-8')
        llmtool = self.repo / 'tools' / 'llmtool'
        llmtool.mkdir(parents=True)
        (llmtool / '.gitignore').write_text(
            '*.pyc\n/.venv/\n/.d6-bootstrap-report.json\n', encoding='utf-8'
        )
        report = {
            'result': 'PASS',
            'task_id': 'executor-task-1',
            'root_realpath': str(self.root),
            'head_sha': None,
            'tooling_sha': None,
            'cache_fingerprint': 'cpython3.13-darwin-arm64-012345abcdef',
        }
        (llmtool / '.d6-bootstrap-report.json').write_text('{}\n', encoding='utf-8')
        self._git('add', '.gitignore', 'src.py', 'tools/llmtool/.gitignore', cwd=self.repo)
        self._git('commit', '-m', 'fixture base', cwd=self.repo)
        self.source_sha = self._git('rev-parse', 'HEAD', cwd=self.repo)
        self._git('worktree', 'add', '-b', 'feat/codex-diff-limit', str(self.root),
                  self.source_sha, cwd=self.repo)
        os.chmod(self.root, 0o700)
        report.update(head_sha=self.source_sha, tooling_sha=self.source_sha)
        report_bytes = (json.dumps(report, sort_keys=True, separators=(',', ':')) + '\n').encode()
        report_path = self.root / 'tools' / 'llmtool' / '.d6-bootstrap-report.json'
        report_path.write_bytes(report_bytes)
        report_path.chmod(0o600)
        common_dir = str((self.repo / '.git').resolve())
        registry_dir = Path(common_dir) / 'llmtool-worktrees'
        registry_dir.mkdir(mode=0o700)
        (registry_dir / '.lifecycle.lock').touch(mode=0o600)
        root_stat = self.root.stat()
        registry = {
            'schema_version': 1,
            'task_id': 'executor-task-1',
            'trusted_agent_id': 'executor-agent',
            'session_ref': 'executor-session',
            'root_realpath': str(self.root),
            'physical_identity': {
                'device': root_stat.st_dev,
                'inode': root_stat.st_ino,
                'uid': root_stat.st_uid,
                'mode': '0o700',
            },
            'git_common_dir': common_dir,
            'branch': 'feat/codex-diff-limit',
            'base_sha': self.source_sha,
            'head_sha': self.source_sha,
            'state': 'ACTIVE',
            'lock_state': 'LOCKED',
            'native_session_id': 'executor-native',
            'env2_approved_tooling_sha': self.source_sha,
            'env2_pass_marker': {
                'schema_version': 1,
                'result': 'PASS',
                'task_id': 'executor-task-1',
                'root_realpath': str(self.root),
                'submitted_head_sha': self.source_sha,
                'current_head_sha': self.source_sha,
                'environment_fingerprint': report['cache_fingerprint'],
                'tooling_sha': self.source_sha,
                'report_sha256': hashlib.sha256(report_bytes).hexdigest(),
            },
        }
        record = registry_dir / 'executor-task-1.json'
        record.write_text(json.dumps(registry), encoding='utf-8')
        record.chmod(0o600)
        self.common_dir = common_dir

    def _task(self):
        response = json.dumps(
            {
                'schema_version': 1,
                'summary': 'PM bounded task.',
                'developer_assignment': {
                    'route': 'codex',
                    'risk': 'LOW',
                    'goal': 'Edit src.py.',
                    'acceptance': ['src.py is changed'],
                },
            },
            separators=(',', ':'),
        )
        return task_submission_cli.run_task_record_pm(
            Namespace(pm_session_id=None, pm_runtime=None, pm_cwd=None),
            store=self.store,
            input_stream=io.StringIO(
                json.dumps({'request': 'Codex diff limit task', 'response': response},
                           separators=(',', ':'))
            ),
            return_record=True,
        )

    def _fake_codex(self, payload_size=70000):
        final = {
            'status': 'DONE',
            'summary': 'updated',
            'tests': [],
            'self_review': 'checked',
            'blocked_reason': None,
        }
        events = '\n'.join((
            json.dumps({'type': 'thread.started',
                        'thread_id': '12345678-1234-4234-8234-123456789abc'}),
            json.dumps({'type': 'item.completed',
                        'item': {'type': 'agent_message', 'text': json.dumps(final)}}),
            json.dumps({'type': 'turn.completed',
                        'usage': {'input_tokens': 2, 'output_tokens': 3}}),
            '',
        ))
        script = self.bin / 'codex'
        source_path = str(self.root / 'src.py')
        script_body = (
            '#!' + os.sys.executable + '\n'
            'from pathlib import Path\n'
            'import sys\n'
            f'Path({source_path!r}).write_text("VALUE = 2\\n" + ("x" * {payload_size}))\n'
            f'sys.stdout.write({events!r})\n'
            'sys.stdout.flush()\n'
        )
        script.write_text(script_body, encoding='utf-8')
        script.chmod(0o700)

    def test_codex_diff_limit_matches_common_limit_and_place_run_accepts_it(self):
        limit = task_submission_cli._CODEX_DIFF_LIMIT
        self.assertEqual(limit, route_base.HARD_MAX_DIFF_BYTES)
        self.assertEqual(limit, opencode_direct_developer.MAX_DIFF_BYTES)
        self.assertEqual(limit, task_submission_cli.RESPONSE_LIMIT)

        seen_limits = []

        def run_fn(_prompt, limits, launched):
            launched()
            seen_limits.append(dict(limits))
            return 'ok'

        record = place_run.run(
            place_run.RunRequest(
                role='codex-developer',
                route='codex',
                d6_root=self.root,
                head_sha=self.source_sha,
                ref='feat/codex-diff-limit',
                write_paths=['src.py'],
                prompt='bounded prompt',
                bounds={
                    'wall_seconds': 600,
                    'prompt_bytes': codex_direct_developer.MAX_PROMPT_BYTES,
                    'stdout_bytes': codex_direct_developer.MAX_OUTPUT_BYTES,
                    'stderr_bytes': codex_direct_developer.MAX_STDERR_BYTES,
                    'changed_entries': 1024,
                    'changed_bytes': limit,
                },
            ),
            place_run.DirectLocalExecutor(run_fn, error_code=lambda _exc: 'ERR'),
        )
        self.assertTrue(record['ok'])
        self.assertEqual(record['code'], place_run.PLACE_RUN_ACCEPTED)
        self.assertEqual(record['bounds']['changed_bytes'], limit)
        self.assertEqual(seen_limits[0]['changed_bytes'], limit)

    def test_cumulative_diff_over_64kb_and_under_common_limit_passes_and_runs_checks(self):
        task = self._task()
        self._fake_codex(payload_size=70000)
        args = Namespace(
            task_id=task['task_id'],
            selection_source='PM',
            acceptance=['src.py is changed'],
            executor_task='executor-task-1',
            read_path=['src.py'],
            write_path=['src.py'],
            egress_basis='approved bounded fixture',
            mode='direct',
            provider='codex',
            background=False,
        )
        observed_bounds = []
        real_place_run = place_run.run

        def spy_place_run(request, executor):
            observed_bounds.append(dict(request.bounds))
            return real_place_run(request, executor)

        original_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.dict(os.environ, {'PATH': str(self.bin) + os.pathsep + os.environ['PATH']}), \
                    patch('llmtool.task_submission_cli._codex_developer_profile',
                          return_value=({'model': 'gpt-6-luna'}, 'high')), \
                    patch('llmtool.task_submission_cli.codex_direct_timeout', return_value=600), \
                    patch('llmtool.task_submission_cli._bootstrap_registered_d6'), \
                    patch('llmtool.codex_direct_developer.worker_dispatch.authorize_dispatch'), \
                    patch.object(task_completion, '_git', side_effect=self._completion_git), \
                    patch('llmtool.place_run.run', side_effect=spy_place_run), \
                    patch('llmtool.task_submission_cli.run_task_direct_result_event',
                          return_value=0) as callback, \
                    redirect_stdout(io.StringIO()):
                result = task_submission_cli.run_task_codex_delegate(args, store=self.store)
        finally:
            os.chdir(original_cwd)

        saved = self.store.get(task['task_id'])
        developer = saved['developer']
        self.assertEqual(result, 0)
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertIsNone(developer['error_code'])
        self.assertGreater(len(developer['artifact'].encode('utf-8')), 64 * 1024)
        self.assertLessEqual(len(developer['artifact'].encode('utf-8')),
                             task_submission_cli._CODEX_DIFF_LIMIT)
        self.assertEqual(observed_bounds[0]['changed_bytes'],
                         task_submission_cli._CODEX_DIFF_LIMIT)
        callback.assert_called_once()

    def test_diff_over_64kb_still_runs_scope_envelope_and_content_checks(self):
        valid_large = (
            'diff --git a/src.py b/src.py\n'
            '--- a/src.py\n+++ b/src.py\n'
            '@@ -1 +1 @@\n-VALUE = 1\n+' + ('x' * 70000) + '\n'
        ).encode('utf-8')
        self.assertGreater(len(valid_large), 64 * 1024)
        self.assertLess(len(valid_large), task_submission_cli._CODEX_DIFF_LIMIT)

        with patch.object(task_completion, '_worktree_diff',
                          return_value=(('src.py',), valid_large)):
            rejection, artifact = task_submission_cli._codex_cumulative_diff_rejection(
                self.root, self.source_sha, ['src.py'])
            self.assertIsNone(rejection)
            self.assertEqual(artifact, valid_large.decode('utf-8'))

        with patch.object(task_completion, '_worktree_diff',
                          return_value=(('outside.py',), valid_large)):
            rejection, _artifact = task_submission_cli._codex_cumulative_diff_rejection(
                self.root, self.source_sha, ['src.py'])
            self.assertEqual(rejection, 'DEVELOPER_OUTPUT_OUT_OF_SCOPE')

        malformed_large = ('not a diff\n' + ('x' * 70000)).encode('utf-8')
        with patch.object(task_completion, '_worktree_diff',
                          return_value=(('src.py',), malformed_large)):
            rejection, _artifact = task_submission_cli._codex_cumulative_diff_rejection(
                self.root, self.source_sha, ['src.py'])
            self.assertEqual(rejection, 'DEVELOPER_OUTPUT_INVALID_ENVELOPE')

        with patch.object(task_completion, '_worktree_diff',
                          return_value=(('src.py',), valid_large)), \
                patch.object(task_submission_cli, 'developer_diff_sensitive', return_value=True):
            rejection, _artifact = task_submission_cli._codex_cumulative_diff_rejection(
                self.root, self.source_sha, ['src.py'])
            self.assertEqual(rejection, 'DEVELOPER_OUTPUT_SENSITIVE')

    def test_cumulative_diff_over_common_limit_is_refused_with_too_large_code(self):
        oversized = b'diff --git a/src.py b/src.py\n' + (b'x' * task_submission_cli._CODEX_DIFF_LIMIT)
        self.assertGreater(len(oversized), task_submission_cli._CODEX_DIFF_LIMIT)
        with patch.object(task_completion, '_worktree_diff',
                          return_value=(('src.py',), oversized)):
            rejection, artifact = task_submission_cli._codex_cumulative_diff_rejection(
                self.root, self.source_sha, ['src.py'])
            self.assertEqual(rejection, 'DEVELOPER_OUTPUT_TOO_LARGE')
            self.assertEqual(artifact, '')

    def test_timeout_diff_capture_uses_common_limit(self):
        between = (
            'diff --git a/src.py b/src.py\n'
            '--- a/src.py\n+++ b/src.py\n'
            '@@ -1 +1 @@\n-VALUE = 1\n+' + ('x' * 70000) + '\n'
        ).encode('utf-8')
        with patch.object(task_completion, '_worktree_diff',
                          return_value=(('src.py',), between)):
            evidence = task_submission_cli._codex_timeout_diff(self.root, self.source_sha)
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence['diff_sha256'], hashlib.sha256(between).hexdigest())
        self.assertEqual(evidence['base_sha'], self.source_sha)

        oversized = b'diff --git a/src.py b/src.py\n' + (b'x' * task_submission_cli._CODEX_DIFF_LIMIT)
        with patch.object(task_completion, '_worktree_diff',
                          return_value=(('src.py',), oversized)):
            self.assertIsNone(task_submission_cli._codex_timeout_diff(self.root, self.source_sha))


if __name__ == '__main__':
    unittest.main()
