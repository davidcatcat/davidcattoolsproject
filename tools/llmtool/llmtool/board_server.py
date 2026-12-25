"""Read-only web server for the local Task board (#2793).

The caller gives a function that returns the board document as bytes, and the
page files as a table ``{name: (content, content_type)}``. This module reads no
Task and no file, and it changes nothing.

The server listens on 127.0.0.1 only. Its path begins with an access value that
is new for each server. The caller gets the address, access value included,
from ``BoardServer.url``, and must not write it to a log. Nothing here writes
to a log or to the screen.
"""

from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import re
import secrets
import socket
import socketserver
import time

from .errors import LLMToolError

LISTEN_ADDRESS = '127.0.0.1'
PAGE_NAME = 'index.html'
DOCUMENT_NAME = 'board.json'
# Limit for each stage of a connection: the whole request, each write of the
# answer, and the wait for the client to close.
CONNECTION_SECONDS = 10
MAX_DISCARDED_BYTES = 1024 * 1024

_ACCESS_BYTES = 32
_FILE_NAME = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9._-]*')
_CONTENT_TYPE = re.compile(r'[\x20-\x7e]+')
_HEADERS = (
    ('Cache-Control', 'no-store'),
    ('X-Content-Type-Options', 'nosniff'),
    ('Referrer-Policy', 'no-referrer'),
    ('Cross-Origin-Resource-Policy', 'same-origin'),
    ('Content-Security-Policy',
     "default-src 'none'; script-src 'self'; style-src 'self'; "
     "connect-src 'self'; base-uri 'none'; form-action 'none'; "
     "frame-ancestors 'none'"),
)
_ERROR_CODES = {
    403: 'BOARD_HOST_REFUSED',
    404: 'BOARD_NOT_FOUND',
    405: 'BOARD_METHOD_REFUSED',
    503: 'BOARD_DOCUMENT_UNAVAILABLE',
}


class _DeadlineReader(io.RawIOBase):
    """Read a socket until one fixed end time, however slowly data arrives."""

    def __init__(self, connection, seconds):
        super().__init__()
        self._connection = connection
        self._end = time.monotonic() + seconds

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining = self._end - time.monotonic()
        if remaining <= 0:
            raise socket.timeout('time limit reached')
        self._connection.settimeout(remaining)
        return self._connection.recv_into(buffer)


class _BoardHandler(BaseHTTPRequestHandler):
    # The HTTP/1.0 default stays: one request for each connection.
    disable_nagle_algorithm = True
    _answered = False

    def setup(self):
        super().setup()
        self.rfile.close()
        self.rfile = io.BufferedReader(
            _DeadlineReader(self.connection, CONNECTION_SECONDS))

    def finish(self):
        super().finish()
        if self._answered:
            self._discard_rest()

    def _discard_rest(self):
        """Read what the client still sends, such as the body of a refused POST.

        Closing a socket with unread data resets the connection, and the client
        could then lose the answer.
        """
        try:
            self.connection.shutdown(socket.SHUT_WR)
            reader = _DeadlineReader(self.connection, CONNECTION_SECONDS)
            buffer = bytearray(65536)
            left = MAX_DISCARDED_BYTES
            while left > 0:
                count = reader.readinto(buffer)
                if not count:
                    break
                left -= count
        except OSError:
            pass  # The client is gone or too slow; the connection closes now.

    def log_message(self, format, *args):
        """Write nothing: a request line holds the access value."""

    def version_string(self):
        return 'llmtool-board'

    def send_error(self, code, message=None, explain=None):
        """Answer with a fixed code; the base class would repeat the request."""
        # The base class answers 501 for a method that has no do_ function.
        status = 405 if int(code) == 501 else int(code)
        text = _ERROR_CODES.get(status, 'BOARD_REQUEST_REFUSED')
        self._answer(status, text.encode('ascii') + b'\n', 'text/plain; charset=utf-8')

    def do_GET(self):
        if not self._host_allowed():
            self.send_error(403)
            return
        name = self._requested_name()
        if name == DOCUMENT_NAME:
            self._answer_document()
        elif name in self.server.page_files:
            self._answer(200, *self.server.page_files[name])
        else:
            self.send_error(404)

    do_HEAD = do_GET

    def _host_allowed(self):
        if self.request_version == 'HTTP/0.9':
            return False  # That version has no headers, so no Host header.
        port = self.server.server_port
        hosts = self.headers.get_all('Host', [])
        return len(hosts) == 1 and hosts[0] in (
            f'{LISTEN_ADDRESS}:{port}', f'localhost:{port}')

    def _requested_name(self):
        """Return the name below the access value, or None. Nothing is decoded."""
        # Not self.path: the base class shortens a leading '//' there.
        target = self.requestline.split()[1]
        access, slash, name = target[1:].partition('/')
        matches = hmac.compare_digest(access.encode('utf-8'),
                                      self.server.access_value.encode('utf-8'))
        if not (matches and slash and target.startswith('/')):
            return None
        return name or PAGE_NAME

    def _answer_document(self):
        try:
            document = self.server.read_document()
        except BaseException:  # Also SystemExit: it must not end this answer.
            document = None
        if type(document) is not bytes:
            self.send_error(503)
            return
        self._answer(200, document, 'application/json; charset=utf-8')

    def _answer(self, status, content, content_type):
        if self.request_version == 'HTTP/0.9':
            # The base class leaves out all headers for this version.
            self.request_version = 'HTTP/1.0'
        self.connection.settimeout(CONNECTION_SECONDS)
        self._answered = True
        self.send_response(status)
        for name, value in _HEADERS:
            self.send_header(name, value)
        if status == 405:
            self.send_header('Allow', 'GET, HEAD')
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(content)


def _checked_page_files(page_files):
    checked = {}
    for name, (content, content_type) in page_files.items():
        if (type(name) is not str or not _FILE_NAME.fullmatch(name) or
                name == DOCUMENT_NAME or type(content) is not bytes or
                type(content_type) is not str or
                not _CONTENT_TYPE.fullmatch(content_type)):
            raise LLMToolError('BOARD_PAGE_FILES_INVALID: a page file entry is not valid.')
        checked[name] = (content, content_type)
    if PAGE_NAME not in checked:
        raise LLMToolError(f'BOARD_PAGE_FILES_INVALID: {PAGE_NAME} is missing.')
    return checked


class BoardServer(socketserver.ThreadingMixIn, HTTPServer):
    """Serve the board; run it with ``serve_forever``.

    ``read_document`` is called once for each request of the document, from the
    thread of that request, so calls can overlap. Port 0 takes a free port. A
    port that is in use raises OSError.
    """

    daemon_threads = True
    block_on_close = False
    allow_reuse_port = False

    def __init__(self, read_document, page_files, *, address=LISTEN_ADDRESS, port=0):
        if address != LISTEN_ADDRESS:
            raise LLMToolError(
                f'BOARD_ADDRESS_REFUSED: the board listens on {LISTEN_ADDRESS} only.')
        self.read_document = read_document
        self.page_files = _checked_page_files(page_files)
        self.access_value = secrets.token_urlsafe(_ACCESS_BYTES)
        super().__init__((LISTEN_ADDRESS, port), _BoardHandler)

    @property
    def url(self):
        """The address of the page. It holds the access value: do not log it."""
        return f'http://{LISTEN_ADDRESS}:{self.server_port}/{self.access_value}/'

    def server_bind(self):
        # HTTPServer.server_bind also looks up the host name, which can use the
        # network.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        """Write nothing; the base class prints a traceback to the screen."""
