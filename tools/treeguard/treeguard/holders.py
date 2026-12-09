"""Find same-user processes that hold a worktree (Issue #2787, P1).

The check runs only a lsof found below :data:`LSOF_PATHS`, without a shell,
and parses its machine-readable field output with a pure parser.  lsof does
not print non-ASCII path bytes as they are; it writes each such byte as a
backslash, the letter ``x`` and two hexadecimal digits.  Name fields are
unescaped before they are compared with the worktree path, and a name that
cannot be unescaped is answered unknown rather than as an absence of
holders.  The answer
is one of :data:`STATE_HOLDERS`, :data:`STATE_NONE` or :data:`STATE_UNKNOWN`.
An unknown answer always carries one of the stable upper-case reasons below.

This module deliberately uses only the standard library and no other
TreeGuard module.
"""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from typing import Optional, Tuple

LSOF_PATHS = (
    '/usr/bin/lsof',
    '/usr/sbin/lsof',
    '/bin/lsof',
    '/sbin/lsof',
    '/usr/local/bin/lsof',
    '/opt/homebrew/bin/lsof',
)
LSOF_TIMEOUT_SECONDS = 5.0

STATE_HOLDERS = 'HOLDERS'
STATE_NONE = 'NONE'
STATE_UNKNOWN = 'UNKNOWN'

REASON_LSOF_NOT_FOUND = 'LSOF_NOT_FOUND'
REASON_LSOF_TIMEOUT = 'LSOF_TIMEOUT'
REASON_LSOF_START_FAILED = 'LSOF_START_FAILED'
REASON_LSOF_EXIT_NONZERO = 'LSOF_EXIT_NONZERO'
REASON_LSOF_NO_OUTPUT = 'LSOF_NO_OUTPUT'
REASON_LSOF_UNPARSEABLE = 'LSOF_UNPARSEABLE'
REASON_LSOF_UNESCAPABLE = 'LSOF_UNESCAPABLE'


@dataclass(frozen=True)
class LsofEntry:
    """One file use reported by lsof."""

    pid: int
    kind: str
    path: str


@dataclass(frozen=True)
class HolderAnswer:
    """The result of a holder check."""

    state: str
    pids: Tuple[int, ...] = ()
    reason: Optional[str] = None


def parse_lsof_field_output(text: str) -> Tuple[LsofEntry, ...]:
    """Turn lsof ``-F pfn`` output into entries.

    Any line the parser cannot place makes the whole output unreadable, so
    a caller can treat the parse error as an unknown answer rather than as
    an absence of holders.
    """

    if text and not text.endswith('\n'):
        raise ValueError('truncated field output')
    entries = []
    pid = None
    kind = None
    has_use = False
    for line in text.splitlines():
        if not line:
            raise ValueError('empty field line')
        field, value = line[0], line[1:]
        if field == 'p':
            if pid is not None and not has_use:
                raise ValueError('process record without file use')
            if kind is not None:
                raise ValueError('process field before name field')
            if not value.isdigit():
                raise ValueError('invalid process id')
            pid = int(value)
            has_use = False
        elif field == 'f':
            if pid is None or kind is not None:
                raise ValueError('invalid file descriptor field')
            kind = value
        elif field == 'n':
            if pid is None or kind is None:
                raise ValueError('invalid name field')
            entries.append(LsofEntry(pid=pid, kind=kind, path=value))
            kind = None
            has_use = True
        else:
            raise ValueError('unexpected field %r' % field)
    if kind is not None:
        raise ValueError('file descriptor field without name field')
    if pid is not None and not has_use:
        raise ValueError('process record without file use')
    return tuple(entries)


def is_inside_worktree(entry_path: str, worktree_root: str) -> bool:
    """Return whether *entry_path* is the root or lies below it.

    Both paths are made absolute lexically.  Symbolic links in the entry
    path are not resolved, and a sibling whose name merely starts with the
    root text is not inside the worktree.
    """

    root = os.path.abspath(worktree_root)
    path = os.path.abspath(entry_path)
    prefix = root if root.endswith(os.sep) else root + os.sep
    return path == root or path.startswith(prefix)


_HEX_DIGITS = frozenset('0123456789abcdefABCDEF')


def _unescape_lsof_path(text: str) -> Optional[bytes]:
    """Turn a lsof name field back into raw path bytes.

    lsof prints each non-ASCII byte as a backslash, the letter ``x`` and two
    hexadecimal digits instead of the byte itself.  ASCII characters pass
    through unchanged, and a raw non-ASCII character is encoded as UTF-8 so
    output lsof did not escape still round-trips.  A backslash must open a
    complete ``\\xNN`` escape; return ``None`` when the text cannot be
    turned back into bytes.
    """

    out = bytearray()
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char != '\\':
            code = ord(char)
            if code < 0x80:
                out.append(code)
            else:
                out += char.encode('utf-8')
            index += 1
            continue
        rest = text[index + 1:]
        if (len(rest) < 3 or rest[0] != 'x'
                or rest[1] not in _HEX_DIGITS
                or rest[2] not in _HEX_DIGITS):
            return None
        out.append(int(rest[1:3], 16))
        index += 4
    return bytes(out)


def _is_regular_executable(path: str) -> bool:
    if not os.path.isabs(path):
        return False
    try:
        info = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    return os.access(path, os.X_OK)


def find_lsof_executable() -> Optional[str]:
    """Return the first regular executable lsof at a fixed absolute path."""

    for path in LSOF_PATHS:
        if _is_regular_executable(path):
            return path
    return None


def _run_process(argv, timeout):
    return subprocess.run(
        argv,
        shell=False,
        capture_output=True,
        text=False,
        timeout=timeout,
        check=False,
    )


def _unknown(reason: str) -> HolderAnswer:
    return HolderAnswer(STATE_UNKNOWN, reason=reason)


def find_worktree_holders(worktree_root: str) -> HolderAnswer:
    """Answer which same-user processes hold *worktree_root*.

    lsof name fields are unescaped before the comparison; a name that
    cannot be turned back into a path is answered unknown with
    :data:`REASON_LSOF_UNESCAPABLE` rather than as an absence of holders.
    """

    lsof = find_lsof_executable()
    if lsof is None:
        return _unknown(REASON_LSOF_NOT_FOUND)

    argv = [lsof, '-n', '-P', '-w', '-F', 'pfn', '-u', str(os.getuid())]
    try:
        completed = _run_process(argv, LSOF_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return _unknown(REASON_LSOF_TIMEOUT)
    except OSError:
        return _unknown(REASON_LSOF_START_FAILED)

    if completed.returncode != 0:
        return _unknown(REASON_LSOF_EXIT_NONZERO)

    output = completed.stdout
    if output is None:
        output = b''
    if isinstance(output, str):
        text = output
    else:
        try:
            text = output.decode('utf-8')
        except UnicodeDecodeError:
            return _unknown(REASON_LSOF_UNPARSEABLE)
    if not text:
        return _unknown(REASON_LSOF_NO_OUTPUT)

    try:
        entries = parse_lsof_field_output(text)
    except ValueError:
        return _unknown(REASON_LSOF_UNPARSEABLE)

    pids = set()
    for entry in entries:
        entry_bytes = _unescape_lsof_path(entry.path)
        if entry_bytes is None:
            # The name cannot be turned back into a path, so the use cannot
            # be placed; never answer NONE on a path we cannot read.
            return _unknown(REASON_LSOF_UNESCAPABLE)
        if is_inside_worktree(os.fsdecode(entry_bytes), worktree_root):
            pids.add(entry.pid)
    pids = tuple(sorted(pids))
    if not pids:
        return HolderAnswer(STATE_NONE)
    return HolderAnswer(STATE_HOLDERS, pids=pids)
