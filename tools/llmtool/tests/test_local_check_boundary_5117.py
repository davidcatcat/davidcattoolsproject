"""#5117: the macOS boundary of a local check.

The first two classes hold the rules and the check of itself on every system;
stand-in programs play macOS there. The last class runs real programs under
the real rules on macOS. All folders are made up, in a temporary place.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool import local_check_boundary as boundary

SENSITIVE_PATHS = Path(__file__).resolve().parents[1] / 'sensitive-paths.json'

# Plays sandbox-exec and the system programs, chosen by its own file name. The
# file "broken" next to it names the one thing that does not hold.
STAND_IN = r'''
import os, socket, subprocess, sys
here = os.path.dirname(os.path.abspath(sys.argv[0]))
name, words = os.path.basename(sys.argv[0]), sys.argv[1:]
broken = open(os.path.join(here, 'broken')).read()
inside = 'STAND_IN_WRITE' in os.environ
def deny(what):
    if inside and broken != what:
        sys.exit(name + ': Operation not permitted')
if name == 'sandbox-exec':
    if broken == 'rules':
        sys.exit(71)
    split = words.index('--')
    given = dict(word.split('=', 1) for word in words[3:split:2])
    os.environ['STAND_IN_WRITE'] = given['WRITE_0']
    command = words[split + 1:]
    os.execv(command[0], command)
elif name == 'touch':
    if not words[0].startswith(os.environ.get('STAND_IN_WRITE', '/')) or broken == 'copy':
        deny('write')
    open(words[0], 'a').close()
elif name == 'cat':
    if broken == 'cat':
        sys.exit('cat: some other error')
    deny('read')
    print(open(words[0]).read())
elif name == 'nc':
    if broken == 'nc':
        sys.exit(1)
    if words[0] == '-U':
        deny('socket')
        socket.socket(socket.AF_UNIX).connect(words[1])
    else:
        socket.create_connection((words[0], int(words[1])))
elif name == 'launchctl':
    if words[0] == 'submit':
        deny('start')
        if broken != 'session':
            open(os.path.join(here, 'jobs', words[2]), 'x').close()
            subprocess.run(words[4:], check=True)
    else:
        job = os.path.join(here, 'jobs', words[1])
        if not os.path.exists(job):
            sys.exit(113)
        if words[0] == 'remove':
            os.unlink(job)
'''


class _Folders(unittest.TestCase):
    def setUp(self):
        # A short place: the path of a local socket has a small limit.
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='lcb-', dir='/tmp')))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.copy, self.home, self.temp, self.tool = (
            self.folder(name) for name in ('copy', 'home', 'temp', 'tool'))

    def folder(self, name):
        path = self.base / name
        path.mkdir(parents=True)
        return path

    def prepare(self, tools=(), internet=False, **changed):
        named = {'copy_dir': self.copy, 'home_dir': self.home, 'temp_dir': self.temp}
        return boundary.prepare(**{**named, **changed}, tool_dirs=tools, internet=internet)


class _StandInMac(_Folders):
    def setUp(self):
        super().setUp()
        self.programs = self.folder('programs')
        self.jobs = self.folder('programs/jobs')
        self.shared = self.folder('shared')
        for name in ('sandbox-exec', 'touch', 'cat', 'nc', 'launchctl'):
            path = self.programs / name
            path.write_text('#!' + sys.executable + '\n' + STAND_IN, encoding='utf-8')
            path.chmod(0o700)
        self.breaks('')
        user_home = self.folder('users/someone')
        for target, name, value in (
                (boundary.sys, 'platform', 'darwin'),
                (boundary, 'SANDBOX_EXECUTABLE', str(self.programs / 'sandbox-exec')),
                (boundary, '_TOUCH', str(self.programs / 'touch')),
                (boundary, '_CAT', str(self.programs / 'cat')),
                (boundary, '_NC', str(self.programs / 'nc')),
                (boundary, '_LAUNCHCTL', str(self.programs / 'launchctl')),
                (boundary, '_TRUE', shutil.which('true')),
                (boundary, '_SHARED_TEMP', str(self.shared)),
                (boundary, '_user_homes', lambda: {str(user_home)})):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def breaks(self, what):
        (self.programs / 'broken').write_text(what, encoding='utf-8')


class RulesTests(_StandInMac):
    def parts(self, made):
        words = made.prefix
        self.assertEqual((words[0], words[1], words[-1]),
                         (boundary.SANDBOX_EXECUTABLE, '-p', '--'))
        self.assertEqual(set(words[3:-1:2]), {'-D'})
        return words[2].split('\n'), dict(word.split('=', 1) for word in words[4:-1:2])

    def test_rules_allow_only_what_is_named(self):
        rows, paths = self.parts(self.prepare([self.tool]))
        self.assertEqual([paths['WRITE_0'], paths['WRITE_1'], paths['WRITE_2'], paths['TOOL_0']],
                         [str(self.copy), str(self.home), str(self.temp), str(self.tool)])
        hidden = {value for name, value in paths.items() if name.startswith('HIDDEN_')}
        for path in ('/Users', '/private/tmp', '/private/var/tmp', '/private/var/folders',
                     str(self.base / 'users')):
            self.assertLessEqual({path, '/System/Volumes/Data' + path}, hidden)
        self.assertEqual(rows[:2], ['(version 1)', '(deny default)'])
        # The last matching rule decides: hide first, then open the named ones.
        reads = [row for row in rows if 'file-read' in row]
        self.assertEqual([row.split(' (')[0] for row in reads],
                         ['(allow file-read*)', '(deny file-read*',
                          '(allow file-read-metadata', '(allow file-read*'])
        writes = '(subpath (param "WRITE_0")) (subpath (param "WRITE_1")) (subpath (param "WRITE_2"))'
        self.assertEqual(reads[-1], '(allow file-read* ' + writes + ' (subpath (param "TOOL_0")))')
        self.assertEqual([row for row in rows if 'file-write' in row], [
            '(allow file-write* ' + writes + ')',
            '(allow file-write-data (literal "/dev/null") (literal "/dev/tty"))'])
        self.assertEqual([row for row in rows if 'mach' in row], [
            '(allow mach-lookup (global-name "' + name + '"))' for name in (
                'com.apple.system.opendirectoryd.libinfo', 'com.apple.system.logger',
                'com.apple.system.notification_center',
                'com.apple.SystemConfiguration.configd',
                'com.apple.SystemConfiguration.DNSConfiguration')])
        self.assertEqual([row for row in rows if 'ipc-posix-sem' in row],
                         ['(allow ipc-posix-sem (ipc-posix-name-prefix "/mp-"))'])
        self.assertNotIn('com.apple.trustd.agent', '\n'.join(rows))
        self.assertNotIn('com.apple.TrustEvaluationAgent', '\n'.join(rows))

    def test_internet_adds_both_services_and_the_name_lookup_only(self):
        without, _ = self.parts(self.prepare())
        with_internet, _ = self.parts(self.prepare(internet=True))
        self.assertEqual([row for row in without if 'network' in row], [
            '(allow network-bind (local ip "localhost:*"))',
            '(allow network-inbound (local ip "localhost:*"))',
            '(allow network-outbound (remote ip "localhost:*"))'])
        self.assertEqual([row for row in without if 'ipc-posix-sem' in row],
                         ['(allow ipc-posix-sem (ipc-posix-name-prefix "/mp-"))'])
        self.assertNotIn('com.apple.trustd.agent', '\n'.join(without))
        self.assertNotIn('com.apple.TrustEvaluationAgent', '\n'.join(without))
        self.assertIn('(allow mach-lookup (global-name "com.apple.trustd.agent"))',
                      with_internet)
        self.assertIn('(allow mach-lookup (global-name "com.apple.TrustEvaluationAgent"))',
                      with_internet)
        self.assertEqual(with_internet, without + [
            '(allow mach-lookup (global-name "com.apple.trustd.agent"))',
            '(allow mach-lookup (global-name "com.apple.TrustEvaluationAgent"))',
            '(allow network-outbound (remote ip "*:*"))',
            '(allow network-outbound (literal "/private/var/run/mDNSResponder"))'])

    def test_a_path_cannot_change_the_rules(self):
        plain, _ = self.parts(self.prepare([self.tool]))
        odd = self.folder('a"))\n(allow default) \\" -D WRITE_0=')
        rows, paths = self.parts(self.prepare([odd]))
        self.assertEqual(rows, plain)
        self.assertEqual(paths['TOOL_0'], str(odd))

    def test_bad_folders_are_refused(self):
        user_home = self.base / 'users' / 'someone'
        link = self.base / 'link'
        link.symlink_to(self.tool)
        plain_file = self.base / 'file'
        plain_file.touch()
        bad = {'missing': self.base / 'missing', 'relative': 'copy', 'link': link,
               'link with a slash': str(link) + '/', 'file': plain_file, 'root': '/',
               'two slashes': '//', 'home': user_home, 'above home': user_home.parent,
               'dots': str(self.tool) + '/../tool', 'zero byte': 'a\x00', 'nothing': None}
        for label, path in bad.items():
            for place in ('copy_dir', 'home_dir', 'temp_dir', 'tools'):
                with self.subTest(label=label, place=place):
                    with self.assertRaises(boundary.LocalCheckBoundaryError) as caught:
                        self.prepare(**{place: [path] if place == 'tools' else path})
                    self.assertEqual(caught.exception.code,
                                     boundary.LOCAL_CHECK_BOUNDARY_FOLDER_REFUSED)
                    self.assertNotIn(str(self.base), str(caught.exception))
        for tool in (self.copy, self.base):  # would be written to, or hold what is
            with self.subTest(tool=tool), self.assertRaises(boundary.LocalCheckBoundaryError):
                self.prepare([tool])

    def test_home_under_another_name_is_refused(self):
        # As on macOS, where a name in other case reaches the same folder.
        user_home = self.base / 'users' / 'someone'
        real_lstat = os.lstat
        with mock.patch.object(boundary.os, 'lstat', side_effect=lambda path: real_lstat(
                user_home if path == str(self.tool) else path)):
            with self.assertRaises(boundary.LocalCheckBoundaryError):
                self.prepare([self.tool])

    def test_not_available_elsewhere(self):
        for target, name, value, word in (
                (boundary.sys, 'platform', 'linux', 'macOS only'),
                (boundary, 'SANDBOX_EXECUTABLE', str(self.base / 'missing'), 'sandbox-exec')):
            with self.subTest(name=name), mock.patch.object(target, name, value):
                self.assertIn('not available', boundary.unavailable_reason())
                self.assertIn(word, boundary.unavailable_reason())
                with self.assertRaises(boundary.LocalCheckBoundaryError) as caught:
                    self.prepare()
                self.assertEqual(caught.exception.code, boundary.LOCAL_CHECK_BOUNDARY_UNAVAILABLE)
                self.assertEqual(str(caught.exception), boundary.unavailable_reason())

    def test_module_is_on_the_exact_sensitive_list(self):
        exact = json.loads(SENSITIVE_PATHS.read_text(encoding='utf-8'))['exact']
        place = exact.index('tools/llmtool/llmtool/developer_routes/write_boundary.py')
        self.assertEqual(exact[place + 1], 'tools/llmtool/llmtool/local_check_boundary.py')


class CheckOfItselfTests(_StandInMac):
    def assert_nothing_left(self):
        for folder in (self.jobs, self.shared, self.copy):
            self.assertEqual(list(folder.iterdir()), [])

    def test_yes_when_everything_holds(self):
        made = self.prepare()
        self.assertIsNone(made._first_failure())
        self.assertIs(made.check_itself(), True)
        self.assert_nothing_left()

    def test_no_when_a_refused_thing_works_or_it_cannot_tell(self):
        cases = {
            'read': 'read outside', 'write': 'write outside',
            'socket': 'local socket outside', 'start': 'start outside',
            # It cannot tell: a program or the rules do not work at all.
            'rules': 'write in the copy', 'copy': 'write in the copy',
            'cat': 'read outside', 'nc': 'local socket outside', 'session': 'start outside',
        }
        made = self.prepare()
        for broken, failure in cases.items():
            with self.subTest(broken=broken):
                self.breaks(broken)
                self.assertEqual(made._first_failure(), failure)
                self.assertIs(made.check_itself(), False)
                self.assert_nothing_left()

    def test_no_when_a_program_is_missing_or_does_not_end(self):
        made = self.prepare()
        with mock.patch.object(boundary, '_CAT', str(self.base / 'missing')):
            self.assertIs(made.check_itself(), False)
        with mock.patch.object(boundary.subprocess, 'run',
                               side_effect=subprocess.TimeoutExpired('x', 1)):
            self.assertIs(made.check_itself(), False)
        self.assert_nothing_left()


SMALL_TEST_RUN = '''
import http.server, os, subprocess, sys, tempfile, threading, unittest, urllib.request

class Small(unittest.TestCase):
    def test_temporary_file(self):
        with tempfile.NamedTemporaryFile() as handle:
            self.assertTrue(os.path.realpath(handle.name).startswith(
                os.path.realpath(os.environ['TMPDIR'])))
            handle.write(b'x')

    def test_child_program(self):
        done = subprocess.run([sys.executable, '-c', 'print(6 * 7)'], stdout=subprocess.PIPE)
        self.assertEqual((done.returncode, done.stdout), (0, b'42\\n'))
        child = subprocess.Popen(['/bin/sleep', '60'], stdout=subprocess.DEVNULL)
        child.terminate()
        self.assertEqual(child.wait(30), -15)

    def test_loopback_server(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(204)
                self.end_headers()
            def log_message(self, *words):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:%d/' % server.server_port, timeout=30) as answer:
            self.assertEqual(answer.status, 204)
        server.shutdown()
        server.server_close()
'''

# Tries each thing and prints what came of it: "ok" or the name of the error.
ATTEMPTS = '''
import errno, json, socket, sys
def attempt(kind, path):
    try:
        if kind == 'connect':
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(path)
        else:
            with open(path, 'r' if kind == 'read' else 'w') as handle:
                handle.read() if kind == 'read' else handle.write('x')
        return 'ok'
    except OSError as error:
        return errno.errorcode.get(error.errno, 'unknown')
print(json.dumps([attempt(*item) for item in json.loads(sys.argv[1])]))
'''

# Makes and uses one named semaphore, removing it afterwards. Prints "ok" or
# the name of the error.
SEMAPHORE_ATTEMPT = '''
import _multiprocessing, errno, sys
name, expect = sys.argv[1], sys.argv[2]
try:
    lock = _multiprocessing.SemLock(0, 1, 1, name, False)
except OSError as error:
    print(errno.errorcode.get(error.errno, 'unknown'))
    sys.exit(0 if expect == 'refused' and error.errno == errno.EPERM else 1)
try:
    lock.acquire()
    lock.release()
finally:
    _multiprocessing.sem_unlink(name)
print('ok')
sys.exit(0 if expect == 'ok' else 1)
'''


@unittest.skipUnless(sys.platform == 'darwin', 'requires real macOS sandbox-exec')
class RealMacTests(_Folders):
    def setUp(self):
        super().setUp()
        self.python = os.path.realpath(sys.executable)
        # The Python of this run may live in a home folder: name it as a tool.
        # In a venv it also reads the folder of the venv; else both are the same.
        self.python_homes = list(dict.fromkeys(
            os.path.realpath(path) for path in (sys.base_prefix, sys.prefix)))

    def run_python(self, made, *words, contained=True):
        return subprocess.run(
            [*(made.prefix if contained else ()), self.python, '-B', *words],
            cwd=self.copy, timeout=120,
            env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(self.home),
                 'TMPDIR': str(self.temp)},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True)

    def test_small_python_test_run_works(self):
        (self.copy / 'test_small.py').write_text(SMALL_TEST_RUN, encoding='utf-8')
        done = self.run_python(self.prepare(self.python_homes), '-m', 'unittest', 'test_small')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Ran 3 tests', done.stderr)

    def test_only_the_named_folders_are_open(self):
        for path in (self.tool, self.folder('other')):
            (path / 'file').write_text('x', encoding='utf-8')
        with boundary.socket.socket(boundary.socket.AF_UNIX) as listener:
            listener.bind(str(self.base / 's'))
            listener.listen(5)
            lookup = '/private/var/run/mDNSResponder'
            expected = [
                ('write', self.copy / 'new', 'ok'), ('write', self.home / 'new', 'ok'),
                ('write', self.temp / 'new', 'ok'), ('write', '/dev/null', 'ok'),
                ('read', self.tool / 'file', 'ok'), ('write', self.tool / 'file', 'EPERM'),
                ('read', self.base / 'other/file', 'EPERM'),
                ('write', self.base / 'other/new', 'EPERM'),
                ('connect', self.base / 's', 'EPERM')]
            for internet in (False, True):
                with self.subTest(internet=internet):
                    wanted = expected + [('connect', lookup, 'ok' if internet else 'EPERM')]
                    done = self.run_python(
                        self.prepare([*self.python_homes, self.tool], internet), '-c', ATTEMPTS,
                        json.dumps([[kind, str(path)] for kind, path, _ in wanted]))
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(json.loads(done.stdout), [result for *_, result in wanted])

    def test_multiprocessing_lock_works_with_and_without_internet(self):
        program = '''
import multiprocessing
lock = multiprocessing.Lock()
if not lock.acquire(timeout=30):
    raise SystemExit('lock not acquired')
lock.release()
print('ok')
'''
        for internet in (False, True):
            with self.subTest(internet=internet):
                done = self.run_python(
                    self.prepare(self.python_homes, internet=internet), '-c', program)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(done.stdout.strip(), 'ok')

    def test_other_named_semaphore_is_refused(self):
        name = '/llmtool-' + self.base.name
        made = self.prepare(self.python_homes)
        outside = self.run_python(made, '-c', SEMAPHORE_ATTEMPT, name, 'ok',
                                  contained=False)
        self.assertEqual(outside.returncode, 0, outside.stderr)
        self.assertEqual(outside.stdout.strip(), 'ok')
        for internet in (False, True):
            with self.subTest(internet=internet):
                inside = self.run_python(
                    self.prepare(self.python_homes, internet=internet),
                    '-c', SEMAPHORE_ATTEMPT, name, 'refused')
                self.assertEqual(inside.returncode, 0, inside.stderr)
                self.assertEqual(inside.stdout.strip(), 'EPERM')

    def test_check_of_itself_says_yes(self):
        # The start through the login session is refused as a part of this.
        odd = self.folder('a"b\\c) (allow default)')
        for copy in (self.copy, odd):
            with self.subTest(copy=copy.name):
                made = self.prepare([self.tool], copy_dir=copy)
                self.assertIsNone(made._first_failure())


if __name__ == '__main__':
    unittest.main()
