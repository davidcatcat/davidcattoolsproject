"""#4478: the Developer card step of a project Task needs its own project selected.

Row S5 of docs/design/project-worktree-git-start-result-2793.md (piece 2).
With no project selected the card step pins main, fetches and reads Git
objects in the worktree root, so a project Task started with no selection or
with another project selected would run them in the project's worktree. Such a
start is refused with PROJECT_SELECTION_MISMATCH before the pin, any fetch or
Git program and any Task write, on the OpenCode, AGY and Claude routes. With the
Task's own project selected the card step reads llmtool's own checkout as on
main; a Task of no project is unchanged whatever is selected.
"""

import contextlib
import copy
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import unittest
from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import skill_manifest, task_submission_cli as cli, trust
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStoreConflict

CODE = 'PROJECT_SELECTION_MISMATCH'
ROUTES = ('opencode', 'agy', 'claude')
PIN = '9' * 40
HEAD = 'd' * 40
PROJECT_RECORD = {'project_id': 'alpha', 'llmtool_environment': 'NONE_PROJECT_WORKTREE',
                  'env2_pass_marker': None, 'env2_approved_tooling_sha': None}
CARDS = {skill_manifest.COMMON_CORE_CARD_PATH: b'Common core rules.\n',
         skill_manifest.DEVELOPER_CARD_PATH: b'Developer card rules.\n'}


class _Store:
    """One-record store; every write is counted."""

    def __init__(self, task):
        self.task = copy.deepcopy(task)
        self.writes = 0

    def task_ids(self):
        return [self.task['task_id']]

    def get(self, _task_id):
        return copy.deepcopy(self.task)

    def compare_and_update(self, _task_id, *, expected, **updates):
        if any(self.task.get(key) != value for key, value in expected.items()):
            raise TaskStoreConflict()
        self.writes += 1
        self.task.update(copy.deepcopy(updates))
        return copy.deepcopy(self.task)

    def update(self, _task_id, **updates):
        self.writes += 1
        self.task.update(copy.deepcopy(updates))
        return copy.deepcopy(self.task)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected, **updates):
        return self.compare_and_update(task_id, expected=expected, **updates)

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        return self.compare_and_update(task_id, expected={'developer': expected_developer},
                                       developer=dict(developer, dispatch_boundary='PREPARED'))

    def authorize_direct_spawn(self, task_id, *, expected_developer):
        return self.compare_and_update(
            task_id, expected={'developer': expected_developer},
            developer=dict(expected_developer, dispatch_boundary='STARTING'))


class _CardGit:
    """In-memory stand-in for skill_manifest._run_git; records each card root."""

    def __init__(self):
        self.blobs = {path: (hashlib.sha1(data).hexdigest(), data)
                      for path, data in CARDS.items()}
        self.roots = []

    def __call__(self, _runner, repo_root, args):
        args = list(args)
        self.roots.append(str(repo_root))
        by_oid = dict(self.blobs.values())

        def ok(stdout, returncode=0):
            return SimpleNamespace(returncode=returncode, stdout=stdout)
        if args[:2] == ['rev-parse', '--show-toplevel']:
            return ok(str(repo_root).encode('utf-8'))
        if args[:3] == ['rev-parse', '--verify', '--quiet']:
            return ok(PIN.encode('ascii'))
        if args[:2] == ['rev-parse', '--verify']:
            return ok(args[2].split('^')[0].encode('ascii'))
        if args[:2] == ['merge-base', '--is-ancestor']:
            return ok(b'', 0 if args[2] == PIN else 1)
        if args[:1] == ['ls-tree'] and args[-1] in self.blobs:
            return ok(('100644 blob ' + self.blobs[args[-1]][0] + '\t' + args[-1] +
                       '\0').encode('utf-8'))
        if args[:2] == ['cat-file', '-s'] and args[2] in by_oid:
            return ok(str(len(by_oid[args[2]])).encode('ascii'))
        if args[:2] == ['cat-file', 'blob'] and args[2] in by_oid:
            return ok(by_oid[args[2]])
        return ok(b'', 1)


def _task(route, project):
    task = {
        'schema_version': 2, 'task_id': 'a' * 32, 'run_id': 'b' * 32,
        'state': 'PM_RESPONDED', 'response': 'PM response', 'request': route + ' request',
        'task_binding': {'contract_digest': 'c' * 64},
        'pm_assignment': {'route': route, 'risk': 'LOW', 'goal': route + ' goal',
                          'acceptance': ['record the bounded result']},
        'pm_route_binding': {'type': 'openai-compatible', 'model': 'pm-model',
                             'base_url': None},
        'developer': None, 'completion': None,
    }
    if project is not None:
        task['project_id'] = project
    return task


@contextlib.contextmanager
def _selection(project):
    """LLMTOOL_PROJECT set to project, or unset for None."""
    with patch.dict(os.environ):
        os.environ.pop(trust.PROJECT_ENV, None)
        if project is not None:
            os.environ[trust.PROJECT_ENV] = project
        yield


class RouteRefusalTests(unittest.TestCase):
    """A project Task without its own selection refuses on each route."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / 'worktree'
        self.root.mkdir()
        # Any Git program started through PATH leaves this marker.
        self.marker = base / 'git-started'
        bin_dir = base / 'bin'
        bin_dir.mkdir()
        git = bin_dir / 'git'
        git.write_text('#!/bin/sh\necho started >> "' + str(self.marker) + '"\nexit 1\n',
                       encoding='utf-8')
        git.chmod(git.stat().st_mode | stat.S_IXUSR)
        self.path = str(bin_dir) + os.pathsep + os.environ.get('PATH', '')

    def _start(self, route, store):
        model = {'agy': 'gemini-test', 'claude': 'claude-test-1',
                 'opencode': 'opencode/sample-model-free'}[route]
        snapshot = SimpleNamespace(root=str(self.root), common_dir=str(self.root / '.git'),
                                   branch='task-branch', head=HEAD, clean=True)
        registration = SimpleNamespace(
            task_id='executor-d6', root=snapshot.root, common_dir=snapshot.common_dir,
            branch=snapshot.branch, source_sha=HEAD, result_sha=HEAD,
            trusted_agent_id={'agy': 'codex', 'claude': 'claude-developer',
                              'opencode': 'opencode-developer'}[route],
            session_ref='session-ref', native_session_id=None, **PROJECT_RECORD)
        args = Namespace(
            task_id='a' * 32, provider=route,
            mode='proposal' if route == 'opencode' else 'direct', background=False,
            owner_ref=None, context_stdin=False, selection_source='PM',
            acceptance=['record the bounded result'],
            egress_basis='Approved non-sensitive Task context.', data_class='PUBLIC_REPO',
            executor_task='executor-d6', cwd=snapshot.root,
            read_path=['src.py'], write_path=['src.py'], repair_packet=None)
        launched = []
        stand_in = {name: Mock(side_effect=AssertionError(name + ' called'))
                    for name in ('pin', 'ensure', 'fetch', 'git', 'build', 'own')}
        boundary = SimpleNamespace(
            prepare=lambda *_args: ((), 'f' * 64),
            verify=lambda *_args, **_kwargs: {'verified': True, 'policy_sha256': 'f' * 64})
        config = {'routes': {route: {
            'executable': route, 'denied_dirs': ['.' + route], 'default_model': model,
            'allowed_models': [model], 'default_effort': 'high',
            'max_diff_bytes': 64 * 1024}}}
        with contextlib.ExitStack() as stack:
            enter = stack.enter_context
            enter(patch.dict(os.environ, {'PATH': self.path}))
            enter(patch.object(cli.worker_dispatch, 'evaluate', return_value=SimpleNamespace(
                allowed=True, reason_code='OWNER_POLICY_ALLOWED')))
            enter(patch.object(cli.worker_dispatch, 'authorize_dispatch'))
            enter(patch.object(cli.task_completion, 'validate_task_binding'))
            enter(patch.object(cli.task_completion, 'bind_executor_task',
                               return_value=(registration, snapshot)))
            enter(patch.object(cli.task_completion, 'read_d6_registration',
                               return_value=registration))
            enter(patch.object(cli.task_completion, 'collect_git_snapshot',
                               return_value=snapshot))
            enter(patch.object(cli, '_delegate_chain_gate',
                               side_effect=lambda _args, _store, _binding, claim: claim()))
            enter(patch.object(cli, '_delegate_d6_binding',
                               return_value=(registration, snapshot)))
            enter(patch.object(cli, '_remote_receipt_test_policy', return_value='LOCAL'))
            enter(patch.object(cli, '_task_view', return_value={}))
            enter(patch.object(cli, '_print'))
            enter(patch.object(cli, 'load_route_config', return_value=config))
            enter(patch.object(cli.shutil, 'which', return_value='/usr/bin/' + route))
            enter(patch.object(cli, '_agy_developer_profile', return_value=(model, 'high')))
            enter(patch.object(cli, '_claude_developer_profile',
                               return_value=(model, 'high', '/tmp/claude-config')))
            enter(patch.object(cli, '_opencode_developer_profile', return_value=(model, 12)))
            enter(patch.object(cli, '_bootstrap_registered_d6',
                               side_effect=AssertionError('no environment step')))
            enter(patch.object(cli, 'for_platform', return_value=boundary))
            enter(patch.object(cli.opencode_direct_developer, 'run',
                               side_effect=lambda **_kw: launched.append(True)))
            # The card step's pin, fetch, Git reads and own-checkout lookup.
            enter(patch.object(cli.skill_ledger, 'pin_dispatch', stand_in['pin']))
            enter(patch.object(cli.task_completion, 'ensure_main_commit', stand_in['ensure']))
            enter(patch.object(cli.source_freshness, '_fetch_origin_main', stand_in['fetch']))
            enter(patch.object(cli.skill_manifest, '_run_git', stand_in['git']))
            enter(patch.object(cli.skill_manifest, 'build_role_cards', stand_in['build']))
            enter(patch.object(cli.own_repository_cards, '_verified_own_trust',
                               stand_in['own']))
            runner = lambda *_args, **_kw: launched.append(True)  # noqa: E731
            with self.assertRaises(LLMToolError) as caught:
                if route == 'agy':
                    cli.run_task_agy_delegate(args, store=store, route_runner=runner)
                elif route == 'claude':
                    cli.run_task_claude_delegate(args, store=store, route_runner=runner)
                else:
                    cli.run_task_opencode_delegate(args, store=store,
                                                   d6_binding=(registration, snapshot))
        for name, mock in stand_in.items():
            self.assertEqual(mock.call_count, 0, name)
        self.assertEqual(launched, [])
        return caught.exception

    def test_project_task_without_its_own_selection_is_refused_before_the_pin(self):
        for route in ROUTES:
            for selected in (None, 'beta'):
                with self.subTest(route=route, selected=selected), _selection(selected):
                    store = _Store(_task(route, 'alpha'))
                    before = copy.deepcopy(store.task)
                    error = self._start(route, store)
                    self.assertEqual(error.code, CODE)
                    self.assertTrue(error.prelaunch_refusal)
                    self.assertEqual(store.writes, 0)
                    self.assertEqual(store.task, before)
                    self.assertFalse(self.marker.exists())


class CardStepTests(unittest.TestCase):
    """The card step itself with a matching selection, and for a Task of no project."""

    def _cards(self, task, provider):
        card_git = _CardGit()
        pin = Mock(return_value=PIN)
        ensure = Mock(return_value=True)
        own = SimpleNamespace(canonical_root='/own/llmtool')
        with patch.object(cli.skill_ledger, 'pin_dispatch', pin), \
                patch.object(cli.task_completion, 'ensure_main_commit', ensure), \
                patch.object(cli.source_freshness, '_fetch_origin_main',
                             side_effect=AssertionError('no second fetch')), \
                patch.object(cli.skill_manifest, '_run_git', card_git), \
                patch.object(cli.own_repository_cards, '_verified_own_trust',
                             return_value=own):
            prefix, digest = cli._developer_card_prefix(
                task, SimpleNamespace(root='/registered/root'), provider)
        self.assertEqual(digest, hashlib.sha256(prefix.encode('utf-8')).hexdigest())
        for text in CARDS.values():
            self.assertIn(text.decode('utf-8'), prefix)
        pin.assert_called_once_with('a' * 32, 'b' * 32, cli._SKILL_CARD_ROUTES[provider])
        ensure.assert_called_once()
        return ensure.call_args.args[0], set(card_git.roots)

    def test_own_project_selected_reads_cards_from_llmtools_own_checkout(self):
        for provider in ROUTES:
            with self.subTest(provider=provider), _selection('alpha'):
                ensured, roots = self._cards(_task(provider, 'alpha'), provider)
                self.assertEqual((ensured, roots), ('/own/llmtool', {'/own/llmtool'}))

    def test_task_of_no_project_is_unchanged_with_or_without_a_selection(self):
        for provider in ROUTES:
            for selected, root in ((None, '/registered/root'), ('beta', '/own/llmtool')):
                with self.subTest(provider=provider, selected=selected), \
                        _selection(selected):
                    ensured, roots = self._cards(_task(provider, None), provider)
                    self.assertEqual((ensured, roots), (root, {root}))


if __name__ == '__main__':
    unittest.main()
