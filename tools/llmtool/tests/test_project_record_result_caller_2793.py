"""#2793: project-mode record-result caller, snapshot binding, and Git safety in advance."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import guidance_refresh as refresh  # noqa: E402
from llmtool import task_advance, task_completion, trust  # noqa: E402


TASK_ID = '1' * 32
RUN_ID = '2' * 32
EXECUTOR_TASK = '3' * 32
BRANCH = 'feat/project-record-2793'
SLUG = 'example/project'
PROJECT_KEY = 'demo-proj'
OTHER_PROJECT_KEY = 'other-proj'


class _GuidanceStore:
    def __init__(self, head, *, project_id=None):
        self.record = {
            'task_id': TASK_ID,
            'pm_session_id': 'pm-session',
            'run_id': RUN_ID,
            'developer': {'state': 'DEVELOPER_RESPONDED', 'write_paths': ['AGENTS.md']},
            'completion': {'executor_task_id': EXECUTOR_TASK, 'state': 'WAITING_REVIEW'},
            'published_pr': {'pr': 17, 'head_sha': head},
            'completion_events': [],
            'review_repair_claims': [],
            'review_dispatch_claim': [],
        }
        if project_id is not None:
            self.record['project_id'] = project_id

    def task_ids(self):
        return [TASK_ID]

    def get(self, _task_id):
        return self.record

    def check_external_action(self, _task_id):
        pass

    def record_published_pr(self, _task_id, pr, head):
        self.record['published_pr'] = {'pr': pr, 'head_sha': head}


class ProjectRecordResultCallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.bare = self.base / 'bare.git'
        self.root = self.base / 'd6'
        self.canonical = self.base / 'canonical'
        (self.canonical / '.git').mkdir(parents=True)
        self.env = dict(
            os.environ,
            GIT_CONFIG_GLOBAL='/dev/null',
            GIT_CONFIG_NOSYSTEM='1',
        )
        self.git(['init', '--bare', '-b', 'main', str(self.bare)], cwd=self.base)
        self.git(['clone', str(self.bare), str(self.root)], cwd=self.base)
        self.git(['config', 'user.name', 'Tester'], cwd=self.root)
        self.git(['config', 'user.email', 'tester@example.invalid'], cwd=self.root)
        self.git(['checkout', '-b', 'main'], cwd=self.root)
        (self.root / 'allowed.txt').write_text('base\n', encoding='utf-8')
        self.git(['add', 'allowed.txt'], cwd=self.root)
        self.git(['commit', '-m', 'initial'], cwd=self.root)
        self.git(['push', 'origin', 'HEAD:refs/heads/main'], cwd=self.root)
        self.main_head = self.head()
        self.git(['checkout', '-b', BRANCH], cwd=self.root)
        self.git(['push', 'origin', f'HEAD:refs/heads/{BRANCH}'], cwd=self.root)
        self.initial_head = self.head()
        self.recorded = []
        self.git_calls = []
        self.events = []
        self.pr_exists = False

    def git(self, args, *, cwd):
        proc = subprocess.run(
            ['/usr/bin/git', *args],
            cwd=cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return proc.stdout

    def git_runner(self, root, args):
        self.git_calls.append(list(args))
        if args and args[0] == 'push':
            self.events.append(('push', list(args)))
        return subprocess.run(
            ['/usr/bin/git', *args],
            cwd=root,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    def head(self):
        return self.git(['rev-parse', 'HEAD'], cwd=self.root).strip()

    def record_result(self, **kwargs):
        current = self.head()
        self.recorded.append((current, dict(kwargs)))
        self.events.append(('record', dict(kwargs)))
        return current

    def gh(self, _root, args):
        args = list(args)
        if args[:2] == ['pr', 'list']:
            pulls = [{'number': 23, 'headRefOid': self.head()}] if self.pr_exists else []
            return subprocess.CompletedProcess(['gh', *args], 0, json.dumps(pulls).encode(), b'')
        if args[:2] == ['pr', 'create']:
            self.pr_exists = True
            return subprocess.CompletedProcess(
                ['gh', *args], 0, b'https://github.com/owner/repo/pull/23\n', b''
            )
        raise AssertionError(f'unexpected gh call: {args}')

    def _d6_binding(self, *, d6_project=None, include_project_key=True):
        binding = {
            'root': str(self.root),
            'common_dir': str(self.canonical / '.git'),
            'branch': BRANCH,
            'task_id': EXECUTOR_TASK,
            'recorded_result_head': self.initial_head,
        }
        if include_project_key:
            binding['project_id'] = d6_project
        return binding

    def _record(self, *, task_project=None):
        record = {
            'task_id': TASK_ID,
            'developer': {'write_paths': ['allowed.txt']},
        }
        if task_project is not None:
            record['project_id'] = task_project
        return record

    def _publish(self, *, d6_project=None, task_project=None, selected_project=None,
                 include_project_key=True):
        env_updates = {}
        if selected_project is None:
            env_patch = patch.dict(os.environ, {}, clear=False)
        else:
            env_updates[trust.PROJECT_ENV] = selected_project
            env_patch = patch.dict(os.environ, env_updates, clear=False)
        with env_patch:
            if selected_project is None:
                os.environ.pop(trust.PROJECT_ENV, None)
            return task_advance._publish_task(
                self._record(task_project=task_project),
                self._d6_binding(d6_project=d6_project, include_project_key=include_project_key),
                EXECUTOR_TASK,
                git_runner=self.git_runner,
                gh_runner=self.gh,
                record_result_call=self.record_result,
            )

    def test_d6_snapshot_carries_registration_project_id(self):
        for registered_project in (None, PROJECT_KEY):
            with self.subTest(project_id=registered_project):
                registration = task_completion.D6Registration(
                    EXECUTOR_TASK,
                    'opencode-developer',
                    'session-ref',
                    str(self.root),
                    str(self.canonical / '.git'),
                    BRANCH,
                    self.initial_head,
                    self.initial_head,
                    'ACTIVE',
                    'LOCKED',
                    1,
                    1,
                    os.getuid(),
                    None,
                    None,
                    None,
                    None,
                    project_id=registered_project,
                    llmtool_environment=(
                        None if registered_project is None else 'NONE_PROJECT_WORKTREE'
                    ),
                )
                record = {
                    'task_id': TASK_ID,
                    'completion': {'evidence': {'common_dir': str(self.canonical / '.git')}},
                }
                with patch.object(task_completion, 'read_d6_registration', return_value=registration):
                    snapshot = task_advance._d6_snapshot(record, EXECUTOR_TASK)
                self.assertEqual(snapshot.get('project_id'), registered_project)

    def test_record_d6_result_helper_passes_project_only_for_project_mode(self):
        captured = []
        fake_module = types.SimpleNamespace(
            record_result=lambda **kw: captured.append(kw) or self.initial_head
        )
        fake_spec = types.SimpleNamespace(
            loader=types.SimpleNamespace(exec_module=lambda _mod: None)
        )
        with patch.object(task_advance.importlib.util, 'spec_from_file_location', return_value=fake_spec), \
                patch.object(task_advance.importlib.util, 'module_from_spec', return_value=fake_module):
            task_advance._record_d6_result(
                task_id=EXECUTOR_TASK,
                canonical_root=str(self.canonical),
                root=str(self.root),
                write_paths=['allowed.txt'],
            )
            task_advance._record_d6_result(
                task_id=EXECUTOR_TASK,
                canonical_root=str(self.canonical),
                root=str(self.root),
                write_paths=['allowed.txt'],
                project=PROJECT_KEY,
            )
        self.assertEqual(
            captured[0],
            {
                'task_id': EXECUTOR_TASK,
                'canonical_root': str(self.canonical),
                'root': str(self.root),
                'write_paths': ['allowed.txt'],
            },
        )
        self.assertNotIn('project', captured[0])
        self.assertEqual(
            captured[1],
            {
                'task_id': EXECUTOR_TASK,
                'canonical_root': str(self.canonical),
                'root': str(self.root),
                'write_paths': ['allowed.txt'],
                'project': PROJECT_KEY,
            },
        )

    def test_publish_non_project_calls_record_with_exact_main_args_before_push(self):
        (self.root / 'allowed.txt').write_text('non-project change\n', encoding='utf-8')
        result = self._publish()
        published_head = self.head()
        self.assertEqual(result, {'pr': 23, 'head': published_head})
        self.assertEqual(len(self.recorded), 1)
        recorded_head, kwargs = self.recorded[0]
        self.assertEqual(recorded_head, published_head)
        self.assertEqual(
            kwargs,
            {
                'task_id': EXECUTOR_TASK,
                'canonical_root': str(self.canonical),
                'root': str(self.root),
                'write_paths': ['allowed.txt'],
            },
        )
        self.assertNotIn('project', kwargs)
        self.assertEqual([kind for kind, _ in self.events], ['record', 'push'])

    def test_publish_project_calls_record_in_project_mode_before_push(self):
        (self.root / 'allowed.txt').write_text('project change\n', encoding='utf-8')
        result = self._publish(
            d6_project=PROJECT_KEY,
            task_project=PROJECT_KEY,
            selected_project=PROJECT_KEY,
        )
        published_head = self.head()
        self.assertEqual(result, {'pr': 23, 'head': published_head})
        self.assertEqual(len(self.recorded), 1)
        recorded_head, kwargs = self.recorded[0]
        self.assertEqual(recorded_head, published_head)
        self.assertEqual(
            kwargs,
            {
                'task_id': EXECUTOR_TASK,
                'canonical_root': str(self.canonical),
                'root': str(self.root),
                'write_paths': ['allowed.txt'],
                'project': PROJECT_KEY,
            },
        )
        self.assertEqual([kind for kind, _ in self.events], ['record', 'push'])

    def test_publish_refuses_binding_code_when_project_identity_disagrees(self):
        cases = [
            (PROJECT_KEY, None, PROJECT_KEY),
            (PROJECT_KEY, OTHER_PROJECT_KEY, PROJECT_KEY),
            (PROJECT_KEY, PROJECT_KEY, None),
            (PROJECT_KEY, PROJECT_KEY, OTHER_PROJECT_KEY),
            (None, PROJECT_KEY, PROJECT_KEY),
            (None, None, PROJECT_KEY),
        ]
        for d6_project, task_project, selected_project in cases:
            with self.subTest(
                d6_project=d6_project,
                task_project=task_project,
                selected_project=selected_project,
            ):
                self.recorded.clear()
                self.git_calls.clear()
                (self.root / 'allowed.txt').write_text('mismatch change\n', encoding='utf-8')
                before_head = self.head()
                with self.assertRaises(task_advance._PublishRefusal) as caught:
                    self._publish(
                        d6_project=d6_project,
                        task_project=task_project,
                        selected_project=selected_project,
                    )
                self.assertEqual(caught.exception.code, 'PUBLISH_BINDING_UNAVAILABLE')
                self.assertEqual(self.recorded, [])
                self.assertEqual(self.git_calls, [])
                self.assertEqual(self.head(), before_head)

    def test_publish_project_unsafe_git_config_gets_no_stage_commit_or_record(self):
        self.git(['config', 'filter.demo.clean', 'cat'], cwd=self.root)
        (self.root / 'allowed.txt').write_text('unsafe tree change\n', encoding='utf-8')
        before_head = self.head()
        with self.assertRaises(task_advance._PublishRefusal):
            self._publish(
                d6_project=PROJECT_KEY,
                task_project=PROJECT_KEY,
                selected_project=PROJECT_KEY,
            )
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.git_calls, [])
        self.assertEqual(self.head(), before_head)
        self.assertEqual(self.git(['diff', '--cached', '--name-only'], cwd=self.root), '')

    def _setup_guidance_conflict(self):
        self.git(['checkout', 'main'], cwd=self.root)
        for path in ('AGENTS.md', 'CLAUDE.md', 'shared'):
            (self.root / path).write_text('base\n', encoding='utf-8')
        drift_path = self.root / refresh.CONFIG_REL_PATH
        drift_path.parent.mkdir(parents=True, exist_ok=True)

        def write_drift():
            hashes = {
                p: hashlib.sha256((self.root / p).read_bytes()).hexdigest()
                for p in ('AGENTS.md', 'CLAUDE.md')
            }
            drift_path.write_text(
                json.dumps({'schema_version': 1, 'hashes': hashes, 'codex_only': []}, indent=2) + '\n',
                encoding='utf-8',
            )

        write_drift()
        self.git(['add', '.'], cwd=self.root)
        self.git(['commit', '-m', 'guidance base'], cwd=self.root)
        source = self.head()

        (self.root / 'CLAUDE.md').write_text('main guidance\n', encoding='utf-8')
        write_drift()
        self.git(['commit', '-am', 'main guidance update'], cwd=self.root)
        main_sha = self.head()

        self.git(['checkout', '-b', 'guidance-task', source], cwd=self.root)
        (self.root / 'AGENTS.md').write_text('task guidance\n', encoding='utf-8')
        self.git(['commit', '-am', 'developer guidance update'], cwd=self.root)
        dev_head = self.head()
        old_head = refresh.refresh_guidance_hashes(
            root=self.root,
            head=dev_head,
            write_paths=['AGENTS.md'],
            task_commits=[(dev_head, [source])],
            git_runner=self.git_runner,
        )['head']
        self.git(['push', 'origin', 'guidance-task', 'main'], cwd=self.root)
        return main_sha, old_head

    def _run_guidance(self, main_sha, old_head, *, d6_project=None, task_project=None,
                      selected_project=None):
        snapshot = task_completion.collect_git_snapshot(str(self.root))
        d6 = {
            'root': snapshot.root,
            'common_dir': snapshot.common_dir,
            'branch': 'guidance-task',
            'result_head': snapshot.head,
            'recorded_result_head': old_head,
            'state': 'CLEAN' if snapshot.clean else 'DIRTY',
            'dirty': not snapshot.clean,
            'task_id': EXECUTOR_TASK,
            'project_id': d6_project,
        }
        repo = {'full_name': SLUG}
        pr = {
            'number': 17,
            'state': 'open',
            'merged': False,
            'mergeable_state': 'dirty',
            'head': {'sha': old_head, 'ref': 'guidance-task', 'repo': repo},
            'base': {'ref': 'main', 'repo': repo},
        }
        store = _GuidanceStore(old_head, project_id=task_project)
        env_patch = (
            patch.dict(os.environ, {trust.PROJECT_ENV: selected_project}, clear=False)
            if selected_project is not None
            else patch.dict(os.environ, {}, clear=False)
        )
        with env_patch, \
                patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                patch.object(task_completion, '_trusted_slug', return_value=SLUG), \
                patch.object(task_completion, 'read_authenticated_main_sha', return_value=main_sha):
            if selected_project is None:
                os.environ.pop(trust.PROJECT_ENV, None)
            return task_advance.advance(
                task_id=TASK_ID,
                store=store,
                pr_number=17,
                github_get=lambda path: pr if path == 'pulls/17' else [],
                publish_git_runner=self.git_runner,
                record_result_call=self.record_result,
            )

    def test_guidance_refresh_non_project_calls_record_with_exact_main_args(self):
        main_sha, old_head = self._setup_guidance_conflict()
        self.recorded.clear()
        result = self._run_guidance(main_sha, old_head)
        self.assertEqual(result.get('step'), 'RESOLVE_GUIDANCE', result)
        self.assertEqual(len(self.recorded), 1)
        _head, kwargs = self.recorded[0]
        self.assertEqual(
            kwargs,
            {
                'task_id': EXECUTOR_TASK,
                'canonical_root': str(self.root),
                'root': str(self.root),
                'write_paths': ['AGENTS.md'],
            },
        )
        self.assertNotIn('project', kwargs)

    def test_guidance_refresh_project_calls_record_in_project_mode(self):
        main_sha, old_head = self._setup_guidance_conflict()
        self.recorded.clear()
        result = self._run_guidance(
            main_sha,
            old_head,
            d6_project=PROJECT_KEY,
            task_project=PROJECT_KEY,
            selected_project=PROJECT_KEY,
        )
        self.assertEqual(result.get('step'), 'RESOLVE_GUIDANCE', result)
        self.assertEqual(len(self.recorded), 1)
        _head, kwargs = self.recorded[0]
        self.assertEqual(
            kwargs,
            {
                'task_id': EXECUTOR_TASK,
                'canonical_root': str(self.root),
                'root': str(self.root),
                'write_paths': ['AGENTS.md'],
                'project': PROJECT_KEY,
            },
        )

    def test_guidance_refresh_refuses_when_project_identity_disagrees(self):
        main_sha, old_head = self._setup_guidance_conflict()
        for d6_project, task_project, selected_project in (
            (PROJECT_KEY, None, PROJECT_KEY),
            (PROJECT_KEY, PROJECT_KEY, None),
            (PROJECT_KEY, OTHER_PROJECT_KEY, PROJECT_KEY),
        ):
            with self.subTest(
                d6_project=d6_project,
                task_project=task_project,
                selected_project=selected_project,
            ):
                self.recorded.clear()
                result = self._run_guidance(
                    main_sha,
                    old_head,
                    d6_project=d6_project,
                    task_project=task_project,
                    selected_project=selected_project,
                )
                self.assertEqual(result.get('codes'), ['PUBLISH_BINDING_UNAVAILABLE'])
                self.assertEqual(self.recorded, [])


    def _write_executable_hook(self, hooks_dir, hook_name, marker_path):
        hooks_dir.mkdir(parents=True, exist_ok=True)
        hook_file = hooks_dir / hook_name
        hook_file.write_text(
            f'#!/bin/sh\necho ran > "{marker_path}"\nexit 0\n',
            encoding='utf-8',
        )
        hook_file.chmod(0o755)
        return hook_file

    def test_publish_project_hooks_path_does_not_run_commit_hook(self):
        hooks_dir = self.root / '.githooks'
        marker = self.base / 'hook_ran.txt'
        self._write_executable_hook(hooks_dir, 'pre-commit', marker)
        self.git(['config', 'core.hooksPath', str(hooks_dir)], cwd=self.root)
        (self.root / 'allowed.txt').write_text('hooksPath change\n', encoding='utf-8')
        before_head = self.head()
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self._publish(
                d6_project=PROJECT_KEY,
                task_project=PROJECT_KEY,
                selected_project=PROJECT_KEY,
            )
        self.assertEqual(caught.exception.code, 'D6_PROJECT_GIT_PROGRAM_CONFIGURED')
        self.assertFalse(marker.exists())
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.git_calls, [])
        self.assertEqual(self.head(), before_head)
        self.assertEqual(self.git(['diff', '--cached', '--name-only'], cwd=self.root), '')

    def test_publish_project_default_hooks_dir_executable_hook_refused(self):
        hooks_dir = self.root / '.git' / 'hooks'
        marker = self.base / 'default_hook_ran.txt'
        self._write_executable_hook(hooks_dir, 'pre-commit', marker)
        (self.root / 'allowed.txt').write_text('default hook change\n', encoding='utf-8')
        before_head = self.head()
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self._publish(
                d6_project=PROJECT_KEY,
                task_project=PROJECT_KEY,
                selected_project=PROJECT_KEY,
            )
        self.assertEqual(caught.exception.code, 'D6_PROJECT_GIT_PROGRAM_CONFIGURED')
        self.assertFalse(marker.exists())
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.git_calls, [])
        self.assertEqual(self.head(), before_head)
        self.assertEqual(self.git(['diff', '--cached', '--name-only'], cwd=self.root), '')

    def test_guidance_refresh_project_hooks_path_does_not_run_hook(self):
        main_sha, old_head = self._setup_guidance_conflict()
        hooks_dir = self.base / 'guidance-hooks'
        marker = self.base / 'guidance_hook_ran.txt'
        self._write_executable_hook(hooks_dir, 'post-merge', marker)
        self.git(['config', 'core.hooksPath', str(hooks_dir)], cwd=self.root)
        self.recorded.clear()
        result = self._run_guidance(
            main_sha,
            old_head,
            d6_project=PROJECT_KEY,
            task_project=PROJECT_KEY,
            selected_project=PROJECT_KEY,
        )
        self.assertEqual(result.get('codes'), ['D6_PROJECT_GIT_PROGRAM_CONFIGURED'])
        self.assertFalse(marker.exists())
        self.assertEqual(self.recorded, [])

    def test_publish_run_git_project_safe_context_disables_hooks_and_global_config(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), kwargs.get('env')))
            return subprocess.CompletedProcess(cmd, 0, stdout=b'', stderr=b'')

        with patch.object(task_advance.subprocess, 'run', side_effect=fake_run):
            task_advance._publish_run_git(str(self.root), ['status'])
            with task_advance._project_git_safe_context():
                task_advance._publish_run_git(str(self.root), ['commit', '-m', 'msg'])
        self.assertEqual(calls[0][0], ['git', 'status'])
        self.assertIsNone(calls[0][1])
        protected_cmd, protected_env = calls[1]
        self.assertEqual(protected_cmd[0], 'git')
        self.assertEqual(protected_cmd[-3:], ['commit', '-m', 'msg'])
        self.assertIn('--no-optional-locks', protected_cmd)
        self.assertIn('--no-replace-objects', protected_cmd)
        self.assertIn('core.hooksPath=/dev/null', protected_cmd)
        self.assertIn('core.fsmonitor=false', protected_cmd)
        self.assertIn('commit.gpgsign=false', protected_cmd)
        self.assertIn('tag.gpgsign=false', protected_cmd)
        self.assertEqual(protected_env.get('GIT_CONFIG_NOSYSTEM'), '1')
        self.assertEqual(protected_env.get('GIT_CONFIG_GLOBAL'), os.devnull)
        self.assertEqual(protected_env.get('GIT_ALLOW_PROTOCOL'), 'https:ssh:file')

    def test_publish_project_program_transport_and_protocol_allow_refused(self):
        marker = self.base / 'ext_transport_ran.txt'
        self.git(['config', 'protocol.ext.allow', 'always'], cwd=self.root)
        self.git(
            ['config', 'remote.origin.url', f'ext::sh -c "echo ran > {marker}"'],
            cwd=self.root,
        )
        (self.root / 'allowed.txt').write_text('ext transport\n', encoding='utf-8')
        before_head = self.head()
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self._publish(
                d6_project=PROJECT_KEY,
                task_project=PROJECT_KEY,
                selected_project=PROJECT_KEY,
            )
        self.assertEqual(caught.exception.code, 'D6_PROJECT_GIT_PROGRAM_CONFIGURED')
        self.assertFalse(marker.exists())
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.git_calls, [])
        self.assertEqual(self.head(), before_head)

    def test_publish_project_remote_helper_refused(self):
        for pushurl in ('customhelper::target', 'https::target'):
            with self.subTest(pushurl=pushurl):
                self.recorded.clear()
                self.git_calls.clear()
                self.git(['config', 'remote.origin.pushurl', pushurl], cwd=self.root)
                (self.root / 'allowed.txt').write_text('helper change\n', encoding='utf-8')
                before_head = self.head()
                with self.assertRaises(task_advance._PublishRefusal) as caught:
                    self._publish(
                        d6_project=PROJECT_KEY,
                        task_project=PROJECT_KEY,
                        selected_project=PROJECT_KEY,
                    )
                self.assertEqual(caught.exception.code, 'D6_PROJECT_GIT_PROGRAM_CONFIGURED')
                self.assertEqual(self.recorded, [])
                self.assertEqual(self.git_calls, [])
                self.assertEqual(self.head(), before_head)

    def test_publish_project_address_rewrite_to_program_transport_refused(self):
        marker = self.base / 'rewrite_ran.txt'
        self.git(
            ['config', f'url.ext::sh -c "echo ran > {marker}".pushInsteadOf', str(self.bare)],
            cwd=self.root,
        )
        (self.root / 'allowed.txt').write_text('rewrite change\n', encoding='utf-8')
        before_head = self.head()
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self._publish(
                d6_project=PROJECT_KEY,
                task_project=PROJECT_KEY,
                selected_project=PROJECT_KEY,
            )
        self.assertEqual(caught.exception.code, 'D6_PROJECT_GIT_PROGRAM_CONFIGURED')
        self.assertFalse(marker.exists())
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.git_calls, [])
        self.assertEqual(self.head(), before_head)

    def test_guidance_refresh_project_remote_helper_refused(self):
        main_sha, old_head = self._setup_guidance_conflict()
        self.git(['config', 'remote.origin.pushurl', 'customhelper::target'], cwd=self.root)
        self.recorded.clear()
        result = self._run_guidance(
            main_sha,
            old_head,
            d6_project=PROJECT_KEY,
            task_project=PROJECT_KEY,
            selected_project=PROJECT_KEY,
        )
        self.assertEqual(result.get('codes'), ['D6_PROJECT_GIT_PROGRAM_CONFIGURED'])
        self.assertEqual(self.recorded, [])

    def test_publish_run_git_project_safe_context_restricts_allowed_protocols(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), dict(kwargs.get('env') or {})))
            return subprocess.CompletedProcess(cmd, 0, stdout=b'', stderr=b'')

        with patch.object(task_advance, 'verified_ai_env', return_value={'PATH': '/usr/bin:/bin'}), \
                patch.object(task_advance.subprocess, 'run', side_effect=fake_run):
            task_advance._publish_run_git(str(self.root), ['ls-remote', 'origin'])
            with task_advance._project_git_safe_context():
                task_advance._publish_run_git(str(self.root), ['ls-remote', 'origin'])
        self.assertEqual(calls[0][0], ['git', 'ls-remote', 'origin'])
        self.assertNotIn('GIT_ALLOW_PROTOCOL', calls[0][1])
        self.assertEqual(calls[1][1].get('GIT_ALLOW_PROTOCOL'), 'https:ssh:file')


if __name__ == '__main__':
    unittest.main()
