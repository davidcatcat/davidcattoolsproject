"""#4950: a practice repository inside a run directory on another host.

No network and no real SSH: as in the #3718 directory tests, the injected
transport runs the module's fixed host program as a local subprocess against
temporary repositories.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_remote_run_dir_3718 as directory_tests
from llmtool import remote_run_dir as rrd

USER, HOST = directory_tests.USER, directory_tests.HOST
_git, _words = directory_tests._git, directory_tests._words
REPO_NAME = 'host-side-original'
FILES = {'.gitattributes', '.gitignore', 'dir/b.txt', 'kept.log', 'link', 'run.sh',
         'windows.txt'}


class LocalHost:
    """Run the fixed host program locally, with extra environment values."""

    def __init__(self):
        self.calls = []
        self.extra = {}

    def __call__(self, argv, script, timeout):
        self.calls.append(_words(argv))
        return subprocess.run([sys.executable, *directory_tests.FLAGS, *_words(argv)],
                              input=script.encode('utf-8'), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, check=False,
                              env={**directory_tests._env(), **self.extra})


@unittest.skipUnless(shutil.which('git'), 'git is required')
@unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
                 'the host program refuses to run as root')
class PracticeRepositoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup)
        self.root = Path(self._tmp.name)
        if not rrd._absolute(str(self.root)):
            self.skipTest('temporary path has characters the module refuses')
        self.repo = self.root / REPO_NAME
        _git('init', '-q', self.repo)
        (self.repo / 'dir').mkdir()
        (self.repo / 'dir' / 'b.txt').write_bytes(b'beta\n')
        (self.repo / 'run.sh').write_bytes(b'#!/bin/sh\necho run\n')
        os.chmod(self.repo / 'run.sh', 0o755)
        os.symlink('run.sh', self.repo / 'link')
        (self.repo / '.gitignore').write_bytes(b'*.log\n')
        (self.repo / 'kept.log').write_bytes(b'ignored but committed\n')
        # Committed bytes that the commit's own attributes would convert.
        (self.repo / 'windows.txt').write_bytes(b'one\r\ntwo\n')
        _git('-C', self.repo, 'add', '-f', '-A')
        (self.repo / '.gitattributes').write_bytes(b'*.txt text eol=crlf\n')
        _git('-C', self.repo, 'add', '.gitattributes')
        _git('-C', self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
             '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'one')
        self.sha = _git('-C', self.repo, 'rev-parse', 'HEAD')
        self.base = self.root / 'runs'
        self.base.mkdir()
        self.host = LocalHost()

    def _cleanup(self):
        for root, dirs, _ in os.walk(self._tmp.name):
            for name in dirs:
                path = os.path.join(root, name)
                if not os.path.islink(path):
                    os.chmod(path, 0o700)
        self._tmp.cleanup()

    def where(self):
        return dict(user=USER, host=HOST, timeout=120, base=str(self.base), transport=self.host)

    def prepare(self, **option):
        return rrd.prepare(repo_path=str(self.repo), sha=self.sha, ref='main', **self.where(),
                           **option)

    def prepared(self):
        reply = self.prepare(practice=True)
        self.assertTrue(reply['ok'], reply)
        return Path(reply['directory'])

    def collect(self, directory, **option):
        return rrd.collect(repo_path=str(self.repo), directory=str(directory), sha=self.sha,
                           max_file_bytes=65536, max_total_bytes=1 << 20, max_entries=200,
                           **self.where(), **option)

    def counts(self, directory, **option):
        return rrd.changed_counts(repo_path=str(self.repo), directory=str(directory),
                                  sha=self.sha, **self.where(), **option)

    def found(self, directory, **option):
        reply = self.collect(directory, **option)
        self.assertTrue(reply['ok'], reply)
        return {entry['path']: (entry['status'], entry['kind']) for entry in reply['entries']}

    def shim(self, body):
        """Put a ``git`` before the real one on the host program's PATH."""
        folder = self.root / 'shim'
        folder.mkdir(exist_ok=True)
        (folder / 'git').write_text(
            '#!/bin/sh\n' + body + '\nexec "' + shutil.which('git') + '" "$@"\n',
            encoding='utf-8')
        os.chmod(folder / 'git', 0o755)
        self.host.extra['PATH'] = str(folder) + os.pathsep + os.environ['PATH']

    def script(self, name, marker):
        path = self.root / name
        path.write_text('#!/bin/sh\ntouch "' + str(marker) + '"\n', encoding='utf-8')
        os.chmod(path, 0o755)
        return path

    # Prepare -------------------------------------------------------------

    def test_one_starting_commit_holds_every_file_and_links_to_nothing(self):
        reply = self.prepare(practice=True)
        self.assertEqual(reply, {'ok': True, 'directory': reply.get('directory'),
                                 'commit': self.sha, 'practice': True})
        directory = Path(reply['directory'])
        self.assertEqual(_git('-C', directory, 'rev-list', '--all', '--count'), '1')
        self.assertEqual(_git('-C', directory, 'for-each-ref', '--format=%(refname)'),
                         'refs/heads/practice')
        self.assertEqual(_git('-C', directory, 'symbolic-ref', 'HEAD'), 'refs/heads/practice')
        self.assertEqual(set(_git('-C', directory, 'ls-files').split('\n')), FILES)
        # Same tree: the same bytes and modes as the commit, nothing converted.
        self.assertEqual(_git('-C', directory, 'rev-parse', 'HEAD^{tree}'),
                         _git('-C', self.repo, 'rev-parse', 'HEAD^{tree}'))
        self.assertEqual(_git('-C', directory, 'status', '--porcelain'), '')
        self.assertEqual(_git('-C', directory, 'log', '--format=%an|%ae|%cn|%ce'),
                         'Practice|practice@example.invalid|Practice|practice@example.invalid')
        self.assertEqual(_git('-C', directory, 'remote'), '')
        settings = _git('-C', directory, 'config', '--local', '--list', '--name-only').split('\n')
        self.assertEqual({name for name in settings if not name.startswith('core.')},
                         {'user.name', 'user.email', 'gc.auto', 'maintenance.auto'})
        self.assertLessEqual({name for name in settings if name.startswith('core.')},
                             {'core.repositoryformatversion', 'core.filemode', 'core.bare',
                              'core.logallrefupdates', 'core.ignorecase',
                              'core.precomposeunicode', 'core.symlinks'})
        git_dir = directory / '.git'
        for name in ('hooks', 'objects/info/alternates', 'commondir', 'FETCH_HEAD'):
            self.assertFalse(os.path.lexists(git_dir / name), name)
        for root, _, names in os.walk(git_dir):
            for name in names:
                self.assertNotIn(REPO_NAME.encode(), (Path(root) / name).read_bytes(), name)
        # Going back to the saved state gives the committed bytes again.
        (directory / 'windows.txt').unlink()
        (directory / 'dir' / 'b.txt').write_bytes(b'other\n')
        _git('-C', directory, 'checkout', '-q', '--', '.')
        self.assertEqual(self.found(directory, practice=True), {})

    def test_settings_and_hooks_of_the_user_are_not_taken(self):
        marker = self.root / 'started'
        program = self.script('program', marker)
        template = self.root / 'template'
        (template / 'hooks').mkdir(parents=True)
        for name in ('pre-commit', 'post-commit', 'reference-transaction', 'post-index-change'):
            shutil.copy(program, template / 'hooks' / name)
        home = self.root / 'user-home'
        home.mkdir()
        (home / 'settings').write_text(
            '[init]\n\ttemplateDir = {0}\n\tdefaultBranch = theirs\n'
            '[core]\n\thooksPath = {0}/hooks\n[user]\n\tname = Someone\n'
            '[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = {1}\n'
            '[remote "theirs"]\n\turl = {0}\n'.format(template, program), encoding='utf-8')
        shutil.copy(home / 'settings', home / '.gitconfig')
        # By the user's settings file, then also by the environment.
        for extra in ({'GIT_CONFIG_GLOBAL': str(home / 'settings')},
                      {'GIT_CONFIG_GLOBAL': str(home / '.gitconfig'), 'HOME': str(home),
                       'GIT_TEMPLATE_DIR': str(template), 'GIT_AUTHOR_NAME': 'Someone',
                       'GIT_ALTERNATE_OBJECT_DIRECTORIES': str(self.repo / '.git' / 'objects')}):
            with self.subTest(extra=sorted(extra)):
                self.host.extra = extra
                directory = self.prepared()
                self.assertFalse(os.path.lexists(marker))
                self.assertFalse(os.path.lexists(directory / '.git' / 'hooks'))
                self.assertEqual(_git('-C', directory, 'log', '--format=%an|%cn|%G?'),
                                 'Practice|Practice|N')
                self.assertEqual(_git('-C', directory, 'remote'), '')
                self.assertEqual(_git('-C', directory, 'symbolic-ref', 'HEAD'),
                                 'refs/heads/practice')
                # Every object is its own: complete without any other place.
                _git('-C', directory, 'fsck', '--full', '--strict')

    def test_a_failed_creation_has_its_own_code_and_leaves_nothing_behind(self):
        cases = {
            'cannot start': 'case " $* " in *" --template= "*) exit 1;; esac',
            'cannot commit': 'case " $* " in *" commit "*) exit 1;; esac',
            # Every command answers success, but the commit lacks the files.
            'not whole': 'case " $* " in *" add "*) exit 0;; esac',
        }
        for name, body in cases.items():
            with self.subTest(case=name):
                self.shim(body)
                self.host.calls = []
                self.assertEqual(self.prepare(practice=True),
                                 {'ok': False, 'code': 'PRACTICE_FAILED',
                                  'removal': 'ALREADY_GONE'})
                self.assertEqual(list(self.base.iterdir()), [])
                self.assertEqual([words[0] for words in self.host.calls], ['prepare', 'remove'])

    # Collect, counts and remove ------------------------------------------

    def test_committed_and_uncommitted_changes_come_back_and_a_removed_file_does_not(self):
        directory = self.prepared()
        (directory / 'dir' / 'b.txt').write_bytes(b'saved\n')
        (directory / 'saved.txt').write_bytes(b'saved\n')
        (directory / 'gone.txt').write_bytes(b'gone\n')
        _git('-C', directory, 'add', '-A')
        _git('-C', directory, 'commit', '-q', '-m', 'a state')
        (directory / 'gone.txt').unlink()
        _git('-C', directory, 'commit', '-q', '-a', '-m', 'another state')
        (directory / 'run.sh').write_bytes(b'#!/bin/sh\necho no\n')
        (directory / 'loose.txt').write_bytes(b'loose\n')
        # Not opened: collection works although nobody can read it.
        os.chmod(directory / '.git', 0)
        self.assertEqual(self.found(directory, practice=True), {
            'dir/b.txt': ('changed', 'file'), 'saved.txt': ('added', 'file'),
            'run.sh': ('changed', 'file'), 'loose.txt': ('added', 'file')})
        self.assertEqual(self.counts(directory, practice=True),
                         {'changed_files': 4, 'changed_bytes': 6 + 6 + 18 + 6})
        self.assertEqual(rrd.remove(directory=str(directory), **self.where()),
                         {'ok': True, 'state': 'REMOVED'})
        self.assertEqual(list(self.base.iterdir()), [])

    def test_a_hook_and_a_setting_written_by_the_run_are_not_started(self):
        directory = self.prepared()
        marker, log = self.root / 'started', self.root / 'log'
        program = self.script('program', marker)
        hooks = directory / '.git' / 'hooks'
        hooks.mkdir()
        for name in ('post-index-change', 'reference-transaction', 'pre-commit'):
            shutil.copy(program, hooks / name)
        _git('-C', directory, 'config', 'core.fsmonitor', program)
        (directory / '.git' / 'info' / 'exclude').write_bytes(b'new.txt\n')
        (directory / 'new.txt').write_bytes(b'new\n')
        # The trap works: Git in that directory would start the program.
        _git('-C', directory, 'status')
        self.assertTrue(marker.exists())
        marker.unlink()
        self.shim('printf "%s\\n" "$PWD|$GIT_DIR|$*" >> "' + str(log) + '"')
        self.assertEqual(self.found(directory, practice=True), {'new.txt': ('added', 'file')})
        self.assertEqual(self.counts(directory, practice=True),
                         {'changed_files': 1, 'changed_bytes': 4})
        self.assertFalse(marker.exists())
        used = log.read_text(encoding='utf-8')
        self.assertIn(str(self.repo), used)
        self.assertNotIn(str(directory), used)

    def test_any_other_git_entry_comes_back(self):
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()

        def as_file(directory):
            shutil.rmtree(directory / '.git')
            (directory / '.git').write_bytes(b'gitdir: elsewhere\n')

        def as_link(directory):
            shutil.rmtree(directory / '.git')
            os.symlink(str(elsewhere), directory / '.git')

        def deeper(directory):
            (directory / 'dir' / '.git').mkdir()
            (directory / 'dir' / '.git' / 'config').write_bytes(b'')

        for change, expected in ((as_file, {'.git': ('added', 'file')}),
                                 (as_link, {'.git': ('added', 'symlink')}),
                                 (deeper, {'dir/.git/config': ('added', 'file')})):
            with self.subTest(case=change.__name__):
                directory = self.prepared()
                change(directory)
                self.assertEqual(self.found(directory, practice=True), expected)

    # Without the option, and the caller's own checks ---------------------

    def test_without_the_option_all_is_as_before(self):
        reply = self.prepare()
        self.assertEqual(set(reply), {'ok', 'directory', 'commit'})
        directory = Path(reply['directory'])
        self.assertFalse(os.path.lexists(directory / '.git'))
        # A repository the run makes itself is not found out: it comes back.
        (directory / '.git').mkdir()
        (directory / '.git' / 'config').write_bytes(b'abc')
        self.assertEqual(self.found(directory), {'.git/config': ('added', 'file')})
        self.assertEqual(self.counts(directory), {'changed_files': 1, 'changed_bytes': 3})
        start = ['120', str(self.base), str(directory), str(self.repo), self.sha]
        nonce = self.host.calls[0][-1]
        self.assertEqual(self.host.calls, [
            ['prepare', *start, 'main', nonce],
            ['collect', *start, '65536', str(1 << 20), '200'],
            ['counts', *start]])
        self.assertRegex(nonce, r'\A[0-9a-f]{32}\Z')


class CallerChecksTests(unittest.TestCase):
    sha = '0123456789abcdef0123456789abcdef01234567'
    directory = '/tmp/llmtool-run-dir.' + 'e' * 32 + '/files'

    def call(self, operation, answer, practice=True):
        """Call ``operation`` with a host that gives ``answer(words)``."""
        def reply(words):
            value = ({'ok': True, 'state': 'REMOVED'} if words[0] == 'remove'
                     else answer(words))
            return 0, json.dumps(value).encode()
        host = directory_tests.Scripted(reply)
        given = dict(user=USER, host=HOST, repo_path='/srv/repo', sha=self.sha, timeout=30,
                     base='/tmp', transport=host, practice=practice)
        if operation is rrd.prepare:
            given.update(ref='main')
        else:
            given.update(directory=self.directory)
        if operation is rrd.collect:
            given.update(max_file_bytes=10, max_total_bytes=10, max_entries=2)
        return operation(**given), host

    def test_an_option_that_is_not_a_boolean_is_refused_before_the_operation(self):
        for value in (1, 'practice', None):
            with self.subTest(value=value):
                results = [self.call(operation, None, value)
                           for operation in (rrd.prepare, rrd.collect, rrd.changed_counts)]
                self.assertEqual([reply for reply, _ in results], [
                    {'ok': False, 'code': 'ARGUMENT_INVALID', 'removal': None},
                    {'ok': False, 'code': 'ARGUMENT_INVALID', 'removal': 'REMOVED'}, None])
                self.assertEqual([host.ops() for _, host in results], [[], ['remove'], []])

    def test_a_prepare_answer_must_confirm_exactly_what_was_asked(self):
        for practice, extra in ((True, {}), (True, {'practice': 1}), (True, {'practice': False}),
                                (False, {'practice': True})):
            with self.subTest(practice=practice, extra=extra):
                reply, _ = self.call(
                    rrd.prepare, lambda words, extra=extra: {
                        'ok': True, 'directory': words[3], 'commit': words[5], **extra}, practice)
                self.assertEqual(reply, {'ok': False, 'code': 'ANSWER_MALFORMED',
                                         'removal': 'REMOVED'})

    def test_a_collect_answer_never_holds_the_practice_repository(self):
        for path, kind, accepted in (('.git', 'directory', False), ('.git/x', 'symlink', False),
                                     ('.git', 'symlink', True), ('dir/.git', 'directory', True)):
            for practice in (True, False):
                with self.subTest(path=path, kind=kind, practice=practice):
                    entries = [{'path': path, 'status': 'added', 'kind': kind}]
                    reply, _ = self.call(rrd.collect, lambda words, entries=entries: {
                        'ok': True, 'entries': entries}, practice)
                    self.assertEqual(reply, {'ok': True, 'entries': entries}
                                     if accepted or not practice else
                                     {'ok': False, 'code': 'ANSWER_MALFORMED',
                                      'removal': 'REMOVED'})


if __name__ == '__main__':
    unittest.main()
