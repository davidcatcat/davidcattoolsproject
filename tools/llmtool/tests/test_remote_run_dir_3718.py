"""#3718: prepare, collect and remove a run directory on another host.

No network and no real SSH. The SSH call is injected (as the EC2 remote test
injects its transport). For the host-side part the injected transport runs
the module's fixed host program as a local subprocess against a temporary
repository (whose ``origin`` is a local temporary repository) and a
temporary base directory.
"""

import ast
import concurrent.futures
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

from llmtool import remote_run_dir as rrd

_PACKAGE = Path(rrd.__file__).resolve().parent
USER = 'runner'
HOST = 'build-host.example'
NAME = re.compile(r'llmtool-run-dir\.[0-9a-f]{32}\Z')


def _run_path(base, hex_part):
    """The files directory a prepare would name for this 32-hex name part."""
    return Path(base) / ('llmtool-run-dir.' + hex_part) / 'files'


def _env():
    env = dict(os.environ)
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
               GIT_TERMINAL_PROMPT='0')
    return env


def _git(*args, data=None):
    feed = {'input': data} if data is not None else {'stdin': subprocess.DEVNULL}
    return subprocess.run(['git', *(str(arg) for arg in args)], env=_env(), check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, **feed
                          ).stdout.decode('utf-8').strip()


# How the host program is started: isolated, UTF-8 mode, program on stdin.
FLAGS = ['-I', '-X', 'utf8', '-']


def _words(argv):
    """The words after `python3 -I -X utf8 -`, i.e. the host program's argv."""
    index = argv.index('python3')
    if argv[index + 1:index + 1 + len(FLAGS)] != FLAGS:
        raise AssertionError(argv)
    return argv[index + 1 + len(FLAGS):]


def _state(top):
    """Every entry under top: relative path -> kind, mode and content."""
    found = {}
    for root, dirs, files in os.walk(top):
        for name in dirs + files:
            full = os.path.join(root, name)
            info = os.lstat(full)
            if stat.S_ISDIR(info.st_mode):
                value = ('directory', stat.S_IMODE(info.st_mode))
            elif stat.S_ISLNK(info.st_mode):
                value = ('symlink', os.readlink(full))
            else:
                with open(full, 'rb') as handle:
                    value = ('file', stat.S_IMODE(info.st_mode), handle.read())
            found[os.path.relpath(full, top).replace(os.sep, '/')] = value
    return found


class LocalHost:
    """Injected transport: run the fixed host program locally, no SSH."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, script, timeout):
        self.calls.append((list(argv), timeout))
        return subprocess.run([sys.executable, *FLAGS, *_words(argv)],
                              input=script.encode('utf-8'), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, check=False,
                              env=_env())

    def ops(self):
        return [_words(argv)[0] for argv, _ in self.calls]


class Scripted:
    """Injected transport with a canned reply per call."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, argv, script, timeout):
        self.calls.append((list(argv), timeout))
        value = self.reply(_words(argv))
        if isinstance(value, BaseException):
            raise value
        return subprocess.CompletedProcess(argv, value[0], value[1], b'')

    def ops(self):
        return [_words(argv)[0] for argv, _ in self.calls]


def _listing(directory):
    found = set()
    for root, dirs, files in os.walk(directory):
        for name in dirs + files:
            found.add(os.path.relpath(os.path.join(root, name), directory).replace(os.sep, '/'))
    return found


@unittest.skipUnless(shutil.which('git'), 'git is required')
@unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
                 'the host program refuses to run as root')
class HostProgramTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup)
        self.root = Path(self._tmp.name)
        if not rrd._absolute(str(self.root)):
            self.skipTest('temporary path has characters the module refuses')
        origin = self.root / 'origin'
        _git('init', '-q', origin)
        _git('-C', origin, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        # As on the real origin: a commit reachable from a ref can be fetched
        # by its id, whatever the protocol version.
        _git('-C', origin, 'config', 'uploadpack.allowReachableSHA1InWant', 'true')
        (origin / 'a.txt').write_bytes(b'alpha\n')
        (origin / 'dir').mkdir()
        (origin / 'dir' / 'b.txt').write_bytes(b'beta\n')
        (origin / 'run.sh').write_bytes(b'#!/bin/sh\necho run\n')
        os.chmod(origin / 'run.sh', 0o755)
        os.symlink('a.txt', origin / 'link')
        (origin / '.gitattributes').write_bytes(b'ignored.txt export-ignore\n')
        (origin / 'ignored.txt').write_bytes(b'kept\n')
        self._commit(origin, 'one')
        self.sha_one = _git('-C', origin, 'rev-parse', 'HEAD')
        (origin / 'a.txt').write_bytes(b'alpha two\n')
        self._commit(origin, 'two')
        self.sha_two = _git('-C', origin, 'rev-parse', 'HEAD')
        self.repo = self.root / 'repo'
        _git('init', '-q', self.repo)
        _git('-C', self.repo, 'remote', 'add', 'origin', origin)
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

    @staticmethod
    def _commit(origin, message):
        _git('-C', origin, 'add', '-A')
        _git('-C', origin, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
             '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', message)

    def prepare(self, sha=None, ref='main'):
        return rrd.prepare(user=USER, host=HOST, repo_path=str(self.repo),
                           sha=sha or self.sha_two, ref=ref, timeout=120,
                           base=str(self.base), transport=self.host)

    def collect(self, directory, max_file=4096, max_total=65536, max_entries=100, sha=None):
        return rrd.collect(user=USER, host=HOST, repo_path=str(self.repo),
                           directory=directory, sha=sha or self.sha_two,
                           max_file_bytes=max_file, max_total_bytes=max_total,
                           max_entries=max_entries, timeout=120,
                           base=str(self.base), transport=self.host)

    def remove(self, directory):
        return rrd.remove(user=USER, host=HOST, directory=directory, timeout=120,
                          base=str(self.base), transport=self.host)

    def prepared(self):
        reply = self.prepare()
        self.assertTrue(reply['ok'], reply)
        return Path(reply['directory'])

    def prepare_with(self, *tokens, sha=None, ref='main'):
        """Prepare with fixed name and nonce words (in that order)."""
        with mock.patch.object(rrd, '_token', side_effect=list(tokens)):
            return self.prepare(sha=sha, ref=ref)

    # Prepare -------------------------------------------------------------

    def test_prepare_holds_exactly_the_commit_files_in_a_private_directory(self):
        reply = self.prepare()
        self.assertEqual(set(reply), {'ok', 'directory', 'commit'})
        self.assertEqual(reply['commit'], self.sha_two)
        directory = Path(reply['directory'])
        self.assertEqual(directory.name, 'files')
        self.assertEqual(directory.parent.parent, self.base)
        self.assertRegex(directory.parent.name, NAME)
        self.assertEqual(sorted(os.listdir(directory.parent)), ['files', 'marker'])
        for path in (directory.parent, directory):
            info = os.lstat(path)
            self.assertTrue(stat.S_ISDIR(info.st_mode))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
            self.assertEqual(info.st_uid, os.getuid())
        self.assertEqual(_listing(directory), {
            '.gitattributes', 'a.txt', 'dir', 'dir/b.txt', 'ignored.txt', 'link', 'run.sh'})
        self.assertEqual((directory / 'a.txt').read_bytes(), b'alpha two\n')
        self.assertEqual((directory / 'dir' / 'b.txt').read_bytes(), b'beta\n')
        # export-ignore does not drop a file: the tree is written, not an archive.
        self.assertEqual((directory / 'ignored.txt').read_bytes(), b'kept\n')
        self.assertEqual(os.readlink(directory / 'link'), 'a.txt')
        self.assertTrue(os.lstat(directory / 'run.sh').st_mode & 0o100)
        self.assertFalse(os.lstat(directory / 'a.txt').st_mode & 0o100)
        self.assertEqual(self.host.ops(), ['prepare'])

    def _odd_commit(self, path, branch):
        """A commit on ``branch`` in origin holding a.txt and ``path`` (bytes).

        Built with Git plumbing, so the path never has to exist on this
        machine's file system."""
        origin = self.root / 'origin'
        blob = _git('-C', origin, 'hash-object', '-w', '--stdin', data=b'odd\n')
        normal = _git('-C', origin, 'rev-parse', 'HEAD:a.txt')
        listing = (b'100644 blob ' + normal.encode('ascii') + b'\ta.txt\0' +
                   b'100644 blob ' + blob.encode('ascii') + b'\t' + path + b'\0')
        tree = _git('-C', origin, 'mktree', '-z', data=listing)
        commit = _git('-C', origin, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                      '-c', 'commit.gpgsign=false', 'commit-tree', tree, '-m', 'odd')
        _git('-C', origin, 'update-ref', 'refs/heads/' + branch, commit)
        return commit

    def test_prepare_changes_no_ref_in_the_host_repository(self):
        self.prepared()
        self.assertEqual(_git('-C', self.repo, 'for-each-ref'), '')

    def test_obtaining_the_commit_adds_only_objects_to_the_host_repository(self):
        origin = self.root / 'origin'
        _git('-C', origin, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
             '-c', 'tag.gpgsign=false', 'tag', '-a', '-m', 'one', 'v1', self.sha_one)
        before = _state(self.repo)
        self.assertFalse(os.path.lexists(self.repo / '.git' / 'FETCH_HEAD'))
        # A fetch of the branch head, a fetch of a commit only reachable
        # through other refs, and a commit already present.
        first = self.prepare(ref='no-such-branch')
        self.assertTrue(first['ok'], first)
        older = self.prepare(sha=self.sha_one, ref='no-such-branch')
        self.assertTrue(older['ok'], older)
        self.assertEqual((Path(older['directory']) / 'a.txt').read_bytes(), b'alpha\n')
        self.prepared()
        after = _state(self.repo)
        objects = '.git/objects/'
        self.assertEqual({path: value for path, value in after.items()
                          if not path.startswith(objects)},
                         {path: value for path, value in before.items()
                          if not path.startswith(objects)})
        for path, value in before.items():
            if path.startswith(objects):
                self.assertEqual(after.get(path), value, path)
        self.assertGreater(len(after), len(before))
        self.assertFalse(os.path.lexists(self.repo / '.git' / 'FETCH_HEAD'))
        self.assertEqual(_git('-C', self.repo, 'for-each-ref'), '')

    def test_prepare_refuses_an_unsupported_committed_path_before_creating_anything(self):
        cases = (('not-utf8', b'bad-\xff-name.txt'), ('too-long', b'p' * 1025))
        # A base the host program cannot write in: a prepare that tried to
        # create its directory would fail with another code.
        os.chmod(self.base, 0o500)
        for branch, path in cases:
            with self.subTest(branch=branch):
                self.host = LocalHost()
                commit = self._odd_commit(path, branch)
                reply = self.prepare(sha=commit, ref=branch)
                self.assertEqual(reply, {'ok': False, 'code': 'PATH_UNSUPPORTED',
                                         'removal': 'ALREADY_GONE'})
                self.assertEqual(list(self.base.iterdir()), [])
                self.assertEqual(self.host.ops(), ['prepare', 'remove'])
        os.chmod(self.base, 0o700)
        self.prepared()

    def test_prepare_writes_a_non_ascii_utf8_path_as_its_bytes(self):
        name = 'café.txt'
        commit = self._odd_commit(name.encode('utf-8'), 'unicode')
        reply = self.prepare(sha=commit, ref='unicode')
        self.assertTrue(reply['ok'], reply)
        directory = Path(reply['directory'])
        self.assertEqual(sorted(os.listdir(os.fsencode(directory))),
                         [b'a.txt', name.encode('utf-8')])
        self.assertEqual((directory / name).read_bytes(), b'odd\n')

    def test_prepare_gets_a_commit_no_named_ref_points_at(self):
        # As for a new Task: its head is on origin, but no ref names it and
        # its branch exists only on the Mac.
        origin = self.root / 'origin'
        self.assertEqual(_git('-C', origin, 'for-each-ref', '--points-at', self.sha_one), '')
        self.assertEqual(_git('-C', origin, 'for-each-ref', 'refs/heads/task-branch'), '')
        reply = self.prepare(sha=self.sha_one, ref='task-branch')
        self.assertEqual(set(reply), {'ok', 'directory', 'commit'})
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['commit'], self.sha_one)
        directory = Path(reply['directory'])
        self.assertEqual(_listing(directory), {
            '.gitattributes', 'a.txt', 'dir', 'dir/b.txt', 'ignored.txt', 'link', 'run.sh'})
        self.assertEqual((directory / 'a.txt').read_bytes(), b'alpha\n')
        self.assertEqual((directory / 'dir' / 'b.txt').read_bytes(), b'beta\n')
        self.assertEqual(self.collect(str(directory), sha=self.sha_one),
                         {'ok': True, 'entries': []})
        self.assertEqual(self.host.ops(), ['prepare', 'collect'])

    def test_prepare_uses_a_commit_the_host_has_without_asking_origin(self):
        self.prepared()
        # origin can no longer answer; the commit the host already holds is
        # still prepared.
        _git('-C', self.repo, 'remote', 'set-url', 'origin', self.root / 'gone')
        reply = self.prepare(ref='no-such-branch')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual((Path(reply['directory']) / 'a.txt').read_bytes(), b'alpha two\n')

    def test_prepare_refuses_a_commit_origin_does_not_have_and_adds_no_ref(self):
        # A commit that exists only in another repository (as on the Mac).
        mac = self.root / 'mac'
        _git('init', '-q', mac)
        (mac / 'only-here.txt').write_bytes(b'mac only\n')
        self._commit(mac, 'mac only')
        absent = _git('-C', mac, 'rev-parse', 'HEAD')
        before = _state(self.repo / '.git')
        for ref in ('main', 'no-such-branch'):
            with self.subTest(ref=ref):
                self.host = LocalHost()
                reply = self.prepare(sha=absent, ref=ref)
                self.assertEqual(reply, {'ok': False, 'code': 'COMMIT_UNAVAILABLE',
                                         'removal': 'ALREADY_GONE'})
                self.assertEqual(list(self.base.iterdir()), [])
                self.assertEqual(self.host.ops(), ['prepare', 'remove'])
        self.assertEqual(_git('-C', self.repo, 'for-each-ref'), '')
        self.assertFalse(os.path.lexists(self.repo / '.git' / 'FETCH_HEAD'))
        self.assertFalse(os.path.lexists(self.repo / '.git' / 'packed-refs'))
        after = _state(self.repo / '.git')
        self.assertEqual({path: value for path, value in after.items()
                          if not path.startswith('objects/')},
                         {path: value for path, value in before.items()
                          if not path.startswith('objects/')})

    def test_prepare_never_removes_an_existing_directory_with_its_name(self):
        name = '1' * 32
        existing = _run_path(self.base, name)
        existing.mkdir(parents=True)
        (existing / 'keep.txt').write_bytes(b'keep\n')
        reply = self.prepare_with(name, '2' * 32)
        self.assertEqual(reply, {'ok': False, 'code': 'DIRECTORY_EXISTS',
                                 'removal': 'DIRECTORY_REFUSED'})
        self.assertEqual(_listing(existing.parent), {'files', 'files/keep.txt'})
        self.assertEqual((existing / 'keep.txt').read_bytes(), b'keep\n')
        self.assertEqual(self.host.ops(), ['prepare', 'remove'])

    def test_prepare_cleanup_is_bound_to_the_directory_this_call_made(self):
        name = '3' * 32
        first = self.prepare_with(name, '4' * 32)
        self.assertTrue(first['ok'], first)
        directory = Path(first['directory'])
        (directory / 'a.txt').write_bytes(b'edited\n')
        # A second prepare that draws the same name must not remove the
        # first one's directory, although it carries a valid marker.
        second = self.prepare_with(name, '5' * 32)
        self.assertEqual(second, {'ok': False, 'code': 'DIRECTORY_EXISTS',
                                  'removal': 'DIRECTORY_REFUSED'})
        self.assertEqual((directory / 'a.txt').read_bytes(), b'edited\n')
        reply = self.collect(str(directory))
        self.assertTrue(reply['ok'], reply)
        self.assertEqual([entry['path'] for entry in reply['entries']], ['a.txt'])

    def test_a_prepare_failure_after_creation_removes_what_it_made(self):
        class Garbled(LocalHost):
            def __call__(self, argv, script, timeout):
                done = super().__call__(argv, script, timeout)
                if _words(argv)[0] == 'prepare':
                    return subprocess.CompletedProcess(argv, 0, b'not json', b'')
                return done
        host = Garbled()
        reply = rrd.prepare(user=USER, host=HOST, repo_path=str(self.repo),
                            sha=self.sha_two, ref='main', timeout=120,
                            base=str(self.base), transport=host)
        self.assertEqual(reply, {'ok': False, 'code': 'ANSWER_MALFORMED', 'removal': 'REMOVED'})
        self.assertEqual(list(self.base.iterdir()), [])
        self.assertEqual(host.ops(), ['prepare', 'remove'])
        prepare_words, remove_words = (_words(argv) for argv, _ in host.calls)
        # The removal carries the prepare's own nonce.
        self.assertEqual(remove_words, ['remove', '120', str(self.base), prepare_words[3],
                                        prepare_words[7]])

    def test_concurrent_prepares_on_one_repository_each_get_their_commit(self):
        _git('-C', self.root / 'origin', 'branch', 'older', self.sha_one)
        jobs = [(self.sha_two, 'main'), (self.sha_one, 'older')] * 3
        with concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool:
            replies = list(pool.map(lambda job: self.prepare(sha=job[0], ref=job[1]), jobs))
        for (sha, _), reply in zip(jobs, replies):
            with self.subTest(sha=sha):
                self.assertTrue(reply['ok'], reply)
                self.assertEqual(reply['commit'], sha)
        self.assertEqual(len({reply['directory'] for reply in replies}), len(jobs))

    @unittest.skipIf(fcntl is None, 'flock is required')
    def test_prepare_waits_for_the_repository_lock_only_within_its_limit(self):
        fd = os.open(self.repo, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        directory = str(_run_path(self.base, '7' * 32))
        done = subprocess.run([sys.executable, *FLAGS, 'prepare', '1', str(self.base),
                               directory, str(self.repo), self.sha_two, 'main', '8' * 32],
                              input=rrd._HOST_SCRIPT.encode('utf-8'), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=120, check=False, env=_env())
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {'ok': False, 'code': 'HOST_TIMEOUT'})
        self.assertEqual(list(self.base.iterdir()), [])
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.prepared()

    # Collect -------------------------------------------------------------

    def test_collect_of_an_untouched_directory_is_empty(self):
        directory = self.prepared()
        self.assertEqual(self.collect(str(directory)), {'ok': True, 'entries': []})
        self.assertTrue(directory.is_dir())

    def test_collect_reports_each_change_once_and_never_follows_links(self):
        directory = self.prepared()
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'marker.txt').write_bytes(b'outside-bytes\n')
        (directory / 'a.txt').write_bytes(b'alpha three\n')
        (directory / 'new').mkdir()
        (directory / 'new' / 'c.txt').write_bytes(b'gamma\n')
        (directory / 'dir' / 'b.txt').unlink()
        os.chmod(directory / 'run.sh', 0o644)
        os.symlink(str(outside / 'marker.txt'), directory / 'file-link')
        os.symlink(str(outside), directory / 'dir-link')
        (directory / 'empty').mkdir()
        expected = {
            'a.txt': {'path': 'a.txt', 'status': 'changed', 'kind': 'file', 'size': 12,
                      'executable': False, 'content': b'alpha three\n'},
            'new/c.txt': {'path': 'new/c.txt', 'status': 'added', 'kind': 'file', 'size': 6,
                          'executable': False, 'content': b'gamma\n'},
            'dir/b.txt': {'path': 'dir/b.txt', 'status': 'removed', 'kind': 'file', 'size': 5},
            'run.sh': {'path': 'run.sh', 'status': 'changed', 'kind': 'file', 'size': 19,
                       'executable': False, 'content': b'#!/bin/sh\necho run\n'},
            'file-link': {'path': 'file-link', 'status': 'added', 'kind': 'symlink'},
            'dir-link': {'path': 'dir-link', 'status': 'added', 'kind': 'symlink'},
            'empty': {'path': 'empty', 'status': 'added', 'kind': 'directory'},
        }
        if hasattr(os, 'mkfifo'):
            os.mkfifo(directory / 'pipe')
            expected['pipe'] = {'path': 'pipe', 'status': 'added', 'kind': 'fifo'}
        reply = self.collect(str(directory))
        self.assertTrue(reply['ok'], reply)
        paths = [entry['path'] for entry in reply['entries']]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual({entry['path']: entry for entry in reply['entries']}, expected)
        for entry in reply['entries']:
            self.assertNotIn(b'outside-bytes', entry.get('content', b''))
        self.assertEqual(self.host.ops(), ['prepare', 'collect'])

    def test_collect_reports_a_committed_directory_replaced_by_a_file_as_changed(self):
        directory = self.prepared()
        shutil.rmtree(directory / 'dir')
        (directory / 'dir').write_bytes(b'now a file\n')
        reply = self.collect(str(directory))
        self.assertTrue(reply['ok'], reply)
        self.assertEqual({entry['path']: entry for entry in reply['entries']}, {
            'dir': {'path': 'dir', 'status': 'changed', 'kind': 'file', 'size': 11,
                    'executable': False, 'content': b'now a file\n'},
            'dir/b.txt': {'path': 'dir/b.txt', 'status': 'removed', 'kind': 'file', 'size': 5},
        })
        self.assertEqual(len(reply['entries']), 2)

    def test_collect_reports_a_committed_directory_replaced_by_a_link_as_changed(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'b.txt').write_bytes(b'outside-bytes\n')
        directory = self.prepared()
        shutil.rmtree(directory / 'dir')
        os.symlink(str(outside), directory / 'dir')
        reply = self.collect(str(directory))
        self.assertTrue(reply['ok'], reply)
        self.assertEqual({entry['path']: entry for entry in reply['entries']}, {
            'dir': {'path': 'dir', 'status': 'changed', 'kind': 'symlink'},
            'dir/b.txt': {'path': 'dir/b.txt', 'status': 'removed', 'kind': 'file', 'size': 5},
        })
        self.assertEqual(len(reply['entries']), 2)
        for entry in reply['entries']:
            self.assertNotIn('content', entry)
        self.assertEqual(_listing(outside), {'b.txt'})

    def test_collect_bounds_stop_with_their_own_code_and_attempt_removal(self):
        cases = (
            ('FILE_LIMIT', {'big.txt': b'x' * 100}, dict(max_file=10)),
            ('ENTRY_LIMIT', {'one.txt': b'1', 'two.txt': b'2', 'three.txt': b'3'},
             dict(max_entries=2)),
            ('TOTAL_LIMIT', {'one.txt': b'12345678', 'two.txt': b'12345678'},
             dict(max_file=10, max_total=12)),
        )
        for code, files, bounds in cases:
            with self.subTest(code=code):
                self.host = LocalHost()
                directory = self.prepared()
                for name, data in files.items():
                    (directory / name).write_bytes(data)
                reply = self.collect(str(directory), **bounds)
                self.assertEqual(reply, {'ok': False, 'code': code, 'removal': 'REMOVED'})
                self.assertFalse(os.path.lexists(directory.parent))
                self.assertEqual(self.host.ops(), ['prepare', 'collect', 'remove'])

    def test_collect_at_exact_bounds_returns_everything(self):
        directory = self.prepared()
        (directory / 'one.txt').write_bytes(b'12345678')
        (directory / 'two.txt').write_bytes(b'1234')
        reply = self.collect(str(directory), max_file=8, max_total=12, max_entries=2)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(sorted(entry['content'] for entry in reply['entries']),
                         [b'1234', b'12345678'])

    def test_collect_with_invalid_arguments_still_removes_a_prepared_directory(self):
        cases = (
            dict(max_file_bytes=-1),
            dict(max_total_bytes='10'),
            dict(max_entries=True),
            dict(sha=self.sha_two + ';true'),
            dict(repo_path='relative/repo'),
        )
        for change in cases:
            with self.subTest(change=change):
                self.host = LocalHost()
                directory = self.prepared()
                arguments = dict(user=USER, host=HOST, repo_path=str(self.repo),
                                 directory=str(directory), sha=self.sha_two,
                                 max_file_bytes=4096, max_total_bytes=65536,
                                 max_entries=100, timeout=120, base=str(self.base),
                                 transport=self.host)
                arguments.update(change)
                reply = rrd.collect(**arguments)
                self.assertEqual(reply, {'ok': False, 'code': 'ARGUMENT_INVALID',
                                         'removal': 'REMOVED'})
                self.assertFalse(os.path.lexists(directory.parent))
                self.assertEqual(self.host.ops(), ['prepare', 'remove'])

    def test_collect_of_a_missing_directory_has_its_own_code(self):
        directory = self.prepared()
        self.assertEqual(self.remove(str(directory)), {'ok': True, 'state': 'REMOVED'})
        reply = self.collect(str(directory))
        self.assertEqual(reply, {'ok': False, 'code': 'DIRECTORY_MISSING',
                                 'removal': 'ALREADY_GONE'})

    # Remove --------------------------------------------------------------

    def test_remove_deletes_everything_and_succeeds_when_already_gone(self):
        directory = self.prepared()
        os.chmod(directory / 'dir', 0o500)
        self.assertEqual(self.remove(str(directory)), {'ok': True, 'state': 'REMOVED'})
        self.assertFalse(os.path.lexists(directory.parent))
        self.assertEqual(self.remove(str(directory)), {'ok': True, 'state': 'ALREADY_GONE'})

    def test_remove_refuses_paths_prepare_could_not_have_made(self):
        base = str(self.base)
        for directory in (base, base + '/other', base + '/llmtool-run-dir.' + 'A' * 32 + '/files',
                          base + '/llmtool-run-dir.' + 'a' * 31 + '/files',
                          base + '/llmtool-run-dir.' + 'a' * 32,
                          base + '/llmtool-run-dir.' + 'a' * 32 + '/other',
                          base + '/llmtool-run-dir.' + 'a' * 32 + '/files/x',
                          base + '/sub/llmtool-run-dir.' + 'a' * 32 + '/files',
                          str(self.root) + '/llmtool-run-dir.' + 'a' * 32 + '/files',
                          base + '/../runs/llmtool-run-dir.' + 'a' * 32 + '/files', None, 7):
            with self.subTest(directory=directory):
                self.assertEqual(self.remove(directory),
                                 {'ok': False, 'code': 'DIRECTORY_REFUSED'})
        self.assertEqual(self.host.calls, [])

    def test_remove_refuses_a_link_or_file_with_a_valid_name(self):
        kept = self.root / 'kept'
        kept.mkdir()
        (kept / 'keep.txt').write_bytes(b'keep\n')
        (kept / 'files').mkdir()
        link = self.base / ('llmtool-run-dir.' + 'b' * 32)
        os.symlink(str(kept), link)
        plain = self.base / ('llmtool-run-dir.' + 'c' * 32)
        plain.write_bytes(b'plain\n')
        for path in (link, plain):
            with self.subTest(path=path.name):
                self.assertEqual(self.remove(str(path / 'files')),
                                 {'ok': False, 'code': 'DIRECTORY_REFUSED'})
        self.assertEqual((kept / 'keep.txt').read_bytes(), b'keep\n')
        self.assertTrue((kept / 'files').is_dir())
        self.assertTrue(os.path.islink(link))
        self.assertEqual(plain.read_bytes(), b'plain\n')

    def _replace_files(self, how):
        """A fresh prepared directory whose files entry is replaced by ``how``.

        Returns (directory, marker bytes, external kept directory)."""
        kept = self.root / ('kept-' + how)
        kept.mkdir()
        (kept / 'keep.txt').write_bytes(b'keep\n')
        directory = self.prepared()
        marker = (directory.parent / 'marker').read_bytes()
        shutil.rmtree(directory)
        if how == 'link':
            os.symlink(str(kept), directory)
        else:
            directory.write_bytes(b'plain\n')
        return directory, marker, kept

    def _assert_replacement_kept(self, how, directory, marker, kept):
        self.assertTrue(directory.parent.is_dir())
        self.assertEqual(sorted(os.listdir(directory.parent)), ['files', 'marker'])
        self.assertEqual((directory.parent / 'marker').read_bytes(), marker)
        if how == 'link':
            self.assertTrue(os.path.islink(directory))
            self.assertEqual(os.readlink(directory), str(kept))
        else:
            self.assertFalse(os.path.islink(directory))
            self.assertEqual(directory.read_bytes(), b'plain\n')
        self.assertEqual(_listing(kept), {'keep.txt'})
        self.assertEqual((kept / 'keep.txt').read_bytes(), b'keep\n')

    def test_remove_refuses_a_prepared_files_entry_replaced_by_a_link_or_file(self):
        for how in ('link', 'file'):
            with self.subTest(how=how):
                self.host = LocalHost()
                directory, marker, kept = self._replace_files(how)
                self.assertEqual(self.remove(str(directory)),
                                 {'ok': False, 'code': 'DIRECTORY_REFUSED'})
                self._assert_replacement_kept(how, directory, marker, kept)
                self.assertEqual(self.host.ops(), ['prepare', 'remove'])

    def test_collect_of_a_files_entry_replaced_by_a_link_or_file_refuses_both(self):
        for how in ('link', 'file'):
            with self.subTest(how=how):
                self.host = LocalHost()
                directory, marker, kept = self._replace_files(how)
                reply = self.collect(str(directory))
                self.assertEqual(reply, {'ok': False, 'code': 'DIRECTORY_REFUSED',
                                         'removal': 'DIRECTORY_REFUSED'})
                self._assert_replacement_kept(how, directory, marker, kept)
                self.assertEqual(self.host.ops(), ['prepare', 'collect', 'remove'])

    def test_remove_with_a_valid_marker_and_no_files_entry_still_cleans_up(self):
        directory = self.prepared()
        shutil.rmtree(directory)
        self.assertEqual(sorted(os.listdir(directory.parent)), ['marker'])
        self.assertEqual(self.remove(str(directory)), {'ok': True, 'state': 'REMOVED'})
        self.assertFalse(os.path.lexists(directory.parent))
        self.assertEqual(self.remove(str(directory)), {'ok': True, 'state': 'ALREADY_GONE'})

    def test_remove_and_collect_refuse_a_valid_name_without_a_prepare_marker(self):
        unrelated = _run_path(self.base, '6' * 32)
        unrelated.mkdir(parents=True)
        (unrelated / 'keep.txt').write_bytes(b'keep\n')
        self.assertEqual(self.remove(str(unrelated)), {'ok': False, 'code': 'DIRECTORY_REFUSED'})
        self.assertEqual(self.collect(str(unrelated)),
                         {'ok': False, 'code': 'DIRECTORY_REFUSED',
                          'removal': 'DIRECTORY_REFUSED'})
        self.assertEqual(_listing(unrelated.parent), {'files', 'files/keep.txt'})

    def test_remove_refuses_a_marker_that_is_wrong_or_has_company(self):
        extra = self.prepared()
        (extra.parent / 'other.txt').write_bytes(b'other\n')
        forged = self.prepared()
        (forged.parent / 'marker').write_bytes(b'not the marker\n')
        replaced = self.prepared()
        (replaced.parent / 'marker').unlink()
        os.symlink(str(extra.parent / 'marker'), replaced.parent / 'marker')
        for directory in (extra, forged, replaced):
            with self.subTest(directory=directory.parent.name):
                self.assertEqual(self.remove(str(directory)),
                                 {'ok': False, 'code': 'DIRECTORY_REFUSED'})
                self.assertTrue((directory / 'a.txt').is_file())

    # Shell metacharacters on the host side --------------------------------

    def test_host_program_refuses_metacharacters_it_receives_directly(self):
        directory = str(_run_path(self.base, 'd' * 32))
        nonce = 'f' * 32
        marker = self.root / 'touched'
        cases = (
            ['prepare', '30', str(self.base), directory, str(self.repo), self.sha_two,
             'main;touch ' + str(marker), nonce],
            ['prepare', '30', str(self.base), directory, str(self.repo),
             self.sha_two + '$(touch ' + str(marker) + ')', 'main', nonce],
            ['prepare', '30', str(self.base), directory, str(self.repo), self.sha_two,
             'main', nonce[:-1] + ';'],
            ['remove', '30', str(self.base), directory + '`touch ' + str(marker) + '`'],
            ['remove', '30', str(self.base), directory, '$(touch ' + str(marker) + ')'],
        )
        for words in cases:
            with self.subTest(words=words):
                done = subprocess.run([sys.executable, *FLAGS, *words],
                                      input=rrd._HOST_SCRIPT.encode('utf-8'),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      timeout=120, check=False, env=_env())
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(json.loads(done.stdout)['code'],
                              ('ARGUMENT_INVALID', 'DIRECTORY_REFUSED'))
        self.assertFalse(os.path.lexists(marker))
        self.assertEqual(list(self.base.iterdir()), [])


class MacSideTests(unittest.TestCase):
    base = '/tmp'
    sha = '0123456789abcdef0123456789abcdef01234567'
    directory = '/tmp/llmtool-run-dir.' + 'e' * 32 + '/files'

    def test_metacharacters_are_refused_before_any_call(self):
        never = Scripted(lambda words: AssertionError('called'))
        for sha in (self.sha + ';true', '$(true)' + self.sha[7:], '`true`' + self.sha[6:],
                    self.sha[:-1] + '\n'):
            with self.subTest(sha=sha):
                self.assertEqual(
                    rrd.prepare(user=USER, host=HOST, repo_path='/srv/repo', sha=sha,
                                ref='main', timeout=30, transport=never),
                    {'ok': False, 'code': 'ARGUMENT_INVALID', 'removal': None})
        for ref in ('main;true', 'main$(true)', 'main`true`', 'main|true', 'main&&true',
                    'main true', '-main', "main'x", 'main"x', 'main>x'):
            with self.subTest(ref=ref):
                self.assertEqual(
                    rrd.prepare(user=USER, host=HOST, repo_path='/srv/repo', sha=self.sha,
                                ref=ref, timeout=30, transport=never),
                    {'ok': False, 'code': 'ARGUMENT_INVALID', 'removal': None})
        for directory in (self.directory + ';true', self.directory + '$(true)',
                          self.directory + '`true`', self.directory + ' x',
                          '/tmp/llmtool-run-dir.$(true)' + 'e' * 25 + '/files',
                          '/tmp/llmtool-run-dir.' + 'e' * 32 + '/files;true'):
            with self.subTest(directory=directory):
                self.assertEqual(
                    rrd.remove(user=USER, host=HOST, directory=directory, timeout=30,
                               transport=never),
                    {'ok': False, 'code': 'DIRECTORY_REFUSED'})
                self.assertEqual(
                    rrd.collect(user=USER, host=HOST, repo_path='/srv/repo',
                                directory=directory, sha=self.sha, max_file_bytes=1,
                                max_total_bytes=1, max_entries=1, timeout=30,
                                transport=never),
                    {'ok': False, 'code': 'DIRECTORY_REFUSED', 'removal': None})
        for user, host in (('runner;x', HOST), (USER, 'host;x'), (USER, '-oProxyCommand=x')):
            with self.subTest(user=user, host=host):
                self.assertEqual(
                    rrd.remove(user=user, host=host, directory=self.directory, timeout=30,
                               transport=never),
                    {'ok': False, 'code': 'ARGUMENT_INVALID'})
        self.assertEqual(never.calls, [])

    def test_valid_values_pass_through_as_unchanged_single_words(self):
        def reply(words):
            return 0, json.dumps({'ok': True, 'directory': words[3],
                                  'commit': words[5]}).encode()
        host = Scripted(reply)
        result = rrd.prepare(user=USER, host=HOST, repo_path='/srv/repo-one', sha=self.sha,
                             ref='refs/pull/12/head', timeout=45, transport=host)
        self.assertTrue(result['ok'], result)
        argv, timeout = host.calls[0]
        self.assertEqual(timeout, 45)
        self.assertEqual(argv[0], 'ssh')
        self.assertEqual(argv[argv.index('--') + 1], USER + '@' + HOST)
        words = _words(argv)
        self.assertEqual(words[:7], ['prepare', '45', '/tmp', result['directory'],
                                     '/srv/repo-one', self.sha, 'refs/pull/12/head'])
        self.assertEqual(len(words), 8)
        self.assertRegex(words[7], r'\A[0-9a-f]{32}\Z')
        self.assertRegex(result['directory'], r'\A/tmp/llmtool-run-dir\.[0-9a-f]{32}/files\Z')

    def test_the_callers_timeout_is_the_only_one_and_a_timeout_has_its_own_code(self):
        host = Scripted(lambda words: subprocess.TimeoutExpired('ssh', 37))
        reply = rrd.prepare(user=USER, host=HOST, repo_path='/srv/repo', sha=self.sha,
                            ref='main', timeout=37, transport=host)
        self.assertEqual(reply, {'ok': False, 'code': 'SSH_TIMEOUT', 'removal': 'SSH_TIMEOUT'})
        self.assertEqual(host.ops(), ['prepare', 'remove'])
        self.assertEqual([timeout for _, timeout in host.calls], [37, 37])
        self.assertEqual([_words(argv)[1] for argv, _ in host.calls], ['37', '37'])
        prepare_words, remove_words = (_words(argv) for argv, _ in host.calls)
        self.assertEqual(remove_words, ['remove', '37', '/tmp', prepare_words[3],
                                        prepare_words[7]])

    def test_connection_failures_have_their_own_code(self):
        for failure in (OSError('no ssh'), ConnectionError('reset'), (255, b'')):
            with self.subTest(failure=failure):
                host = Scripted(lambda words, failure=failure: failure)
                reply = rrd.remove(user=USER, host=HOST, directory=self.directory,
                                   timeout=30, transport=host)
                self.assertEqual(reply, {'ok': False, 'code': 'CONNECTION_FAILED'})

    def test_a_failed_host_program_has_its_own_code(self):
        host = Scripted(lambda words: (1, b''))
        self.assertEqual(rrd.remove(user=USER, host=HOST, directory=self.directory,
                                    timeout=30, transport=host),
                         {'ok': False, 'code': 'HOST_FAILED'})

    def test_malformed_answers_have_their_own_code(self):
        answers = (b'not json', b'[]', b'{"ok":"yes"}', b'{"ok":false,"code":"INVENTED"}',
                   b'{"ok":true,"state":"MAYBE"}', b'\xff\xfe',
                   b'{"ok":false,"code":"REMOVE_FAILED","extra":1}',
                   b'{"ok":false,"code":[]}', b'{"ok":false,"code":{}}',
                   b'{"ok":false,"code":1}', b'{"ok":true,"state":[]}',
                   b'{"ok":true,"state":{"a":1}}')
        for answer in answers:
            with self.subTest(answer=answer):
                host = Scripted(lambda words, answer=answer: (0, answer))
                self.assertEqual(rrd.remove(user=USER, host=HOST, directory=self.directory,
                                            timeout=30, transport=host),
                                 {'ok': False, 'code': 'ANSWER_MALFORMED'})

    def test_collect_with_invalid_bounds_attempts_removal_of_a_valid_directory(self):
        host = Scripted(lambda words: (0, b'{"ok":true,"state":"REMOVED"}'))
        result = rrd.collect(user=USER, host=HOST, repo_path='/srv/repo',
                             directory=self.directory, sha=self.sha, max_file_bytes=-1,
                             max_total_bytes=10, max_entries=2, timeout=30, transport=host)
        self.assertEqual(result, {'ok': False, 'code': 'ARGUMENT_INVALID',
                                  'removal': 'REMOVED'})
        self.assertEqual(host.ops(), ['remove'])
        self.assertEqual(_words(host.calls[0][0]), ['remove', '30', '/tmp', self.directory])
        # Without a usable time limit no call is made at all.
        never = Scripted(lambda words: AssertionError('called'))
        self.assertEqual(
            rrd.collect(user=USER, host=HOST, repo_path='/srv/repo', directory=self.directory,
                        sha=self.sha, max_file_bytes=1, max_total_bytes=1, max_entries=1,
                        timeout=0, transport=never),
            {'ok': False, 'code': 'ARGUMENT_INVALID', 'removal': None})
        self.assertEqual(never.calls, [])

    def test_prepare_answer_naming_another_directory_is_malformed(self):
        def reply(words):
            if words[0] == 'prepare':
                return 0, json.dumps({'ok': True, 'directory': self.directory,
                                      'commit': self.sha}).encode()
            return 0, b'{"ok":true,"state":"ALREADY_GONE"}'
        host = Scripted(reply)
        reply_value = rrd.prepare(user=USER, host=HOST, repo_path='/srv/repo', sha=self.sha,
                                  ref='main', timeout=30, transport=host)
        self.assertEqual(reply_value, {'ok': False, 'code': 'ANSWER_MALFORMED',
                                       'removal': 'ALREADY_GONE'})
        self.assertEqual(host.ops(), ['prepare', 'remove'])

    def test_too_large_answers_have_their_own_code_and_collect_attempts_removal(self):
        def reply(words):
            if words[0] == 'collect':
                return 0, b' ' * 200000
            return 0, b'{"ok":true,"state":"REMOVED"}'
        host = Scripted(reply)
        result = rrd.collect(user=USER, host=HOST, repo_path='/srv/repo',
                             directory=self.directory, sha=self.sha, max_file_bytes=10,
                             max_total_bytes=10, max_entries=2, timeout=30, transport=host)
        self.assertEqual(result, {'ok': False, 'code': 'ANSWER_TOO_LARGE', 'removal': 'REMOVED'})
        self.assertEqual(host.ops(), ['collect', 'remove'])
        big = Scripted(lambda words: (0, b' ' * 5000))
        self.assertEqual(rrd.remove(user=USER, host=HOST, directory=self.directory,
                                    timeout=30, transport=big),
                         {'ok': False, 'code': 'ANSWER_TOO_LARGE'})

    def test_collect_answer_beyond_the_bounds_is_refused(self):
        content = 'YWJjZGVmZ2hpams='  # base64 of 11 bytes
        bad = (
            [{'path': 'a', 'status': 'added', 'kind': 'file', 'size': 11,
              'executable': False, 'content_b64': content}],
            [{'path': 'a', 'status': 'added', 'kind': 'symlink'},
             {'path': 'b', 'status': 'added', 'kind': 'symlink'},
             {'path': 'c', 'status': 'added', 'kind': 'symlink'}],
            [{'path': '../a', 'status': 'added', 'kind': 'symlink'}],
            [{'path': 'a', 'status': 'added', 'kind': 'symlink', 'content_b64': content}],
            [{'path': 'a', 'status': 'added', 'kind': 'fifo'},
             {'path': 'a', 'status': 'added', 'kind': 'fifo'}],
            [{'path': 'a', 'status': [], 'kind': 'fifo'}],
            [{'path': 'a', 'status': 'added', 'kind': {}}],
            [{'path': 'a', 'status': {'x': 1}, 'kind': ['file']}],
            # A removed regular file must carry its size and nothing more.
            [{'path': 'a', 'status': 'removed', 'kind': 'file'}],
            [{'path': 'a', 'status': 'removed', 'kind': 'file', 'size': -1}],
            [{'path': 'a', 'status': 'removed', 'kind': 'file', 'size': '5'}],
            [{'path': 'a', 'status': 'removed', 'kind': 'file', 'size': 5,
              'content_b64': content}],
            [{'path': 'a', 'status': 'removed', 'kind': 'symlink', 'size': 5}],
        )
        for entries in bad:
            with self.subTest(entries=entries):
                def reply(words, entries=entries):
                    if words[0] == 'collect':
                        return 0, json.dumps({'ok': True, 'entries': entries}).encode()
                    return 0, b'{"ok":true,"state":"REMOVED"}'
                host = Scripted(reply)
                result = rrd.collect(user=USER, host=HOST, repo_path='/srv/repo',
                                     directory=self.directory, sha=self.sha,
                                     max_file_bytes=10, max_total_bytes=10, max_entries=2,
                                     timeout=30, transport=host)
                self.assertEqual(result, {'ok': False, 'code': 'ANSWER_MALFORMED',
                                          'removal': 'REMOVED'})

    def test_removed_regular_file_reports_its_size_without_content(self):
        entries = [{'path': 'gone.txt', 'status': 'removed', 'kind': 'file', 'size': 5000},
                   {'path': 'gone-link', 'status': 'removed', 'kind': 'symlink'}]

        def reply(words):
            if words[0] == 'collect':
                return 0, json.dumps({'ok': True, 'entries': entries}).encode()
            return 0, b'{"ok":true,"state":"REMOVED"}'
        host = Scripted(reply)
        result = rrd.collect(user=USER, host=HOST, repo_path='/srv/repo',
                             directory=self.directory, sha=self.sha, max_file_bytes=10,
                             max_total_bytes=10, max_entries=2, timeout=30, transport=host)
        self.assertEqual(result, {'ok': True, 'entries': entries})
        self.assertEqual(host.ops(), ['collect'])

    def test_default_transport_sends_no_mac_environment_and_no_forwarding(self):
        class Stream:
            def __init__(self):
                self.data = bytearray()
                self.closed = False

            def write(self, data):
                if self.closed:
                    raise ValueError('closed')
                self.data.extend(data)
                return len(data)

            def close(self):
                self.closed = True

        class Process:
            def __init__(self):
                self.stdin = Stream()
                self.stdout = io.BytesIO(b'{"ok":true,"state":"ALREADY_GONE"}')
                self.returncode = 0

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                return self.returncode

            def kill(self):
                self.returncode = -9

        proc = Process()
        extra = {'LANG': 'C.UTF-8', 'LC_ALL': 'C', 'LLMTOOL_RUN_DIR_MARKER': 'present'}
        with mock.patch.dict(os.environ, extra), \
                mock.patch.object(rrd.subprocess, 'Popen', return_value=proc) as popen:
            reply = rrd.remove(user=USER, host=HOST, directory=self.directory, timeout=23)
        self.assertEqual(reply, {'ok': True, 'state': 'ALREADY_GONE'})
        argv = popen.call_args.args[0]
        kwargs = popen.call_args.kwargs
        self.assertEqual(argv[0], 'ssh')
        for option in ('BatchMode=yes', 'ForwardAgent=no', 'ForwardX11=no',
                       'ClearAllForwardings=yes', 'PermitLocalCommand=no'):
            self.assertIn(option, argv)
        self.assertIs(kwargs['shell'], False)
        self.assertEqual(kwargs['stdin'], subprocess.PIPE)
        self.assertEqual(kwargs['stdout'], subprocess.PIPE)
        self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
        self.assertLessEqual(set(kwargs['env']), set(rrd._SSH_ENV_KEEP))
        for name in extra:
            self.assertNotIn(name, kwargs['env'])
        self.assertEqual(bytes(proc.stdin.data), rrd._HOST_SCRIPT.encode('utf-8'))
        self.assertEqual(_words(argv), ['remove', '23', '/tmp', self.directory])


class StaticTests(unittest.TestCase):
    source = Path(rrd.__file__).read_text(encoding='utf-8')

    def test_exact_directory_module_users(self):
        importers = []
        for path in sorted(_PACKAGE.rglob('*.py')):
            if path.name == 'remote_run_dir.py':
                continue
            if 'remote_run_dir' in path.read_text(encoding='utf-8'):
                importers.append(path.relative_to(_PACKAGE).as_posix())
        self.assertEqual(importers, ['remote_check_runner.py', 'remote_developer_run.py',
                                     'test_request_offer.py'])

    def test_no_sudo_su_root_or_shell(self):
        self.assertIsNone(re.search(r'\b(?:sudo|su)\b', rrd._HOST_SCRIPT))
        self.assertNotIn('shell=True', self.source)
        self.assertNotIn('os.system', self.source)
        self.assertNotIn('os.popen', self.source)

    def test_no_fixed_time_limit_of_its_own(self):
        tree = ast.parse(self.source)
        # Reading a clock is allowed only to know what is left of the caller's
        # limit: deadline = time.monotonic() + timeout, then deadline - clock.
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        clocks = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == 'time'
                    and node.func.attr in ('monotonic', 'time')):
                clocks.append(node)
                parent = parents[node]
                if isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add):
                    other = parent.right if parent.left is node else parent.left
                    self.assertIsInstance(other, ast.Name)
                    self.assertEqual(other.id, 'timeout')
                elif isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Sub):
                    self.assertIs(parent.right, node)
                    self.assertIsInstance(parent.left, ast.Name)
                    self.assertEqual(parent.left.id, 'deadline')
                else:
                    self.fail('clock read is not bounded by the caller limit')
        self.assertTrue(clocks)
        # Every timeout keyword is the caller's limit, what is left of it, or
        # the short fixed wait to reap a program already told to end.
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == 'timeout':
                self.assertIsInstance(node.value, ast.Name)
                self.assertIn(node.value.id, {'timeout', 'left', '_STOP_WAIT'})
        self.assertLessEqual(rrd._STOP_WAIT, 10)
        # #3718: SSH's connection bound and alive check are not a run limit of
        # this module's own; they still sit on the command line.
        self.assertIn("'ConnectTimeout=10'", self.source)
        self.assertIn("'ServerAliveInterval=15'", self.source)
        self.assertIn("'ServerAliveCountMax=3'", self.source)
        self.assertEqual(re.findall(r'timeout=([A-Za-z0-9_.]+)', rrd._HOST_SCRIPT), ['left'])


if __name__ == '__main__':
    unittest.main()
