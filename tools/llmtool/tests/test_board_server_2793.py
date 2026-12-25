"""The read-only board web server (#2793). Uses 127.0.0.1 and a free port only."""

import contextlib
import http.client
import io
import socket
import threading
import unittest
from unittest import mock

from llmtool import board_server
from llmtool.errors import LLMToolError

PAGE = b'<!doctype html><title>Board</title>'
SCRIPT = b'"use strict";'
DOCUMENT = b'{"tasks": []}'
FILES = {
    'index.html': (PAGE, 'text/html; charset=utf-8'),
    'board.js': (SCRIPT, 'text/javascript; charset=utf-8'),
}
DETAIL = 'detail-of-the-failure'


class BoardServerTests(unittest.TestCase):
    def setUp(self):
        self.document = mock.Mock(return_value=DOCUMENT)
        self.server = board_server.BoardServer(self.document, FILES)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(
            target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.base = '/' + self.server.access_value + '/'

    def ask(self, path, method='GET', hosts=None, body=None):
        """Send one request with exactly these Host headers."""
        connection = http.client.HTTPConnection('127.0.0.1', self.port)
        self.addCleanup(connection.close)
        connection.putrequest(method, path, skip_host=True)
        for host in [f'127.0.0.1:{self.port}'] if hosts is None else hosts:
            connection.putheader('Host', host)
        if body is not None:
            connection.putheader('Content-Length', str(len(body)))
        connection.endheaders(body)
        response = connection.getresponse()
        return response, response.read()

    def ask_raw(self, data):
        """Send these bytes and return everything the server answers."""
        with socket.create_connection(('127.0.0.1', self.port)) as connection:
            connection.sendall(data)
            with connection.makefile('rb') as stream:
                return stream.read()

    def assertSafeHeaders(self, headers):
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(headers['Referrer-Policy'], 'no-referrer')
        self.assertEqual(
            set(headers['Content-Security-Policy'].split('; ')),
            {"default-src 'none'", "script-src 'self'", "style-src 'self'",
             "connect-src 'self'", "base-uri 'none'", "form-action 'none'",
             "frame-ancestors 'none'"})
        self.assertEqual(
            [name for name in headers if name.lower().startswith('access-control-')], [])

    def test_served_paths(self):
        for name, content, content_type in (
                ('', PAGE, 'text/html; charset=utf-8'),
                ('index.html', PAGE, 'text/html; charset=utf-8'),
                ('board.js', SCRIPT, 'text/javascript; charset=utf-8'),
                ('board.json', DOCUMENT, 'application/json; charset=utf-8')):
            for method, body in (('GET', content), ('HEAD', b'')):
                with self.subTest(name=name, method=method):
                    response, answer = self.ask(self.base + name, method)
                    self.assertEqual((response.status, answer), (200, body))
                    self.assertEqual(response.headers['Content-Type'], content_type)
                    self.assertEqual(response.headers['Content-Length'], str(len(content)))
                    self.assertSafeHeaders(response.headers)
        response, _ = self.ask(self.base, hosts=[f'localhost:{self.port}'])
        self.assertEqual(response.status, 200)
        self.assertEqual(self.server.url, f'http://127.0.0.1:{self.port}{self.base}')

    def test_wrong_or_missing_access_value_is_not_found(self):
        with board_server.BoardServer(self.document, FILES) as other:
            self.assertNotEqual(other.access_value, self.server.access_value)
            other_base = '/' + other.access_value + '/'
        for path in ('/', '/board.json', '/index.html', '//board.json', other_base,
                     other_base + 'board.json', self.base[:-2] + '/', '/%ff/', '*'):
            with self.subTest(path=path.replace(other.access_value, 'other')):
                response, answer = self.ask(path)
                self.assertEqual((response.status, answer), (404, b'BOARD_NOT_FOUND\n'))
        self.document.assert_not_called()

    def test_encoded_parent_and_unknown_paths_are_not_found(self):
        base = self.base
        for path in (base[:-1], '/' + base, base + '/', base + 'other.js',
                     base + 'board%2ejs', base + 'board%2Ejson', base + '%2e%2e/board.js',
                     base + '../board.js', base + '..' + base + 'board.js',
                     base + './board.js', base + 'BOARD.JS', base + 'board.js?x=1',
                     base[:-1] + '%2fboard.js',
                     f'http://127.0.0.1:{self.port}{base}'):
            with self.subTest(path=path.replace(self.server.access_value, 'access')):
                response, answer = self.ask(path)
                self.assertEqual((response.status, answer), (404, b'BOARD_NOT_FOUND\n'))
        self.document.assert_not_called()

    def test_foreign_or_missing_host_is_refused(self):
        good = f'127.0.0.1:{self.port}'
        for hosts in ([], [''], ['board.example'], [f'board.example:{self.port}'],
                      ['127.0.0.1'], ['localhost'], ['127.0.0.1:1'], [good + '.example'],
                      [good, good], [good, 'board.example']):
            with self.subTest(hosts=len(hosts), first=hosts[:1] == [good]):
                response, answer = self.ask(self.base + 'board.json', hosts=hosts)
                self.assertEqual((response.status, answer), (403, b'BOARD_HOST_REFUSED\n'))
                self.assertSafeHeaders(response.headers)
        self.document.assert_not_called()

    def test_every_other_method_is_refused(self):
        for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'TRACE', 'CONNECT',
                       'PROPFIND', 'get'):
            with self.subTest(method=method):
                response, answer = self.ask(self.base + 'board.json', method, body=b'x' * 1000)
                self.assertEqual((response.status, answer), (405, b'BOARD_METHOD_REFUSED\n'))
                self.assertEqual(response.headers['Allow'], 'GET, HEAD')
                self.assertSafeHeaders(response.headers)
        self.document.assert_not_called()

    def test_failing_document_function_gives_no_detail_and_server_goes_on(self):
        screen = io.StringIO()
        with contextlib.redirect_stderr(screen), contextlib.redirect_stdout(screen):
            for effect in (ValueError(DETAIL), SystemExit(DETAIL), [None], [DETAIL]):
                with self.subTest(effect=type(effect).__name__):
                    self.document.side_effect = effect
                    response, answer = self.ask(self.base + 'board.json')
                    self.assertEqual((response.status, answer),
                                     (503, b'BOARD_DOCUMENT_UNAVAILABLE\n'))
                    self.assertNotIn(DETAIL, str(response.headers))
                    self.assertSafeHeaders(response.headers)
            self.document.side_effect = None
            response, answer = self.ask(self.base + 'board.json')
            self.assertEqual((response.status, answer), (200, DOCUMENT))
        self.assertEqual(screen.getvalue(), '')

    def test_malformed_request_does_not_repeat_the_access_value(self):
        screen = io.StringIO()
        base = self.base.encode('ascii')
        with contextlib.redirect_stderr(screen), contextlib.redirect_stdout(screen):
            for label, line, status in (('version', b'GET ' + base + b' NONE', 400),
                                        ('words', b'GET ' + base + b' x HTTP/1.0', 400),
                                        ('no version', b'GET ' + base, 403)):
                with self.subTest(case=label):
                    head, _, body = self.ask_raw(line + b'\r\n\r\n').partition(b'\r\n\r\n')
                    status_line, _, fields = head.partition(b'\r\n')
                    self.assertEqual(int(status_line.split()[1]), status)
                    self.assertNotIn(self.server.access_value.encode('ascii'), head + body)
                    self.assertSafeHeaders(
                        http.client.parse_headers(io.BytesIO(fields + b'\r\n\r\n')))
            # An error outside an answer also reaches the server's error hook.
            try:
                raise ValueError(DETAIL)
            except ValueError:
                self.server.handle_error(None, None)
        self.assertEqual(screen.getvalue(), '')

    def test_silent_client_does_not_hold_the_server_or_its_end(self):
        with socket.create_connection(('127.0.0.1', self.port)):
            response, _ = self.ask(self.base)
            self.assertEqual(response.status, 200)
            self.server.shutdown()
            self.server.server_close()
        self.assertTrue(self.server.daemon_threads)

    def test_connection_has_a_time_limit(self):
        self.assertEqual(board_server.CONNECTION_SECONDS, 10)
        # With no time left, the server closes the connection by itself.
        with mock.patch.object(board_server, 'CONNECTION_SECONDS', 0):
            self.assertEqual(self.ask_raw(b''), b'')

    def test_other_listen_address_is_refused(self):
        for address in ('0.0.0.0', '', '::', '::1', 'localhost', '127.0.0.2', None):
            with self.subTest(address=address), \
                    self.assertRaisesRegex(LLMToolError, '^BOARD_ADDRESS_REFUSED'):
                board_server.BoardServer(self.document, FILES, address=address)
        self.assertEqual(self.server.socket.getsockname()[0], '127.0.0.1')

    def test_invalid_page_file_table_is_refused(self):
        page = FILES['index.html']
        for label, files in (('no page', {}),
                             ('document name', {**FILES, 'board.json': page}),
                             ('parent folder', {**FILES, '../a.js': page}),
                             ('header break', {**FILES, 'a.js': (b'', 'text/plain\r\nA: b')})):
            with self.subTest(case=label), \
                    self.assertRaisesRegex(LLMToolError, '^BOARD_PAGE_FILES_INVALID'):
                board_server.BoardServer(self.document, files)


if __name__ == '__main__':
    unittest.main()
