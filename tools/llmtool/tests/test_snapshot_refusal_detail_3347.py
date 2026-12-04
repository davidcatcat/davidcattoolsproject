"""#3347: fixed refusal detail for every snapshot and status Git read."""

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import task_completion
from llmtool.developer_routes import RouteError, base as route_base
from llmtool.errors import LLMToolError

try:
    from test_developer_route_contract import FakeBoundary, FakeRoute
except ImportError:
    from tests.test_developer_route_contract import FakeBoundary, FakeRoute


# Every Git read performed by capture_snapshot(), collect_git_snapshot(), and _git_status_paths().
# Tuple: (snapshot_step, git_subcommand, args_pattern, bad_output, before_occ, after_occ)
SNAPSHOT_GIT_READS = (
    ('branch', 'branch', ('branch', '--show-current'), b'\xff', 2, 1),
    ('branch_ref', 'rev-parse', ('rev-parse', '--verify', 'refs/heads/'), b'\xff', 1, 1),
    ('git_dir', 'rev-parse', ('rev-parse', '--path-format=absolute', '--git-dir'), b'\n', 3, 1),
    ('common_dir', 'rev-parse', ('rev-parse', '--path-format=absolute', '--git-common-dir'), b'\xff', 2, 1),
    ('refs', 'for-each-ref',
     ('for-each-ref', '--format=%(refname) %(objectname) %(*objectname) %(objecttype)'),
     b'malformed-ref-line\n', 1, 1),
    ('worktree_branches', 'worktree', ('worktree', 'list', '--porcelain'),
     b'branch refs/heads/\xff\n', 1, 1),
    ('head', 'rev-parse', ('rev-parse', '--verify', 'HEAD'), b'', 2, 1),
    ('head_commits', 'rev-list', ('rev-list', '--topo-order', 'HEAD'), b'\xff', 1, 1),
    ('index', 'ls-files', ('ls-files', '--stage', '-z'), b'bad-index-without-nul', 1, 1),
    ('stash', 'for-each-ref', ('for-each-ref', '--format=%(objectname)', 'refs/stash'),
     b'not-a-sha\n', 1, 1),
    ('status', 'status',
     ('status', '--porcelain=v1', '-z', '--untracked-files=all', '--ignored'),
     b'??x\0', 1, 1),
    ('git_snapshot_toplevel', 'rev-parse', ('rev-parse', '--show-toplevel'), b'\xff', 1, 1),
    ('git_snapshot_common_dir', 'rev-parse',
     ('rev-parse', '--path-format=absolute', '--git-common-dir'), b'\xff', 1, 2),
    ('grafts_git_dir', 'rev-parse',
     ('rev-parse', '--path-format=absolute', '--git-dir'), b'\n', 1, 2),
    ('git_snapshot_branch', 'branch', ('branch', '--show-current'), b'\xff', 1, 2),
    ('git_snapshot_head', 'rev-parse', ('rev-parse', '--verify', 'HEAD'), b'', 1, 2),
    ('git_snapshot_status', 'status',
     ('status', '--porcelain=v1', '-z', '--untracked-files=all'), b'?? out.txt', 1, 1),
)

# Tolerated/fallback reads in capture_snapshot() that do not refuse the snapshot.
TOLERATED_GIT_READS = (
    ('config', '--no-includes', '--null', '--list', '--file'),
    ('config', '--no-includes', '--get', 'init.defaultBranch'),
    ('symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD'),
)

FAILURE_CASES = ('not_started', 'failed_status', 'unusable_output', 'too_large')


def _matches_args(args, pattern):
    if pattern == ('config', '--no-includes', '--null', '--list', '--file'):
        return len(args) == len(pattern) + 1 and tuple(args[:len(pattern)]) == pattern
    if pattern[-1].endswith('/'):
        return (len(args) == len(pattern) and
                tuple(args[:-1]) == pattern[:-1] and
                args[-1].startswith(pattern[-1]))
    return tuple(args) == pattern


def _match_indices(args):
    return [index for index, entry in enumerate(SNAPSHOT_GIT_READS)
            if _matches_args(args, entry[2])]


def _init_repo(root):
    git = '/usr/bin/git'
    subprocess.run([git, 'init', str(root)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([git, '-C', str(root), 'config', 'user.name', 'Test'], check=True)
    subprocess.run([git, '-C', str(root), 'config', 'user.email', 'test@example.invalid'],
                   check=True)
    (root / 'out.txt').write_text('before\n', encoding='utf-8')
    subprocess.run([git, '-C', str(root), 'add', 'out.txt'], check=True)
    subprocess.run([git, '-C', str(root), 'commit', '-m', 'initial'], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    branch = subprocess.check_output([git, '-C', str(root), 'branch', '--show-current'],
                                     text=True).strip()
    head = subprocess.check_output([git, '-C', str(root), 'rev-parse', 'HEAD'],
                                   text=True).strip()
    return {
        'root': str(root),
        'model': 'fake-model',
        'effort': 'low',
        'expected_branch': branch,
        'expected_head': head,
        'write_paths': ['out.txt'],
        'executable': '/fake/cli',
        'log_path': '/nonexistent/fake-log',
    }


def _make_git_error(code, *, started, subcommand=None, exit_status=None):
    err = LLMToolError('Executor completion evidence is unavailable; details omitted')
    err.completion_code = code
    err.git_started = started
    if started and subcommand is not None:
        err.git_subcommand = subcommand
    if exit_status is not None:
        err.git_exit_status = exit_status
    return err


class SnapshotRefusalDetailTests(unittest.TestCase):
    def setUp(self):
        self.route = FakeRoute({})

    def test_table_covers_every_git_read_performed_by_route(self):
        recorded = []
        real_git = task_completion._git

        def spy(root, args, **kwargs):
            recorded.append(tuple(args))
            return real_git(root, args, **kwargs)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _init_repo(root)
            with mock.patch.object(route_base.task_completion, '_git', side_effect=spy):
                route_base.run_route(
                    self.route,
                    request,
                    gate=lambda: True,
                    runner=lambda *_args: (0, b'output', b''),
                    boundary=FakeBoundary(),
                    snapshot=route_base.capture_snapshot,
                )

        seen_indices = set()
        for args in recorded:
            indices = _match_indices(args)
            if indices:
                seen_indices.update(indices)
                continue
            self.assertTrue(
                any(_matches_args(args, pattern) for pattern in TOLERATED_GIT_READS),
                f'Unlisted Git read performed by route: {args!r}',
            )
        self.assertEqual(seen_indices, set(range(len(SNAPSHOT_GIT_READS))))

    def test_all_git_reads_crossed_with_failure_cases_before_and_after_runner(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _init_repo(root)
            real_git = task_completion._git

            for phase in ('before', 'after'):
                expected_label = 'PRE_SPAWN_SNAPSHOT' if phase == 'before' else 'SNAPSHOT'
                for target_step, subcommand, pattern, bad_output, before_occ, after_occ in SNAPSHOT_GIT_READS:
                    target_occ = before_occ if phase == 'before' else after_occ
                    if target_occ is None:
                        continue
                    is_before_binding = (
                        phase == 'before' and
                        (target_step.startswith('git_snapshot_') or target_step == 'grafts_git_dir')
                    )
                    expected_code = (
                        'FAKE_D6_BINDING_INVALID'
                        if is_before_binding
                        else f'FAKE_GIT_STATE_CHANGED_{expected_label}'
                    )
                    for case in FAILURE_CASES:
                        with self.subTest(phase=phase, step=target_step, case=case):
                            state = {'after_runner': False, 'hits': 0}

                            def failing_git(repo_root, args, **kwargs):
                                if (_matches_args(args, pattern) and
                                        (phase == 'before' or state['after_runner'])):
                                    state['hits'] += 1
                                    if state['hits'] == target_occ:
                                        if case == 'not_started':
                                            raise _make_git_error(
                                                'GIT_INSPECTION_UNAVAILABLE', started=False)
                                        if case == 'failed_status':
                                            raise _make_git_error(
                                                'GIT_INSPECTION_FAILED',
                                                started=True,
                                                subcommand=subcommand,
                                                exit_status=128,
                                            )
                                        if case == 'too_large':
                                            raise _make_git_error(
                                                'GIT_EVIDENCE_TOO_LARGE',
                                                started=True,
                                                subcommand=subcommand,
                                            )
                                        return bad_output
                                return real_git(repo_root, args, **kwargs)

                            def runner(*_args):
                                state['after_runner'] = True
                                return 0, b'output', b''

                            with mock.patch.object(
                                route_base.task_completion, '_git', side_effect=failing_git
                            ):
                                with self.assertRaises(RouteError) as caught:
                                    route_base.run_route(
                                        self.route,
                                        request,
                                        gate=lambda: True,
                                        runner=runner,
                                        boundary=FakeBoundary(),
                                        snapshot=route_base.capture_snapshot,
                                    )

                            exc = caught.exception
                            self.assertEqual(exc.code, expected_code)
                            facts = exc.facts
                            if is_before_binding:
                                self.assertNotIn('git_state_label', facts)
                            else:
                                self.assertEqual(facts['git_state_label'], expected_label)
                            self.assertEqual(facts['snapshot_step'], target_step)
                            if case == 'not_started':
                                self.assertNotIn('git_subcommand', facts)
                                self.assertNotIn('git_exit_status', facts)
                                self.assertEqual(facts['inner_code'], 'GIT_INSPECTION_UNAVAILABLE')
                            elif case == 'failed_status':
                                self.assertEqual(facts['git_subcommand'], subcommand)
                                self.assertEqual(facts['git_exit_status'], 128)
                                self.assertEqual(facts['inner_code'], 'GIT_INSPECTION_FAILED')
                            elif case == 'too_large':
                                self.assertEqual(facts['git_subcommand'], subcommand)
                                self.assertNotIn('git_exit_status', facts)
                                self.assertEqual(facts['inner_code'], 'GIT_EVIDENCE_TOO_LARGE')
                            else:
                                self.assertEqual(facts['git_subcommand'], subcommand)
                                self.assertEqual(facts['git_exit_status'], 0)
                                expected_inner = (
                                    'ROUTE_GIT_STATUS_INVALID'
                                    if target_step == 'status'
                                    else 'GIT_OUTPUT_INVALID'
                                )
                                self.assertEqual(facts['inner_code'], expected_inner)

                            rendered = repr(facts)
                            for forbidden in (str(root), 'out.txt', request['expected_branch'],
                                              'malformed-ref-line', 'bad-index-without-nul',
                                              'not-a-sha'):
                                self.assertNotIn(forbidden, rendered)

    def test_malformed_status_after_git_ran_records_status_subcommand(self):
        for raw in (b'??x\0', b'?? out.txt', b'R  new.txt\0old.txt'):
            with self.subTest(raw=raw):
                with mock.patch.object(route_base.task_completion, '_git', return_value=raw):
                    with self.assertRaises(RouteError) as caught:
                        route_base._git_status_paths('/tmp/ignored')
                self.assertEqual(caught.exception.code, 'ROUTE_GIT_STATUS_INVALID')
                self.assertEqual(caught.exception.facts, {
                    'snapshot_step': 'status',
                    'git_subcommand': 'status',
                    'git_exit_status': 0,
                    'inner_code': 'ROUTE_GIT_STATUS_INVALID',
                })

    def test_non_llmtool_exception_records_generic_inner_code_and_no_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _init_repo(root)
            git_snap = route_base.task_completion.collect_git_snapshot(root)
            with mock.patch.object(route_base.task_completion, 'collect_git_snapshot',
                                   return_value=git_snap):
                with mock.patch.object(route_base.task_completion, '_git',
                                       side_effect=RuntimeError('stderr-secret /path/to/file')):
                    with self.assertRaises(RouteError) as caught:
                        route_base.run_route(
                            self.route,
                            request,
                            gate=lambda: True,
                            runner=lambda *_args: (0, b'ok', b''),
                            boundary=FakeBoundary(),
                            snapshot=route_base.capture_snapshot,
                        )
        facts = caught.exception.facts
        self.assertEqual(caught.exception.code, 'FAKE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')
        self.assertEqual(facts, {
            'git_state_label': 'PRE_SPAWN_SNAPSHOT',
            'snapshot_step': 'branch',
            'inner_code': 'UNEXPECTED_ERROR',
        })
        self.assertNotIn('stderr-secret', repr(facts))
        self.assertNotIn('/path/to/file', repr(facts))

    def test_refs_read_failing_once_from_ref_rewrite_race_records_step_and_inner_code(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _init_repo(root)
            real_popen = task_completion.subprocess.Popen
            race_fired = {'done': False}

            def racing_popen(argv, *args, **kwargs):
                if (not race_fired['done'] and 'for-each-ref' in argv and
                        any(item.startswith('--format=%(refname)') for item in argv)):
                    race_fired['done'] = True
                    return real_popen(
                        ['/bin/sh', '-c', 'echo "fatal: ref rewrite race" >&2; exit 1'],
                        *args,
                        **kwargs,
                    )
                return real_popen(argv, *args, **kwargs)

            with mock.patch.object(task_completion.subprocess, 'Popen', side_effect=racing_popen):
                with self.assertRaises(RouteError) as caught:
                    route_base.run_route(
                        self.route,
                        request,
                        gate=lambda: True,
                        runner=lambda *_args: (0, b'ok', b''),
                        boundary=FakeBoundary(),
                        snapshot=route_base.capture_snapshot,
                    )

        exc = caught.exception
        self.assertEqual(exc.code, 'FAKE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')
        self.assertEqual(exc.facts, {
            'git_state_label': 'PRE_SPAWN_SNAPSHOT',
            'snapshot_step': 'refs',
            'git_subcommand': 'for-each-ref',
            'git_exit_status': 1,
            'inner_code': 'GIT_INSPECTION_FAILED',
        })
        self.assertNotIn('ref rewrite race', repr(exc.facts))
        self.assertNotIn('ref rewrite race', str(exc))

    def test_collect_git_snapshot_unusable_branch_or_head_retains_facts(self):
        cases = (
            ('git_snapshot_branch', 'branch', ('branch', '--show-current'), b'\n', 1, 2),
            ('git_snapshot_head', 'rev-parse', ('rev-parse', '--verify', 'HEAD'), b'not-a-sha\n', 1, 2),
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _init_repo(root)
            real_git = task_completion._git
            for phase in ('before', 'after'):
                for target_step, subcommand, pattern, bad_output, before_occ, after_occ in cases:
                    target_occ = before_occ if phase == 'before' else after_occ
                    with self.subTest(phase=phase, step=target_step):
                        state = {'after_runner': False, 'hits': 0}

                        def bad_git(repo_root, args, **kwargs):
                            if (_matches_args(args, pattern) and
                                    (phase == 'before' or state['after_runner'])):
                                state['hits'] += 1
                                if state['hits'] == target_occ:
                                    return bad_output
                            return real_git(repo_root, args, **kwargs)

                        def runner(*_args):
                            state['after_runner'] = True
                            return 0, b'output', b''

                        with mock.patch.object(
                            route_base.task_completion, '_git', side_effect=bad_git
                        ):
                            with self.assertRaises(RouteError) as caught:
                                route_base.run_route(
                                    self.route,
                                    request,
                                    gate=lambda: True,
                                    runner=runner,
                                    boundary=FakeBoundary(),
                                    snapshot=route_base.capture_snapshot,
                                )

                        exc = caught.exception
                        expected_facts = {
                            'snapshot_step': target_step,
                            'git_subcommand': subcommand,
                            'git_exit_status': 0,
                            'inner_code': 'GIT_OUTPUT_INVALID',
                        }
                        if phase == 'before':
                            self.assertEqual(exc.code, 'FAKE_D6_BINDING_INVALID')
                        else:
                            self.assertEqual(exc.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
                            expected_facts['git_state_label'] = 'SNAPSHOT'
                        self.assertEqual(exc.facts, expected_facts)
                        self.assertNotIn('not-a-sha', repr(exc.facts))

    def test_git_os_error_after_popen_retains_started_and_subcommand(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _init_repo(root)
            with mock.patch.object(
                task_completion.os,
                'set_blocking',
                side_effect=OSError('os-secret /path/to/file'),
            ):
                with self.assertRaises(LLMToolError) as git_caught:
                    task_completion._git(root, ('status', '--porcelain=v1', '-z'))
                self.assertEqual(git_caught.exception.completion_code, 'GIT_INSPECTION_FAILED')
                self.assertTrue(git_caught.exception.git_started)
                self.assertEqual(git_caught.exception.git_subcommand, 'status')
                self.assertIsNone(getattr(git_caught.exception, 'git_exit_status', None))

                with self.assertRaises(RouteError) as route_caught:
                    route_base.run_route(
                        self.route,
                        request,
                        gate=lambda: True,
                        runner=lambda *_args: (0, b'ok', b''),
                        boundary=FakeBoundary(),
                        snapshot=route_base.capture_snapshot,
                    )
        exc = route_caught.exception
        self.assertEqual(exc.code, 'FAKE_D6_BINDING_INVALID')
        self.assertEqual(exc.facts, {
            'snapshot_step': 'git_snapshot_toplevel',
            'git_subcommand': 'rev-parse',
            'inner_code': 'GIT_INSPECTION_FAILED',
        })
        self.assertNotIn('os-secret', repr(exc.facts))
        self.assertNotIn('/path/to/file', repr(exc.facts))


if __name__ == '__main__':
    unittest.main()
