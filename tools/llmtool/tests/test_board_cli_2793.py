"""`llmtool board`: the joined read-only Task board command (#2793).

A served board runs in a child process with a temporary home, on a free port of
127.0.0.1. The child reports every program start and every outgoing connection.
"""

import contextlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlsplit

import llmtool
from llmtool import board_cli, board_server, cli, installed_package, trust

TOOLS = Path(__file__).resolve().parents[1]
WEB = TOOLS / 'llmtool' / 'board_web'
SERVED_FILES = {
    '': ('board.html', 'text/html; charset=utf-8'),
    'board.js': ('board.js', 'text/javascript; charset=utf-8'),
    'board.css': ('board.css', 'text/css; charset=utf-8'),
}
TASK_ID = 'a' * 32
# Runs the board of the llmtool package in the folder that is its first argument.
RUN_BOARD = '''
import os, sys
def guard(event, args):
    if event in ('subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn', 'os.fork',
                 'os.forkpty', 'socket.connect', 'socket.getaddrinfo'):
        os.write(2, ('GUARD ' + event + '\\n').encode('ascii'))
sys.addaudithook(guard)
sys.path.insert(0, sys.argv[1])
from llmtool.entrypoint import main
sys.exit(main(['board']))
'''


def _load(name):
    spec = importlib.util.spec_from_file_location(
        f'_{name}_board_cli_2793', TOOLS / 'npm' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
            for path in root.rglob('*')}


class BoardCommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir()
        env = {name: value for name, value in os.environ.items()
               if name not in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME', trust.PROJECT_ENV)}
        env['HOME'] = str(self.home)
        environment = mock.patch.dict(os.environ, env, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def start(self, package_parent):
        errors = open(self.base / 'errors.txt', 'w+', encoding='utf-8')
        self.addCleanup(errors.close)
        process = subprocess.Popen(
            [sys.executable, '-B', '-c', RUN_BOARD, str(package_parent)], cwd=str(self.base),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process, errors

    def fetch(self, url, name):
        parts = urlsplit(url)
        connection = http.client.HTTPConnection(parts.hostname, parts.port)
        self.addCleanup(connection.close)
        connection.request('GET', parts.path + name)
        response = connection.getresponse()
        return response.status, response.headers['Content-Type'], response.read()

    def use_board(self, package_parent):
        """Start the board, read all of it, end it by Ctrl+C; return the document."""
        before = _snapshot(self.home)
        process, errors = self.start(package_parent)
        address = process.stdout.readline()
        self.assertRegex(address, r'\ATask board: http://127\.0\.0\.1:[0-9]+/[^/\s]+/\n\Z')
        self.assertIn('Ctrl+C', process.stdout.readline())
        url = address.split()[-1]
        for name, (source, content_type) in SERVED_FILES.items():
            with self.subTest(name=name):
                self.assertEqual(self.fetch(url, name),
                                 (200, content_type, (WEB / source).read_bytes()))
        status, content_type, document = self.fetch(url, 'board.json')
        self.assertEqual((status, content_type), (200, 'application/json; charset=utf-8'))

        process.send_signal(signal.SIGINT)
        self.assertEqual(process.wait(timeout=60), 0)
        # Nothing more is printed, so the address stands there once; no
        # traceback, no started program and no outgoing connection.
        self.assertEqual(process.stdout.read(), '')
        errors.seek(0)
        self.assertEqual(errors.read(), '')
        self.assertEqual(_snapshot(self.home), before)
        return json.loads(document.decode('utf-8'))

    def refused(self, *options):
        """Run the command in this process; it must end before it serves."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(board_server.BoardServer, 'serve_forever',
                               side_effect=AssertionError('served')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['board', *options])
        self.assertEqual((code, out.getvalue()), (2, ''))
        return err.getvalue()

    def test_checkout_serves_the_page_and_a_task_until_ctrl_c(self):
        folder = self.home
        for part in ('.local', 'state', 'llmtool', 'tasks'):
            folder = folder / part
            folder.mkdir()
            folder.chmod(0o700)
        record = folder / (TASK_ID + '.json')
        # The lone surrogate cannot be written as UTF-8 without an escape.
        record.write_text(json.dumps({'task_id': TASK_ID, 'request': 'Größe \ud800',
                                      'project_id': 'project-one'}), encoding='utf-8')
        record.chmod(0o600)

        document = self.use_board(TOOLS)

        self.assertIsNone(document['problem'])
        self.assertEqual([(card['id'], card['title'], card['project'])
                          for card in document['cards']],
                         [(TASK_ID, 'Größe \ud800', 'project-one')])

    def test_installed_package_serves_an_empty_store_and_refuses_a_changed_page(self):
        tree = self.base / 'tree'
        _load('build_tree').build_tree(TOOLS, tree)
        (tree / 'package.json').write_text(
            json.dumps({'name': 'board-fixture', 'version': '1.2.3'}), encoding='utf-8')
        self.assertEqual(len(_load('pack_manifest').write_manifest(str(tree))), 64)

        document = self.use_board(tree / 'python')

        self.assertIsNone(document['problem'])
        self.assertEqual(document['cards'], [])

        with open(tree / board_cli.PACKED_PAGE_DIR / 'board.js', 'ab') as stream:
            stream.write(b'\n')
        process, errors = self.start(tree / 'python')
        self.assertEqual((process.stdout.read(), process.wait(timeout=60)), ('', 2))
        errors.seek(0)
        self.assertEqual(errors.read(),
                         installed_package.LLMTOOL_ARTIFACT_IDENTITY_MISMATCH + '\n')

    def test_ctrl_c_closes_the_server(self):
        servers = []

        def interrupted(server):
            servers.append(server)
            raise KeyboardInterrupt

        with mock.patch.object(board_server.BoardServer, 'serve_forever', interrupted), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['board']), 0)
        self.assertEqual([server.socket.fileno() for server in servers], [-1])

    def test_port_in_use_is_refused(self):
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            error = self.refused('--port', str(other.getsockname()[1]))
        self.assertEqual(error, 'BOARD_PORT_UNAVAILABLE\n')

    def test_value_that_is_no_port_is_refused(self):
        for value in ('65536', '-1', '1_0', 'x'):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as caught:
                cli.main(['board', '--port', value])
            self.assertEqual(caught.exception.code, 2)

    def test_unreadable_page_file_of_a_checkout_is_refused(self):
        package = self.base / 'checkout' / 'tools' / 'llmtool' / 'llmtool'
        (package / 'board_web').mkdir(parents=True)
        for name in ('board.html', 'board.js'):
            (package / 'board_web' / name).write_bytes(b'synthetic')
        with mock.patch.object(llmtool, '__file__', str(package / '__init__.py')):
            self.assertEqual(self.refused(), 'BOARD_PAGE_UNREADABLE\n')


if __name__ == '__main__':
    unittest.main()
