"""#2793 piece 2: the network leg of the protected project Git runner.

Fixtures are throwaway repositories built with the real ``/usr/bin/git``; no
test uses the network or any credential. Where a test needs a network command
to "succeed", a stand-in replaces only that process start: it records the exact
program, arguments, working directory and environment, and starts a harmless
shell that prints a canned answer instead. Marker programs only create a file
in a test-owned marker directory; each refusal test has a control in which
plain Git on the same fixture does start the marker.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import ai_github_exec, sensitive_paths
from llmtool import project_git_network as network
from llmtool import project_git_runner as runner

GIT = '/usr/bin/git'
SLUG = 'example-org/example-repo'
ORIGIN = f'https://github.com/{SLUG}.git'
SSH_ORIGIN = f'git@github.com:{SLUG}.git'
IDENTITY_ENV = {
    'GIT_AUTHOR_NAME': 'Network Test', 'GIT_AUTHOR_EMAIL': 'network@example.invalid',
    'GIT_COMMITTER_NAME': 'Network Test', 'GIT_COMMITTER_EMAIL': 'network@example.invalid',
}
# Design note §4, written out here rather than read from the module.
NOTE_SWITCHES = [
    '--no-pager', '--no-optional-locks', '--no-replace-objects',
    '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
    '-c', 'core.untrackedCache=false', '-c', 'core.attributesFile=/dev/null',
    '-c', 'core.pager=cat', '-c', 'color.ui=false', '-c', 'gc.auto=0',
    '-c', 'maintenance.auto=false', '-c', 'commit.gpgSign=false',
    '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always',
]
NOTE_ENV = {
    'PATH': '/usr/bin:/bin', 'HOME': pwd.getpwuid(os.getuid()).pw_dir,
    'LC_ALL': 'C', 'TMPDIR': '/tmp', 'GIT_CONFIG_NOSYSTEM': '1',
    'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_ATTR_NOSYSTEM': '1',
    'GIT_OPTIONAL_LOCKS': '0', 'GIT_NO_LAZY_FETCH': '1',
    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0',
    'GIT_PAGER': 'cat', 'PAGER': 'cat', 'GIT_ALLOW_PROTOCOL': 'https',
}
RECEIVING_HOOKS = ('pre-receive', 'update', 'post-receive', 'post-update',
                   'reference-transaction', 'proc-receive')
NETWORK_SUBCOMMANDS = ('ls-remote', 'fetch', 'push')


def _marker_program(path, marker):
    path.write_text(f"#!/bin/sh\n: > '{marker}'\nexit 1\n", encoding='utf-8')
    path.chmod(0o755)
    return path


class Fixture:
    """A project repository on ``main`` and a registered worktree on ``task``."""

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
        self.head = self.read('rev-parse', 'HEAD')
        self.root = str(self.worktree)
        self.common = str(self.repo / '.git')
        # The AI sign-in stand-in: a gh program that is itself a marker.
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.gh = str(_marker_program(self.bin / 'gh', self.markers / 'gh'))
        self.gh_config = str(self.home / '.config' / 'gh-ai')

    def plain(self, *args, cwd=None, env=None):
        """Plain Git as a careless caller would run it: no protective switch."""
        base = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'LC_ALL': 'C',
                'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                **IDENTITY_ENV, **(env or {})}
        return subprocess.run([GIT, *args], cwd=str(cwd or self.worktree), env=base,
                              stdin=subprocess.DEVNULL, capture_output=True, check=False)

    def read(self, *args):
        result = self.plain(*args)
        assert result.returncode == 0, args
        return result.stdout.decode().strip()

    def receiving(self):
        """A local bare repository whose own hooks are marker programs."""
        receiving = self.base / 'receiving.git'
        self.plain('init', '-q', '--bare', str(receiving), cwd=self.base)
        for name in RECEIVING_HOOKS:
            _marker_program(receiving / 'hooks' / name, self.markers / name)
        return receiving

    def markers_left(self):
        return sorted(os.listdir(self.markers))

    def clear_markers(self):
        for name in os.listdir(self.markers):
            os.unlink(self.markers / name)

    def call(self, operation, origins=(ORIGIN,), commit=None):
        if operation == 'ls-remote':
            return network.read_remote_head(self.root, self.common, SLUG, list(origins), 'task')
        if operation == 'fetch':
            return network.fetch_commit(self.root, self.common, SLUG, list(origins),
                                        commit or self.head)
        return network.push_commit(self.root, self.common, SLUG, list(origins), self.head,
                                   'task')


class _Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp(prefix='project-git-network-')
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.fx = Fixture(directory)
        self.signed_in = mock.patch.object(
            ai_github_exec, 'verified_ai_env',
            return_value={'GH_CONFIG_DIR': self.fx.gh_config, 'PATH': str(self.fx.bin)})
        self.identity_check = self.signed_in.start()
        self.addCleanup(self.signed_in.stop)

    def helper_switches(self):
        return ['-c', 'http.followRedirects=false', '-c', 'credential.helper=',
                '-c', f'credential.helper=!{self.fx.gh} auth git-credential']

    @contextlib.contextmanager
    def spy(self, answers=None):
        """Record every process; a network one is replaced by a canned answer."""
        calls = []
        real = subprocess.Popen

        def start(argv, **kwargs):
            argv = list(argv)
            subcommand = argv[len(NOTE_SWITCHES) + 1 + len(self.helper_switches())] \
                if len(argv) > len(NOTE_SWITCHES) + 7 else None
            calls.append({'argv': argv, 'env': kwargs.get('env'), 'cwd': kwargs.get('cwd')})
            if answers is not None and subcommand in NETWORK_SUBCOMMANDS:
                record = calls[-1]
                # What a careless reader would see in the private repository now.
                record['settings'] = real(
                    [*argv[:len(NOTE_SWITCHES) + 7], 'config', '--list', '-z',
                     '--show-scope', '--includes'], **{**kwargs, 'stderr': subprocess.DEVNULL}
                ).communicate()[0]
                record['private_mode'] = stat.S_IMODE(os.lstat(kwargs['cwd']).st_mode)
                out, err, status = answers[subcommand]
                return real(['/bin/sh', '-c', 'printf "%s" "$1"; printf "%s" "$2" >&2; exit "$3"',
                             'sh', out, err, str(status)], **kwargs)
            return real(argv, **kwargs)
        with mock.patch.object(runner.subprocess, 'Popen', side_effect=start):
            yield calls

    def network_calls(self, calls):
        return [call for call in calls
                if call['argv'][len(NOTE_SWITCHES) + 7:][:1] in
                (['ls-remote'], ['fetch'], ['push'])]


class ArgumentAndEnvironmentTests(_Base):
    CALLER = {
        'GIT_DIR': '/nonexistent-dir', 'GIT_SSH_COMMAND': 'false', 'GIT_SSH': 'false',
        'GIT_PROXY_COMMAND': 'false', 'GIT_ASKPASS': 'false', 'SSH_ASKPASS': 'false',
        'http_proxy': 'http://proxy.invalid:1', 'HTTPS_PROXY': 'http://proxy.invalid:1',
        'ALL_PROXY': 'http://proxy.invalid:1', 'GIT_EXEC_PATH': '/nonexistent-dir',
        'GIT_CONFIG_COUNT': '2', 'GIT_CONFIG_KEY_0': 'url.file:///x/.insteadOf',
        'GIT_CONFIG_VALUE_0': 'https://github.com/', 'GIT_CONFIG_KEY_1': 'credential.helper',
        'GIT_CONFIG_VALUE_1': 'store', 'GIT_CONFIG_PARAMETERS': "'http.proxy'='x'",
        'PATH': '/nonexistent-dir:/usr/bin:/bin', 'GIT_ALLOW_PROTOCOL': 'file:ext:ssh',
    }

    def test_exact_program_switches_arguments_directory_and_environment(self):
        head = self.fx.head
        answers = {'ls-remote': (f'{head}\trefs/heads/task\n', '', 0),
                   'fetch': ('', '', 0), 'push': ('', '', 0)}
        refs_before = self.fx.read('for-each-ref')
        expected_args = {
            'ls-remote': ['ls-remote', '--heads', ORIGIN, 'refs/heads/task'],
            'fetch': ['fetch', '--quiet', '--no-auto-gc', '--no-tags', '--no-write-fetch-head',
                      '--no-recurse-submodules', ORIGIN, head],
            'push': ['push', '--quiet', '--no-verify', '--recurse-submodules=no', ORIGIN,
                     f'{head}:refs/heads/task'],
        }
        objects = {'ls-remote': {}, 'fetch': {'GIT_OBJECT_DIRECTORY': self.fx.common + '/objects'},
                   'push': {'GIT_ALTERNATE_OBJECT_DIRECTORIES': self.fx.common + '/objects'}}
        for origins in ((ORIGIN,), (SSH_ORIGIN,), (SSH_ORIGIN, ORIGIN)):
            for operation in NETWORK_SUBCOMMANDS:
                with self.subTest(origins=origins, operation=operation):
                    # The worktree's own origin is one the registration covers.
                    self.fx.plain('remote', 'set-url', 'origin', origins[0], cwd=self.fx.repo)
                    with mock.patch.dict(os.environ, self.CALLER), self.spy(answers) as calls:
                        result = self.fx.call(operation, origins)
                    self.assertEqual(result, head if operation == 'ls-remote' else None)
                    [call] = self.network_calls(calls)
                    private = call['cwd']
                    self.assertEqual(call['argv'], [GIT, *NOTE_SWITCHES, *self.helper_switches(),
                                                    *expected_args[operation]])
                    self.assertEqual(call['env'], {**NOTE_ENV, 'GH_CONFIG_DIR': self.fx.gh_config,
                                                   'GIT_DIR': private, **objects[operation]})
                    self.assertEqual(call['private_mode'], 0o700)
                    self.assertFalse(os.path.exists(private))
                    self.assertNotIn(private, (self.fx.root, self.fx.common))
                    # The settings in effect there: exactly the expected set; the
                    # project's (remote, branch) entries are not visible.
                    entries = runner.parse_settings(call['settings'])
                    self.assertEqual(
                        [(s, k, v) for s, k, v in entries if s != 'command'],
                        [('local', 'core.repositoryformatversion', '0'),
                         ('local', 'core.bare', 'true')])
                    self.assertEqual(
                        [(k, v) for s, k, v in entries if s == 'command'],
                        [*((k.lower(), v) for k, v in runner.COMMAND_SETTINGS),
                         ('http.followredirects', 'false'), ('credential.helper', ''),
                         ('credential.helper', f'!{self.fx.gh} auth git-credential')])
                    # Every process before it: piece 1's worktree checks, then the
                    # private settings read; nothing else.
                    subcommands = [c['argv'][len(NOTE_SWITCHES) + 1] for c in calls[:-1]]
                    self.assertEqual(subcommands, ['rev-parse', 'config', 'ls-files', 'config',
                                                   '-c'])
        self.assertEqual(self.identity_check.call_count, 9)
        self.assertEqual(network.NETWORK_TIMEOUT, 30)
        self.assertEqual(self.fx.read('for-each-ref'), refs_before)
        self.assertEqual(self.fx.markers_left(), [])

    def test_failed_push_reports_mains_cause_word_and_no_error_text(self):
        text = ' ! [rejected]  task -> task (non-fast-forward)\nexample-detail-3391\n'
        with self.spy({'push': ('', text, 1)}), \
                self.assertRaises(network.PushRefused) as caught:
            self.fx.call('push')
        error = caught.exception
        self.assertEqual((error.code, error.cause, error.reason, error.exit_status),
                         ('PROJECT_GIT_PUSH_FAILED', 'NON_FAST_FORWARD', None, 1))
        self.assertNotIn('example-detail-3391', repr(vars(error)) + str(error))

    def test_remote_answer_without_the_branch_or_malformed(self):
        for answer, expected in (('', None), ('zz\trefs/heads/task\n', 'invalid'),
                                 (f'{self.fx.head}\trefs/heads/other/task\n', None)):
            with self.subTest(answer=answer), self.spy({'ls-remote': (answer, '', 0)}):
                if expected is None:
                    self.assertIsNone(self.fx.call('ls-remote'))
                else:
                    with self.assertRaises(runner.ProjectGitError) as caught:
                        self.fx.call('ls-remote')
                    self.assertEqual(caught.exception.code, 'PROJECT_GIT_REMOTE_ANSWER_INVALID')

    def test_unexpected_private_setting_refuses_before_the_command(self):
        extra = network.PRIVATE_CONFIG + '[zzexample]\n\tflag = 1\n'
        with mock.patch.object(network, 'PRIVATE_CONFIG', extra), \
                self.spy({'ls-remote': ('', '', 0)}) as calls, \
                self.assertRaises(runner.ProjectGitError) as caught:
            self.fx.call('ls-remote')
        self.assertEqual((caught.exception.code, caught.exception.scope, caught.exception.key),
                         ('PROJECT_GIT_SETTING_REFUSED', 'local', 'zzexample.flag'))
        self.assertEqual(self.network_calls(calls), [])


class TransportRefusalTests(_Base):
    """Addresses other than HTTPS: Git refuses them before any program starts."""

    def addresses(self):
        receiving = self.fx.receiving()
        # The receiver's branch holds history the project lacks, so a fetch
        # from it must pack objects.
        source = self.fx.base / 'source'
        self.fx.plain('init', '-q', '-b', 'task', str(source), cwd=self.fx.base)
        self.fx.plain('commit', '-q', '--allow-empty', '-m', 'S', cwd=source)
        self.fx.plain('-c', 'core.hooksPath=/dev/null', 'fetch', '-q', str(source),
                      'task:refs/heads/task', cwd=receiving)
        self.source_head = self.fx.plain('rev-parse', 'task', cwd=source).stdout.strip()
        ext = _marker_program(self.fx.base / 'ext-program', self.fx.markers / 'ext')
        ssh = _marker_program(self.fx.base / 'ssh-program', self.fx.markers / 'ssh')
        pack_hook = _marker_program(self.fx.base / 'pack-hook', self.fx.markers / 'pack-hook')
        settings = self.fx.base / 'caller-global.cfg'
        settings.write_text(f'[protocol]\n\tallow = always\n'
                            f'[uploadpack]\n\tpackObjectsHook = {pack_hook}\n',
                            encoding='utf-8')
        # A caller environment that makes plain Git start each marker.
        caller = {'GIT_SSH_COMMAND': str(ssh), 'GIT_CONFIG_GLOBAL': str(settings)}
        return caller, (
            ('program transport', f'ext::{ext}', {'ext'}),
            ('local path', str(receiving), set(RECEIVING_HOOKS)),
            ('file address', f'file://{receiving}', set(RECEIVING_HOOKS)),
            ('ssh address', 'git@example.invalid:example-org/example-repo.git', {'ssh'}),
        )

    def plain_network(self, operation, address, caller):
        """The control: the same command, plain Git, careless environment."""
        args = {'ls-remote': ('ls-remote', address, 'refs/heads/task'),
                'fetch': ('fetch', '--no-write-fetch-head', address, 'refs/heads/task'),
                'push': ('push', address, 'HEAD:refs/heads/control')}[operation]
        return self.fx.plain(*args, env=caller)

    def test_non_https_addresses_refused_and_no_marker(self):
        caller, cases = self.addresses()
        receiving = self.fx.base / 'receiving.git'
        for label, address, markers in cases:
            for operation in NETWORK_SUBCOMMANDS:
                with self.subTest(address=label, operation=operation):
                    refs = self.fx.plain('for-each-ref', cwd=receiving).stdout
                    with mock.patch.object(network, 'registered_address',
                                           return_value=address), \
                            mock.patch.dict(os.environ, caller), \
                            self.spy() as calls, \
                            self.assertRaises(runner.ProjectGitError) as caught:
                        # A commit the project lacks, so the fetch must reach out.
                        self.fx.call(operation, commit=self.source_head.decode())
                    self.assertIn(caught.exception.code,
                                  ('PROJECT_GIT_FAILED', 'PROJECT_GIT_PUSH_FAILED'))
                    self.assertEqual(len(self.network_calls(calls)), 1)
                    self.assertEqual(self.fx.markers_left(), [])
                    self.assertEqual(self.fx.plain('for-each-ref', cwd=receiving).stdout, refs)
                    # Control: plain Git reaches the same address and starts the
                    # marker (a local read starts no program: it reads the head).
                    control = self.plain_network(operation, address, caller)
                    left = set(self.fx.markers_left())
                    if operation == 'ls-remote' and label in ('local path', 'file address'):
                        self.assertEqual(control.returncode, 0)
                        self.assertIn(self.source_head, control.stdout)
                    elif operation == 'fetch' and label in ('local path', 'file address'):
                        self.assertEqual(left, {'pack-hook'})
                    else:
                        self.assertTrue(left and left <= markers | {'pack-hook'}, left)
                    self.fx.clear_markers()
                    self.fx.plain('-c', 'core.hooksPath=/dev/null', 'update-ref', '-d',
                                  'refs/heads/control', cwd=receiving)


class WorktreeSettingRefusalTests(_Base):
    """Settings that name another address refuse on the key before any command."""

    def cases(self, receiving):
        included = self.fx.base / 'included.cfg'
        included.write_text(f'[remote "origin"]\n\tpushurl = {receiving}\n', encoding='utf-8')
        return (
            ('push address', [('remote.origin.pushurl', str(receiving))],
             ('local', 'remote.origin.pushurl'), ('push', 'origin', 'HEAD:refs/heads/c')),
            ('second remote', [('remote.backup.url', str(receiving))],
             ('local', 'remote.backup.url'), ('push', 'backup', 'HEAD:refs/heads/c')),
            ('address rewrite', [(f'url.file://{receiving}.insteadOf', ORIGIN)],
             ('local', 'url.*.insteadof'), ('push', ORIGIN, 'HEAD:refs/heads/c')),
            ('included push address', [('include.path', str(included))],
             ('local', 'include.path'), ('push', 'origin', 'HEAD:refs/heads/c')),
        )

    def test_worktree_address_settings_refused_and_no_marker_in_receiver(self):
        receiving = self.fx.receiving()
        for label, settings, refused, control in self.cases(receiving):
            for operation in NETWORK_SUBCOMMANDS:
                with self.subTest(setting=label, operation=operation):
                    for key, value in settings:
                        self.fx.plain('config', key, value, cwd=self.fx.repo)
                    with self.spy() as calls, \
                            self.assertRaises(runner.ProjectGitError) as caught:
                        self.fx.call(operation)
                    error = caught.exception
                    self.assertEqual(error.code, 'PROJECT_GIT_SETTING_REFUSED')
                    self.assertIn(refused, error.refused)
                    self.assertNotIn(str(receiving), str(error) + repr(error.refused))
                    self.assertEqual([c['cwd'] for c in calls], [self.fx.root] * len(calls))
                    self.assertLessEqual(
                        {c['argv'][len(NOTE_SWITCHES) + 1] for c in calls},
                        {'rev-parse', 'config'})
                    self.identity_check.assert_not_called()
                    self.assertEqual(self.fx.markers_left(), [])
                    # Control: plain Git follows the setting into the receiver.
                    self.fx.plain(*control, env={'GIT_ALLOW_PROTOCOL': 'file'})
                    self.assertTrue(set(self.fx.markers_left()) & set(RECEIVING_HOOKS))
                    self.fx.clear_markers()
                    for key, _ in settings:
                        self.fx.plain('config', '--unset-all', key, cwd=self.fx.repo)
                    self.fx.plain('-c', 'core.hooksPath=/dev/null', 'update-ref', '-d',
                                  'refs/heads/c', cwd=receiving)


class NoProcessRefusalTests(_Base):
    def refuse(self, code, call):
        with mock.patch.object(runner.subprocess, 'Popen',
                               side_effect=AssertionError('no process may start')), \
                self.assertRaises(runner.ProjectGitError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        self.identity_check.assert_not_called()

    def test_uncovered_slug_or_address_refused(self):
        other = 'https://github.com/other-org/other-repo.git'
        for slug, origins in (('other-org/other-repo', [ORIGIN]),
                              (SLUG, [other]), (SLUG, [ORIGIN, other]),
                              (SLUG, [f'file:///tmp/{SLUG}.git']), (SLUG, []),
                              (SLUG, [ORIGIN, ORIGIN]), ('example-org/..', [ORIGIN]),
                              (SLUG, ORIGIN)):
            for operation in (network.read_remote_head, network.fetch_commit):
                with self.subTest(slug=slug, origins=origins, operation=operation.__name__):
                    last = 'task' if operation is network.read_remote_head else self.fx.head
                    self.refuse('PROJECT_GIT_ADDRESS_REFUSED', lambda: operation(
                        self.fx.root, self.fx.common, slug, origins, last))

    def test_ssh_only_registration_is_reached_as_https_of_the_same_slug(self):
        with mock.patch.object(runner.subprocess, 'Popen',
                               side_effect=AssertionError('no process may start')):
            self.assertEqual(network.registered_address(SLUG, [SSH_ORIGIN]), ORIGIN)
            self.assertEqual(network.registered_address(SLUG, [SSH_ORIGIN, ORIGIN]), ORIGIN)

    def test_invalid_branch_commit_or_paths_refused(self):
        head = self.fx.head
        for branch in ('', '-task', '+task', 'a..b', 'HEAD', 'x.lock', 'a:b', 'a b',
                       'task/', '.hidden', None):
            with self.subTest(branch=branch):
                self.refuse('PROJECT_GIT_INPUT_INVALID', lambda: network.push_commit(
                    self.fx.root, self.fx.common, SLUG, [ORIGIN], head, branch))
                self.refuse('PROJECT_GIT_INPUT_INVALID', lambda: network.read_remote_head(
                    self.fx.root, self.fx.common, SLUG, [ORIGIN], branch))
        for commit in ('HEAD', 'main', head[:39], head + '0', head.upper(), '0' * 40,
                       f'{head}:refs/heads/x', None):
            with self.subTest(commit=commit):
                self.refuse('PROJECT_GIT_INPUT_INVALID', lambda: network.push_commit(
                    self.fx.root, self.fx.common, SLUG, [ORIGIN], commit, 'task'))
                self.refuse('PROJECT_GIT_INPUT_INVALID', lambda: network.fetch_commit(
                    self.fx.root, self.fx.common, SLUG, [ORIGIN], commit))
        for root, common in (('wt', self.fx.common), (self.fx.root, self.fx.common + '/'),
                             (self.fx.root + '/../wt', self.fx.common)):
            with self.subTest(root=root, common=common):
                self.refuse('PROJECT_GIT_INPUT_INVALID', lambda: network.fetch_commit(
                    root, common, SLUG, [ORIGIN], head))


class ModuleBoundaryTests(unittest.TestCase):
    def test_sensitive_path_and_no_caller_but_project_publish(self):
        self.assertTrue(sensitive_paths.is_sensitive(
            'tools/llmtool/llmtool/project_git_network.py'))
        package = Path(network.__file__).resolve().parent
        callers = [path.name for path in sorted(package.rglob('*.py'))
                   if path.name != 'project_git_network.py' and
                   'project_git_network' in path.read_text(encoding='utf-8')]
        # #2793 piece 3: exactly the publish-shaped runner, which has no caller.
        self.assertEqual(callers, ['project_publish.py'])


if __name__ == '__main__':
    unittest.main()
