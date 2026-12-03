"""Tests that llmtool git fetch commands disable automatic gc and maintenance (#3354).

Enumerates every fetch call site in merge_import_gate, source_freshness, and
task_advance and asserts that each passes per-command ``-c gc.auto=0`` and
``-c maintenance.auto=0`` options before ``fetch``, without touching repository
or global git config. All git/subprocess runners are injected fakes.
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

root_dir = str(Path(__file__).resolve().parents[1])
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

from llmtool import github_identity, merge_import_gate, source_freshness, task_advance


MAIN_SHA = '2' * 40
HEAD_SHA = 'a' * 40
REMOTE_HEAD = 'b' * 40
MERGE_SHA = 'c' * 40
TRAIN_HEAD = 'd' * 40
TASK_ID = '1' * 32


class _Proc:
    def __init__(self, returncode=0, stdout=b''):
        self.returncode = returncode
        self.stdout = stdout


def _assert_no_auto_gc_fetch(testcase, argv, expected_tail):
    """Assert argv disables gc.auto and maintenance.auto before fetch and keeps tail."""
    testcase.assertIn('fetch', argv)
    fetch_idx = argv.index('fetch')
    prefix = argv[:fetch_idx]
    pairs = [(prefix[i], prefix[i + 1]) for i in range(0, len(prefix) - 1, 2)]
    testcase.assertEqual(len(prefix) % 2, 0, f'unexpected prefix before fetch: {prefix}')
    testcase.assertIn(('-c', 'gc.auto=0'), pairs)
    testcase.assertIn(('-c', 'maintenance.auto=0'), pairs)
    testcase.assertEqual(list(argv[fetch_idx:]), ['fetch', *expected_tail])


class FetchNoAutoGcTests(unittest.TestCase):
    def test_every_fetch_site_disables_auto_gc_and_maintenance(self):
        # 1. merge_import_gate._main_refusal
        gate_calls = []

        def gate_git(_root, args):
            gate_calls.append(list(args))
            if args[:2] == ['cat-file', '-e']:
                return _Proc(1)
            return _Proc(0)

        result = merge_import_gate.check('/fake/d6', MAIN_SHA, HEAD_SHA, git_runner=gate_git)
        self.assertEqual(result['codes'], [merge_import_gate.MAIN_UNAVAILABLE])
        gate_fetches = [call for call in gate_calls if 'fetch' in call]
        self.assertEqual(len(gate_fetches), 1)
        _assert_no_auto_gc_fetch(self, gate_fetches[0], ['origin', 'main'])
        self.assertFalse(any('config' in call for call in gate_calls))

        # 2. source_freshness._fetch_origin_main
        freshness_argvs = []

        class _FakePopen:
            def communicate(self, timeout=None):
                return '', ''

        def fake_popen(argv, *args, **kwargs):
            freshness_argvs.append(list(argv))
            return _FakePopen()

        with patch.object(github_identity, 'ai_github_env', return_value={'PATH': '/usr/bin'}), \
                patch.object(source_freshness.subprocess, 'Popen', side_effect=fake_popen):
            source_freshness._fetch_origin_main('/fake/repo')
        self.assertEqual(len(freshness_argvs), 1)
        self.assertEqual(freshness_argvs[0][0], 'git')
        _assert_no_auto_gc_fetch(
            self, freshness_argvs[0][1:], ['--quiet', '--no-tags', 'origin', 'main'])

        # 3. task_advance._adopt_remote_main_merge
        adopt_calls = []

        def adopt_git(_root, args):
            adopt_calls.append(list(args))
            if 'fetch' in args:
                return _Proc(0)
            return _Proc(1)

        adopted = task_advance._adopt_remote_main_merge(
            adopt_git, '/fake/d6', {'dirty': False}, False, HEAD_SHA, REMOTE_HEAD)
        self.assertFalse(adopted)
        adopt_fetches = [call for call in adopt_calls if 'fetch' in call]
        self.assertEqual(len(adopt_fetches), 1)
        _assert_no_auto_gc_fetch(self, adopt_fetches[0], ['--no-tags', 'origin', REMOTE_HEAD])
        self.assertFalse(any('config' in call for call in adopt_calls))

        # 4. task_advance._integration_delta_verified
        delta_calls = []

        def delta_git(_root, args):
            delta_calls.append(list(args))
            if 'fetch' in args:
                return _Proc(0, b'')
            return _Proc(1, b'')

        verified = task_advance._integration_delta_verified(
            '/fake/d6', HEAD_SHA, REMOTE_HEAD, MERGE_SHA, 42, git_runner=delta_git)
        self.assertFalse(verified)
        delta_fetches = [call for call in delta_calls if 'fetch' in call]
        self.assertEqual(len(delta_fetches), 1)
        _assert_no_auto_gc_fetch(self, delta_fetches[0], ['origin', 'main', 'refs/pull/42/head'])
        self.assertFalse(any('config' in call for call in delta_calls))

        # 5. task_advance._train_member_merged
        train_calls = []

        def train_git(_root, args):
            train_calls.append(list(args))
            if 'fetch' in args:
                return _Proc(0, b'')
            return _Proc(1, b'')

        train = {
            'state': 'MERGED',
            'train_pr': 55,
            'main_sha': MAIN_SHA,
            'train_head': TRAIN_HEAD,
            'merge_sha': MERGE_SHA,
            'members': [{'task_id': TASK_ID, 'pr': 17, 'head': HEAD_SHA}],
        }
        integration = {
            'merged': True,
            'number': 55,
            'head': {'sha': TRAIN_HEAD},
            'merge_commit_sha': MERGE_SHA,
        }
        merged = task_advance._train_member_merged(
            train, TASK_ID, 17, HEAD_SHA, integration, 55, root='/fake/d6', git_runner=train_git)
        self.assertFalse(merged)
        train_fetches = [call for call in train_calls if 'fetch' in call]
        self.assertEqual(len(train_fetches), 1)
        _assert_no_auto_gc_fetch(self, train_fetches[0], ['origin', 'main', 'refs/pull/55/head'])
        self.assertFalse(any('config' in call for call in train_calls))

        # 6. task_advance._fast_forward_steps
        ff_calls = []
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / '.git').mkdir()

            def ff_git(_root, args):
                ff_calls.append(list(args))
                if args[:2] == ['ls-remote', '--heads']:
                    return _Proc(0, f'{MAIN_SHA}\trefs/heads/main\n'.encode('utf-8'))
                if 'fetch' in args:
                    return _Proc(0, b'')
                if args[:2] == ['cat-file', '-e']:
                    return _Proc(0, b'')
                return _Proc(1, b'')

            reason = task_advance._fast_forward_installed_checkout(tmpdir, ff_git)
        self.assertEqual(reason, 'NOT_ON_MAIN')
        ff_fetches = [call for call in ff_calls if 'fetch' in call]
        self.assertEqual(len(ff_fetches), 1)
        _assert_no_auto_gc_fetch(self, ff_fetches[0], ['--no-tags', 'origin', 'refs/heads/main'])
        self.assertFalse(any('config' in call for call in ff_calls))

    def test_publish_run_git_recognizes_fetch_with_leading_config_options(self):
        fetch_args = task_advance._fetch_args('origin', 'main')
        fake_env = {'PATH': '/usr/bin', 'GIT_AI': '1'}
        with patch.object(task_advance, 'verified_ai_env', return_value=fake_env) as env_mock, \
                patch.object(task_advance.subprocess, 'run',
                             return_value=subprocess.CompletedProcess(['git', *fetch_args], 0, b'', None)) as run_mock:
            proc = task_advance._publish_run_git('/fake/d6', fetch_args)
        self.assertEqual(proc.returncode, 0)
        env_mock.assert_called_once_with()
        run_mock.assert_called_once()
        self.assertEqual(run_mock.call_args.args[0], ['git', *fetch_args])
        self.assertEqual(run_mock.call_args.kwargs['env'], fake_env)

    def test_publish_run_git_refuses_fetch_when_ai_identity_fails(self):
        fetch_args = task_advance._fetch_args('origin', 'main')
        with patch.object(task_advance, 'verified_ai_env',
                          side_effect=task_advance.AiIdentityError('MISSING_IDENTITY')), \
                patch.object(task_advance.subprocess, 'run') as run_mock:
            proc = task_advance._publish_run_git('/fake/d6', fetch_args)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b'')
        run_mock.assert_not_called()

    def test_plan_runner_reports_plan_requires_git_fetch_for_prefixed_fetch(self):
        reached = []
        run = task_advance._plan_runner(lambda *a: reached.append(a), gh=False)
        for args in (['fetch', 'origin', 'main'], task_advance._fetch_args('origin', 'main')):
            with self.subTest(args=args):
                with self.assertRaises(task_advance._PlanStop) as stopped:
                    run('/fake/d6', args)
                self.assertEqual(stopped.exception.code, task_advance.PLAN_REQUIRES_GIT_FETCH)
        self.assertEqual(reached, [])


if __name__ == '__main__':
    unittest.main()
