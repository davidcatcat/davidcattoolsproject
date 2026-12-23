"""#4950: the host probe accepts a practice repository made by prepare, and nothing else.

No network and no real SSH. Practice repositories are made by the real host
program of remote_run_dir; the probe step runs as a local process on them.
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_remote_launch_state_3897 as sbx
import test_remote_run_dir_3718 as directory_tests
import test_remote_sandbox_evidence_4139 as evidence_tests
from llmtool import remote_run_dir as rrd
from llmtool import remote_run_process as rrp
from llmtool import remote_sandbox_evidence as rse
from llmtool.developer_routes.base import RouteError

_git = directory_tests._git
# Runs a step and names every process start it makes on standard error.
_WATCHED = (
    'import sys\n'
    'def watch(event, args):\n'
    '    if event in ("subprocess.Popen", "os.system", "os.exec", "os.fork", "os.forkpty",\n'
    '                 "os.posix_spawn", "os.spawn"):\n'
    '        sys.stderr.write(event + "\\n")\n'
    'sys.addaudithook(watch)\n'
    'step = sys.argv.pop(1)\n'
    'exec(compile(step, "<probe>", "exec"), {"__name__": "__main__"})\n')


@unittest.skipUnless(shutil.which('git'), 'git is required')
@unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
                 'the host program refuses to run as root')
class _Prepared(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.shared = Path(tmp.name).resolve()
        if not rrd._absolute(str(cls.shared)):
            raise unittest.SkipTest('temporary path has characters the module refuses')
        cls.repo = cls.shared / 'original'
        _git('init', '-q', cls.repo)
        (cls.repo / 'dir').mkdir()
        (cls.repo / 'dir' / 'b.txt').write_bytes(b'beta\n')
        os.symlink('dir/b.txt', cls.repo / 'link')
        _git('-C', cls.repo, 'add', '-A')
        _git('-C', cls.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
             '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'one')
        cls.sha = _git('-C', cls.repo, 'rev-parse', 'HEAD')
        base = cls.shared / 'runs'
        base.mkdir()
        reply = rrd.prepare(user='runner', host='build-host.example', repo_path=str(cls.repo),
                            sha=cls.sha, ref='main', timeout=120, base=str(base),
                            transport=directory_tests.LocalHost(), practice=True)
        if not reply['ok']:
            raise AssertionError(reply)
        cls.original = Path(reply['directory'])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def copy(self, name='run'):
        """A fresh copy of the run directory that prepare made."""
        run_dir = self.root / name / 'files'
        shutil.copytree(self.original, run_dir, symlinks=True)
        return run_dir

    def probe(self, run_dir, step=rse.SANDBOX_PRACTICE_PROBE_STEP, **extra):
        env = {name: value for name, value in os.environ.items() if not name.startswith('GIT_')}
        spec = json.dumps({'run_dir': str(run_dir), 'bound_paths': []})
        done = subprocess.run([sys.executable, '-I', '-S', '-c', _WATCHED, step, spec],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env={**env, **extra}, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        points = json.loads(done.stdout)
        # Four true or false answers: no content of the repository.
        self.assertEqual({name: type(value) for name, value in points.items()},
                         dict.fromkeys(rse.EVIDENCE_POINTS, bool))
        return points['git']


class ProbeStepTests(_Prepared):
    def test_a_prepared_repository_passes_and_nothing_is_changed(self):
        run_dir = self.copy()
        before = directory_tests._state(run_dir)
        self.assertIs(self.probe(run_dir), True)
        self.assertEqual(directory_tests._state(run_dir), before)

    def test_a_repository_that_is_not_as_prepared_fails(self):
        def setting(*words):
            return lambda git: _git('-C', git.parent, 'config', '--local', *words)

        def file(path, data=b'x\n'):
            def change(git):
                (git / path).parent.mkdir(parents=True, exist_ok=True)
                (git / path).write_bytes(data)
            return change

        def append(path, data):
            return lambda git: (git / path).write_bytes((git / path).read_bytes() + data)

        def link(path):
            def change(git):
                moved = git.parent.parent / 'moved'
                (git / path).rename(moved)
                os.symlink(str(moved), git / path)
            return change

        def hard_link(git):
            made = next((git / 'objects').glob('[0-9a-f][0-9a-f]/*'))
            os.link(made, self.root / 'other-name')

        other = str(self.repo / '.git')
        cases = {
            'remote': lambda git: _git('-C', git.parent, 'remote', 'add', 'origin', self.repo),
            'old remote': file('remotes/origin'),
            'other objects': file('objects/info/alternates', (other + '/objects\n').encode()),
            'objects over http': file('objects/info/http-alternates'),
            'hard linked object': hard_link,
            'shared folder': file('commondir', (other + '\n').encode()),
            'other place': file('gitdir', (other + '\n').encode()),
            'worktree': file('worktrees/w/HEAD'),
            'submodule': file('modules/m/HEAD'),
            'hook': file('hooks/pre-commit'),
            'empty hooks folder': lambda git: (git / 'hooks').mkdir(),
            'included settings': setting('include.path', '../more'),
            'included settings on condition': setting('includeIf.gitdir:/.path', '../more'),
            'program': setting('core.fsmonitor', 'dir/program'),
            'hooks place': setting('core.hooksPath', 'dir'),
            'worktree place': setting('core.worktree', other),
            'filter program': setting('filter.f.clean', 'program'),
            'alias program': setting('alias.st', '!program'),
            'value of a known name': setting('user.name', 'Someone'),
            'same name twice': append('config', b'[core]\n\tbare = false\n'),
            'setting on the section line': append('config', b'[core] pager = program\n'),
            'missing setting': setting('--unset', 'gc.auto'),
            'second settings file': file('config.worktree'),
            'attributes': append('info/attributes', b'* filter=f\n'),
            'other branch': file('refs/heads/other'),
            'other head': file('HEAD', b'ref: refs/heads/other\n'),
            'linked file': link('HEAD'),
            'linked folder': link('objects'),
            'pipe': lambda git: os.mkfifo(git / 'pipe'),
            'pipe as head': lambda git: (os.unlink(git / 'HEAD'), os.mkfifo(git / 'HEAD')),
            'large settings': append('config', b'\n' * 5000),
            'no settings': lambda git: (git / 'config').unlink(),
            'unreadable settings': lambda git: os.chmod(git / 'config', 0),
            'empty': lambda git: (shutil.rmtree(git), git.mkdir()),
        }
        for index, (name, change) in enumerate(cases.items()):
            with self.subTest(case=name):
                run_dir = self.copy(f'case-{index}')
                change(run_dir / '.git')
                self.assertIs(self.probe(run_dir), False)

    def test_a_missing_file_or_linked_git_entry_fails(self):
        run_dir = self.copy()
        kept = self.root / 'kept'
        shutil.move(str(run_dir / '.git'), str(kept))
        self.assertIs(self.probe(run_dir), False)
        (run_dir / '.git').write_text(f'gitdir: {kept}\n', encoding='utf-8')
        self.assertIs(self.probe(run_dir), False)
        (run_dir / '.git').unlink()
        os.symlink(str(kept), run_dir / '.git')
        self.assertIs(self.probe(run_dir), False)
        self.assertIs(self.probe(self.root / 'absent'), False)

    def test_other_git_data_beside_a_good_repository_fails(self):
        run_dir = self.copy()
        for place in (run_dir / 'dir', run_dir.parent):
            with self.subTest(place=place.name):
                shutil.copytree(run_dir / '.git', place / '.git')
                self.assertIs(self.probe(run_dir), False)
                shutil.rmtree(place / '.git')
        for name in ('GIT_DIR', 'GIT_COMMON_DIR'):
            with self.subTest(name=name):
                self.assertIs(self.probe(run_dir, **{name: str(run_dir / '.git')}), False)
        self.assertIs(self.probe(run_dir), True)

    def test_without_the_option_every_git_entry_fails(self):
        run_dir = self.copy()
        self.assertIs(self.probe(run_dir, rse.SANDBOX_PROBE_STEP), False)
        shutil.rmtree(run_dir / '.git')
        self.assertIs(self.probe(run_dir, rse.SANDBOX_PROBE_STEP), True)
        (run_dir / '.git').write_bytes(b'')
        self.assertIs(self.probe(run_dir, rse.SANDBOX_PROBE_STEP), False)


class HostRunTests(_Prepared):
    def run_host(self, practice, change=None):
        """One run of the host script that requires the git point."""
        root = self.root / f'host-{len(list(self.root.iterdir()))}'
        (root / 'home').mkdir(parents=True)
        (root / 'tools').mkdir()
        run_dir = root / 'base' / 'files'
        shutil.copytree(self.original, run_dir, symlinks=True)
        if change is not None:
            change(run_dir)
        step = rse.SANDBOX_PRACTICE_PROBE_STEP if practice else rse.SANDBOX_PROBE_STEP
        with mock.patch.object(rrp, 'SANDBOX_PROBE_STEP', step):
            tool = evidence_tests._make_confining_tool(root / 'tools', root / 'log')
        self.marker, self.record = root / 'ran', root / 'record'

        def transport(argv, script, timeout):
            return sbx._run_host_script_locally(argv, script, timeout, pw_dir=str(root / 'home'),
                                                env_home=str(root / 'home'))

        self.runner = sbx._runner(
            transport, remote_executable=str(sbx._make_cli(root / 'install', 'claude', self.marker)),
            remote_dir=str(run_dir), sandbox_executable=str(tool),
            launch_record_path=str(self.record), required_points={'git'}, practice=practice)
        try:
            return self.runner(['/local/claude'], '/local/d6', {}, 60)[0]
        except RouteError as exc:
            return exc.code
        finally:
            argv = sbx._read_log(root / 'log')[0]['argv']
            self.sandbox_args = argv[1:argv.index('--')]

    def evidence(self, git, **option):
        return rse.build_evidence(self.sandbox_args, writes=True, reads=True, git=git,
                                  network=False, **option)

    def test_a_run_with_the_option_starts_with_its_own_digest(self):
        self.assertEqual(self.run_host(True), 0)
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.runner.last_sandbox_evidence, self.evidence(True, practice=True))
        self.assertNotEqual(self.runner.last_sandbox_evidence, self.evidence(True))
        self.assertEqual(self.run_host(False, lambda run: shutil.rmtree(run / '.git')), 0)
        self.assertEqual(self.runner.last_sandbox_evidence, self.evidence(True))

    def test_a_missing_or_changed_repository_starts_nothing(self):
        cases = ((True, lambda run: shutil.rmtree(run / '.git')),
                 (True, lambda run: (run / '.git' / 'hooks').mkdir()),
                 (False, None))
        for practice, change in cases:
            with self.subTest(practice=practice, changed=change is not None):
                self.assertEqual(self.run_host(practice, change), rrp.REMOTE_BOUNDARY_UNPROVED)
                self.assertEqual(self.runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
                self.assertIs(self.runner.last_sandbox_evidence['git'], False)
                self.assertFalse(self.marker.exists() or self.record.exists())


class CallerTests(unittest.TestCase):
    def sent(self, **option):
        calls = []

        def transport(argv, script, _timeout):
            calls.append((argv, script))
            raise OSError
        with self.assertRaises(RouteError):
            sbx._runner(transport, **option)(['/local/claude', '-p'], '/local/d6', {}, 10)
        return calls

    def test_only_the_option_changes_what_is_sent(self):
        plain = self.sent()
        self.assertEqual(self.sent(practice=False), plain)
        [(argv, script)] = plain
        payload = base64.b64encode(json.dumps({
            'executable': '/usr/local/bin/claude', 'dir': '/srv/work', 'args': ['-p'],
            'timeout': 10, 'max_stdout_bytes': rrp.MAX_STDOUT_BYTES,
            'max_stderr_bytes': rrp.MAX_STDERR_BYTES, 'sandbox_executable': rrp.SANDBOX_EXECUTABLE,
        }, separators=(',', ':')).encode('ascii')).decode('ascii')
        self.assertEqual(script, rrp._REMOTE_SCRIPT_TEMPLATE.replace(
            '__PAYLOAD_B64__', payload, 1))
        self.assertNotIn('practice', script)
        [(practice_argv, practice_script)] = self.sent(practice=True)
        self.assertEqual(practice_argv, argv)
        self.assertIn(repr(rse.SANDBOX_PRACTICE_PROBE_STEP), practice_script)

    def test_an_option_that_is_not_a_boolean_is_refused_before_a_connection(self):
        for value in (1, None, 'practice'):
            with self.subTest(value=value):
                with self.assertRaises(RouteError) as caught:
                    sbx._runner(self.fail, practice=value)
                self.assertEqual(caught.exception.code, rrp.REMOTE_RUN_INVALID)


if __name__ == '__main__':
    unittest.main()
