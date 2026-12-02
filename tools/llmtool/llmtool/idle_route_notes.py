"""#1019: why an idle Developer route has no work, and when the PM is reminded.

``task idle-note`` records one note per route, only while that route is idle.
The inbox read shows the newest note of each idle route and marks which idle
routes it reminds the PM about. A reminder only: nothing here dispatches a
Worker, chooses work or grants dispatch authority.

One owner-only file under the TaskStore root holds the notes and the last
reminder time of each route. It is written atomically under its own lock. It is
not a completion event, so it is never pending and never acknowledged.

#3195: a note is refused while the route holds a Task that needs a PM action
(``idle_route_reminder.pm_needed``), with ``IDLE_NOTE_PM_NEEDED`` and each Task ID
with its step code; and with ``IDLE_NOTE_PM_NEEDED_UNREADABLE`` when that reading
cannot be made. Unattributed Tasks belong to no route and never block. No step
list is kept here.

A note is valid only while all of these hold:

- its route is idle (idle_route_reminder);
- the route's finished-run identity equals the one recorded with the note, so
  any newer run invalidates it; an unreadable identity never matches;
- it is less than 30 minutes old.

An idle route without a valid note is due for a reminder unless it was reminded
in the last 30 minutes. A route with a stale run (``stale_runs`` of
idle_route_reminder) is due under the same limit, because the PM must close that
record; no note silences it, and none can be recorded for it, as it is not idle.
Only ``remind`` (the inbox read) records a reminder; ``pending`` writes nothing.
Here time is used only for those two 30-minute bounds.

A reminder time after the clock (the clock was set back) is within the limit.
``remind`` moves it back to the current time without reminding, so it holds the
route for no longer than 30 minutes from that read.

An unreadable or unwritable file fails closed: no route is reported idle, the
view carries a fixed ``error_code`` and no reminder is due.
"""

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

from . import idle_route_reminder
from .errors import LLMToolError
from .task_store import TaskStore
from .test_output_excerpts import _emitted_sensitive

NOTE_KINDS = ('NO_ELIGIBLE_WORK', 'WAITING_DEPENDENCY', 'WAITING_AUTHORIZATION',
              'WAITING_MERGE_WINDOW')
NOTES_NAME = '.idle-route-notes.json'
NOTES_LOCK_NAME = '.idle-route-notes.lock'
NOTES_UNREADABLE = 'IDLE_ROUTE_NOTES_UNREADABLE'
NOTES_UNWRITABLE = 'IDLE_ROUTE_NOTES_UNWRITABLE'
# #3195: the route holds Tasks that need a PM action / that reading cannot be made.
PM_NEEDED_CODE = 'IDLE_NOTE_PM_NEEDED'
PM_NEEDED_UNREADABLE_CODE = 'IDLE_NOTE_PM_NEEDED_UNREADABLE'
_STEP_CODE = re.compile(r'[A-Z][A-Z0-9_]{0,63}')
NOTE_VALID_FOR = timedelta(minutes=30)
REMIND_EVERY = timedelta(minutes=30)
MAX_REASON_CHARS = 500
MAX_NOTES_BYTES = 64 * 1024
_SCHEMA_VERSION = 1
_SIDECAR_CODE = 'IDLE_ROUTE_NOTES'
_UTC_SECONDS = '%Y-%m-%dT%H:%M:%SZ'
_REFERENCE = re.compile(r'(?:PR )?#[1-9][0-9]{0,9}')
_RUN = re.compile(r'[0-9a-f]{64}')
_NOTE_FIELDS = frozenset(('kind', 'reason', 'reference', 'run', 'noted_at'))


class IdleNoteRefused(LLMToolError):
    """An idle note was refused; ``idle_note_code`` says why.

    ``idle_note_tasks`` is a list of ``{'task_id', 'step'}`` entries, set only
    for ``PM_NEEDED_CODE``.
    """

    def __init__(self, code, tasks=None):
        super().__init__('idle route note refused; details omitted')
        self.idle_note_code = code
        self.idle_note_tasks = tasks


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _parse(stamp):
    return datetime.strptime(stamp, _UTC_SECONDS).replace(tzinfo=timezone.utc)


def _recent(stamp, now, bound):
    """True when ``stamp`` is less than ``bound`` old; a future stamp is not."""
    return timedelta(0) <= now - _parse(stamp) < bound


def _limited(stamp, now):
    """True while a reminder at ``stamp`` blocks the next one; a future stamp does."""
    return stamp is not None and now - _parse(stamp) < REMIND_EVERY


def _ahead(data, now):
    """The routes whose reminder time is after ``now``."""
    return [route for route, stamp in data['reminders'].items() if _parse(stamp) > now]


def _valid_reason(reason):
    return (type(reason) is str and 0 < len(reason) <= MAX_REASON_CHARS and
            reason.isprintable() and bool(reason.strip()))


def _valid_reference(reference):
    return reference is None or (type(reference) is str and
                                 _REFERENCE.fullmatch(reference) is not None)


def _check_file(value):
    """Raise unless ``value`` is exactly a notes file."""
    if (type(value) is not dict or
            set(value) != {'schema_version', 'notes', 'reminders'} or
            type(value['schema_version']) is not int or
            value['schema_version'] != _SCHEMA_VERSION or
            type(value['notes']) is not dict or type(value['reminders']) is not dict):
        raise ValueError('invalid idle note file')
    routes = idle_route_reminder.DEVELOPER_ROUTES
    for route, note in value['notes'].items():
        if (route not in routes or type(note) is not dict or set(note) != _NOTE_FIELDS or
                note['kind'] not in NOTE_KINDS or not _valid_reason(note['reason']) or
                not _valid_reference(note['reference']) or
                not (note['run'] is None or
                     type(note['run']) is str and _RUN.fullmatch(note['run']))):
            raise ValueError('invalid idle note')
        _parse(note['noted_at'])
    for route, stamp in value['reminders'].items():
        if route not in routes:
            raise ValueError('invalid idle reminder')
        _parse(stamp)


def _read_at(store, directory):
    value = store._read_sidecar_at(directory, NOTES_NAME, max_bytes=MAX_NOTES_BYTES,
                                   code=_SIDECAR_CODE)
    if value is None:
        return {'schema_version': _SCHEMA_VERSION, 'notes': {}, 'reminders': {}}
    _check_file(value)
    return value


def _load(store):
    """The stored notes and reminders; creates nothing."""
    directory = store._dirfd(create=False)
    if directory is None:
        return {'schema_version': _SCHEMA_VERSION, 'notes': {}, 'reminders': {}}
    lock_fd = None
    try:
        lock_fd = store._read_lock_sidecar(directory, NOTES_LOCK_NAME, code=_SIDECAR_CODE)
        return _read_at(store, directory)
    finally:
        store._unlock_sidecar(lock_fd)
        os.close(directory)


def _update(store, change):
    """Run ``change(data)`` under the exclusive lock; write ``data`` when it returns True."""
    directory = store._dirfd()
    lock_fd = None
    try:
        lock_fd = store._lock_sidecar(directory, NOTES_LOCK_NAME, exclusive=True,
                                      code=_SIDECAR_CODE)
        data = _read_at(store, directory)
        if change(data):
            _check_file(data)
            raw = json.dumps(data, ensure_ascii=True, sort_keys=True,
                             separators=(',', ':')).encode('ascii') + b'\n'
            if len(raw) > MAX_NOTES_BYTES:
                raise ValueError('idle note file is too large')
            store._write_sidecar_at(directory, NOTES_NAME, raw, code=_SIDECAR_CODE)
    finally:
        store._unlock_sidecar(lock_fd)
        os.close(directory)


def _task_steps(store, task_ids):
    """``[{'task_id', 'step'}]`` for each Task ID, from the child A step reading.

    The step is ``idle_route_reminder.task_step`` of the stored record; a record
    or step that cannot be read is ``STEP_RECORD_UNREADABLE``. Only a fixed-shape
    step code is returned. Nothing is written.
    """
    unreadable = idle_route_reminder.STEP_RECORD_UNREADABLE
    directory = None
    try:
        directory = store._dirfd(create=False)
    except Exception:
        directory = None
    try:
        def read_child(task_id):
            if (directory is None or type(task_id) is not str or
                    idle_route_reminder._HEX32.fullmatch(task_id) is None):
                raise ValueError('repair Task ID is not readable')
            return store._read_at(directory, task_id, validate=False)

        entries = []
        for task_id in task_ids:
            try:
                step = idle_route_reminder.task_step(read_child(task_id), read_child)
            except Exception:
                step = unreadable
            if type(step) is not str or _STEP_CODE.fullmatch(step) is None:
                step = unreadable
            entries.append({'task_id': task_id, 'step': step})
        return entries
    finally:
        if directory is not None:
            os.close(directory)


def _refuse_pm_needed(store, route):
    """Refuse when ``route`` holds a Task that needs the PM, or that cannot be read.

    Uses the scan ``observe_runs`` just took. Tasks under ``UNATTRIBUTED`` belong
    to no route and never block.
    """
    try:
        needs = idle_route_reminder.pm_needed(store)
    except Exception:
        needs = None
    if needs is None:
        raise IdleNoteRefused(PM_NEEDED_UNREADABLE_CODE)
    task_ids = needs.get(route)
    if task_ids:
        raise IdleNoteRefused(PM_NEEDED_CODE, _task_steps(store, task_ids))


def record(store, *, route, kind, reason, reference=None):
    """Replace an idle route's note, bound to the route's current finished runs.

    A route that is busy, excused, not allowed or unknown is refused: no run
    need end before it becomes idle, so its note would still be valid then.
    A route that holds a Task needing a PM action (#3195, ``pm_needed``) is
    refused too, and so is any doubt about that reading: it is not idle by
    choice. Nothing is written for a refusal.
    """
    if route not in idle_route_reminder.DEVELOPER_ROUTES:
        raise IdleNoteRefused('IDLE_NOTE_ROUTE_INVALID')
    if kind not in NOTE_KINDS:
        raise IdleNoteRefused('IDLE_NOTE_KIND_INVALID')
    if not _valid_reason(reason):
        raise IdleNoteRefused('IDLE_NOTE_REASON_INVALID')
    if _emitted_sensitive(reason):
        raise IdleNoteRefused('IDLE_NOTE_REASON_SENSITIVE')
    if not _valid_reference(reference):
        raise IdleNoteRefused('IDLE_NOTE_REFERENCE_INVALID')
    # Read before the note is written: a run that ends later invalidates it.
    view, runs = idle_route_reminder.observe_runs(store)
    if route not in runs:
        raise IdleNoteRefused('IDLE_NOTE_RUN_UNREADABLE')
    if route not in view['idle']:
        raise IdleNoteRefused('IDLE_NOTE_ROUTE_NOT_IDLE')
    _refuse_pm_needed(store, route)
    note = {'kind': kind, 'reason': reason, 'reference': reference, 'run': runs[route]}

    def change(data):
        note['noted_at'] = _now().strftime(_UTC_SECONDS)
        data['notes'][route] = note
        return True

    try:
        _update(store, change)
    except (TypeError, ValueError):
        raise IdleNoteRefused(NOTES_UNREADABLE) from None
    return {'worker': route, 'kind': kind, 'reason': reason, 'reference': reference,
            'noted_at': note['noted_at']}


def _evaluate(view, runs, data, now):
    """(newest note of each idle route, idle or stale routes due for a reminder)."""
    notes, due = [], []
    for route in view['idle']:
        note = data['notes'].get(route)
        valid = False
        if note is not None:
            valid = (route in runs and runs[route] == note['run'] and
                     _recent(note['noted_at'], now, NOTE_VALID_FOR))
            notes.append({'worker': route, 'kind': note['kind'], 'reason': note['reason'],
                          'reference': note['reference'], 'noted_at': note['noted_at'],
                          'valid': valid})
        if not valid and not _limited(data['reminders'].get(route), now):
            due.append(route)
    # A stale route is not idle, so no stored note is read for it.
    due.extend(item['worker'] for item in view.get('stale_runs', [])
               if not _limited(data['reminders'].get(item['worker']), now))
    return notes, sorted(due)


def _doubt(view, code):
    """The view when the notes cannot be used: an idle route becomes unknown."""
    doubt = {'idle': [], 'excused': view['excused'],
             'unknown': sorted(view['unknown'] + view['idle']), 'error_code': code}
    if 'stale_runs' in view:
        doubt['stale_runs'] = view['stale_runs']
    return doubt


def pending(store, *, unreadable_records=False, rescan=False):
    """(route view, notes, due routes) without writing anything.

    The arguments are those of ``idle_route_reminder.observe``; by default the
    last record scan is reused, for a caller that knows the store is unchanged.
    """
    return _look(store, unreadable_records, rescan)[:3]


def _look(store, unreadable_records, rescan):
    """``pending``, and whether a stored reminder time is after the clock."""
    view, runs = idle_route_reminder.observe_runs(
        store, unreadable_records=unreadable_records, rescan=rescan)
    if 'error_code' in view:
        return view, [], [], False
    try:
        data, now = _load(store), _now()
        notes, due = _evaluate(view, runs, data, now)
        ahead = bool(_ahead(data, now))
    except Exception:
        return _doubt(view, NOTES_UNREADABLE), [], [], False
    return view, notes, due, ahead


def remind(store, *, unreadable_records=False):
    """``pending`` for the inbox read: record a reminder for every due route.

    A route is returned as due only after its reminder time is stored, so a
    failed write never wakes a wait. A reminder time after the clock is moved
    back to now; that alone reminds nobody.
    """
    view, notes, due, ahead = _look(store, unreadable_records, True)
    if not due and not ahead:
        return view, notes, due
    result = []

    def change(data):
        # Read again under the lock: another read may have reminded already, and
        # a note stored by now was bound to runs no newer than this scan.
        current, runs = idle_route_reminder.observe_runs(
            store, unreadable_records=unreadable_records)
        now = _now()
        found, routes = ([], []) if 'error_code' in current else _evaluate(
            current, runs, data, now)
        result.append((current, found, routes))
        # A route with a future time is never due, so the two lists are disjoint.
        stamped = routes + _ahead(data, now)
        for route in stamped:
            data['reminders'][route] = now.strftime(_UTC_SECONDS)
        return bool(stamped)

    try:
        _update(store, change)
    except Exception:
        return _doubt(view, NOTES_UNWRITABLE), [], []
    return result[0]


def add_idle_note_parser(task_actions):
    """Register ``task idle-note``."""
    parser = task_actions.add_parser(
        'idle-note', help='Record why an idle Developer route has no work')
    parser.add_argument('--route', required=True,
                        help='one of: ' + ', '.join(idle_route_reminder.DEVELOPER_ROUTES))
    parser.add_argument('--kind', required=True, help='one of: ' + ', '.join(NOTE_KINDS))
    parser.add_argument('--reason', required=True,
                        help='printable text, at most %d characters' % MAX_REASON_CHARS)
    parser.add_argument('--ref', dest='reference', help="optional '#N' or 'PR #N'")
    return parser


def run_idle_note(args, store=None, stdout=None):
    """Print the stored note, or a fixed refusal code with exit code 1."""
    stdout = sys.stdout if stdout is None else stdout
    try:
        result = record(TaskStore() if store is None else store, route=args.route,
                        kind=args.kind, reason=args.reason, reference=args.reference)
        code = 0
    except LLMToolError as exc:
        result = {'code': (getattr(exc, 'idle_note_code', None) or
                           getattr(exc, 'task_store_error_code', None) or
                           'IDLE_NOTE_UNAVAILABLE')}
        code = 1
        tasks = getattr(exc, 'idle_note_tasks', None)
        if tasks:
            result['tasks'] = tasks
    print(json.dumps(result, ensure_ascii=True, sort_keys=True), file=stdout)
    return code
