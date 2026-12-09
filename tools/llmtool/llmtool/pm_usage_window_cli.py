"""#1019 C2: read-only PM session token usage for one UTC window.

Run as ``python -m llmtool.pm_usage_window_cli --start T --end T`` with each
time as ``YYYY-MM-DDTHH:MM:SSZ``. It lists every PM session the TaskStore
records as having acted on a Task inside the window, finds that session's
Claude Code transcript in the PM account's Claude configuration directory and
reports token usage per session and per model, counting only transcript
entries whose own time lies inside the window (both bounds inclusive).

A session acted on a Task in the window when its holding interval overlaps
the window. The first PM session holds a Task from ``created_at``; each
session adoption hands the Task from ``old_session_key`` to
``new_session_key`` at its ``at`` time; the last session holds it until
``updated_at``. A session that only appears in an adoption is included.

Every session found gets either ``status: COUNTED`` with totals or
``status: UNKNOWN`` with one fixed ``reason`` code (``REASONS``), so the report
is complete. The command only reads: it writes nothing to the TaskStore or
anywhere else. Its one JSON document holds only session ids, model names,
counts, reason codes and the window; it never holds message content, a path
or an account name. A refusal (``REFUSALS``) prints only its code on stderr
and nothing on stdout.
"""

import argparse
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import stat
import sys

from . import pm_session_usage

# No '/' anywhere in the report, so a path-shaped value is easy to rule out.
SCHEMA = 'llmtool.pm_usage_window.v1'
MAX_TRANSCRIPT_BYTES = 64 * 1024 * 1024
_WINDOW_FORMAT = '%Y-%m-%dT%H:%M:%SZ'
_WINDOW_TIME = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')
_SESSION_ID = re.compile(r'pm-[a-z0-9-]{1,60}')
_NATIVE_SESSION_ID = re.compile(
    r'pm-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})')

# Why a found session's usage is UNKNOWN.
PM_CONFIG_DIR_UNAVAILABLE = 'PM_CONFIG_DIR_UNAVAILABLE'
PM_RUNTIME_NOT_CLAUDE = 'PM_RUNTIME_NOT_CLAUDE'
SESSION_ID_NOT_NATIVE = 'SESSION_ID_NOT_NATIVE'
TRANSCRIPT_NOT_FOUND = 'TRANSCRIPT_NOT_FOUND'
TRANSCRIPT_AMBIGUOUS = 'TRANSCRIPT_AMBIGUOUS'
TRANSCRIPT_LINK = 'TRANSCRIPT_LINK'
TRANSCRIPT_NOT_REGULAR = 'TRANSCRIPT_NOT_REGULAR'
TRANSCRIPT_TOO_LARGE = 'TRANSCRIPT_TOO_LARGE'
TRANSCRIPT_CHANGED = 'TRANSCRIPT_CHANGED'
TRANSCRIPT_UNREADABLE = 'TRANSCRIPT_UNREADABLE'
TRANSCRIPT_DIRECTORY_INVALID = 'TRANSCRIPT_DIRECTORY_INVALID'
REASONS = frozenset((
    PM_CONFIG_DIR_UNAVAILABLE, PM_RUNTIME_NOT_CLAUDE, SESSION_ID_NOT_NATIVE,
    TRANSCRIPT_NOT_FOUND, TRANSCRIPT_AMBIGUOUS, TRANSCRIPT_LINK,
    TRANSCRIPT_NOT_REGULAR, TRANSCRIPT_TOO_LARGE, TRANSCRIPT_CHANGED,
    TRANSCRIPT_UNREADABLE, TRANSCRIPT_DIRECTORY_INVALID,
))

# Why the command refused to report at all.
ARGS_INVALID = 'PM_USAGE_WINDOW_ARGS_INVALID'
WINDOW_TIME_INVALID = 'PM_USAGE_WINDOW_TIME_INVALID'
WINDOW_ORDER_INVALID = 'PM_USAGE_WINDOW_ORDER_INVALID'
TASK_STORE_UNREADABLE = 'PM_USAGE_WINDOW_TASK_STORE_UNREADABLE'
REFUSALS = frozenset((ARGS_INVALID, WINDOW_TIME_INVALID, WINDOW_ORDER_INVALID,
                      TASK_STORE_UNREADABLE))

# Where the PM config directory came from (never the directory itself).
CONFIG_SOURCES = frozenset(('role_config', 'environment', 'default', 'argument',
                            'unavailable'))


class Refusal(Exception):
    """A whole-command refusal; ``code`` is the only diagnostic detail."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class _RecordInvalid(Exception):
    pass


def parse_window_time(value):
    """Return ``YYYY-MM-DDTHH:MM:SSZ`` as an aware UTC datetime, else None."""
    if type(value) is not str or _WINDOW_TIME.fullmatch(value) is None:
        return None
    try:
        stamp = datetime.strptime(value, _WINDOW_FORMAT)
    except ValueError:
        return None
    return stamp.replace(tzinfo=timezone.utc)


def parse_window(start_text, end_text):
    """Return ``(start, end)``; refuse a malformed time or an end not after start."""
    start = parse_window_time(start_text)
    end = parse_window_time(end_text)
    if start is None or end is None:
        raise Refusal(WINDOW_TIME_INVALID)
    if end <= start:
        raise Refusal(WINDOW_ORDER_INVALID)
    return start, end


def _record_time(value):
    stamp = parse_window_time(value)
    if stamp is None:
        raise _RecordInvalid()
    return stamp


def _session_key(value):
    if type(value) is not str or _SESSION_ID.fullmatch(value) is None:
        raise _RecordInvalid()
    return value


def _runtime(value):
    return value if type(value) is str else None


def task_segments(record):
    """Return ``[(session_id, holds_from, holds_until, runtime_or_None)]`` for a Task."""
    if type(record) is not dict:
        raise _RecordInvalid()
    current = _session_key(record.get('pm_session_id'))
    created = _record_time(record.get('created_at'))
    updated = _record_time(record.get('updated_at'))
    adoptions = record.get('pm_session_adoptions', [])
    if type(adoptions) is not list:
        raise _RecordInvalid()
    provenance = record.get('pm_provenance')
    current_runtime = (_runtime(provenance.get('pm_runtime'))
                       if type(provenance) is dict else None)
    segments = []
    since, holder, holder_runtime = created, None, None
    for item in adoptions:
        if type(item) is not dict:
            raise _RecordInvalid()
        old_key = _session_key(item.get('old_session_key'))
        new_key = _session_key(item.get('new_session_key'))
        at = _record_time(item.get('at'))
        segments.append((old_key, since, at, _runtime(item.get('old_runtime')) or
                         (holder_runtime if holder == old_key else None)))
        # Each side of an adoption acted on the Task at its 'at' time.
        segments.append((new_key, at, at, _runtime(item.get('new_runtime'))))
        since, holder = at, new_key
        holder_runtime = _runtime(item.get('new_runtime'))
    segments.append((current, since, updated, current_runtime or
                     (holder_runtime if holder == current else None)))
    return segments


def sessions_in_window(store, start, end):
    """Return ``({session_id: set(runtimes)}, task_count)`` for the window.

    Any TaskStore read or record shape failure refuses the whole command, so a
    report never silently omits a session.
    """
    sessions = {}
    try:
        task_ids = list(store.task_ids())
        for task_id in task_ids:
            for key, since, until, runtime in task_segments(store.get(task_id)):
                if since <= end and until >= start:
                    runtimes = sessions.setdefault(key, set())
                    if runtime is not None:
                        runtimes.add(runtime)
    except Refusal:
        raise
    except Exception:
        raise Refusal(TASK_STORE_UNREADABLE) from None
    return sessions, len(task_ids)


def locate_transcript(config_dir, native_id):
    """Return ``((path, lstat), None)`` for the one transcript, else ``(None, reason)``."""
    projects = os.path.join(config_dir, 'projects')
    name = native_id + '.jsonl'
    try:
        info = os.lstat(projects)
    except FileNotFoundError:
        return None, TRANSCRIPT_NOT_FOUND
    except OSError:
        return None, TRANSCRIPT_UNREADABLE
    if not stat.S_ISDIR(info.st_mode):
        return None, TRANSCRIPT_DIRECTORY_INVALID
    found = []
    try:
        with os.scandir(projects) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                candidate = os.path.join(entry.path, name)
                try:
                    found.append((candidate, os.lstat(candidate)))
                except FileNotFoundError:
                    continue
    except OSError:
        return None, TRANSCRIPT_UNREADABLE
    if not found:
        return None, TRANSCRIPT_NOT_FOUND
    if len(found) > 1:
        return None, TRANSCRIPT_AMBIGUOUS
    path, info = found[0]
    if stat.S_ISLNK(info.st_mode):
        return None, TRANSCRIPT_LINK
    if not stat.S_ISREG(info.st_mode):
        return None, TRANSCRIPT_NOT_REGULAR
    if info.st_nlink != 1:
        return None, TRANSCRIPT_LINK
    if info.st_size > MAX_TRANSCRIPT_BYTES:
        return None, TRANSCRIPT_TOO_LARGE
    return (path, info), None


def read_transcript(path, info):
    """Return ``(raw_lines, None)`` or ``(None, reason)``; never follows a link."""
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
             getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        return None, TRANSCRIPT_LINK if exc.errno == errno.ELOOP else TRANSCRIPT_UNREADABLE
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            return None, TRANSCRIPT_CHANGED
        if not stat.S_ISREG(opened.st_mode):
            return None, TRANSCRIPT_NOT_REGULAR
        if opened.st_nlink != 1:
            return None, TRANSCRIPT_LINK
        if opened.st_size > MAX_TRANSCRIPT_BYTES:
            return None, TRANSCRIPT_TOO_LARGE
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            data = stream.read(MAX_TRANSCRIPT_BYTES + 1)
    except OSError:
        return None, TRANSCRIPT_UNREADABLE
    finally:
        if fd is not None:
            os.close(fd)
    if len(data) > MAX_TRANSCRIPT_BYTES:
        return None, TRANSCRIPT_TOO_LARGE
    lines = data.split(b'\n')
    if lines and lines[-1] == b'':
        lines.pop()
    return lines, None


def session_usage(session_id, runtimes, config_dir, start, end):
    """Return one report row: COUNTED with totals, or UNKNOWN with a reason."""
    row = {'pm_session_id': session_id}

    def unknown(reason):
        row.update(status='UNKNOWN', reason=reason)
        return row

    if runtimes and 'claude-code' not in runtimes:
        return unknown(PM_RUNTIME_NOT_CLAUDE)
    match = _NATIVE_SESSION_ID.fullmatch(session_id)
    if match is None:
        return unknown(SESSION_ID_NOT_NATIVE)
    if config_dir is None:
        return unknown(PM_CONFIG_DIR_UNAVAILABLE)
    located, reason = locate_transcript(config_dir, match.group(1))
    if located is None:
        return unknown(reason)
    lines, reason = read_transcript(*located)
    if lines is None:
        return unknown(reason)
    row['status'] = 'COUNTED'
    row.update(pm_session_usage.summarize_window_usage(lines, start, end))
    return row


def resolve_pm_config_dir(environ=None):
    """Return ``(config_dir_or_None, source)`` for the PM account's Claude directory.

    The PM role configuration wins; otherwise Claude Code's own default
    (``CLAUDE_CONFIG_DIR`` when absolute, else ``~/.claude``). A role
    configuration error is never replaced by another directory.
    """
    env = os.environ if environ is None else environ
    try:
        from . import role_config
        resolved = role_config.resolve_role('pm', environ=env).get('config_dir')
    except Exception:
        return None, 'unavailable'
    if resolved:
        return resolved, 'role_config'
    configured = env.get('CLAUDE_CONFIG_DIR')
    if type(configured) is str and os.path.isabs(configured):
        return configured, 'environment'
    try:
        return str(Path.home() / '.claude'), 'default'
    except (KeyError, OSError, RuntimeError):
        return None, 'unavailable'


def build_report(start_text, end_text, *, store=None, config_dir=None,
                 config_source=None, environ=None):
    """Return the window report, or raise ``Refusal``. Reads only."""
    start, end = parse_window(start_text, end_text)
    if store is None:
        from .task_store import TaskStore
        store = TaskStore()
    if config_dir is None:
        config_dir, config_source = resolve_pm_config_dir(environ)
    elif config_source is None:
        config_source = 'argument'
    sessions, task_count = sessions_in_window(store, start, end)
    rows = [session_usage(key, sessions[key], config_dir, start, end)
            for key in sorted(sessions)]
    totals = {}
    for row in rows:
        for model, counts in row.get('models', {}).items():
            model_totals = totals.setdefault(
                model, {field: 0 for field in pm_session_usage.USAGE_FIELDS})
            for field, value in counts.items():
                model_totals[field] += value
    counted = sum(1 for row in rows if row['status'] == 'COUNTED')
    return {
        'schema': SCHEMA,
        'window': {'start': start.strftime(_WINDOW_FORMAT),
                   'end': end.strftime(_WINDOW_FORMAT)},
        'config_source': config_source,
        'tasks_scanned': task_count,
        'session_count': len(rows),
        'sessions_counted': counted,
        'sessions_unknown': len(rows) - counted,
        'sessions': rows,
        'totals': {'models': totals},
    }


class _SilentArgumentError(Exception):
    """Raised when argument parsing fails, without echoing input."""


class _SilentArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise _SilentArgumentError()


def main(argv=None, *, store=None, config_dir=None, environ=None,
         stdout=None, stderr=None):
    """Print one JSON report and return 0, or print a refusal code on stderr and return 2."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    parser = _SilentArgumentParser(
        prog='python -m llmtool.pm_usage_window_cli',
        description='Read-only PM session token usage for one UTC window.',
        add_help=False, allow_abbrev=False)
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    try:
        args = parser.parse_args(argv)
    except _SilentArgumentError:
        print(ARGS_INVALID, file=err)
        return 2
    try:
        report = build_report(args.start, args.end, store=store,
                              config_dir=config_dir, environ=environ)
    except Refusal as refusal:
        print(refusal.code, file=err)
        return 2
    out.write(json.dumps(report, sort_keys=True, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
