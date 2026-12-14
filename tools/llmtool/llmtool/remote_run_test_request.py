"""Optional duplex channel for a host run (#4199).

SSH stdin starts with one encoded program line, then carries only replies.
Each host stdout write gets a four-byte length. Zero alone asks for tests,
so even a complete imitation in CLI output remains ordinary frame data.
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
import socket
import threading
import time

# SSH joins its remote command with spaces. Only this constant goes in -c.
LOADER = "'import base64,sys;exec(base64.b64decode(sys.stdin.buffer.readline()))'"

_COMMAND = r'''import os, socket, sys
if len(sys.argv) != 1:
    sys.exit(2)
try:
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(os.path.join(os.path.dirname(__file__), 'channel'))
        client.sendall(b'?')
        client.shutdown(socket.SHUT_WR)
        answer = client.makefile('rb').read()
    if not answer:
        sys.exit(1)
    sys.stdout.buffer.write(answer[1:])
    sys.exit(answer[0])
except OSError:
    sys.exit(1)
'''

HOST = r'''
import socket, threading

_REQUEST_DIR = '/tmp/llmtool-tests'
_frame_lock = threading.Lock()


def _write_packet(data):
    with _frame_lock:
        view = memoryview(len(data).to_bytes(4, 'big') + data)
        while view:
            view = view[os.write(1, view):]


def _request_listener(args, interpreter):
    for path in _sandbox_bound_paths(args):
        if _within(path, _REQUEST_DIR) or _within(_REQUEST_DIR, path):
            raise OSError()
    stage = tempfile.mkdtemp(prefix='llmtool-tests-', dir='/tmp')
    _STAGING_DIRS.append(stage)
    for i, option in enumerate(args):
        if option in ('--bind', '--bind-try') and _within(stage, args[i + 1]):
            raise OSError()
    command = ('#!' + interpreter + ' -IS\n' + __COMMAND__).encode()
    _write_new_file(os.path.join(stage, 'request-tests'), command, 0o500)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(os.path.join(stage, 'channel'))
    listener.listen()
    args.extend(['--ro-bind', stage, _REQUEST_DIR])
    return listener


def _serve_requests(listener):
    # One connection per invocation. Require EOF after exactly one byte,
    # including when untrusted writes arrive in separate packets.
    with listener, os.fdopen(os.dup(0), 'rb') as replies:
        while True:
            client, _ = listener.accept()
            with client:
                try:
                    if client.recv(2, socket.MSG_WAITALL) != b'?':
                        continue
                    if client.recv(1):
                        continue
                except OSError:
                    continue
                _write_packet(b'')
                line = replies.readline()
                if not line:
                    return
                try:
                    client.sendall(base64.b64decode(line.rstrip(b'\n'), validate=True))
                except OSError:
                    pass
'''.replace('__COMMAND__', repr(_COMMAND))


class Requests:
    """One supervisor callback and ordered record shared by a run's calls."""

    def __init__(self, handler):
        self.handler = handler
        self.serial = threading.Lock()
        self.count = 0
        self.results = []

    def answer(self, directory, remaining):
        try:
            response, result = self.handler(directory=directory, timeout=remaining)
            if result is None:
                # A named refusal has no test exit status. Numeric refusals
                # can be returned directly as an empty command result.
                if type(response) is str and re.fullmatch('[A-Z][A-Z0-9_]*', response):
                    return 1, response.encode(), hashlib.sha256(b'').hexdigest()
                if type(response) is int and 0 < response <= 255:
                    return response, b'', hashlib.sha256(b'').hexdigest()
            status, digest = result
            if (type(status) is int and -127 <= status <= 255 and
                    response['exit_code'] == status and
                    re.fullmatch('[0-9a-f]{64}', digest)):
                # subprocess reports a signal as -N, shells as 128 + N.
                code = status if status >= 0 else 128 - status
                return code, response['excerpt'].encode('utf-8'), digest
        except Exception:
            pass
        return 1, b'TEST_REQUEST_FAILED', hashlib.sha256(b'').hexdigest()


class Channel:
    """An individual SSH call. The report reader never waits for a callback."""

    def __init__(self, requests, directory, timeout, completion_deadline):
        self.requests = requests
        self.directory = directory
        self.timeout = timeout
        self.completion_deadline = completion_deadline
        self.deadline = None
        self.buffer = bytearray()
        self.pending = threading.Event()
        self.closed = threading.Event()

    def start(self, script):
        reader, writer = socket.socketpair()

        def send():
            with writer:
                try:
                    writer.sendall(base64.b64encode(script) + b'\n')
                    while True:
                        self.pending.wait()
                        self.pending.clear()
                        with self.requests.serial:
                            if self.closed.is_set():
                                return
                            remaining = math.ceil(self.deadline - time.monotonic())
                            if remaining <= 0:
                                return
                            status, text, digest = self.requests.answer(self.directory, remaining)
                            if self.closed.is_set():
                                return
                            writer.sendall(base64.b64encode(bytes([status]) + text) + b'\n')
                            self.requests.results.append((status, digest))
                except OSError:
                    return

        threading.Thread(target=send, daemon=True).start()
        return reader

    def feed(self, chunk):
        self.buffer.extend(chunk)
        frames = bytearray()
        while len(self.buffer) >= 4:
            size = int.from_bytes(self.buffer[:4], 'big')
            if len(self.buffer) < size + 4:
                break
            if size:
                if self.deadline is None:
                    self.deadline = min(self.completion_deadline, time.monotonic() + self.timeout)
                frames.extend(self.buffer[4:size + 4])
            elif self.deadline is not None:
                self.requests.count += 1
                self.pending.set()
            del self.buffer[:size + 4]
        return frames

    def close(self):
        self.closed.set()
        self.pending.set()
