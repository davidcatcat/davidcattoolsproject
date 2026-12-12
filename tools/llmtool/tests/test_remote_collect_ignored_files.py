"""#4139 Task B: a remote collection drops added files the commit ignores.

No network and no real SSH.  The fixed host program runs locally against a
temporary origin repository and a temporary run base, as the #3718 collection
tests do.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_dir as rrd
from llmtool import remote_run_result as rrr

USER = 'runner'
HOST = 'ignored-collect.example'
FLAGS = ['-I', '-X', 'utf8', '-']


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


def _words(argv):
    index = argv.index('python3')
    return argv[index + 1 + len(FLAGS):]


class LocalHost:
    """Injected transport: run the fixed host program locally, no SSH."""

    def __init__(self):
        self.calls = []
        self.directory = None

    def __call__(self, argv, script, timeout):
        self.calls.append((list(argv), timeout))
        done = subprocess.run([sys.executable, *FLAGS, *_words(argv)],
                              input=script.encode('utf-8'), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, check=False,
                              env=_env())
        if _words(argv)[0] == 'prepare' and done.returncode == 0:
            try:
                self.directory = json.loads(done.stdout)['directory']
            except Exception:
                self.directory = None
        return done

    def ops(self):
        return [_words(argv)[0] for argv, _ in self.calls]


def _never_process(_argv, _script, _timeout):
    raise AssertionError('process transport must not be called')


@unittest.skipUnless(shutil.which('git'), 'git is required')
@unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
                 'the host program refuses to run as root')
class _RepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup)
        self.root = Path(self._tmp.name)
        if not rrd._absolute(str(self.root)):
            self.skipTest('temporary path has characters the module refuses')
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

    def make_repo(self, files, gitignore=None):
        origin = self.root / 'origin'
        _git('init', '-q', origin)
        _git('-C', origin, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        _git('-C', origin, 'config', 'uploadpack.allowReachableSHA1InWant', 'true')
        for name, data in files.items():
            path = origin / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        # ``files`` is the commit's tracked content.  The ignore rule arrives
        # afterwards, as a rule added after a file was tracked, so it does not
        # stop a listed file from being committed and tracked.
        _git('-C', origin, 'add', '-A')
        if gitignore is not None:
            (origin / '.gitignore').write_bytes(gitignore)
            _git('-C', origin, 'add', '-A')
        _git('-C', origin, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
             '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'one')
        sha = _git('-C', origin, 'rev-parse', 'HEAD')
        repo = self.root / 'repo'
        _git('init', '-q', repo)
        _git('-C', repo, 'remote', 'add', 'origin', origin)
        return repo, sha

    def prepare(self, repo, sha):
        reply = rrd.prepare(user=USER, host=HOST, repo_path=str(repo), sha=sha,
                            ref='main', timeout=120, base=str(self.base),
                            transport=self.host)
        self.assertTrue(reply['ok'], reply)
        return Path(reply['directory'])

    def collect(self, repo, directory, sha, **bounds):
        values = dict(max_file_bytes=4096, max_total_bytes=65536, max_entries=100)
        values.update(bounds)
        return rrd.collect(user=USER, host=HOST, repo_path=str(repo),
                           directory=str(directory), sha=sha, timeout=120,
                           base=str(self.base), transport=self.host, **values)

    def run_remote(self, repo, sha, write_paths, run_fn, **bounds):
        d6 = self.root / 'd6'
        d6.mkdir()
        with mock.patch.object(rdr, '_lock_dir', return_value=self.root / 'locks'):
            return rdr.run_remote_developer(
                host_entry={
                    'host': HOST,
                    'user': USER,
                    'repo_path': str(repo),
                    'executable': '/usr/local/bin/claude',
                    'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
                },
                d6_root=d6,
                head_sha=sha,
                ref='main',
                write_paths=write_paths,
                account_name='acct-alpha',
                run_fn=run_fn,
                base=str(self.base),
                dir_transport=self.host,
                process_transport=_never_process,
                max_file_bytes=bounds.get('max_file_bytes', 4096),
                max_total_bytes=bounds.get('max_total_bytes', 65536),
                max_entries=bounds.get('max_entries', 100),
            )


class IgnoredCollectionTests(_RepoCase):
    def test_bytecode_caches_over_the_total_limit_do_not_fail_the_collection(self):
        repo, sha = self.make_repo({'tools/app.py': b'print("old")\n'},
                                   gitignore=b'__pycache__/\n*.pyc\n')
        directory = self.prepare(repo, sha)
        (directory / 'tools' / 'app.py').write_bytes(b'print("new")\n')
        cache = directory / 'tools' / '__pycache__'
        cache.mkdir()
        (cache / 'app.cpython-311.pyc').write_bytes(b'x' * 64)
        (cache / 'other.cpython-311.pyc').write_bytes(b'y' * 64)
        reply = self.collect(repo, directory, sha, max_file_bytes=64,
                             max_total_bytes=13, max_entries=1)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['entries'], [{
            'path': 'tools/app.py',
            'status': 'changed',
            'kind': 'file',
            'size': 13,
            'executable': False,
            'content': b'print("new")\n',
        }])
        self.assertEqual(self.host.ops(), ['prepare', 'collect'])

    def test_an_ignored_file_is_not_returned_or_counted_as_an_entry(self):
        repo, sha = self.make_repo({'app.py': b'old\n'}, gitignore=b'*.pyc\n')
        directory = self.prepare(repo, sha)
        (directory / 'cache.pyc').write_bytes(b'x' * 100)
        reply = self.collect(repo, directory, sha, max_file_bytes=16,
                             max_total_bytes=16, max_entries=1)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['entries'], [])

    def test_a_new_file_outside_the_ignore_rules_is_still_collected(self):
        repo, sha = self.make_repo({'app.py': b'old\n'}, gitignore=b'*.pyc\n')
        directory = self.prepare(repo, sha)
        (directory / 'extra.txt').write_bytes(b'extra\n')
        reply = self.collect(repo, directory, sha)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual([entry['path'] for entry in reply['entries']], ['extra.txt'])
        code, paths = rrr.check_returned_set(
            [{'path': 'extra.txt', 'kind': 'file', 'size': 6}],
            ('app.py',), 4096, 65536, 100)
        self.assertEqual((code, paths),
                         (rrr.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS, ()))

    def test_a_large_file_outside_the_ignore_rules_still_hits_the_file_limit(self):
        repo, sha = self.make_repo({'app.py': b'old\n'}, gitignore=b'*.pyc\n')
        directory = self.prepare(repo, sha)
        (directory / 'large.txt').write_bytes(b'x' * 100)
        reply = self.collect(repo, directory, sha, max_file_bytes=10,
                             max_total_bytes=1000)
        self.assertEqual(reply, {'ok': False, 'code': 'FILE_LIMIT',
                                 'removal': 'REMOVED'})

    def test_a_tracked_file_is_collected_even_when_a_rule_matches_it(self):
        repo, sha = self.make_repo({'data.bin': b'one\n'}, gitignore=b'*.bin\n')
        directory = self.prepare(repo, sha)
        (directory / 'data.bin').write_bytes(b'two\n')
        (directory / 'new.bin').write_bytes(b'ignored\n')
        reply = self.collect(repo, directory, sha)
        self.assertTrue(reply['ok'], reply)
        self.assertEqual([entry['path'] for entry in reply['entries']], ['data.bin'])
        self.assertEqual(reply['entries'][0]['content'], b'two\n')

    def test_ignore_rules_come_from_the_commit_not_the_run_directory(self):
        repo, sha = self.make_repo({'app.py': b'old\n'}, gitignore=b'*.pyc\n')
        directory = self.prepare(repo, sha)
        (directory / '.gitignore').write_bytes(b'hidden.txt\n')
        (directory / 'hidden.txt').write_bytes(b'visible\n')
        (directory / 'cache.pyc').write_bytes(b'cache\n')
        reply = self.collect(repo, directory, sha)
        self.assertTrue(reply['ok'], reply)
        paths = {entry['path'] for entry in reply['entries']}
        self.assertIn('hidden.txt', paths)
        self.assertIn('.gitignore', paths)
        self.assertNotIn('cache.pyc', paths)

    def test_a_run_without_an_ignored_file_keeps_the_main_result(self):
        repo, sha = self.make_repo({'app.py': b'old\n'}, gitignore=b'*.pyc\n')
        directory = self.prepare(repo, sha)
        (directory / 'app.py').write_bytes(b'new\n')
        reply = self.collect(repo, directory, sha)
        self.assertEqual(reply, {'ok': True, 'entries': [{
            'path': 'app.py',
            'status': 'changed',
            'kind': 'file',
            'size': 4,
            'executable': False,
            'content': b'new\n',
        }]})


class RemoteDeveloperIgnoreTests(_RepoCase):
    def test_caches_over_the_total_limit_deliver_and_apply_the_one_change(self):
        repo, sha = self.make_repo({'app.py': b'print("old")\n'},
                                   gitignore=b'__pycache__/\n*.pyc\n')

        def run_fn(_runner, _mapper):
            directory = Path(self.host.directory)
            cache = directory / '__pycache__'
            cache.mkdir()
            (cache / 'app.cpython-311.pyc').write_bytes(b'x' * 64)
            (cache / 'other.cpython-311.pyc').write_bytes(b'y' * 64)
            (directory / 'app.py').write_bytes(b'print("new")\n')
            return 'ok'

        result = self.run_remote(repo, sha, ('app.py',), run_fn,
                                 max_file_bytes=64, max_total_bytes=13,
                                 max_entries=1)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['code'], rdr.REMOTE_RUN_ACCEPTED)
        self.assertEqual(result['applied_paths'], ('app.py',))
        d6 = self.root / 'd6'
        self.assertEqual((d6 / 'app.py').read_bytes(), b'print("new")\n')
        self.assertFalse((d6 / '__pycache__').exists())

    def test_a_new_file_outside_the_write_list_still_refuses_the_run(self):
        repo, sha = self.make_repo({'app.py': b'old\n'}, gitignore=b'*.pyc\n')

        def run_fn(_runner, _mapper):
            directory = Path(self.host.directory)
            (directory / 'app.py').write_bytes(b'new\n')
            (directory / 'extra.txt').write_bytes(b'extra\n')
            return 'ok'

        result = self.run_remote(repo, sha, ('app.py',), run_fn)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], rrr.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)
        d6 = self.root / 'd6'
        self.assertFalse((d6 / 'app.py').exists())
        self.assertFalse((d6 / 'extra.txt').exists())


if __name__ == '__main__':
    unittest.main()
