"""Save and undo the partial writes of a gw-agent run that ended without a result (#3781).

Advisor ruling: a Developer run that ends without a recorded result must not
leave writes in its D6. For the gw-agent route, when the failure writer
records a non-success outcome and the run is known to have ended, llmtool

1. saves the partial change (the diff against the run's start head, limited to
   the Task's write paths) into the Task's private state for a later Debug,
   never into the Task record, a log or the failure output; then
2. restores each touched write path to the start head: a file the run created
   is removed, a file it changed or removed is written back from the start head.

This runs inside the delegate, under the D6 lease it already holds. It never
runs Git mutations: Git is only read (``task_completion._git``), and the files
are put back with plain file operations below the D6 root, never following a
symlink.

When the run may still be writing (no confirmed process cleanup from the
runner: security review v91 F1, a timeout included), when its outcome is
UNKNOWN, or when its result is (or may be) recorded, nothing is touched. The
caller decides this in one place (``task_submission_cli._gw_agent_run_ended``)
and passes ``restore``; a timeout with confirmed cleanup is restored.
A touched write path whose content is not plain UTF-8 text is never saved or
restored (security review v92 F1): an encoded binary patch would hide its
content from the sensitive screen.
When the save or the restore cannot be done safely, nothing more is deleted.
In both cases, if a write path is (or may be) left dirty, ``settle`` returns
``DIRTY_AFTER_FAILURE``, the one fixed cause code the failed Developer record
carries so the PM can see why the D6 is dirty. Paths outside the write paths
are never read, saved, restored or removed here; the existing scope checks
report them.

#4353: the same step settles a Codex Developer run that ended BLOCKED with
edits in its write paths (``settle_codex_blocked``), saving them to their own
private directory, so the D6 is clean for the next dispatch.

#4597: a Claude, AGY or OpenCode run stopped by a Developer card marker with
edits in its write paths is settled the same way (``settle_marker_blocked``),
each route with its own private directory and cause codes.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import task_completion
from .test_output_excerpts import _emitted_sensitive

# The fixed cause code: a dirty D6 after a failed run (no result recorded).
DIRTY_AFTER_FAILURE = 'GW_AGENT_D6_DIRTY_AFTER_FAILURE'

# The private state directory, beside the Task store directory (owner-only).
PARTIAL_DIR_NAME = 'gw-agent-partial-diffs'

# A saved partial diff larger than this is not saved, so nothing is restored.
PARTIAL_DIFF_MAX_BYTES = 1024 * 1024

_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_HEX40 = re.compile(r'[0-9a-f]{40}')
_REGULAR_MODES = {'100644': 0o644, '100755': 0o755}
_DIFF_HEADER = re.compile(r'diff --git a/(.+) b/(.+)')


class _Refused(Exception):
    """A step that cannot be done safely; the caller keeps every write.

    ``reason`` is one fixed, content-free code naming the step (#4353), never
    a path, a message or file content.
    """

    def __init__(self, reason='SETTLE_REFUSED'):
        super().__init__(reason)
        self.reason = reason


def _check_path(path):
    if (type(path) is not str or not path or path.startswith('/') or '\\' in path or
            any(ord(char) < 0x20 or ord(char) == 0x7f for char in path)):
        raise _Refused('PATH_INVALID')
    parts = path.split('/')
    if any(part in ('', '.', '..', '.git') for part in parts):
        raise _Refused('PATH_INVALID')
    return parts


def _git(root, args, **kwargs):
    try:
        return task_completion._git(root, args, **kwargs)
    except Exception:
        raise _Refused('GIT_READ_FAILED') from None


def _head_entry(root, head, path):
    """Return (file mode, blob id) of ``path`` at ``head``, or None when absent."""
    raw = _git(root, ('ls-tree', '-z', '--full-tree', head, '--', path),
               limit=64 * 1024)
    entries = [entry for entry in raw.split(b'\x00') if entry]
    if not entries:
        return None
    if len(entries) != 1:
        raise _Refused('GIT_READ_FAILED')
    try:
        meta, name = entries[0].decode('utf-8', 'strict').split('\t', 1)
        mode, kind, oid = meta.split(' ')
    except ValueError:
        raise _Refused('GIT_READ_FAILED') from None
    except UnicodeError:
        raise _Refused('GIT_READ_FAILED') from None
    if name != path or kind != 'blob' or mode not in _REGULAR_MODES or not oid:
        # a symlink, submodule or tree is never restored here
        raise _Refused('PATH_NOT_REGULAR')
    return mode, oid


def _open_parent(root_fd, parts, *, create=False):
    """Open the parent directory of ``parts`` below the root, never following a link.

    Returns the fd, or None when a parent is missing and ``create`` is False.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    os.close(fd)
                    fd = None
                    return None
                os.mkdir(part, 0o755, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            except OSError:
                raise _Refused('PATH_NOT_REGULAR') from None
            os.close(fd)
            fd = child
        opened, fd = fd, None
        return opened
    except OSError:
        raise _Refused('PATH_NOT_REGULAR') from None
    finally:
        if fd is not None:
            os.close(fd)


def _read_current(root_fd, parts):
    """Return None (absent) or (bytes, executable) of a regular file; refuse anything else."""
    parent = _open_parent(root_fd, parts)
    if parent is None:
        return None
    try:
        try:
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise _Refused('PATH_NOT_REGULAR')
        if info.st_size > PARTIAL_DIFF_MAX_BYTES * 8:
            raise _Refused('DIFF_TOO_LARGE')
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                     dir_fd=parent)
        try:
            chunks = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
        finally:
            os.close(fd)
        return b''.join(chunks), bool(info.st_mode & 0o100)
    except OSError:
        raise _Refused('PATH_NOT_REGULAR') from None
    finally:
        os.close(parent)


def _require_text(data):
    """Refuse content that is not plain UTF-8 text (security review v92 F1).

    Binary content would reach the saved diff only in an encoded form the
    sensitive screen cannot read, so it is never saved and never restored.
    """
    if b'\x00' in data:
        raise _Refused('CONTENT_NOT_TEXT')
    try:
        data.decode('utf-8', 'strict')
    except UnicodeError:
        raise _Refused('CONTENT_NOT_TEXT') from None


def _plan(root, root_fd, head, write_paths):
    """Return one entry per touched write path: (path, parts, change, head entry, blob)."""
    plan = []
    for path in sorted(set(write_paths)):
        parts = _check_path(path)
        entry = _head_entry(root, head, path)
        current = _read_current(root_fd, parts)
        if entry is None:
            if current is not None:
                _require_text(current[0])
                plan.append((path, parts, 'created', None, None))
            continue
        mode, oid = entry
        blob = _git(root, ('cat-file', 'blob', oid))
        if current is None:
            _require_text(blob)
            plan.append((path, parts, 'removed', mode, blob))
        elif current != (blob, mode == '100755'):
            _require_text(blob)
            _require_text(current[0])
            plan.append((path, parts, 'changed', mode, blob))
    return plan


def _partial_diff(root, head, plan):
    """The diff of the touched write paths against the start head, as text.

    Never a binary patch (security review v92 F1): no ``--binary``, and a diff
    Git still treats as binary (for example by a ``binary`` attribute) is
    refused, so the screen always reads the saved content as plain text.
    """
    pieces = []
    for path, _parts, change, _mode, _blob in plan:
        if change == 'created':
            raw = _git(root, ('diff', '--no-index', '--no-ext-diff',
                              '--no-textconv', '--no-renames', '/dev/null', path),
                       allow_exit_1=True)
        else:
            raw = _git(root, ('diff', '--no-ext-diff', '--no-textconv',
                              '--no-renames', head, '--', path))
        try:
            text = raw.decode('utf-8', 'strict')
        except UnicodeError:
            raise _Refused('CONTENT_NOT_TEXT') from None
        if '\x00' in text or any(line.startswith(('Binary files ', 'GIT binary patch'))
                                 for line in text.splitlines()):
            raise _Refused('CONTENT_NOT_TEXT')
        standard = f'diff --git a/{path} b/{path}\n'
        null = f'diff --git a/dev/null b/{path}\n'
        if text.startswith(null):
            text = standard + text[len(null):]
        if not text.startswith(standard):
            raise _Refused('DIFF_INVALID')
        pieces.append(text)
    diff = ''.join(pieces)
    if len(diff.encode('utf-8')) > PARTIAL_DIFF_MAX_BYTES:
        raise _Refused('DIFF_TOO_LARGE')
    return diff


def _screen_diff(diff, root, write_paths):
    """Refuse a diff that carries a credential or names a path outside the D6."""
    if _emitted_sensitive(diff):
        raise _Refused('DIFF_SENSITIVE')
    for line in diff.splitlines():
        if line.startswith('diff --git '):
            header = _DIFF_HEADER.fullmatch(line)
            if header is None or header[1] != header[2] or header[1] not in write_paths:
                raise _Refused('DIFF_INVALID')
    outside = {str(root), os.path.realpath(root)}
    home = os.path.expanduser('~')
    if home not in ('', '/', '~'):
        outside.add(home)
    if any(value and value in diff for value in outside):
        raise _Refused('DIFF_SENSITIVE')


def partial_state_path(store, task_id, assignment_id, *, directory_name=PARTIAL_DIR_NAME):
    """The private file a Task run's saved partial diff is kept in."""
    if (type(task_id) is not str or _ID.fullmatch(task_id) is None or
            type(assignment_id) is not str or _ID.fullmatch(assignment_id) is None or
            directory_name not in (PARTIAL_DIR_NAME, CODEX_BLOCKED_DIR_NAME,
                                   *_MARKER_BLOCKED_DIR_NAMES)):
        raise _Refused('SETTLE_INPUT_INVALID')
    root = getattr(store, 'root', None)
    if root is None:
        raise _Refused('SETTLE_INPUT_INVALID')
    return Path(root).parent / directory_name / f'{task_id}.{assignment_id}.json'


def _save(store, task_id, assignment_id, head, plan, diff, directory_name=PARTIAL_DIR_NAME):
    target = partial_state_path(store, task_id, assignment_id,
                                directory_name=directory_name)
    directory = target.parent
    try:
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(directory)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o700):
            raise _Refused('SAVE_FAILED')
        payload = json.dumps({
            'schema_version': 1, 'task_id': task_id, 'assignment_id': assignment_id,
            'start_head': head,
            'paths': [{'path': path, 'change': change}
                      for path, _parts, change, _mode, _blob in plan],
            'diff_sha256': hashlib.sha256(diff.encode('utf-8')).hexdigest(),
            'diff': diff,
        }, ensure_ascii=True, sort_keys=True).encode('ascii')
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW |
                     getattr(os, 'O_CLOEXEC', 0), 0o600)
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
    except _Refused:
        raise
    except OSError:
        raise _Refused('SAVE_FAILED') from None
    return target, hashlib.sha256(diff.encode('utf-8')).hexdigest()


def _restore_one(root_fd, parts, change, mode, blob):
    if change == 'created':
        parent = _open_parent(root_fd, parts)
        if parent is None:
            raise _Refused
        try:
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise _Refused
            os.unlink(parts[-1], dir_fd=parent)
        except OSError:
            raise _Refused from None
        finally:
            os.close(parent)
        return
    parent = _open_parent(root_fd, parts, create=True)
    temp = '.' + parts[-1] + '.llmtool-restore-' + os.urandom(6).hex()
    try:
        if change == 'changed':
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise _Refused
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW |
                     getattr(os, 'O_CLOEXEC', 0), 0o600, dir_fd=parent)
        try:
            view = memoryview(blob)
            while view:
                view = view[os.write(fd, view):]
            os.fchmod(fd, _REGULAR_MODES[mode])
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
        temp = None
    except OSError:
        raise _Refused from None
    finally:
        if temp is not None:
            try:
                os.unlink(temp, dir_fd=parent)
            except OSError:
                pass
        os.close(parent)


def _open_root(root):
    try:
        return os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW |
                       getattr(os, 'O_CLOEXEC', 0))
    except OSError:
        raise _Refused('SETTLE_INPUT_INVALID') from None


def _settle(store, *, task_id, assignment_id, root, start_head, write_paths, restore,
            directory_name=PARTIAL_DIR_NAME):
    """The shared save-and-restore step. Returns one of

    - ('CLEAN', None): no write path differs from the start head;
    - ('KEPT', None): a write path differs and ``restore`` is not True, so
      nothing was touched;
    - ('SETTLED', (saved file, diff digest)): the diff was saved, then every
      touched write path was put back and the write paths are clean;
    - ('REFUSED', reason): a fixed, content-free code; nothing more was
      deleted after the failing step.

    Never raises and never returns the diff.
    """
    root_fd = None
    try:
        if (type(root) is not str or not os.path.isabs(root) or
                type(start_head) is not str or _HEX40.fullmatch(start_head) is None or
                type(write_paths) not in (list, tuple)):
            raise _Refused('SETTLE_INPUT_INVALID')
        root_fd = _open_root(root)
        # The start head is what the run's writes are measured against; a D6
        # whose HEAD moved is never restored to it.
        head = _git(root, ('rev-parse', '--verify', 'HEAD'), limit=4096)
        if head.strip().decode('ascii', 'replace') != start_head:
            raise _Refused('D6_HEAD_MOVED')
        plan = _plan(root, root_fd, start_head, write_paths)
        if not plan:
            return 'CLEAN', None
        if restore is not True:
            return 'KEPT', None
        diff = _partial_diff(root, start_head, plan)
        _screen_diff(diff, root, list(write_paths))
        saved = _save(store, task_id, assignment_id, start_head, plan, diff,
                      directory_name)
        try:
            for _path, parts, change, mode, blob in plan:
                _restore_one(root_fd, parts, change, mode, blob)
        except Exception:
            raise _Refused('RESTORE_FAILED') from None
        if _plan(root, root_fd, start_head, write_paths):
            raise _Refused('D6_STILL_DIRTY')
        return 'SETTLED', saved
    except _Refused as exc:
        return 'REFUSED', exc.reason
    except Exception:
        return 'REFUSED', 'SETTLE_REFUSED'
    finally:
        if root_fd is not None:
            os.close(root_fd)


def settle(store, *, task_id, assignment_id, root, start_head, write_paths, restore):
    """Save and undo a failed run's partial writes; return None or DIRTY_AFTER_FAILURE.

    ``restore`` is True only when the run is known to have ended. With False
    (the run may still be writing) nothing is touched; the D6 write paths are
    only read, and the cause code is returned when any is (or may be) dirty.
    With True, the touched write paths' diff is saved to the Task's private
    state first; only a saved diff is restored, path by path, stopping at the
    first step that fails so nothing more is deleted. Never raises, never
    prints, and never returns the diff.
    """
    outcome, _detail = _settle(
        store, task_id=task_id, assignment_id=assignment_id, root=root,
        start_head=start_head, write_paths=write_paths, restore=restore)
    return None if outcome in ('CLEAN', 'SETTLED') else DIRTY_AFTER_FAILURE


# #4353: a Codex Developer run that ended BLOCKED with edits in its write
# paths. Its edits are saved beside the Task store, in their own private
# directory, and the D6 is put back to the commit the run started from, so the
# next dispatch to the D6 passes its clean-tree check.
CODEX_BLOCKED_DIR_NAME = 'codex-blocked-diffs'
# The record's fixed cause codes: the edits were saved and the D6 is clean
# (the saved file is codex_blocked_state_path(store, task id, assignment id),
# holding the diff and its digest), or the settle was not done and the D6 is
# left as the run left it (the reason code goes beside it).
CODEX_BLOCKED_EDITS_SAVED = 'CODEX_BLOCKED_EDITS_SAVED'
CODEX_BLOCKED_D6_DIRTY = 'CODEX_BLOCKED_D6_DIRTY'
# The reason a settle was not started: the run's process end is not confirmed.
CODEX_RUN_END_UNCONFIRMED = 'RUN_END_UNCONFIRMED'


def codex_blocked_state_path(store, task_id, assignment_id):
    """The private file a blocked Codex run's saved edits are kept in."""
    return partial_state_path(store, task_id, assignment_id,
                              directory_name=CODEX_BLOCKED_DIR_NAME)


def settle_codex_blocked(store, *, task_id, assignment_id, root, start_head,
                         write_paths, run_ended):
    """#4353: save and put back a blocked Codex run's edits in its write paths.

    Returns None when no write path holds an edit (the record stays as on
    main), ('CODEX_BLOCKED_EDITS_SAVED', diff sha256) when the edits were saved
    and the write paths are back at ``start_head``, or
    ('CODEX_BLOCKED_D6_DIRTY', reason) when the settle was not done. Only
    ``run_ended`` exactly True (the run's process cleanup confirmed) lets
    anything be touched; otherwise the write paths are only read. A refusal
    before the first put-back (a moved HEAD, content that is not text or may
    be sensitive, a save that failed) leaves every file as the run left it.
    Paths outside ``write_paths`` are never read or written here. Never raises.
    """
    return _settle_blocked(
        store, CODEX_BLOCKED_DIR_NAME, CODEX_BLOCKED_EDITS_SAVED, CODEX_BLOCKED_D6_DIRTY,
        task_id=task_id, assignment_id=assignment_id, root=root, start_head=start_head,
        write_paths=write_paths, run_ended=run_ended)


def _settle_blocked(store, directory_name, saved_cause, dirty_cause, *, task_id,
                    assignment_id, root, start_head, write_paths, run_ended):
    """The blocked-run settle shared by Codex (#4353) and the marker stops (#4597)."""
    outcome, detail = _settle(
        store, task_id=task_id, assignment_id=assignment_id, root=root,
        start_head=start_head, write_paths=write_paths, restore=run_ended is True,
        directory_name=directory_name)
    if outcome == 'CLEAN':
        return None
    if outcome == 'SETTLED':
        return saved_cause, detail[1]
    if outcome == 'KEPT':
        return dirty_cause, CODEX_RUN_END_UNCONFIRMED
    return dirty_cause, detail


# #4597: a Claude, AGY or OpenCode run whose final reply starts with a Developer
# card marker (BLOCKED: or SPEC_MISMATCH:) and that left edits in its write
# paths is settled as a blocked Codex run is: under the same conditions its
# edits are saved, each route in its own private directory beside the Task
# store, and the D6 is put back to the commit the run started from; otherwise
# the D6 is left as the run left it and the route's D6_DIRTY cause is recorded.
CLAUDE_BLOCKED_DIR_NAME = 'claude-blocked-diffs'
AGY_BLOCKED_DIR_NAME = 'agy-blocked-diffs'
OPENCODE_BLOCKED_DIR_NAME = 'opencode-blocked-diffs'
CLAUDE_BLOCKED_EDITS_SAVED = 'CLAUDE_BLOCKED_EDITS_SAVED'
CLAUDE_BLOCKED_D6_DIRTY = 'CLAUDE_BLOCKED_D6_DIRTY'
AGY_BLOCKED_EDITS_SAVED = 'AGY_BLOCKED_EDITS_SAVED'
AGY_BLOCKED_D6_DIRTY = 'AGY_BLOCKED_D6_DIRTY'
OPENCODE_BLOCKED_EDITS_SAVED = 'OPENCODE_BLOCKED_EDITS_SAVED'
OPENCODE_BLOCKED_D6_DIRTY = 'OPENCODE_BLOCKED_D6_DIRTY'
# Route profile: (save directory, edits-saved cause, D6-dirty cause).
MARKER_BLOCKED_ROUTES = {
    'claude': (CLAUDE_BLOCKED_DIR_NAME, CLAUDE_BLOCKED_EDITS_SAVED, CLAUDE_BLOCKED_D6_DIRTY),
    'agy': (AGY_BLOCKED_DIR_NAME, AGY_BLOCKED_EDITS_SAVED, AGY_BLOCKED_D6_DIRTY),
    'opencode': (OPENCODE_BLOCKED_DIR_NAME, OPENCODE_BLOCKED_EDITS_SAVED,
                 OPENCODE_BLOCKED_D6_DIRTY),
}
_MARKER_BLOCKED_DIR_NAMES = tuple(entry[0] for entry in MARKER_BLOCKED_ROUTES.values())


def marker_blocked_state_path(store, route, task_id, assignment_id):
    """The private file a marker-stopped run's saved edits are kept in (#4597)."""
    if route not in MARKER_BLOCKED_ROUTES:
        raise _Refused('SETTLE_INPUT_INVALID')
    return partial_state_path(store, task_id, assignment_id,
                              directory_name=MARKER_BLOCKED_ROUTES[route][0])


def settle_marker_blocked(store, *, route, task_id, assignment_id, root, start_head,
                          write_paths, run_ended):
    """#4597: save and put back a marker-stopped run's edits in its write paths.

    ``route`` is 'claude', 'agy' or 'opencode'. Returns None when no write path
    holds an edit (the record stays as on main), (the route's EDITS_SAVED
    cause, diff sha256) when the edits were saved to
    marker_blocked_state_path and the write paths are back at ``start_head``,
    or (the route's D6_DIRTY cause, reason) when the settle was not done.
    The conditions are settle_codex_blocked's: only ``run_ended`` exactly True
    lets anything be touched, a moved HEAD is never put back, and paths
    outside ``write_paths`` are never read or written. Never raises.
    """
    entry = MARKER_BLOCKED_ROUTES.get(route) if type(route) is str else None
    if entry is None:
        return None
    directory_name, saved_cause, dirty_cause = entry
    return _settle_blocked(
        store, directory_name, saved_cause, dirty_cause, task_id=task_id,
        assignment_id=assignment_id, root=root, start_head=start_head,
        write_paths=write_paths, run_ended=run_ended)
