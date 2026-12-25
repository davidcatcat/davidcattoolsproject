"""`llmtool board`: serve the read-only Task board on this machine.

The command joins three parts: ``board_data`` builds the board document,
``board_server`` serves it on 127.0.0.1, and ``board_web`` holds the page. An
installed copy reads the page from the verified package, a source checkout from
its own files. The command writes no file and starts no program: a browser
started here would show the address, access value included, in the process list.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import signal
import sys

import llmtool

from . import installed_package
from .errors import LLMToolError

COMMAND = 'board'
# Name the server gives a file -> (name in board_web, content type).
PAGE_FILES = {
    'index.html': ('board.html', 'text/html; charset=utf-8'),
    'board.js': ('board.js', 'text/javascript; charset=utf-8'),
    'board.css': ('board.css', 'text/css; charset=utf-8'),
}
PAGE_DIR = 'board_web'
PACKED_PAGE_DIR = 'python/llmtool/' + PAGE_DIR
MAX_PAGE_BYTES = 1024 * 1024
MAX_PORT = 65535

BOARD_PORT_UNAVAILABLE = 'BOARD_PORT_UNAVAILABLE'
BOARD_PAGE_UNREADABLE = 'BOARD_PAGE_UNREADABLE'


def _refuse(code):
    error = LLMToolError(code)
    error.completion_code = code
    raise error


def _read_checkout_files(names):
    try:
        package_dir = Path(llmtool.__file__).resolve().parent
        root_descriptor = installed_package._open_root(package_dir)
    except (installed_package._ReadRefusal, OSError, RuntimeError, TypeError, ValueError):
        _refuse(BOARD_PAGE_UNREADABLE)
    try:
        return [installed_package._read_relative(
            root_descriptor, PAGE_DIR + '/' + name, MAX_PAGE_BYTES) for name in names]
    except installed_package._ReadRefusal:
        _refuse(BOARD_PAGE_UNREADABLE)
    finally:
        os.close(root_descriptor)


def read_page_files():
    """Return the page files in the form that ``BoardServer`` takes."""
    names = [name for name, _ in PAGE_FILES.values()]
    installed = installed_package.installed_package()
    if installed is None:
        contents = _read_checkout_files(names)
    else:
        contents = [installed_package.read_packed_file(
            installed, PACKED_PAGE_DIR + '/' + name, MAX_PAGE_BYTES) for name in names]
    return {served: (content, content_type) for (served, (_, content_type)), content
            in zip(PAGE_FILES.items(), contents)}


def _port(value):
    if re.fullmatch(r'[0-9]{1,5}', value) is None or int(value) > MAX_PORT:
        raise argparse.ArgumentTypeError('not a port')
    return int(value)


def add_board_parser(sub):
    parser = sub.add_parser(
        COMMAND,
        help='Show your Tasks on a local page in the browser (read-only)',
    )
    parser.add_argument(
        '--port', type=_port, default=0,
        help='port on 127.0.0.1, 0 through 65535; without it a free port is taken',
    )
    return parser


def _open_server(port):
    """Return the listening server; everything that can be refused is done here."""
    from .board_data import build_board
    from .board_server import BoardServer
    from .task_store import TaskStore

    page_files = read_page_files()
    store = TaskStore()

    def read_document():
        # ASCII escapes keep a lone surrogate in a Task title encodable.
        return json.dumps(build_board(store), ensure_ascii=True).encode('utf-8')

    try:
        return BoardServer(read_document, page_files, port=port)
    except OSError:
        _refuse(BOARD_PORT_UNAVAILABLE)


def _first_interrupt(signum, frame):
    # A second Ctrl+C must not break the orderly end. The launcher can also
    # forward the one that the terminal has sent to this process already.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    raise KeyboardInterrupt


def run_board(args, stdout=None):
    stream = sys.stdout if stdout is None else stdout
    try:
        server = _open_server(args.port)
    except LLMToolError as exc:
        print(getattr(exc, 'completion_code', None) or
              getattr(exc, 'task_store_error_code', None) or str(exc), file=sys.stderr)
        return 2
    previous = signal.getsignal(signal.SIGINT)
    try:
        signal.signal(signal.SIGINT, _first_interrupt)
        stream.write(f'Task board: {server.url}\nPress Ctrl+C to end it.\n')
        stream.flush()
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        # After Ctrl+C the signal stays ignored until the process has ended.
        if signal.getsignal(signal.SIGINT) is _first_interrupt:
            signal.signal(signal.SIGINT, previous)
    return 0


__all__ = [
    'BOARD_PAGE_UNREADABLE',
    'BOARD_PORT_UNAVAILABLE',
    'COMMAND',
    'MAX_PAGE_BYTES',
    'PACKED_PAGE_DIR',
    'PAGE_DIR',
    'PAGE_FILES',
    'add_board_parser',
    'read_page_files',
    'run_board',
]
