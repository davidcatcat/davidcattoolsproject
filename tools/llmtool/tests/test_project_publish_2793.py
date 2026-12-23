"""#2793 piece 3: the publish-shaped runner for a project worktree.

Fixtures are throwaway repositories built with the real ``/usr/bin/git``, as in
the protected runner's tests; marker programs only create a file in a
test-owned marker directory, and each test that shows no marker ran has a
control in which plain Git on the same fixture does start one. Network
commands use the network leg's tests' stand-in: only that process start is
replaced by a harmless shell printing a canned answer, after its exact
arguments are recorded. The merge tests replace every ``gh`` start the same
way (``MergeTests.gh``). No test uses the network or any credential.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import ai_github_exec, sensitive_paths
from llmtool import project_git_network as network
from llmtool import project_git_runner as runner
from llmtool import project_publish as publish

GIT = '/usr/bin/git'
SLUG = 'example-org/example-repo'
ORIGIN = f'https://github.com/{SLUG}.git'
SSH_ORIGIN = f'git@github.com:{SLUG}.git'
IDENTITY = runner.CommitIdentity('Publish Test', 'publish@example.invalid')
IDENTITY_ENV = {
    'GIT_AUTHOR_NAME': 'Plain Test', 'GIT_AUTHOR_EMAIL': 'plain@example.invalid',
    'GIT_COMMITTER_NAME': 'Plain Test', 'GIT_COMMITTER_EMAIL': 'plain@example.invalid',
}
MARKER_HOOKS = ('pre-commit', 'commit-msg', 'post-commit', 'post-merge',
                'reference-transaction', 'post-index-change')
# Design note §4, written out here rather than read from the module.
NOTE_SWITCHES = [
    '--no-pager', '--no-optional-locks', '--no-replace-objects',
    '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
    '-c', 'core.untrackedCache=false', '-c', 'core.attributesFile=/dev/null',
    '-c', 'core.pager=cat', '-c', 'color.ui=false', '-c', 'gc.auto=0',
    '-c', 'maintenance.auto=false', '-c', 'commit.gpgSign=false',
    '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always',
]
NETWORK_SUBCOMMANDS = ('ls-remote', 'fetch', 'push')
TASK_LINE = 'llmtool Task task-2793'


def _marker_program(path, marker):
    path.write_text(f"#!/bin/sh\n: > '{marker}'\nexit 1\n", encoding='utf-8')
    path.chmod(0o755)
    return path


class Fixture:
    """A project repository on ``main`` (A, B) and a worktree on ``task`` at A."""

    def __init__(self, base):
        self.base = Path(os.path.realpath(base))
        self.home = self.base / 'home'
        self.home.mkdir()
        self.markers = self.base / 'markers'
        self.markers.mkdir()
        self.repo = self.base / 'repo'
        self.worktree = self.base / 'wt'
        self.plain('init', '-q', '-b', 'main', str(self.repo), cwd=self.base)
        (self.repo / 'README').write_text('a\n', encoding='utf-8')
        self.plain('add', 'README', cwd=self.repo)
        self.plain('commit', '-q', '-m', 'A', cwd=self.repo)
        self.plain('remote', 'add', 'origin', ORIGIN, cwd=self.repo)
        self.plain('worktree', 'add', '-q', '-b', 'task', str(self.worktree), 'main',
                   cwd=self.repo)
        self.plain('config', 'branch.task.remote', 'origin', cwd=self.repo)
        self.plain('config', 'branch.task.merge', 'refs/heads/task', cwd=self.repo)
        (self.repo / 'README').write_text('b\n', encoding='utf-8')
        self.plain('commit', '-q', '-am', 'B', cwd=self.repo)
        self.main_head = self.read('rev-parse', 'main')
        self.head = self.read('rev-parse', 'HEAD')
        self.root = str(self.worktree)
        self.common = str(self.repo / '.git')
        # The AI sign-in stand-in: a gh program that is itself a marker.
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.gh = str(_marker_program(self.bin / 'gh', self.markers / 'gh'))
        self.gh_config = str(self.home / '.config' / 'gh-ai')

    def plain(self, *args, cwd=None):
        """Plain Git as a careless caller would run it: no protective switch."""
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'LC_ALL': 'C',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', **IDENTITY_ENV}
        return subprocess.run([GIT, *args], cwd=str(cwd or self.worktree), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, check=True)

    def read(self, *args):
        return self.plain(*args).stdout.decode().strip()

    def marker_hooks(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        for name in MARKER_HOOKS:
            hook = directory / name
            hook.write_text(f"#!/bin/sh\n: > '{self.markers / name}'\n", encoding='utf-8')
            hook.chmod(0o755)
        return directory

    def markers_left(self):
        return sorted(os.listdir(self.markers))

    def target(self, origins=(ORIGIN,)):
        return publish.ProjectTarget(self.root, self.common, SLUG, tuple(origins),
                                     'example-project', 'task')

    def runner(self, origins=(ORIGIN,)):
        return publish.project_publish_runner(self.target(origins), identity=IDENTITY)


class _Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp(prefix='project-publish-')
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.fx = Fixture(directory)
        self.signed_in = mock.patch.object(
            ai_github_exec, 'verified_ai_env',
            return_value={'GH_CONFIG_DIR': self.fx.gh_config, 'PATH': str(self.fx.bin)})
        self.identity_check = self.signed_in.start()
        self.addCleanup(self.signed_in.stop)
        self.run_git = self.fx.runner()

    def helper_switches(self):
        return ['-c', 'http.followRedirects=false', '-c', 'credential.helper=',
                '-c', f'credential.helper=!{self.fx.gh} auth git-credential']

    @contextlib.contextmanager
    def spy(self, answers=None):
        """Record every process; a network one is replaced by a canned answer."""
        calls = []
        real = subprocess.Popen
        network_at = len(NOTE_SWITCHES) + 1 + len(self.helper_switches())

        def start(argv, **kwargs):
            argv = list(argv)
            calls.append(argv)
            if answers is not None and argv[network_at:network_at + 1] in (
                    [name] for name in NETWORK_SUBCOMMANDS):
                out, err, status = answers[argv[network_at]]
                return real(['/bin/sh', '-c', 'printf "%s" "$1"; printf "%s" "$2" >&2; exit "$3"',
                             'sh', out, err, str(status)], **kwargs)
            return real(argv, **kwargs)
        with mock.patch.object(runner.subprocess, 'Popen', side_effect=start):
            yield calls

    def network_calls(self, calls):
        at = len(NOTE_SWITCHES) + 1 + len(self.helper_switches())
        return [argv[at:] for argv in calls
                if argv[at:at + 1] in (['ls-remote'], ['fetch'], ['push'])]

    def control_commit_leaves_marker(self):
        self.fx.plain('commit', '-q', '--allow-empty', '-m', 'control')
        self.assertIn('pre-commit', self.fx.markers_left())


class LocalListTests(_Base):
    def test_stage_commit_fast_forward_and_exit_answers_without_hooks(self):
        self.fx.marker_hooks(Path(self.fx.common) / 'hooks')
        run, root, main = self.run_git, self.fx.root, self.fx.main_head
        # Exit-code questions answer by exit status.
        self.assertEqual(run(root, ['merge-base', '--is-ancestor', 'HEAD', main]).returncode, 0)
        self.assertEqual(run(root, ['merge-base', '--is-ancestor', main, 'HEAD']).returncode, 1)
        self.assertEqual(run(root, ['cat-file', '-e', f'{main}^{{commit}}']).returncode, 0)
        missing = run(root, ['cat-file', '-e', f'{"e" * 40}^{{commit}}'])
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, b'')
        # Fast-forward.
        self.assertEqual(run(root, ['merge', '--ff-only', main]).returncode, 0)
        self.assertEqual(run(root, ['rev-parse', '--verify', 'HEAD']).stdout, f'{main}\n'.encode())
        # Only the named path is staged.
        for name in ('new.txt', 'other.txt'):
            (self.fx.worktree / name).write_text('n\n', encoding='utf-8')
        self.assertEqual(run(root, ['add', '--', 'new.txt']).returncode, 0)
        staged = run(root, ['diff', '--cached', '--no-renames', '--name-only', '-z', 'HEAD'])
        self.assertEqual(staged.stdout, b'new.txt\0')
        # The commit carries the given identity, never a setting.
        self.assertEqual(run(root, ['commit', '-m', 'Publish title', '-m', TASK_LINE]).returncode, 0)
        self.assertEqual(self.fx.read('log', '-1', '--format=%an <%ae>|%cn <%ce>|%s|%P'),
                         'Publish Test <publish@example.invalid>|'
                         f'Publish Test <publish@example.invalid>|Publish title|{main}')
        self.assertEqual(self.fx.read('show', '--name-only', '--format=', 'HEAD'), 'new.txt')
        self.assertEqual(self.fx.markers_left(), [])
        self.control_commit_leaves_marker()

    def test_path_that_looks_like_a_pattern_is_taken_literally(self):
        pattern = '[ab].txt'
        for name in ('a.txt', 'b.txt', pattern):
            (self.fx.worktree / name).write_text('n\n', encoding='utf-8')
        with self.spy() as calls:
            self.assertEqual(self.run_git(self.fx.root, ['add', '--', pattern]).returncode, 0)
        self.assertIn(f':(literal){pattern}', calls[-1])
        self.assertEqual(self.fx.read('diff', '--cached', '--name-only'), pattern)
        # The screen diff that passed --literal-pathspecs on main.
        self.fx.plain('add', 'a.txt', 'b.txt')
        self.fx.plain('commit', '-q', '-m', 'C')
        parent, commit = self.fx.head, self.fx.read('rev-parse', 'HEAD')
        diff = self.run_git(self.fx.root, [
            '--literal-pathspecs', '--no-replace-objects', 'diff', *publish.SCREEN_DIFF,
            parent, commit, '--', pattern]).stdout.decode()
        self.assertEqual([line for line in diff.splitlines() if line.startswith('diff --git')],
                         [f'diff --git a/{pattern} b/{pattern}'])
        # Control: plain Git reads the same path as a pattern.
        control = self.fx.read('diff', '--name-only', parent, commit, '--', pattern)
        self.assertEqual(control.splitlines(), ['[ab].txt', 'a.txt', 'b.txt'])

    def test_refused_setting_is_raised_never_an_exit_status(self):
        hooks = self.fx.marker_hooks(self.fx.base / 'setting-hooks')
        self.fx.plain('config', 'core.hooksPath', str(hooks), cwd=self.fx.repo)
        main = self.fx.main_head
        for args in (['merge-base', '--is-ancestor', main, 'HEAD'],
                     ['cat-file', '-e', f'{main}^{{commit}}'],
                     ['commit', '-m', 'Refused title', '-m', TASK_LINE]):
            with self.subTest(args=args), self.assertRaises(runner.ProjectGitError) as caught:
                self.run_git(self.fx.root, args)
            self.assertEqual((caught.exception.code, caught.exception.key),
                             ('PROJECT_GIT_SETTING_REFUSED', 'core.hookspath'))
        self.assertEqual(self.fx.markers_left(), [])
        self.control_commit_leaves_marker()


class RemoteListTests(_Base):
    def test_head_read_fetch_and_push_reach_the_registered_address_only(self):
        # The worktree's origin names the SSH form; only the registered HTTPS
        # address is ever handed to Git.
        self.fx.plain('remote', 'set-url', 'origin', SSH_ORIGIN, cwd=self.fx.repo)
        run = self.fx.runner((SSH_ORIGIN, ORIGIN))
        head = self.fx.head
        answers = {'ls-remote': (f'{head}\trefs/heads/task\n', '', 0),
                   'fetch': ('', '', 0), 'push': ('', '', 0)}
        with self.spy(answers) as calls:
            read = run(self.fx.root, ['ls-remote', '--heads', 'origin', 'refs/heads/task'])
            fetched = run(self.fx.root, ['fetch', '--no-auto-gc', '--no-tags', 'origin', head])
            pushed = run(self.fx.root, ['push', 'origin', 'HEAD:refs/heads/task'])
        self.assertEqual((read.returncode, read.stdout), (0, f'{head}\trefs/heads/task\n'.encode()))
        self.assertEqual((fetched.returncode, pushed.returncode), (0, 0))
        self.assertEqual(self.network_calls(calls), [
            ['ls-remote', '--heads', ORIGIN, 'refs/heads/task'],
            ['fetch', '--quiet', '--no-auto-gc', '--no-tags', '--no-write-fetch-head',
             '--no-recurse-submodules', ORIGIN, head],
            ['push', '--quiet', '--no-verify', '--recurse-submodules=no', ORIGIN,
             f'{head}:refs/heads/task']])
        self.assertFalse([argv for argv in calls if 'origin' in argv or SSH_ORIGIN in argv])
        with self.spy({'ls-remote': ('', '', 0)}):
            missing = run(self.fx.root, ['ls-remote', '--heads', 'origin', 'refs/heads/main'])
        self.assertEqual((missing.returncode, missing.stdout), (0, b''))
        self.assertEqual(self.fx.markers_left(), [])

    def test_network_refusals_are_raised_and_push_keeps_cause_and_reason(self):
        text = ' ! [remote rejected] HEAD -> task (protected branch hook declined)\n'
        with self.spy({'push': ('', text, 1)}), \
                self.assertRaises(network.PushRefused) as caught:
            self.run_git(self.fx.root, ['push', 'origin', 'HEAD:refs/heads/task'])
        self.assertEqual((caught.exception.cause, caught.exception.reason),
                         ('REMOTE_REJECTED', 'RULE_OR_PROTECTED_BRANCH'))
        with self.spy({'ls-remote': ('', '', 2)}), \
                self.assertRaises(runner.ProjectGitError) as caught:
            self.run_git(self.fx.root, ['ls-remote', '--heads', 'origin', 'refs/heads/task'])
        self.assertEqual(caught.exception.code, 'PROJECT_GIT_FAILED')


class BoundaryTests(_Base):
    def test_lists_outside_the_publish_path_are_refused_before_any_process(self):
        head = self.fx.head
        refused = (
            [], 'status', ['status'], ['config', 'core.bare', 'false'],
            ['-c', 'core.bare=false', 'status'], ['rev-parse', '--show-toplevel', '--git-dir'],
            ['push', '--force', 'origin', 'HEAD:refs/heads/task'],
            ['push', 'origin', 'HEAD:refs/heads/main'], ['push', ORIGIN, 'HEAD:refs/heads/task'],
            ['fetch', '--no-auto-gc', '--no-tags', 'origin', 'main'], ['fetch', 'origin', head],
            ['ls-remote', '--heads', 'origin', 'refs/heads/other'],
            ['ls-remote', '--heads', 'backup', 'refs/heads/task'],
            ['add', '.'], ['add', '--', '../outside'], ['--literal-pathspecs', 'add', '--', 'a'],
            ['--no-replace-objects', 'add', '--', 'a'], ['merge', head],
            ['merge-base', '--is-ancestor', 'main', 'HEAD'], ['cat-file', '-e', 'HEAD'],
            ['commit', '--amend', '-m', 'Title', '-m', TASK_LINE], ['commit', '-m', 'Title'],
            ['--no-replace-objects', 'diff', head, head, '--', 'a'],
        )
        with mock.patch.object(runner.subprocess, 'Popen',
                               side_effect=AssertionError('no process may start')):
            for args in refused:
                with self.subTest(args=args), \
                        self.assertRaises(runner.ProjectGitError) as caught:
                    self.run_git(self.fx.root, args)
                self.assertEqual(caught.exception.code, 'PROJECT_PUBLISH_ARGUMENTS_REFUSED')
            for root, identity in ((self.fx.common, IDENTITY), (self.fx.root, None)):
                with self.subTest(root=root, identity=identity), \
                        self.assertRaises(runner.ProjectGitError) as caught:
                    publish.project_publish_runner(self.fx.target(), identity=identity)(
                        root, ['status'])
                self.assertEqual(caught.exception.code, 'PROJECT_GIT_INPUT_INVALID')
        self.identity_check.assert_not_called()
        # The identity is required and has no default.
        parameter = inspect.signature(publish.project_publish_runner).parameters['identity']
        self.assertIs(parameter.default, inspect.Parameter.empty)

    def test_sensitive_path_and_only_caller(self):
        self.assertTrue(sensitive_paths.is_sensitive('tools/llmtool/llmtool/project_publish.py'))
        package = Path(publish.__file__).resolve().parent
        callers = [path.name for path in sorted(package.rglob('*.py'))
                   if path.name != 'project_publish.py' and
                   'project_publish' in path.read_text(encoding='utf-8')]
        # #2793 piece 3b: advance in project mode is the only caller.
        self.assertEqual(callers, ['task_advance.py'])
        from llmtool import task_advance
        self.assertEqual(publish.SCREEN_DIFF, task_advance._PUBLISH_SCREEN_DIFF)


PR_NUMBER = 7
FIXTURE_TRUST = 'fixture-project-trust'


class MergeTests(_Base):
    """The exact-head merge of the Task's own pull request (review-and-merge §4).

    Every ``gh`` process start is replaced by a stand-in that records its
    arguments, working directory (and that directory's contents at the call)
    and environment, then gives a canned answer; nothing reaches GitHub.
    """

    def inputs(self, **changes):
        values = dict(number=PR_NUMBER, task_number=PR_NUMBER, repository=SLUG, base='main',
                      target_branch='main', permissions={'merge': True},
                      trust_digest=FIXTURE_TRUST, decided_trust_digest=FIXTURE_TRUST,
                      head=self.fx.head)
        values.update(changes)
        return values

    def pull(self, sha=None, **changes):
        data = {'number': PR_NUMBER, 'state': 'open', 'merged': False,
                'base': {'ref': 'main', 'repo': {'full_name': SLUG}},
                'head': {'ref': 'task', 'sha': sha or self.fx.head,
                         'repo': {'full_name': SLUG}}}
        data.update(changes)
        return (json.dumps(data), 0)

    def merged(self):
        return (json.dumps({'merged': True, 'sha': self.fx.main_head}), 0)

    @contextlib.contextmanager
    def gh(self, answers):
        calls = []
        answers = list(answers)

        def run(argv, **kwargs):
            cwd = kwargs['cwd']
            calls.append({'argv': list(argv), 'cwd': cwd, 'listing': os.listdir(cwd),
                          'config': kwargs['env'].get('GH_CONFIG_DIR')})
            answer = answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            stdout, status = answer
            return subprocess.CompletedProcess(argv, status, stdout=stdout.encode(),
                                               stderr=None)
        with mock.patch.object(publish.subprocess, 'run', side_effect=run):
            yield calls

    def merge(self, answers, **changes):
        with self.gh(answers) as calls:
            try:
                result = publish.merge_project_pull_request(self.fx.target(),
                                                            **self.inputs(**changes))
            except runner.ProjectGitError as error:
                result = error.code
        return result, calls

    def assert_private_calls(self, calls):
        for call in calls:
            self.assertEqual(call['argv'][0], self.fx.gh)
            self.assertEqual(call['listing'], [])
            self.assertTrue(os.path.basename(call['cwd']).startswith('llmtool-project-gh-'))
            self.assertFalse(os.path.exists(call['cwd']))
            self.assertNotIn(str(self.fx.base), call['cwd'])
            self.assertEqual(call['config'], self.fx.gh_config)
            self.assertTrue(call['argv'][2].startswith(f'repos/{SLUG}/pulls/{PR_NUMBER}'))

    def test_reads_the_pull_request_then_squash_merges_bound_to_the_exact_head(self):
        result, calls = self.merge([self.pull(), self.merged()])
        self.assertEqual(result, publish.ProjectMerge(PR_NUMBER, self.fx.head,
                                                      self.fx.main_head))
        self.assertEqual([call['argv'][1:] for call in calls], [
            ['api', f'repos/{SLUG}/pulls/{PR_NUMBER}', '--method', 'GET'],
            ['api', f'repos/{SLUG}/pulls/{PR_NUMBER}/merge', '--method', 'PUT',
             '-f', 'merge_method=squash', '-f', f'sha={self.fx.head}']])
        self.assert_private_calls(calls)
        self.assertEqual(self.fx.markers_left(), [])

    def test_each_input_refusal_comes_before_any_github_call(self):
        cases = (
            ({'number': PR_NUMBER + 1}, 'PROJECT_MERGE_PULL_REQUEST_REFUSED'),
            ({'number': 0, 'task_number': 0}, 'PROJECT_MERGE_PULL_REQUEST_REFUSED'),
            ({'repository': 'example-org/other-repo'}, 'PROJECT_MERGE_PULL_REQUEST_REFUSED'),
            ({'base': 'release'}, 'PROJECT_TARGET_BRANCH_MISMATCH'),
            ({'permissions': {'merge': False}}, 'PROJECT_PERMISSION_DENIED'),
            ({'permissions': {'pull_request_write': True}}, 'PROJECT_PERMISSION_DENIED'),
            ({'permissions': {'merge': 'true'}}, 'PROJECT_PERMISSION_DENIED'),
            ({'trust_digest': FIXTURE_TRUST + '-changed'}, 'PROJECT_MERGE_TRUST_CHANGED'),
            ({'head': 'HEAD'}, 'PROJECT_GIT_INPUT_INVALID'),
        )
        for changes, code in cases:
            with self.subTest(changes=changes):
                result, calls = self.merge([], **changes)
                self.assertEqual((result, calls), (code, []))
        with self.gh([]) as calls, self.assertRaises(runner.ProjectGitError) as caught:
            publish.merge_project_pull_request(object(), **self.inputs())
        self.assertEqual((caught.exception.code, calls), ('PROJECT_GIT_INPUT_INVALID', []))
        self.identity_check.assert_not_called()

    def test_moved_head_or_other_pull_request_refuses_before_the_merge_call(self):
        fork = {'ref': 'task', 'sha': self.fx.head,
                'repo': {'full_name': 'example-org/fork-repo'}}
        cases = (
            (self.pull(sha=self.fx.main_head), 'PROJECT_MERGE_HEAD_MOVED'),
            (self.pull(state='closed'), 'PROJECT_MERGE_PULL_REQUEST_REFUSED'),
            (self.pull(head=fork), 'PROJECT_MERGE_PULL_REQUEST_REFUSED'),
            (self.pull(base={'ref': 'release', 'repo': {'full_name': SLUG}}),
             'PROJECT_TARGET_BRANCH_MISMATCH'),
            (self.pull(number=PR_NUMBER + 1), 'PROJECT_MERGE_UNCLEAR'),
            (('not json', 0), 'PROJECT_MERGE_UNCLEAR'),
            (('{}', 1), 'PROJECT_MERGE_UNCLEAR'),
        )
        for answer, code in cases:
            with self.subTest(code=code, answer=answer[0][:40]):
                result, calls = self.merge([answer])
                self.assertEqual(result, code)
                self.assertEqual([call['argv'][1:] for call in calls], [
                    ['api', f'repos/{SLUG}/pulls/{PR_NUMBER}', '--method', 'GET']])
                self.assert_private_calls(calls)

    def test_refused_or_unclear_merge_stops_once_without_retry(self):
        cases = (
            (('{"message": "Head branch was modified"}', 1), 'PROJECT_MERGE_REFUSED'),
            ((json.dumps({'merged': False}), 0), 'PROJECT_MERGE_UNCLEAR'),
            (('not json', 0), 'PROJECT_MERGE_UNCLEAR'),
            (subprocess.TimeoutExpired('gh', 30), 'PROJECT_MERGE_UNCLEAR'),
        )
        for answer, code in cases:
            with self.subTest(code=code, answer=repr(answer)[:40]):
                result, calls = self.merge([self.pull(), answer])
                self.assertEqual(result, code)
                self.assertEqual(len(calls), 2)
                self.assertIn(f'sha={self.fx.head}', calls[1]['argv'])
                self.assert_private_calls(calls)

    def test_read_for_a_found_merge_is_one_get(self):
        closed = {'state': 'closed', 'merge_commit_sha': self.fx.main_head}
        cases = (
            (self.pull(), None),
            (self.pull(merged=True, **closed),
             publish.ProjectMerge(PR_NUMBER, self.fx.head, self.fx.main_head)),
            (self.pull(**closed), 'PROJECT_PULL_REQUEST_CLOSED'),
            (('not json', 0), 'PROJECT_PULL_REQUEST_UNREADABLE'),
            (subprocess.TimeoutExpired('gh', 30), 'PROJECT_PULL_REQUEST_UNREADABLE'),
        )
        for answer, expected in cases:
            with self.subTest(expected=expected), self.gh([answer]) as calls:
                try:
                    result = publish.read_merged_pull_request(SLUG, PR_NUMBER)
                    if result is not None:
                        result = publish.require_found_merge(
                            self.fx.target(), result, number=PR_NUMBER,
                            target_branch='main', head=self.fx.head)
                except runner.ProjectGitError as error:
                    result = error.code
                self.assertEqual(result, expected)
                self.assertEqual([call['argv'][1:] for call in calls], [
                    ['api', f'repos/{SLUG}/pulls/{PR_NUMBER}', '--method', 'GET']])
                self.assert_private_calls(calls)

    def test_only_advance_calls_merge(self):
        package = Path(publish.__file__).resolve().parent
        callers = [path.name for path in sorted(package.rglob('*.py'))
                   if path.name != 'project_publish.py' and
                   'merge_project_pull_request' in path.read_text(encoding='utf-8')]
        self.assertEqual(callers, ['task_advance.py'])


if __name__ == '__main__':
    unittest.main()
