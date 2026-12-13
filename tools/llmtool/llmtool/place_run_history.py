"""The bounded, read-only history extract of one run (#4200, #4139 note section 3.5).

A run states ``history``: ``none`` (the default; nothing is written) or
``extract``. With ``extract``, llmtool makes the extract from the repository
it already holds (the D6): the log of the head from the Task's base and the
diff from that base. The extract never carries author or committer names or
addresses: the log holds each commit's id, subject and body only.

The extract is cut to the size the run states. Each part keeps its leading
bytes; the log is taken first and the diff gets what is left. ``truncated``
says whether anything was cut.

Git runs with no pager, no external diff and no text conversion, reads no
standard input and is ended when its output passes the stated size or when
the stated time passes. Nothing in llmtool calls this module except
``place_run``.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence

HISTORY_NONE = 'none'
HISTORY_EXTRACT = 'extract'
HISTORY_VALUES = (HISTORY_NONE, HISTORY_EXTRACT)

# The parts of an extract, in the order they are taken and written.
FILE_NAMES = ('log', 'diff')

HISTORY_INVALID = 'HISTORY_INVALID'
HISTORY_GIT_FAILED = 'HISTORY_GIT_FAILED'
HISTORY_WRITE_FAILED = 'HISTORY_WRITE_FAILED'

_SHA = re.compile(r'[0-9a-f]{40}\Z')
_READ_CHUNK = 65536
_LOG_FORMAT = '--format=commit %H%n%n%s%n%n%b'


class HistoryError(Exception):
    """One fixed code; never carries repository content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Extract:
    files: Mapping[str, bytes]
    size: int
    sha256: str
    truncated: bool

    def record(self) -> dict[str, Any]:
        """Metadata for the run record: no content."""
        return {'bytes': self.size, 'sha256': self.sha256, 'truncated': self.truncated}


def _count(value: Any, low: int = 1) -> bool:
    return type(value) is int and value >= low


def _git_argv(root: str, args: Sequence[str]) -> list[str]:
    return ['git', '--no-pager', '-c', 'core.fsmonitor=false', '-C', root, *args]


def _bounded_git(root: str, args: Sequence[str], limit: int, deadline: float) -> tuple[bytes, bool]:
    """Run one Git command; return at most ``limit`` bytes and whether more came.

    The command is ended once it has given more than ``limit`` bytes, and a
    timer ends it at ``deadline``; reaching the deadline refuses.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
    left = deadline - time.monotonic()
    if left <= 0:
        raise HistoryError(HISTORY_GIT_FAILED)
    try:
        process = subprocess.Popen(_git_argv(root, args), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   shell=False, close_fds=True, env=env)
    except OSError:
        raise HistoryError(HISTORY_GIT_FAILED) from None
    expired = threading.Event()

    def _expire() -> None:
        expired.set()
        try:
            process.kill()
        except OSError:
            pass

    timer = threading.Timer(left, _expire)
    timer.daemon = True
    kept = bytearray()
    more = False
    try:
        timer.start()
        stream = process.stdout
        if stream is None:
            raise HistoryError(HISTORY_GIT_FAILED)
        while True:
            chunk = stream.read1(_READ_CHUNK)
            if not chunk:
                break
            room = limit - len(kept)
            if len(chunk) > room:
                kept.extend(chunk[:room])
                more = True
                process.kill()
                break
            kept.extend(chunk)
        code = process.wait()
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout is not None:
            process.stdout.close()
    if expired.is_set() or (not more and code != 0):
        raise HistoryError(HISTORY_GIT_FAILED)
    return bytes(kept), more


def make_extract(root: str | Path, base_sha: str, head_sha: str, max_bytes: int,
                 timeout: int, *,
                 git: Callable[[str, Sequence[str], int, float], tuple[bytes, bool]] | None = None,
                 ) -> Extract:
    """Make the extract of ``head_sha`` from ``base_sha`` in ``root``, at most ``max_bytes``."""
    if (not isinstance(root, (str, Path)) or not str(root) or
            type(base_sha) is not str or _SHA.fullmatch(base_sha) is None or
            type(head_sha) is not str or _SHA.fullmatch(head_sha) is None or
            not _count(max_bytes) or not _count(timeout)):
        raise HistoryError(HISTORY_INVALID)
    run_git = _bounded_git if git is None else git
    deadline = time.monotonic() + timeout
    root_text = str(root)
    commands = {
        'log': ['log', '--no-color', '--no-decorate', '--no-show-signature', _LOG_FORMAT,
                f'{base_sha}..{head_sha}', '--'],
        'diff': ['diff', '--no-color', '--no-ext-diff', '--no-textconv', '--binary',
                 base_sha, head_sha, '--'],
    }
    files: dict[str, bytes] = {}
    truncated = False
    left = max_bytes
    for name in FILE_NAMES:
        if left <= 0:
            files[name] = b''
            truncated = True
            continue
        data, more = run_git(root_text, commands[name], left, deadline)
        if type(data) is not bytes or len(data) > left:
            raise HistoryError(HISTORY_GIT_FAILED)
        files[name] = data
        truncated = truncated or bool(more)
        left -= len(data)
    digest = hashlib.sha256()
    for name in FILE_NAMES:
        digest.update(name.encode('ascii') + b'\0' + str(len(files[name])).encode('ascii') + b'\0')
        digest.update(files[name])
    return Extract(files=dict(files), size=sum(len(files[name]) for name in FILE_NAMES),
                   sha256=digest.hexdigest(), truncated=truncated)


def write_private(extract: Extract) -> str:
    """Write ``extract`` read-only into a new private state directory; return its path.

    The directory is made by this call (mode 0700 while written, then 0500)
    and each file is mode 0400. It is never inside the D6, so it is outside
    every write path. ``remove_private`` deletes it.
    """
    if not isinstance(extract, Extract):
        raise HistoryError(HISTORY_INVALID)
    try:
        folder = tempfile.mkdtemp(prefix='llmtool-run-history-')
    except OSError:
        raise HistoryError(HISTORY_WRITE_FAILED) from None
    try:
        os.chmod(folder, 0o700)
        for name in FILE_NAMES:
            fd = os.open(os.path.join(folder, name),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW |
                         getattr(os, 'O_CLOEXEC', 0), 0o600)
            try:
                view = memoryview(extract.files[name])
                while view:
                    view = view[os.write(fd, view):]
                os.fchmod(fd, 0o400)
            finally:
                os.close(fd)
        os.chmod(folder, 0o500)
    except (OSError, KeyError):
        remove_private(folder)
        raise HistoryError(HISTORY_WRITE_FAILED) from None
    return folder


def remove_private(folder: str) -> bool:
    """Delete a directory ``write_private`` made; True when it is gone."""
    if type(folder) is not str or not folder:
        return False
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    try:
        os.chmod(folder, 0o700)
    except OSError:
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return not os.path.lexists(folder)
