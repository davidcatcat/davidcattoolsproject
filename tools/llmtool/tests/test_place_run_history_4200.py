"""#4200: the bounded, read-only history extract of a run.

The extract is made from a temporary local repository. The host side runs
the run directory's fixed host program locally (no SSH), as its own tests
do. The remote run's handling of the extract uses scripted transports.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

from llmtool import place_run_history as history
from llmtool import remote_developer_run as rdr
from llmtool import remote_run_dir as rrd

import test_remote_launch_state_3897 as launch
import test_remote_run_dir_3718 as directory

_HAVE_GIT = shutil.which('git') is not None
LAUNCHED_FRAMES = launch.STARTED + b'B boot-1\nS\nO 3\nok\nE 0\nX 0\n'


def _commit(root: Path, message: str) -> str:
    directory._git('-C', root, 'add', '-A')
    directory._git('-C', root, '-c', 'user.name=Synthetic Author',
                   '-c', 'user.email=author@example.invalid',
                   '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', message)
    return directory._git('-C', root, 'rev-parse', 'HEAD')


@unittest.skipUnless(_HAVE_GIT, 'git is required')
class ExtractTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name) / 'd6'
        directory._git('init', '-q', self.root)
        (self.root / 'a.txt').write_bytes(b'alpha\n')
        self.base = _commit(self.root, 'base commit')
        (self.root / 'a.txt').write_bytes(b'alpha\nnew line\n')
        self.head = _commit(self.root, 'add a line')

    def test_extract_holds_the_log_and_diff_from_the_base_and_no_author(self):
        extract = history.make_extract(self.root, self.base, self.head, 4096, 60)
        self.assertIn(self.head.encode('ascii'), extract.files['log'])
        self.assertIn(b'add a line', extract.files['log'])
        self.assertNotIn(b'base commit', extract.files['log'])
        self.assertIn(b'+new line', extract.files['diff'])
        for data in extract.files.values():
            self.assertNotIn(b'example.invalid', data)
            self.assertNotIn(b'Synthetic Author', data)
        self.assertFalse(extract.truncated)
        self.assertEqual(extract.size, sum(map(len, extract.files.values())))
        self.assertEqual(set(extract.record()), {'bytes', 'sha256', 'truncated'})

    def test_extract_is_cut_to_its_stated_size(self):
        extract = history.make_extract(self.root, self.base, self.head, 10, 60)
        self.assertEqual(extract.size, 10)
        self.assertEqual(len(extract.files['log']), 10)
        self.assertEqual(extract.files['diff'], b'')
        self.assertTrue(extract.truncated)

    def test_private_copy_is_read_only_and_removed(self):
        extract = history.make_extract(self.root, self.base, self.head, 4096, 60)
        folder = history.write_private(extract)
        try:
            self.assertFalse(Path(folder).resolve().is_relative_to(self.root.resolve()))
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o500)
            for name in history.FILE_NAMES:
                path = Path(folder) / name
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
                self.assertEqual(path.read_bytes(), extract.files[name])
        finally:
            self.assertTrue(history.remove_private(folder))
        self.assertFalse(os.path.lexists(folder))

    def test_invalid_input_is_refused(self):
        for args in ((self.root, 'nothex', self.head, 10, 60),
                     (self.root, self.base, self.head, 0, 60)):
            with self.subTest(args=args[1:]):
                with self.assertRaises(history.HistoryError) as ctx:
                    history.make_extract(*args)
                self.assertEqual(ctx.exception.code, history.HISTORY_INVALID)


@unittest.skipUnless(_HAVE_GIT, 'git is required')
@unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
                 'the host program refuses to run as root')
class HostHistoryTests(unittest.TestCase):
    """The host program writes the extract once, read-only, and collect reports it."""

    setUp = directory.HostProgramTests.setUp
    _cleanup = directory.HostProgramTests._cleanup
    _commit = staticmethod(directory.HostProgramTests._commit)
    prepare = directory.HostProgramTests.prepare
    collect = directory.HostProgramTests.collect
    remove = directory.HostProgramTests.remove
    prepared = directory.HostProgramTests.prepared

    def write(self, run_dir, files):
        return rrd.write_history(user=directory.USER, host=directory.HOST,
                                 directory=str(run_dir), files=files, timeout=120,
                                 base=str(self.base), transport=self.host)

    def test_history_is_written_read_only_and_reported_as_added(self):
        run_dir = self.prepared()
        files = {'log': b'commit one\n', 'diff': b'+line\n'}
        self.assertEqual(self.write(run_dir, files), {'ok': True, 'history': rrd.HISTORY_DIR})
        folder = run_dir / rrd.HISTORY_DIR
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o555)
        for name, data in files.items():
            self.assertEqual(stat.S_IMODE((folder / name).stat().st_mode), 0o444)
            self.assertEqual((folder / name).read_bytes(), data)
        collected = self.collect(str(run_dir))
        self.assertTrue(collected['ok'], collected)
        self.assertEqual(
            {entry['path']: (entry['status'], entry['content']) for entry in collected['entries']},
            {f'{rrd.HISTORY_DIR}/{name}': ('added', data) for name, data in files.items()})
        self.assertEqual(self.remove(str(run_dir)), {'ok': True, 'state': 'REMOVED'})

    def test_the_extract_travels_in_no_argument_list(self):
        """A9: only the operation, time, base and directory are arguments."""
        run_dir = self.prepared()
        files = {'log': b'commit synthetic-log-marker\n', 'diff': b'+synthetic-diff-marker\n'}
        self.assertTrue(self.write(run_dir, files)['ok'])
        argv, _timeout = self.host.calls[-1]
        self.assertEqual(directory._words(argv), ['history', '120', str(self.base), str(run_dir)])
        text = ' '.join(argv)
        for data in files.values():
            self.assertNotIn(base64.b64encode(data).decode('ascii'), text)
            self.assertNotIn(data.decode('ascii').strip(), text)

    def test_a_program_without_the_extract_is_refused(self):
        run_dir = self.prepared()
        argv = ['ssh', '--', 'x', 'python3', '-I', '-X', 'utf8', '-', 'history', '120',
                str(self.base), str(run_dir)]
        done = self.host(argv, rrd._HOST_SCRIPT, 120)
        self.assertEqual(json.loads(done.stdout), {'ok': False, 'code': rrd.ARGUMENT_INVALID})
        self.assertFalse((run_dir / rrd.HISTORY_DIR).exists())

    def test_a_second_write_is_refused(self):
        run_dir = self.prepared()
        files = {'log': b'', 'diff': b''}
        self.assertTrue(self.write(run_dir, files)['ok'])
        self.assertEqual(self.write(run_dir, files), {'ok': False, 'code': 'HISTORY_EXISTS'})

    def test_an_extract_over_its_bound_is_refused_before_any_call(self):
        run_dir = self.prepared()
        calls = len(self.host.calls)
        reply = self.write(run_dir, {'log': b'x' * (rrd.HISTORY_MAX_BYTES + 1), 'diff': b''})
        self.assertEqual(reply, {'ok': False, 'code': rrd.ARGUMENT_INVALID})
        self.assertEqual(len(self.host.calls), calls)


class _HistoryDirTransport(launch._DirTransport):
    """Scripted run directory: answers the history call and returns ``entries`` at collect."""

    def __init__(self, *, entries, history_reply=None):
        super().__init__(make_dir=False)
        self.entries = entries
        self.history_reply = history_reply or {'ok': True, 'history': rdr.HISTORY_DIR}

    def __call__(self, argv, script, timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        if words[0] == 'history':
            self.ops.append('history')
            payload = self.history_reply
        elif words[0] == 'collect':
            self.ops.append('collect')
            payload = {'ok': True, 'entries': self.entries}
        else:
            return super().__call__(argv, script, timeout)
        return subprocess.CompletedProcess(list(argv), 0, json.dumps(payload).encode(), b'')


def _added(path, data):
    return {'path': path, 'status': 'added', 'kind': 'file', 'size': len(data),
            'executable': False, 'content_b64': base64.b64encode(data).decode('ascii')}


class RemoteRunHistoryTests(launch._HoldCleanupMixin, unittest.TestCase):
    FILES = {'log': b'commit one\n', 'diff': b'+line\n'}

    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.d6 = Path(handle.name) / 'd6'
        self.d6.mkdir()

    def _run(self, host, dir_transport, process_transport):
        return rdr.run_remote_developer(
            host_entry=launch._host_entry(self._fresh_host(host)), d6_root=self.d6,
            head_sha=launch.SHA, ref=launch.REF, write_paths=('out.txt',),
            account_name='acct-alpha',
            run_fn=lambda runner, _m: runner(['/usr/local/bin/claude'], str(self.d6), {}, 10),
            dir_transport=dir_transport, process_transport=process_transport,
            history_files=dict(self.FILES))

    def _history_entries(self, **changed):
        files = {**self.FILES, **changed}
        return [_added(f'{rdr.HISTORY_DIR}/{name}', data) for name, data in files.items()]

    def test_an_unchanged_extract_is_taken_out_and_never_applied(self):
        transport = _HistoryDirTransport(
            entries=self._history_entries() + [_added('out.txt', b'work\n')])
        res = self._run('hist-same.example', transport, launch._crafted(LAUNCHED_FRAMES))
        self.assertTrue(res['ok'], res)
        self.assertEqual(transport.ops, ['prepare', 'history', 'collect', 'remove'])
        self.assertEqual(res['applied_paths'], ('out.txt',))
        self.assertEqual((self.d6 / 'out.txt').read_bytes(), b'work\n')
        self.assertFalse((self.d6 / rdr.HISTORY_DIR).exists())

    def test_a_changed_extract_refuses_the_run(self):
        transport = _HistoryDirTransport(
            entries=self._history_entries(log=b'rewritten\n') + [_added('out.txt', b'work\n')])
        res = self._run('hist-changed.example', transport, launch._crafted(LAUNCHED_FRAMES))
        self.assertEqual(res['code'], rdr.REMOTE_HISTORY_CHANGED)
        self.assertFalse((self.d6 / 'out.txt').exists())

    def test_a_failed_write_ends_the_run_not_launched(self):
        transport = _HistoryDirTransport(
            entries=[], history_reply={'ok': False, 'code': 'HISTORY_EXISTS'})
        process = launch._crafted(LAUNCHED_FRAMES)
        res = self._run('hist-exists.example', transport, process)
        self.assertEqual(res['code'], 'HISTORY_EXISTS')
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(transport.ops, ['prepare', 'history', 'remove'])
        self.assertEqual(process.calls, [])


if __name__ == '__main__':
    unittest.main()
