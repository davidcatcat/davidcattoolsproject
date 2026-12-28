"""Best-effort metadata index for read-only Task status listings."""

import fcntl
import hashlib
import json
import os
import stat
import time
import uuid
from pathlib import Path


_INDEX_NAME = 'task-status-index.json'
# Upper bound for the index file. The 8904-Task store has about 6.5 million
# bytes of content with its list data, so ten times that store is about 65
# million bytes; 128 MiB leaves room for that with margin.
_MAX_INDEX_BYTES = 128 * 1024 * 1024
_SCHEMA_VERSION = 1
# A full rebuild can take minutes on a large store (Issue 4120). The wait for a
# rebuild lock is longer than that observation, yet bounded: a rebuilder that
# stays alive but stalls must not block a call without end.
_REBUILD_LOCK_TIMEOUT_SECONDS = 900.0
_REBUILD_LOCK_POLL_SECONDS = 0.5
_BASE_KEYS = frozenset({'stat', 'readable', 'created_at', 'pm_session_id'})
EXTRA_KEY = 'fingerprint_modules'
_INDEX_KEYS = frozenset({'schema_version', 'fingerprint', 'entries'})
INBOX_NONE = 'NONE'
INBOX_IDLE = 'IDLE'
INBOX_PENDING = 'PENDING'
_INBOX_STATES = frozenset({INBOX_NONE, INBOX_IDLE, INBOX_PENDING})
_OPTIONAL_KEYS = frozenset({'tui', 'inbox'})
# Optional 'tui' projection of a readable record: the chat TUI's Task list row and its
# newest events, so the list and events views need no per-record TaskStore.get.
TUI_EVENT_LIMIT = 3     # newest events kept per Task
TUI_TEXT_LIMIT = 200    # characters kept per event text
_TUI_KEYS = frozenset({'updated_at', 'stage', 'name', 'executor', 'prs', 'owner',
                       'terminal', 'events', 'event_count'})


def validator_fingerprint(kept=None):
    """Hash the names and contents of the Python modules used by this index."""
    from .task_index_fingerprint import validator_fingerprint as _compute_fingerprint
    if kept is None:
        return _compute_fingerprint()
    return _compute_fingerprint(kept=kept)


def _fingerprint_using(extra):
    """The current fingerprint, using an index extra part when supplied.

    A replaced validator function takes precedence and its value is used as is.
    """
    if extra is None:
        return validator_fingerprint()
    try:
        return validator_fingerprint(extra)
    except TypeError:
        # A test replacement that takes no argument still supplies the value.
        return validator_fingerprint()


def _current_hint(fingerprint):
    """The index extra part for the package behind ``fingerprint``, or None."""
    try:
        from .task_index_fingerprint import index_hint
        return index_hint(fingerprint=fingerprint)
    except Exception:
        return None


def _extra_matches(extra, hint):
    """True when the stored extra part already equals the current hint."""
    if type(extra) is not dict or type(hint) is not dict:
        return False
    if extra.get('hash') != hint.get('hash'):
        return False
    modules, expected = extra.get('modules'), hint.get('modules')
    if type(modules) is not list or type(expected) not in (list, tuple):
        return False
    if any(type(name) is not str for name in modules):
        return False
    return sorted(modules) == sorted(expected)


def _stat_key(path):
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise OSError('task record is not a regular file')
    return (info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _valid_tui(value):
    """The optional TUI projection: exact keys and JSON types only."""
    if type(value) is not dict or set(value) != _TUI_KEYS:
        return False
    if (not (value['updated_at'] is None or type(value['updated_at']) is str) or
            type(value['stage']) is not str or type(value['name']) is not str or
            not (value['executor'] is None or type(value['executor']) is str) or
            type(value['prs']) is not list or
            any(type(number) is not int for number in value['prs']) or
            type(value['owner']) is not bool or type(value['terminal']) is not bool or
            type(value['events']) is not list or
            len(value['events']) > TUI_EVENT_LIMIT or
            type(value['event_count']) is not int or
            value['event_count'] < len(value['events'])):
        return False
    for event in value['events']:
        if (type(event) is not list or len(event) != 4 or
                not (event[0] is None or type(event[0]) is str) or
                type(event[1]) is not str or type(event[2]) is not str or
                len(event[2]) > TUI_TEXT_LIMIT or type(event[3]) is not bool):
            return False
    return True


def _valid_entry(task_id, value):
    if type(value) is not dict:
        return False
    keys = set(value)
    if not _BASE_KEYS <= keys or not keys <= (_BASE_KEYS | _OPTIONAL_KEYS):
        return False
    key = value['stat']
    if (type(key) is not list or len(key) != 5 or
            any(type(part) is not int for part in key) or
            type(value['readable']) is not bool):
        return False
    if value['readable']:
        return (type(value['created_at']) is str and
                (value['pm_session_id'] is None or
                 type(value['pm_session_id']) is str) and
                ('tui' not in value or _valid_tui(value['tui'])) and
                ('inbox' not in value or value['inbox'] in _INBOX_STATES))
    return ('tui' not in value and 'inbox' not in value and
            value['created_at'] is None and value['pm_session_id'] is None)


def _tui_summary(record):
    """The TUI projection of one record, or None when it cannot be built."""
    try:
        from .chat_tui_status import index_summary
        summary = index_summary(record)
    except Exception:
        return None
    return summary if _valid_tui(summary) else None


def _inbox_summary(record):
    """The inbox projection of one readable record, or None when it cannot be built."""
    try:
        from .active_pm_inbox import _handoff_event
        from .task_submission_cli import _active_pm_handoff, _active_pm_runtime

        if not _active_pm_runtime(record):
            return INBOX_NONE
        events = record.get('completion_events', [])
        if any(event.get('state') != 'ACKED' for event in events):
            return INBOX_PENDING
        handoff = _active_pm_handoff(record)
        if handoff is not None:
            event_id = _handoff_event(record, handoff)['event_id']
            tombstones = record.get('completion_event_tombstones', [])
            if not any(event.get('event_id') == event_id for event in events + tombstones):
                return INBOX_PENDING
        if events or record.get('completion_event_tombstones'):
            return INBOX_IDLE
        return INBOX_NONE
    except Exception:
        return None


def _index_path(store):
    """The index path beside a private TaskStore root, else None. Only stats paths."""
    root = Path(store.root)
    if not root.is_absolute():
        return None
    root_info = os.stat(root, follow_symlinks=False)
    parent_info = os.stat(root.parent, follow_symlinks=False)
    if (not stat.S_ISDIR(root_info.st_mode) or
            root_info.st_uid != os.getuid() or
            stat.S_IMODE(root_info.st_mode) != 0o700 or
            not stat.S_ISDIR(parent_info.st_mode) or
            parent_info.st_uid != os.getuid() or
            parent_info.st_mode & 0o022):
        return None
    return root.parent / _INDEX_NAME


class _RebuildLock:
    """An exclusive advisory lock, released by closing the held directory."""

    def __init__(self, descriptor):
        self._descriptor = descriptor

    def release(self):
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is None:
            return
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(descriptor)
        except OSError:
            pass


def _acquire_rebuild_lock(directory):
    """The lock guarding a full index rebuild, or None when it cannot be held.

    The lock is the index's own private directory: no lock file is created, and
    the kernel drops the lock if the rebuilding process ends. None is a normal
    answer; every caller then reads the store by itself as before.

    The wait is bounded: when a live rebuilder holds the lock past
    ``_REBUILD_LOCK_TIMEOUT_SECONDS``, None is returned and the caller scans
    the store itself instead of waiting without end.
    """
    try:
        flags = (os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) |
                 getattr(os, 'O_NOFOLLOW', 0))
        descriptor = os.open(Path(directory), flags)
    except Exception:
        return None
    try:
        deadline = time.monotonic() + _REBUILD_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(_REBUILD_LOCK_POLL_SECONDS)
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        return None
    return _RebuildLock(descriptor)


def _read_index(path):
    """Read and parse the raw index JSON; (data, None) or (None, reason)."""
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None, 'missing'
    except Exception:
        return None, 'unreadable'
    try:
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or
                info.st_size > _MAX_INDEX_BYTES):
            return None, 'unreadable'
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        return None, 'missing'
    except Exception:
        return None, 'unreadable'
    try:
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.getuid() or
                stat.S_IMODE(opened.st_mode) != 0o600 or
                opened.st_size > _MAX_INDEX_BYTES):
            return None, 'unreadable'
        with os.fdopen(descriptor, 'rb', closefd=False) as stream:
            raw = stream.read(_MAX_INDEX_BYTES + 1)
    except Exception:
        return None, 'unreadable'
    finally:
        os.close(descriptor)
    if len(raw) > _MAX_INDEX_BYTES:
        return None, 'unreadable'
    try:
        data = json.loads(raw.decode('utf-8'))
    except Exception:
        return None, 'unreadable'
    return data, None


def _valid_index_shape(data):
    """Base keys, allowed optional extra key and JSON container types."""
    return (type(data) is dict and
            _INDEX_KEYS <= set(data) <= (_INDEX_KEYS | {EXTRA_KEY}) and
            type(data['schema_version']) is int and
            type(data['entries']) is dict)


def _extra_from_data(data):
    """The optional extra part when well formed, else None (ignored)."""
    value = data.get(EXTRA_KEY)
    if type(value) is not dict or set(value) != {'hash', 'modules'}:
        return None
    if type(value['hash']) is not str or type(value['modules']) is not list:
        return None
    return value


def _load_with_hint(path):
    """(data, extra, None) or (None, None, reason) for one index file."""
    data, reason = _read_index(path)
    if data is None:
        return None, None, reason
    if not _valid_index_shape(data):
        return None, None, 'unreadable'
    return data, _extra_from_data(data), None


def _entries_from_data(data, fingerprint):
    """(entries, None) or (None, reason) after the fingerprint is checked."""
    if (data['schema_version'] != _SCHEMA_VERSION or
            data['fingerprint'] != fingerprint):
        return None, 'stale'
    entries = data['entries']
    if any(type(task_id) is not str or not _valid_entry(task_id, value)
           for task_id, value in entries.items()):
        return None, 'unreadable'
    return entries, None


def _load(path, fingerprint):
    """(entries, None) or (None, reason); reason is missing, unreadable or stale."""
    data, reason = _read_index(path)
    if data is None:
        return None, reason
    if not _valid_index_shape(data):
        return None, 'unreadable'
    return _entries_from_data(data, fingerprint)


def display_entries(store):
    """Read-only index read for display: (entries, None) or (None, reason).

    reason: unavailable (store root not private or not found), missing, unreadable or
    stale (schema or validator fingerprint differs). Never writes, creates or repairs.
    """
    try:
        path = _index_path(store)
        if path is None:
            return None, 'unavailable'
        data, extra, reason = _load_with_hint(path)
        if data is None:
            return None, reason
        return _entries_from_data(data, _fingerprint_using(extra))
    except Exception:
        return None, 'unavailable'


def record_key(store, task_id):
    """The index stat key of one record file as a list, or None. Only stats the file."""
    try:
        return list(_stat_key(Path(store.root) / (task_id + '.json')))
    except Exception:
        return None


class TaskStatusIndex:
    """A disposable index; every failure falls back to TaskStore.get."""

    def __init__(self, store):
        self.store = store
        self.path = None
        self.fingerprint = None
        self.entries = {}
        self.enabled = False
        self.changed = False
        # Set by scan/scan_inbox; the index extra part is written after a full scan.
        self._scanned = False
        self._lock = None
        # True once a rebuild lock attempt failed: this call must scan the store
        # by itself as before, never wait a second bounded period.
        self._lock_failed = False
        try:
            path = _index_path(store)
            if path is None:
                return
            self.path = path
            try:
                data, extra, reason = _load_with_hint(path)
            except Exception:
                data, extra, reason = None, None, 'unreadable'
            self.fingerprint = _fingerprint_using(extra)
            entries = None
            if data is not None:
                try:
                    entries, reason = _entries_from_data(data, self.fingerprint)
                except Exception:
                    entries, reason = None, 'unreadable'
            if entries is None and reason in ('missing', 'stale'):
                # A full rebuild is needed: only one call may do it. A call that
                # waited here reloads the index the other call wrote.
                self._lock = _acquire_rebuild_lock(path.parent)
                if self._lock is None:
                    self._lock_failed = True
                else:
                    try:
                        reloaded, reloaded_extra, _ = _load_with_hint(path)
                        if reloaded is not None:
                            entries, _reason = _entries_from_data(
                                reloaded, self.fingerprint)
                            extra = reloaded_extra
                    except Exception:
                        entries = None
            self.entries = {} if entries is None else entries
            self.enabled = True
            if entries is not None:
                hint = _current_hint(self.fingerprint)
                if hint is not None and not _extra_matches(extra, hint):
                    self._extra_missing = True
        except Exception:
            self._release_lock()
            self.path = None
            self.entries = {}

    def _read(self):
        entries, _reason = _load(self.path, self.fingerprint)
        return {} if entries is None else entries

    def _entry_is_stale(self, task_id):
        """True unless this index entry names the record's exact current stat."""
        try:
            entry = self.entries.get(task_id)
            if type(entry) is not dict:
                return True
            key = list(_stat_key(Path(self.store.root) / (task_id + '.json')))
            return entry.get('stat') != key
        except Exception:
            return True

    def _rebuild_if_all_unusable(self, task_ids):
        """Serialize a full rebuild after a bulk rewrite of every record.

        The fingerprint can still match while every recorded stat is out of
        date. Only when no entry is usable is every record read anyway, so that
        read is done under the same lock and after reloading the written index.
        """
        if (not self.enabled or self.path is None or self._lock is not None or
                self._lock_failed):
            return
        if not task_ids or any(not self._entry_is_stale(task_id)
                               for task_id in task_ids):
            return
        self._lock = _acquire_rebuild_lock(self.path.parent)
        if self._lock is None:
            self._lock_failed = True
            return
        try:
            entries, _reason = _load(self.path, self.fingerprint)
        except Exception:
            entries = None
        if entries is not None:
            self.entries = entries

    def _save(self):
        try:
            if not self.enabled or self.path is None:
                return
            hint = _current_hint(self.fingerprint) if self._scanned else None
            payload = self._payload(self.entries, hint)
            if len(payload) > _MAX_INDEX_BYTES:
                # The extra part is optional: leave it out first and keep the
                # TUI projection within the bound.
                payload = self._payload(self.entries)
            if len(payload) > _MAX_INDEX_BYTES:
                # The TUI projection is optional too: leave it out as well.
                payload = self._payload({
                    task_id: {key: item for key, item in value.items() if key != 'tui'}
                    for task_id, value in self.entries.items()})
            if len(payload) > _MAX_INDEX_BYTES:
                payload = self._payload({
                    task_id: {key: item for key, item in value.items()
                              if key not in ('tui', 'inbox')}
                    for task_id, value in self.entries.items()})
            if len(payload) > _MAX_INDEX_BYTES:
                return
            temp_path = self.path.parent / ('.task-status-index-' + uuid.uuid4().hex)
            descriptor = None
            try:
                descriptor = os.open(
                    temp_path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                )
                os.fchmod(descriptor, 0o600)
                with os.fdopen(descriptor, 'wb') as stream:
                    descriptor = None
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_path, self.path)
            except Exception:
                pass
            finally:
                if descriptor is not None:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
        finally:
            self._release_lock()

    def _release_lock(self):
        lock, self._lock = getattr(self, '_lock', None), None
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass

    def __del__(self):
        try:
            self._release_lock()
        except Exception:
            pass

    def _payload(self, entries, hint=None):
        data = {
            'schema_version': _SCHEMA_VERSION,
            'fingerprint': self.fingerprint,
            'entries': entries,
        }
        if hint is not None:
            data[EXTRA_KEY] = {
                'hash': hint['hash'],
                'modules': list(hint['modules']),
            }
        return json.dumps(data, sort_keys=True, separators=(',', ':')).encode('utf-8')

    def flush(self):
        """Persist refreshed entries once after the status selection."""
        try:
            if getattr(self, 'changed', False):
                self._save()
            elif getattr(self, '_extra_missing', False) and self._scanned:
                hint = _current_hint(self.fingerprint)
                if hint is not None:
                    try:
                        if len(self._payload(self.entries, hint)) <= _MAX_INDEX_BYTES:
                            self._save()
                    except Exception:
                        pass
        finally:
            self._release_lock()

    def _record_entry(self, task_id, key, record):
        entry = {
            'stat': list(key),
            'readable': True,
            'created_at': record.get('created_at', ''),
            'pm_session_id': record.get('pm_session_id'),
        }
        summary = _tui_summary(record)
        if summary is not None:
            entry['tui'] = summary
        inbox = _inbox_summary(record)
        if inbox is not None:
            entry['inbox'] = inbox
        if self.entries.get(task_id) != entry:
            self.entries[task_id] = entry
            self.changed = True

    def remember_full_scan(self, task_id):
        """Read one record and cache it only if its metadata stayed stable."""
        path = self.store.root / (task_id + '.json')
        before_key = None
        try:
            before_key = _stat_key(path)
        except Exception:
            if self.enabled:
                self.entries.pop(task_id, None)
                self.changed = True
        try:
            record = self.store.get(task_id)
        except Exception:
            try:
                after_key = _stat_key(path)
            except Exception:
                after_key = None
            if self.enabled:
                if before_key == after_key:
                    self._unreadable_entry(task_id, before_key)
                else:
                    self.entries.pop(task_id, None)
                    self.changed = True
            return None, False
        try:
            after_key = _stat_key(path)
        except Exception:
            after_key = None
        if self.enabled:
            if before_key is not None and before_key == after_key:
                self._record_entry(task_id, after_key, record)
            else:
                self.entries.pop(task_id, None)
                self.changed = True
        return record, True

    def _unreadable_entry(self, task_id, key):
        if key is None:
            if self.entries.pop(task_id, None) is not None:
                self.changed = True
            return
        entry = {
            'stat': list(key), 'readable': False,
            'created_at': None, 'pm_session_id': None,
        }
        if self.entries.get(task_id) != entry:
            self.entries[task_id] = entry
            self.changed = True

    def scan_inbox(self, task_ids, session_key, *, include_idle=False):
        """Return (records, unreadable) for ``session_key``, failing closed on any doubt."""
        from .errors import LLMToolError

        task_ids = list(task_ids)
        self._scanned = True
        self._rebuild_if_all_unusable(task_ids)
        records = []
        unreadable = 0
        root = self.store.root
        for task_id in task_ids:
            path = os.path.join(root, task_id + '.json')
            key = None
            entry = None
            try:
                key = _stat_key(path)
            except Exception:
                pass
            if self.enabled and key is not None:
                candidate = self.entries.get(task_id)
                if candidate is not None and candidate['stat'] == list(key):
                    entry = candidate
            if entry is not None:
                if not entry['readable']:
                    unreadable += 1
                    continue
                if entry['pm_session_id'] != session_key:
                    continue
                inbox_state = entry.get('inbox')
                if inbox_state == INBOX_NONE:
                    continue
                if inbox_state == INBOX_IDLE and not include_idle:
                    continue
                try:
                    record, _ = self.reread(task_id)
                except LLMToolError:
                    unreadable += 1
                    continue
                if record.get('pm_session_id') == session_key:
                    records.append(record)
                continue
            before_key = key
            try:
                record = self.store.get(task_id)
            except LLMToolError:
                unreadable += 1
                try:
                    after_key = _stat_key(path)
                except Exception:
                    after_key = None
                if self.enabled:
                    if before_key == after_key:
                        self._unreadable_entry(task_id, before_key)
                    elif self.entries.pop(task_id, None) is not None:
                        self.changed = True
                continue
            try:
                after_key = _stat_key(path)
            except Exception:
                after_key = None
            if self.enabled:
                if before_key is not None and before_key == after_key:
                    self._record_entry(task_id, after_key, record)
                elif self.entries.pop(task_id, None) is not None:
                    self.changed = True
            if record.get('pm_session_id') == session_key:
                records.append(record)
        return records, unreadable

    def scan(self, task_ids):
        """Return metadata rows and the number of known unreadable records."""
        task_ids = list(task_ids)
        self._scanned = True
        self._rebuild_if_all_unusable(task_ids)
        rows = []
        unreadable = 0
        for task_id in task_ids:
            path = self.store.root / (task_id + '.json')
            key = None
            entry = None
            try:
                key = _stat_key(path)
            except Exception:
                pass
            if self.enabled:
                try:
                    candidate = self.entries.get(task_id)
                    if candidate is not None and candidate['stat'] == list(key):
                        entry = candidate
                except Exception:
                    pass
            if entry is not None:
                if entry['readable']:
                    rows.append((task_id, entry['created_at'], entry['pm_session_id']))
                else:
                    unreadable += 1
                continue
            before_key = key
            try:
                record = self.store.get(task_id)
            except Exception:
                unreadable += 1
                try:
                    after_key = _stat_key(path)
                except Exception:
                    after_key = None
                if self.enabled:
                    if before_key == after_key:
                        self._unreadable_entry(task_id, before_key)
                    else:
                        self.entries.pop(task_id, None)
                        self.changed = True
                continue
            try:
                after_key = _stat_key(path)
            except Exception:
                after_key = None
            if self.enabled:
                if before_key is not None and before_key == after_key:
                    self._record_entry(task_id, after_key, record)
                else:
                    self.entries.pop(task_id, None)
                    self.changed = True
            rows.append((task_id, record.get('created_at', ''), record.get('pm_session_id')))
        return rows, unreadable

    def reread(self, task_id):
        """Revalidate a printed record and report metadata disagreement."""
        previous = self.entries.get(task_id) if self.enabled else None
        path = self.store.root / (task_id + '.json')
        try:
            before_key = _stat_key(path)
        except Exception:
            before_key = None
        try:
            record = self.store.get(task_id)
        except Exception:
            try:
                after_key = _stat_key(path)
            except Exception:
                after_key = None
            if self.enabled and before_key != after_key:
                self.entries.pop(task_id, None)
                self.changed = True
            raise
        try:
            after_key = _stat_key(path)
        except Exception:
            after_key = None
        changed = (previous is not None and previous['readable'] and
                   (record.get('created_at', '') != previous['created_at'] or
                    record.get('pm_session_id') != previous['pm_session_id']))
        if self.enabled:
            if before_key is not None and before_key == after_key:
                self._record_entry(task_id, after_key, record)
            else:
                self.entries.pop(task_id, None)
                self.changed = True
        return record, changed

    def discard(self):
        self.entries = {}
        self.enabled = False
        self._release_lock()

