"""Tests for the contained place of a local check on Linux (#5117).

The words, the refusals and the judgement of the answers are tested on every
system. Where a contained place can really be made, real programs run in it;
elsewhere those tests are skipped with the reason. All folders are made up and
lie in a temporary place; nothing uses the internet.
"""

import errno
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool import local_check_boundary_linux as boundary

_PYTHON = '/usr/bin/python3'
_LIMIT = 60


def _no_real_place():
    """Why no contained place can be made here; asks bwrap, not the module."""
    if not sys.platform.startswith('linux'):
        return 'needs Linux'
    if not os.path.isfile('/usr/bin/bwrap') or not os.path.isfile(_PYTHON):
        return 'needs /usr/bin/bwrap and ' + _PYTHON
    try:
        done = subprocess.run(
            ['/usr/bin/bwrap', '--unshare-user', '--unshare-pid', '--unshare-net',
             '--ro-bind', '/', '/', '--proc', '/proc', _PYTHON, '-I', '-S', '-c', ''],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=_LIMIT, check=False)
    except (OSError, subprocess.SubprocessError):
        return 'bwrap cannot be run here'
    return None if done.returncode == 0 else 'a normal user may not make a contained place here'


_NO_REAL_PLACE = _no_real_place()


class _Folders(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='llmtool-5117-')))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        for name in ('copy', 'home', 'tmp', 'user', 'user/tools', 'outside'):
            (self.base / name).mkdir()
        self.copy, self.home, self.tmp, self.user, self.outside = (
            str(self.base / name) for name in ('copy', 'home', 'tmp', 'user', 'outside'))
        self.tools = str(self.base / 'user' / 'tools')
        environment = mock.patch.dict(os.environ, {
            'HOME': self.user,
            'XDG_CONFIG_HOME': self.user + '/config',
            'XDG_STATE_HOME': self.user + '/state'})
        environment.start()
        self.addCleanup(environment.stop)

    def words(self, tools=(), internet=False):
        return boundary.boundary_words(
            self.copy, self.home, self.tmp, tools, internet=internet)

    def verify(self, internet=False):
        return boundary.verify_boundary(
            self.copy, self.home, self.tmp, [self.tools], internet=internet)


class WordsTests(_Folders):
    def setUp(self):
        super().setUp()
        present = mock.patch.object(boundary, 'unavailable_reason', return_value=None)
        present.start()
        self.addCleanup(present.stop)

    def refused(self, **changed):
        values = {'copy': self.copy, 'home': self.home, 'temporary': self.tmp,
                  'tool_folders': [], 'internet': False, **changed}
        with self.assertRaises(boundary.LocalCheckBoundaryError) as caught:
            boundary.boundary_words(**values)
        return caught.exception

    def test_the_words(self):
        shown = []
        for place in ('/usr', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/etc',
                      '/run/systemd/resolve/resolv.conf',
                      '/run/systemd/resolve/stub-resolv.conf'):
            shown += ['--ro-bind-try', place, place]
        flags = ['/usr/bin/bwrap', '--unshare-user', '--unshare-ipc', '--unshare-pid',
                 '--unshare-uts', '--unshare-cgroup-try', '--die-with-parent',
                 '--new-session', '--cap-drop', 'ALL']
        rest = ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', *shown,
                '--ro-bind', self.tools, self.tools,
                '--bind', self.copy, self.copy, '--bind', self.home, self.home,
                '--bind', self.tmp, self.tmp,
                '--remount-ro', '/', '--chdir', self.copy, '--']
        self.assertEqual(self.words([self.tools], internet=True), flags + rest)
        self.assertEqual(self.words([self.tools], internet=False),
                         flags + ['--unshare-net'] + rest)

    def test_a_bad_folder_is_refused_in_every_place(self):
        link = self.base / 'link'
        link.symlink_to(self.outside)
        (self.base / 'outside' / 'inner').mkdir()
        (self.base / 'file').write_text('x')
        bad = {
            'missing': str(self.base / 'missing'),
            'not absolute': 'copy',
            'a link': str(link),
            'a link with a slash': str(link) + '/',
            'through a link': str(link / 'inner'),
            'a file': str(self.base / 'file'),
            'root': '/',
            'root in two slashes': '//',
            'user home': self.user,
            'above the user home': str(self.base),
            'system': '/usr',
            'in system': '/usr/bin',
            'above system': '/run',
            'programs': '/proc',
            'devices': '/dev',
            'temporary files of others': '/tmp',
        }
        for label, folder in bad.items():
            for changed in ({'copy': folder}, {'home': folder}, {'temporary': folder},
                            {'tool_folders': [self.tools, folder]}):
                with self.subTest(case=label, place=list(changed)):
                    self.assertEqual(self.refused(**changed).code,
                                     boundary.BOUNDARY_FOLDER_REFUSED)

    def test_a_tool_folder_that_overlaps_a_folder_of_the_check_is_refused(self):
        parent = self.base / 'work'
        inner = parent / 'copy' / 'inner'
        inner.mkdir(parents=True)
        copy = str(parent / 'copy')
        for tool in (copy, str(inner), str(parent)):
            with self.subTest(tool=tool):
                error = self.refused(copy=copy, tool_folders=[tool])
                self.assertEqual(error.code, boundary.BOUNDARY_FOLDER_REFUSED)
                self.assertIn('overlaps', str(error))

    def assert_unfit(self, expected):
        error = self.refused(tool_folders=[self.tools])
        self.assertEqual(error.code, boundary.BOUNDARY_FOLDER_REFUSED)
        self.assertIn(expected, str(error))
        self.assertNotIn(str(self.base), str(error))
        answer = self.verify()
        self.assertFalse(answer)
        self.assertEqual(answer.reason, str(error))

    def test_a_socket_or_a_pipe_deep_in_a_tool_folder_is_refused(self):
        deep = Path(self.tools) / 'a' / 'b'
        deep.mkdir(parents=True)
        entry = str(deep / 's')
        with socket.socket(socket.AF_UNIX) as local:
            local.bind(entry)
            local.listen(1)
            with self.subTest(entry='socket'):
                self.assert_unfit('holds something other')
        os.unlink(entry)
        self.words([self.tools])
        os.mkfifo(entry)
        with self.subTest(entry='pipe'):
            self.assert_unfit('holds something other')

    def test_a_link_to_a_socket_outside_is_no_reason_to_refuse(self):
        with socket.socket(socket.AF_UNIX) as local:
            local.bind(self.outside + '/s')
            (Path(self.tools) / 'socket').symlink_to(self.outside + '/s')
            (Path(self.tools) / 'folder').symlink_to(self.outside)
            self.assertIn(self.tools, self.words([self.tools]))

    @unittest.skipIf(os.geteuid() == 0, 'root may list every folder')
    def test_a_folder_that_cannot_be_listed(self):
        closed = Path(self.tools) / 'closed'
        closed.mkdir()
        self.addCleanup(closed.chmod, 0o700)
        closed.chmod(0o000)
        self.assertIn(self.tools, self.words([self.tools]))
        closed.chmod(0o100)
        self.assert_unfit('cannot be looked through')

    def test_another_error_while_looking_is_a_refusal(self):
        with mock.patch.object(boundary.os, 'scandir',
                               side_effect=OSError(errno.EIO, 'made up')):
            self.assert_unfit('cannot be looked through')

    def test_internet_must_be_true_or_false(self):
        self.assertEqual(self.refused(internet='no').code, boundary.BOUNDARY_INPUT_INVALID)

    def test_a_user_home_inside_a_system_folder_gives_no_words(self):
        with mock.patch.object(boundary, '_user_homes', return_value=['/usr/someone']):
            self.assertEqual(self.refused().code, boundary.BOUNDARY_NOT_AVAILABLE)


class NotAvailableTests(_Folders):
    def test_another_system_or_no_bwrap_gives_no_words(self):
        cases = (('Linux', mock.patch.object(boundary.sys, 'platform', 'darwin')),
                 ('missing', mock.patch.object(boundary, '_BWRAP', self.outside + '/bwrap')))
        for expected, change in cases:
            with self.subTest(expected=expected), change, \
                    mock.patch.object(boundary.subprocess, 'Popen') as started:
                if expected == 'missing':
                    platform = mock.patch.object(boundary.sys, 'platform', 'linux')
                    platform.start()
                    self.addCleanup(platform.stop)
                with self.assertRaises(boundary.LocalCheckBoundaryError) as caught:
                    self.words()
                self.assertEqual(caught.exception.code, boundary.BOUNDARY_NOT_AVAILABLE)
                self.assertIn('not available', str(caught.exception))
                self.assertIn(expected, str(caught.exception))
                answer = self.verify()
                self.assertFalse(answer)
                self.assertIn('not available', answer.reason)
                started.assert_not_called()


class JudgeTests(unittest.TestCase):
    OUTSIDE = dict.fromkeys(boundary._POINTS, 'works')
    INSIDE = {**dict.fromkeys(boundary._POINTS, 'refused'), 'copy': 'works'}

    def test_yes_only_when_every_point_is_clear(self):
        judge = boundary._judge
        self.assertTrue(judge(self.OUTSIDE, self.INSIDE, False))
        self.assertTrue(judge(self.OUTSIDE, {**self.INSIDE, 'loopback': 'works'}, True))
        self.assertFalse(judge(None, self.INSIDE, False))
        self.assertFalse(judge(self.OUTSIDE, None, False))
        for point in boundary._POINTS:
            bad = ('refused', 'unknown') if point == 'copy' else ('works', 'unknown')
            for answer in bad:
                with self.subTest(point=point, answer=answer):
                    self.assertFalse(
                        judge(self.OUTSIDE, {**self.INSIDE, point: answer}, False))
            with self.subTest(point=point, outside='refused'):
                self.assertFalse(
                    judge({**self.OUTSIDE, point: 'refused'}, self.INSIDE, False))


_SMALL_TEST_RUN = '''
import http.server, pathlib, subprocess, sys, tempfile, threading, unittest
import urllib.request

class Small(unittest.TestCase):
    def test_temporary_file(self):
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(b"x")
        pathlib.Path("/tmp/own").write_text("x")
        pathlib.Path("made").write_text("x")
        (pathlib.Path.home() / "made").write_text("x")

    def test_child_program(self):
        out = subprocess.check_output([sys.executable, "-c", "print(6 * 7)"])
        self.assertEqual(out.strip(), b"42")

    def test_loopback_server(self):
        server = http.server.HTTPServer(
            ("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:%d/" % server.server_port, timeout=20) as got:
            self.assertEqual(got.status, 200)
        thread.join()
        server.server_close()
'''

# Tries each thing by itself, apart from the program of the module.
_TRY = '''
import json, os, socket, sys
spec = json.loads(sys.argv[1])
def works(action):
    try:
        action()
        return True
    except OSError:
        return False
def connect(family, address):
    with socket.socket(family) as client:
        client.settimeout(5)
        client.connect(address)
print(json.dumps({
    "tool read": works(lambda: open(spec["tool"]).read()),
    "tool write": works(lambda: open(spec["tool"], "a")),
    "tool new": works(lambda: open(spec["tool"] + "2", "w")),
    "read": works(lambda: open(spec["file"]).read()),
    "write": works(lambda: open(spec["file"], "a")),
    "write in root": works(lambda: open("/new", "w")),
    "socket": works(lambda: connect(socket.AF_UNIX, spec["socket"])),
    "loopback": works(lambda: connect(socket.AF_INET, ("127.0.0.1", spec["port"]))),
    "resolver": sorted(set(os.listdir("/run/systemd/resolve")) -
                       {"resolv.conf", "stub-resolv.conf"})
                if os.path.isdir("/run/systemd/resolve") else [],
    "programs": [name for name in os.listdir("/proc") if name.isdigit()
                 and spec["mark"].encode() in open("/proc/" + name + "/environ", "rb").read()],
}))
'''


@unittest.skipIf(_NO_REAL_PLACE, _NO_REAL_PLACE)
class RealPlaceTests(_Folders):
    def environment(self):
        return {'PATH': '/usr/bin:/bin', 'HOME': self.home, 'TMPDIR': self.tmp}

    def run_inside(self, words, *command):
        return subprocess.run(
            [*words, *command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, env=self.environment(), cwd=self.copy,
            timeout=_LIMIT, check=False)

    def test_a_small_test_run_works(self):
        (Path(self.copy) / 'test_small.py').write_text(_SMALL_TEST_RUN)
        for internet in (True, False):
            with self.subTest(internet=internet):
                done = self.run_inside(self.words(internet=internet),
                                       _PYTHON, '-m', 'unittest', 'test_small')
                self.assertEqual(done.returncode, 0, done.stdout)
                self.assertIn(b'Ran 3 tests', done.stdout)
                self.assertTrue((Path(self.copy) / 'made').is_file())

    def test_what_must_be_refused_is_refused(self):
        tool = Path(self.tools) / 'tool'
        tool.write_text('tool')
        file = Path(self.outside) / 'file'
        file.write_text('outside')
        with socket.socket(socket.AF_UNIX) as local, socket.socket() as loopback:
            local.bind(self.outside + '/s')
            local.listen(8)
            loopback.bind(('127.0.0.1', 0))
            loopback.listen(8)
            mark = 'mark-' + self.base.name
            program = subprocess.Popen(
                [_PYTHON, '-I', '-c', 'import sys; print(1, flush=True); sys.stdin.read()'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={'MARK': mark})
            self.addCleanup(program.communicate)
            self.addCleanup(program.kill)
            program.stdout.readline()
            spec = {'tool': str(tool), 'file': str(file), 'socket': self.outside + '/s',
                    'port': loopback.getsockname()[1], 'mark': mark}
            for internet in (True, False):
                with self.subTest(internet=internet):
                    done = self.run_inside(
                        self.words([self.tools], internet=internet),
                        _PYTHON, '-I', '-c', _TRY, json.dumps(spec))
                    self.assertEqual(done.returncode, 0, done.stdout)
                    self.assertEqual(json.loads(done.stdout), {
                        'tool read': True, 'tool write': False, 'tool new': False,
                        'read': False, 'write': False, 'write in root': False,
                        'socket': False, 'loopback': internet,
                        'resolver': [], 'programs': []})
        self.assertEqual(file.read_text(), 'outside')

    def test_child_programs_end_with_the_check_and_with_its_parent(self):
        # The child holds the pipe open, so its end is the end of the output.
        child = ('import subprocess, sys; '
                 'subprocess.Popen(["/usr/bin/python3", "-c", '
                 '"import time; time.sleep(600)"], start_new_session=True); '
                 'print("started", flush=True); ')
        done = self.run_inside(self.words(), _PYTHON, '-c', child)
        self.assertEqual((done.returncode, done.stdout), (0, b'started\n'))

        command = [*self.words(), _PYTHON, '-c', child + 'import time; time.sleep(600)']
        parent = subprocess.Popen(
            [_PYTHON, '-c', 'import subprocess, sys; subprocess.call(sys.argv[1:])', *command],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, env=self.environment())
        self.addCleanup(parent.stdout.close)
        self.assertEqual(parent.stdout.readline(), b'started\n')
        parent.kill()
        rest, _ = parent.communicate(timeout=_LIMIT)
        self.assertEqual(rest, b'')

    def test_the_check_of_itself_says_yes_and_leaves_nothing(self):
        place = str(self.base / 'place')
        os.mkdir(place)
        for internet in (True, False):
            with self.subTest(internet=internet), \
                    mock.patch.object(boundary.tempfile, 'gettempdir', return_value=place):
                answer = self.verify(internet=internet)
                self.assertTrue(answer, answer.reason)
        self.assertEqual(os.listdir(place) + os.listdir(self.copy), [])

    def test_the_check_of_itself_looks_again_after_its_programs(self):
        real = boundary._try_out
        answers = []

        def then_a_pipe(*values):
            answers.append(real(*values))
            os.mkfifo(self.tools + '/pipe')
            return answers[0]

        with mock.patch.object(boundary, '_try_out', side_effect=then_a_pipe):
            answer = self.verify()
        self.assertTrue(answers[0], answers[0].reason)
        self.assertFalse(answer)
        self.assertIn('holds something other', answer.reason)

    def test_the_check_of_itself_says_no_for_a_place_with_a_hole(self):
        def without(words, *left_out):
            return [word for word in words if word not in left_out]

        def showing(words, folder):
            # Before the folders of the check, so that these still work.
            place = words.index('--tmpfs') + 2
            return [*words[:place], '--ro-bind', folder, folder, *words[place:]]

        def copy_only_read(words):
            place = words.index(self.copy) - 1
            return [*words[:place], '--ro-bind', *words[place + 1:]]

        outside = os.path.realpath(tempfile.gettempdir())
        holes = {
            'nothing contained': (lambda words: [], 'does not refuse'),
            'loopback': (lambda words: without(words, '--unshare-net'), 'loopback'),
            'files can be read': (
                lambda words: showing(words, outside), 'reading a file'),
            'home of the user': (
                lambda words: showing(words, self.user), 'home folder'),
            'programs': (
                lambda words: showing(words, '/proc'), 'program'),
            'copy cannot be written': (copy_only_read, 'copy'),
            'no place at all': (lambda words: ['/usr/bin/false'], 'could not be made'),
        }
        real = boundary.boundary_words
        for label, (change, expected) in holes.items():
            with self.subTest(hole=label), mock.patch.object(
                    boundary, 'boundary_words',
                    side_effect=lambda *a, **k: change(real(*a, **k))):
                answer = self.verify()
                self.assertFalse(answer)
                self.assertIn(expected, answer.reason)


if __name__ == '__main__':
    unittest.main()
