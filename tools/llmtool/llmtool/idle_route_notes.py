"""#1019: why an idle Developer route has no work, and when the PM was reminded.

One owner-only sidecar in the Task store root, replaced atomically, holds for
each route the newest idle note (``task idle-note``) and the time ``task inbox
--wait`` last reminded the PM about it. It is not a completion event: nothing
here is pending or acknowledged, chooses work, dispatches a Worker or grants
dispatch authority. Peek never reads or writes it.

A note is valid for less than ``WINDOW`` after it was written, and only when it
was written after the route became idle. It is never valid when the route was not
seen idle as it was written (not idle, or unknown, including any Task that fails
the full record check the inbox read applies). It stops being valid for good when
an inbox read later sees the route not idle. It is also not valid when a
Developer run of the route was created after it, so a run that no inbox read saw
still counts. A pause, quota failure or assignment that starts and ends between
two inbox reads is not seen.

An inbox wait reminds about an idle route without a valid note at most once per
``WINDOW``, across every PM session of the store.

A file that cannot be read or written fails closed with ``UNREADABLE``: no route
is reported idle, nothing wakes the PM and the file is not overwritten.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import idle_route_reminder
from .errors import LLMToolError

NAME = '.idle-route-notes.json'
LOCK_NAME = '.idle-route-notes.lock'
UNREADABLE = 'IDLE_ROUTES_NOTES_UNREADABLE'
WORKER_INVALID = 'IDLE_NOTE_WORKER_INVALID'
KIND_INVALID = 'IDLE_NOTE_KIND_INVALID'
REASON_INVALID = 'IDLE_NOTE_REASON_INVALID'
REF_INVALID = 'IDLE_NOTE_REF_INVALID'
KINDS = ('NO_ELIGIBLE_WORK', 'WAITING_DEPENDENCY', 'WAITING_AUTHORIZATION',
         'WAITING_MERGE_WINDOW')
# How long a note stays valid, and the least time between two reminders of a route.
WINDOW = timedelta(minutes=30)
REASON_MAX_CHARS = 200
_MAX_BYTES = 32 * 1024
_SCHEMA_VERSION = 1
_REF = re.compile(r'(?:PR )?#[1-9][0-9]{0,9}')
_UTC_SECONDS = '%Y-%m-%dT%H:%M:%SZ'
_NOTE_KEYS = frozenset(('kind', 'reason', 'written_at', 'superseded'))


def _utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _parse(stamp):
    return datetime.strptime(stamp, _UTC_SECONDS).replace(tzinfo=timezone.utc)


def _refusal(code):
    error = LLMToolError(code)
    error.task_store_error_code = code
    return error


def _reason_ok(value):
    return (type(value) is str and len(value) <= REASON_MAX_CHARS and
            bool(value.strip()) and value.isprintable())


def _ref_ok(value):
    return type(value) is str and _REF.fullmatch(value) is not None


def _check(condition):
    if not condition:
        raise ValueError('invalid idle route notes')


def _validated(record):
    """The per-route entries of a stored record; raises on any other shape."""
    _check(type(record) is dict and set(record) == {'schema_version', 'routes'})
    _check(record['schema_version'] == _SCHEMA_VERSION and type(record['routes']) is dict)
    for route, entry in record['routes'].items():
        _check(route in idle_route_reminder.DEVELOPER_ROUTES)
        _check(type(entry) is dict and set(entry) <= {'note', 'reminded_at'})
        if 'reminded_at' in entry:
            _parse(entry['reminded_at'])
        if 'note' in entry:
            note = entry['note']
            _check(type(note) is dict and _NOTE_KEYS <= set(note) <= _NOTE_KEYS | {'ref'})
            _check(note['kind'] in KINDS and _reason_ok(note['reason']))
            _check(type(note['superseded']) is bool)
            _check('ref' not in note or _ref_ok(note['ref']))
            _parse(note['written_at'])
    return record['routes']


def _read_at(store, directory):
    record = store._read_sidecar_at(directory, NAME, max_bytes=_MAX_BYTES,
                                    code='IDLE_NOTES')
    return {} if record is None else _validated(record)


def _load(store):
    """The stored per-route entries; an absent root or file is empty. Writes nothing."""
    try:
        directory = store._dirfd(create=False)
        if directory is None:
            return {}
        lock_fd = None
        try:
            # None when no writer has created the lock yet.
            lock_fd = store._read_lock_sidecar(directory, LOCK_NAME, code='IDLE_NOTES')
            return _read_at(store, directory)
        finally:
            store._unlock_sidecar(lock_fd)
            os.close(directory)
    except Exception:
        raise _refusal(UNREADABLE) from None


def _update(store, change):
    """Run ``change(routes) -> (result, changed)`` under the exclusive lock."""
    try:
        directory = store._dirfd()
        lock_fd = None
        try:
            lock_fd = store._lock_sidecar(directory, LOCK_NAME, exclusive=True,
                                          code='IDLE_NOTES')
            routes = _read_at(store, directory)
            result, changed = change(routes)
            if changed:
                record = {'schema_version': _SCHEMA_VERSION, 'routes': routes}
                _validated(record)
                raw = json.dumps(record, ensure_ascii=True, sort_keys=True,
                                 separators=(',', ':')).encode('ascii')
                _check(len(raw) <= _MAX_BYTES)
                store._write_sidecar_at(directory, NAME, raw, code='IDLE_NOTES')
            return result
        finally:
            store._unlock_sidecar(lock_fd)
            os.close(directory)
    except Exception:
        raise _refusal(UNREADABLE) from None


def _valid(note, run_started_at, now):
    if note is None or note['superseded']:
        return False
    # Both are fixed-width UTC stamps, so they order as text.
    if run_started_at is not None and run_started_at > note['written_at']:
        return False
    return timedelta(0) <= now - _parse(note['written_at']) < WINDOW


def _due(routes, idle, run_starts, now):
    """The idle routes with no valid note and no reminder inside the window."""
    due = []
    for route in idle:
        entry = routes.get(route, {})
        if _valid(entry.get('note'), run_starts.get(route), now):
            continue
        reminded = entry.get('reminded_at')
        # A stamp a whole window ahead (a clock set back) must not silence a route.
        if reminded is None or abs(now - _parse(reminded)) >= WINDOW:
            due.append(route)
    return due


def _unreadable_records(store):
    """True when any Task fails the full read the inbox applies, or none can be listed."""
    try:
        for task_id in store.task_ids():
            store.get(task_id)
    except Exception:
        return True
    return False


def record(store, worker, kind, reason, ref=None):
    """Store the newest idle note of one route; a refusal writes nothing."""
    if worker not in idle_route_reminder.DEVELOPER_ROUTES:
        raise _refusal(WORKER_INVALID)
    if kind not in KINDS:
        raise _refusal(KIND_INVALID)
    if not _reason_ok(reason):
        raise _refusal(REASON_INVALID)
    if ref is not None and not _ref_ok(ref):
        raise _refusal(REF_INVALID)
    view = idle_route_reminder.observe(
        store, unreadable_records=_unreadable_records(store))
    state = ('IDLE' if worker in view['idle'] else
             'UNKNOWN' if worker in view['unknown'] else 'NOT_IDLE')
    note = {'kind': kind, 'reason': reason, 'written_at': _utc_now().strftime(_UTC_SECONDS),
            # Only a route seen idle proves the note came after it became idle.
            'superseded': state != 'IDLE'}
    if ref is not None:
        note['ref'] = ref

    def change(routes):
        routes.setdefault(worker, {})['note'] = note
        return None, True

    _update(store, change)
    result = {'worker': worker, 'route_state': state, **note}
    del result['superseded']
    return result


def _supersede(store, before, not_idle):
    """Invalidate the notes, read before the observation, of routes seen not idle."""
    targets = {}
    for route in not_idle:
        note = before.get(route, {}).get('note')
        if note is not None and not note['superseded']:
            targets[route] = note
    if not targets:
        return

    def change(routes):
        changed = False
        for route, note in targets.items():
            # A note replaced since then is newer than this observation: keep it.
            if routes.get(route, {}).get('note') == note:
                routes[route]['note'] = dict(note, superseded=True)
                changed = True
        return None, changed

    _update(store, change)


def _annotated(store, view, routes):
    """``view`` with ``notes``: the newest note of each idle route that has one."""
    run_starts = idle_route_reminder.run_starts(store)
    now = _utc_now()
    notes = {}
    for route in view['idle']:
        note = routes.get(route, {}).get('note')
        if note is not None:
            shown = {key: value for key, value in note.items() if key != 'superseded'}
            shown['valid'] = _valid(note, run_starts.get(route), now)
            notes[route] = shown
    return dict(view, notes=notes) if notes else view


def unreadable_view(view):
    """The fail-closed view: no route is idle. An earlier error code is kept."""
    return {'idle': [], 'excused': view['excused'],
            'unknown': sorted(set(view['idle']) | set(view['unknown'])),
            'error_code': view.get('error_code', UNREADABLE)}


def read_view(store, *, unreadable_records=False):
    """The route view of one inbox read; it writes only to invalidate a note."""
    try:
        before = _load(store)
    except LLMToolError:
        before = None
    view = idle_route_reminder.observe(store, unreadable_records=unreadable_records)
    if before is None:
        return unreadable_view(view)
    try:
        _supersede(store, before, idle_route_reminder.known_not_idle(view))
        return _annotated(store, view, _load(store))
    except LLMToolError:
        return unreadable_view(view)


def current_view(store):
    """What a read would show now, from the last record scan. Writes nothing."""
    view = idle_route_reminder.observe(store, rescan=False)
    try:
        return _annotated(store, view, _load(store))
    except LLMToolError:
        return unreadable_view(view)


def reminders_due(store, idle):
    """The routes of ``idle`` a wait should remind about now. Writes nothing."""
    if not idle:
        return []
    try:
        routes = _load(store)
    except LLMToolError:
        return []  # current_view reports an unreadable file.
    return _due(routes, idle, idle_route_reminder.run_starts(store), _utc_now())


def claim_reminders(store, idle):
    """Record and return the due reminders; each route at most once per window.

    The check and the write share the exclusive lock, so concurrent waits cannot
    both claim a route. Raises ``UNREADABLE`` when the claim cannot be stored.
    """
    if not idle:
        return []
    run_starts = idle_route_reminder.run_starts(store)
    if not _due(_load(store), idle, run_starts, _utc_now()):
        return []

    def change(routes):
        now = _utc_now()
        due = _due(routes, idle, run_starts, now)
        for route in due:
            routes.setdefault(route, {})['reminded_at'] = now.strftime(_UTC_SECONDS)
        return due, bool(due)

    return _update(store, change)


def add_idle_note_parser(actions):
    parser = actions.add_parser(
        'idle-note', help='Record why one idle Developer route has no work')
    parser.add_argument('worker', help='Developer route, for example claude-developer')
    parser.add_argument('--kind', required=True, help=', '.join(KINDS))
    parser.add_argument('--reason', required=True,
                        help='printable text, at most %d characters' % REASON_MAX_CHARS)
    parser.add_argument('--ref', help="optional reference written as '#N' or 'PR #N'")
    return parser


def run_idle_note(args, store=None):
    if store is None:
        from .task_store import TaskStore
        store = TaskStore()
    result = record(store, args.worker, args.kind, args.reason, args.ref)
    print(json.dumps(result, separators=(',', ':'), ensure_ascii=True))
    return 0
