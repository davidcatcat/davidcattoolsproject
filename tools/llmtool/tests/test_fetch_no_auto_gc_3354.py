"""#3354: every git fetch in llmtool disables automatic gc and maintenance.

Verifies that every fetch call site in merge_import_gate, source_freshness, and
task_advance passes ``--no-auto-gc`` on the fetch command itself and never
writes repository or global git config.

Test data (Owner #763 A): synthetic SHAs and fake runners only; no
credential-shaped strings, network calls, or real repository mutations.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

root_dir = str(Path(__file__).resolve().parents[1])
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

from llmtool import merge_import_gate, source_freshness, task_advance

MAIN_SHA = '1' * 40
HEAD_SHA = '2' * 40
MERGE_SHA = '3' * 40
MEMBER_SHA = '4' * 40
TASK_ID = 'a' * 32


class _Proc:
    def __init__(self, returncode=0, stdout=b''):
        self.returncode = returncode
        self.stdout = stdout


class FetchNoAutoGcTests(unittest.TestCase):
    def _collect_merge_import_gate_fetch(self):
        calls = []

        def git_runner(_root, args):
            calls.append(list(args))
            if args[:2] == ['cat-file', '-e']:
                return _Proc(1)
            if args[:1] == ['fetch']:
                return _Proc(0)
            if args == ['rev-parse', '--verify', 'FETCH_HEAD^{commit}']:
                return _Proc(0, MAIN_SHA.encode() + b'\n')
            raise AssertionError(f'unexpected git command: {args}')

        refusal = merge_import_gate.check('/fake/d6', MAIN_SHA, HEAD_SHA, git_runner=git_runner)
        self.assertEqual(refusal['codes'], [merge_import_gate.MAIN_UNAVAILABLE])
        return calls

    def _collect_source_freshness_fetch(self):
        calls = []

        class FakePopen:
            pid = 1

            def communicate(self, timeout=None):
                return '', ''

        def fake_popen(argv, *args, **kwargs):
            calls.append(list(argv))
            return FakePopen()

        with patch.object(source_freshness.github_identity, 'ai_github_env', return_value={}), \
             patch.object(source_freshness.subprocess, 'Popen', side_effect=fake_popen):
            source_freshness._fetch_origin_main('/fake/repo')
        return calls

    def _collect_adopt_remote_main_merge_fetch(self):
        calls = []

        def git_runner(_root, args):
            calls.append(list(args))
            if args[:1] == ['fetch']:
                return _Proc(0)
            if args[:2] == ['cat-file', '-e']:
                return _Proc(1)
            raise AssertionError(f'unexpected git command: {args}')

        adopted = task_advance._adopt_remote_main_merge(
            git_runner, '/fake/d6', {'dirty': False, 'state': 'CLEAN'},
            [], MAIN_SHA, HEAD_SHA)
        self.assertFalse(adopted)
        return calls

    def _collect_integration_delta_fetch(self):
        calls = []

        def git_runner(_root, args):
            calls.append(list(args))
            if args[:2] == ['cat-file', '-e']:
                return _Proc(1)
            if args[:1] == ['fetch']:
                return _Proc(0)
            raise AssertionError(f'unexpected git command: {args}')

        verified = task_advance._integration_delta_verified(
            '/fake/d6', MAIN_SHA, HEAD_SHA, MERGE_SHA, 27, git_runner=git_runner)
        self.assertFalse(verified)
        return calls

    def _collect_train_member_fetch(self):
        calls = []

        def git_runner(_root, args):
            calls.append(list(args))
            if args[:2] == ['cat-file', '-e']:
                return _Proc(1)
            if args[:1] == ['fetch']:
                return _Proc(0)
            raise AssertionError(f'unexpected git command: {args}')

        train = {
            'state': 'MERGED',
            'train_pr': 541,
            'main_sha': MAIN_SHA,
            'train_head': HEAD_SHA,
            'merge_sha': MERGE_SHA,
            'members': [{'task_id': TASK_ID, 'pr': 17, 'head': MEMBER_SHA}],
        }
        integration = {
            'number': 541,
            'merged': True,
            'head': {'sha': HEAD_SHA},
            'merge_commit_sha': MERGE_SHA,
        }
        merged = task_advance._train_member_merged(
            train, TASK_ID, 17, MEMBER_SHA, integration, 541,
            root='/fake/d6', git_runner=git_runner)
        self.assertFalse(merged)
        return calls

    def _collect_fast_forward_fetch(self):
        calls = []

        def git_runner(_root, args):
            calls.append(list(args))
            if args[:3] == ['ls-remote', '--heads', 'origin']:
                return _Proc(0, f'{HEAD_SHA}\trefs/heads/main\n'.encode())
            if args[:1] == ['fetch']:
                return _Proc(0)
            if args[:2] == ['cat-file', '-e']:
                return _Proc(0)
            if args[:2] == ['symbolic-ref', '-q']:
                return _Proc(0, b'refs/heads/main\n')
            if args[:2] == ['rev-parse', '--verify']:
                return _Proc(0, HEAD_SHA.encode() + b'\n')
            if args[:2] == ['status', '--porcelain=v1']:
                return _Proc(0, b'')
            raise AssertionError(f'unexpected git command: {args}')

        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.realpath(tmp)
            os.mkdir(os.path.join(root, '.git'))
            task_advance._fast_forward_steps(root, git_runner)
        return calls

    def test_every_fetch_site_passes_no_auto_gc_and_never_writes_git_config(self):
        sites = (
            ('merge_import_gate._main_refusal',
             self._collect_merge_import_gate_fetch,
             ['fetch', '--no-auto-gc', 'origin', 'main']),
            ('source_freshness._fetch_origin_main',
             self._collect_source_freshness_fetch,
             ['git',
              '-c', f'http.lowSpeedLimit={source_freshness._FETCH_STALL_BYTES_PER_SECOND}',
              '-c', f'http.lowSpeedTime={source_freshness._FETCH_STALL_SECONDS}',
              'fetch', '--no-auto-gc', '--quiet', '--no-tags', 'origin', 'main']),
            ('task_advance._adopt_remote_main_merge',
             self._collect_adopt_remote_main_merge_fetch,
             ['fetch', '--no-auto-gc', '--no-tags', 'origin', HEAD_SHA]),
            ('task_advance._integration_delta_verified',
             self._collect_integration_delta_fetch,
             ['fetch', '--no-auto-gc', 'origin', 'main', 'refs/pull/27/head']),
            ('task_advance._train_member_merged',
             self._collect_train_member_fetch,
             ['fetch', '--no-auto-gc', 'origin', 'main', 'refs/pull/541/head']),
            ('task_advance._fast_forward_steps',
             self._collect_fast_forward_fetch,
             ['fetch', '--no-auto-gc', '--no-tags', 'origin', 'refs/heads/main']),
        )
        for name, collect, expected_fetch in sites:
            with self.subTest(site=name):
                calls = collect()
                fetches = [argv for argv in calls if 'fetch' in argv]
                self.assertEqual(len(fetches), 1)
                self.assertIn('--no-auto-gc', fetches[0])
                self.assertEqual(fetches[0], expected_fetch)
                self.assertFalse(any('config' in argv for argv in calls), calls)

    def test_origin_main_fetch_carries_stall_setting_and_every_main_argument(self):
        # #3715: Git's low-speed setting bounds a stalled transfer for this one
        # command; every argument the fetch had on main is still present.
        main_argv = ['git', 'fetch', '--no-auto-gc', '--quiet', '--no-tags',
                     'origin', 'main']
        stall_limit = source_freshness._FETCH_STALL_BYTES_PER_SECOND
        stall_time = source_freshness._FETCH_STALL_SECONDS
        self.assertIs(type(stall_limit), int)
        self.assertIs(type(stall_time), int)
        self.assertGreater(stall_limit, 0)
        self.assertGreater(stall_time, 0)

        calls = self._collect_source_freshness_fetch()
        self.assertEqual(len(calls), 1)
        argv = calls[0]
        self.assertEqual(argv[0], 'git')
        fetch_at = argv.index('fetch')
        options = argv[1:fetch_at]
        self.assertEqual(options, [
            '-c', f'http.lowSpeedLimit={stall_limit}',
            '-c', f'http.lowSpeedTime={stall_time}',
        ])
        # The fetch and its own arguments are unchanged, in main's order.
        self.assertEqual(['git'] + argv[fetch_at:], main_argv)
        # Passed on the command line only: no config subcommand or file option.
        self.assertNotIn('config', argv)
        self.assertFalse(any(item.startswith('--file') or item == '--global'
                             for item in argv))

    def test_plan_runner_still_recognizes_fetch_with_no_auto_gc(self):
        wrapped = task_advance._plan_runner(lambda *_a: _Proc(0), gh=False)
        with self.assertRaises(task_advance._PlanStop) as caught:
            wrapped('/fake/d6', ['fetch', '--no-auto-gc', 'origin', 'main'])
        self.assertEqual(caught.exception.code, task_advance.PLAN_REQUIRES_GIT_FETCH)


if __name__ == '__main__':
    unittest.main()
