"""#1019: why an idle Developer route has no work, and when the PM is reminded.

``task idle-note`` records one note per route, only while that route is idle.
The inbox read shows the newest note of each idle route and marks which idle
routes it reminds the PM about. A reminder only: nothing here dispatches a
Worker, chooses work or grants dispatch authority.

One owner-only file under the TaskStore root holds the notes and the last
reminder time of each route. It is written atomically under its own lock. It is
not a completion event, so it is never pending and never acknowledged.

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

#3195 child B. A note is also refused while the named route holds a Task that
``idle_route_reminder.pm_needed`` reports as needing the PM, because the note
would record a false idle-by-choice reason on the board. The refusal code is
``IDLE_NOTE_PM_NEEDED``; it lists each such Task with its next-step code from
``idle_route_reminder.task_step`` (the one step reading; no second list is kept
here) and records nothing. The check runs before the finished-run identities are
read, on the same scan. When the Task store cannot be scanned at all,
``pm_needed`` gives None and the refusal is ``IDLE_NOTE_PM_NEEDED_UNREADABLE``:
a note is never recorded on doubt. That refusal carries a fixed cause: the
raised error's task-store code when it has a valid one, else the exception type
name (or ``UNKNOWN_EXCEPTION``), else ``SCAN_IN_DOUBT`` when ``pm_needed`` gave
None. No exception message is printed or stored. An unattributed Task (an
unreadable record) belongs to no route, so it never blocks a note: ``record``
judges the route view and the run identities from the same scan without the
all-or-nothing rule of ``observe_runs``. The refusal still lists it, apart from
the route's own Tasks;
the inbox read is unchanged and still treats an unreadable record as doubt. A
record whose route is the named one but whose Developer state cannot be read
(for example a finished Task) is not unattributed: its run identity is missing,
so the note is refused as ``IDLE_NOTE_RUN_UNREADABLE``, as before. A route with
no PM-needed Task keeps every rule above. For this note alone, Tasks of
foreign sessions shown gone are reported separately as ignored_task_ids.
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
PM_NEEDED_REFUSED = 'IDLE_NOTE_PM_NEEDED'
PM_NEEDED_UNREADABLE = 'IDLE_NOTE_PM_NEEDED_UNREADABLE'
UNKNOWN_EXCEPTION = 'UNKNOWN_EXCEPTION'
SCAN_IN_DOUBT = 'SCAN_IN_DOUBT'
# Printed for a Task whose next step cannot be named as a fixed code.
STEP_UNRECOGNIZED = 'STEP_UNRECOGNIZED'
_STEP_CODE = re.compile(r'[A-Z][A-Z0-9_]{0,63}')
_TASK_STORE_ERROR_CODE = re.compile(r'[A-Z0-9_]{1,64}')
_EXCEPTION_TYPE = re.compile(r'[A-Za-z0-9_]{1,64}')


class IdleNoteRefused(LLMToolError):
    """An idle note was refused; ``idle_note_code`` says why.

    ``tasks`` and ``unattributed`` are set only by the PM-needed refusal: lists
    of ``{'task_id', 'step'}`` for the route's Tasks and for unattributed Tasks.
    ``idle_note_cause`` is the fixed cause of an unreadable PM-needed check.
    """

    def __init__(self, code, tasks=None, unattributed=None, cause=None):
        super().__init__('idle route note refused; details omitted')
        self.idle_note_code = code
        self.tasks = tasks
        self.unattributed = unattributed
        self.idle_note_cause = cause


def _exception_cause(exc):
    """The fixed cause of ``exc``: its store code, else its type name, else UNKNOWN_EXCEPTION."""
    try:
        code = getattr(exc, 'task_store_error_code', None)
    except Exception:
        code = None
    if type(code) is str and _TASK_STORE_ERROR_CODE.fullmatch(code) is not None:
        return code
    name = getattr(type(exc), '__name__', None)
    if type(name) is str and _EXCEPTION_TYPE.fullmatch(name) is not None:
        return name
    return UNKNOWN_EXCEPTION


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


def _step_entries(store, task_ids):
    """``[{'task_id', 'step'}]`` for these Tasks, from ``idle_route_reminder.task_step``.

    A Task whose record cannot be read or judged is listed with
    ``idle_route_reminder.STEP_RECORD_UNREADABLE``, as ``needs_pm`` counts it
    PM-needed; a step that is not a fixed code is ``STEP_UNRECOGNIZED``. Reads
    only; never raises.
    """
    steps = dict.fromkeys(task_ids, idle_route_reminder.STEP_RECORD_UNREADABLE)
    directory = None
    try:
        directory = store._dirfd(create=False)
        if directory is not None:
            def read_child(task_id):
                if type(task_id) is not str or idle_route_reminder._HEX32.fullmatch(
                        task_id) is None:
                    raise ValueError('repair Task ID is not readable')
                return store._read_at(directory, task_id, validate=False)

            for task_id in task_ids:
                try:
                    step = idle_route_reminder.task_step(
                        store._read_at(directory, task_id, validate=False), read_child)
                except Exception:
                    continue
                steps[task_id] = (step if type(step) is str and
                                  _STEP_CODE.fullmatch(step) is not None
                                  else STEP_UNRECOGNIZED)
    except Exception:
        pass
    finally:
        if directory is not None:
            os.close(directory)
    return [{'task_id': task_id, 'step': steps[task_id]} for task_id in task_ids]


def _gone_tasks(store, held, pm_session):
    """Without a known caller or readable ownership, keep the original blockers."""
    from . import pm_caller, pm_session_liveness

    try:
        caller = pm_caller.resolve_caller_session(pm_session)
        if pm_caller.fence_refusal_code(caller):
            return []
    except pm_caller.PMCallerRefused:
        return []
    groups = {}
    for task_id in held:
        try:
            record = store.get(task_id)
            owner = record.get('pm_session_id')
            if type(owner) is str and owner != caller and record.get('task_id') == task_id:
                groups.setdefault(owner, []).append(record)
        except Exception:
            continue
    return sorted(record['task_id'] for owner, records in groups.items()
                  if pm_session_liveness.session_shown_gone(owner, records)
                  for record in records)


def _refuse_pm_needed(store, route, pm_session):
    """Return IDs of gone sessions' Tasks, refusing if other blockers remain.

    The scan is taken afresh here, and ``observe_runs`` then reuses it, so the
    check and the run identities come from one read of the store.
    """
    try:
        needed = idle_route_reminder.pm_needed(store, rescan=True)
    except Exception as exc:
        raise IdleNoteRefused(PM_NEEDED_UNREADABLE,
                              cause=_exception_cause(exc)) from None
    if needed is None:
        raise IdleNoteRefused(PM_NEEDED_UNREADABLE, cause=SCAN_IN_DOUBT)
    held = needed.get(route, [])
    ignored = _gone_tasks(store, held, pm_session) if held else []
    if ignored:
        held = sorted(set(held).difference(ignored))
    if held:
        # An unattributed Task is shown, but it belongs to no route and blocks nothing.
        loose = needed.get(idle_route_reminder.UNATTRIBUTED, [])
        entries = _step_entries(store, list(held) + list(loose))
        refusal = IdleNoteRefused(PM_NEEDED_REFUSED, tasks=entries[:len(held)],
                                  unattributed=entries[len(held):])
        refusal.ignored_task_ids = ignored
        raise refusal
    return ignored


def _holds_unreadable_run(store, route, task_ids):
    """True when one of these unreadable-summary Tasks is attributed to ``route``.

    A record that cannot be read at all, or whose Developer route cannot be read,
    is unattributed (``idle_route_reminder._developer_route`` gives None) and
    never counts. A finished Task whose route is readable but whose Developer
    state is not is left out of ``pm_needed`` and of the run identities, so the
    named route's identity is incomplete: that is the old refusal (F1 of PR #3307
    v3). Reads only; raises ``IdleNoteRefused`` when the store cannot be opened.
    """
    if not task_ids:
        return False
    directory = None
    try:
        directory = store._dirfd(create=False)
        if directory is None:
            raise OSError('Task store root is gone')
        for task_id in task_ids:
            try:
                record = store._read_at(directory, task_id, validate=False)
            except Exception:
                continue
            if idle_route_reminder._developer_route(record) == route:
                return True
    except Exception as exc:
        raise IdleNoteRefused(PM_NEEDED_UNREADABLE,
                              cause=_exception_cause(exc)) from None
    finally:
        if directory is not None:
            os.close(directory)
    return False


def _route_state(store, route):
    """(route view, finished-run identity by route) from the scan of the PM-needed check.

    Unlike ``observe_runs``, a record that cannot be read does not blank the view:
    such a record is unattributed, belongs to no route and must not block the note
    of a named route (#3195 child B). A record whose route is known is already
    refused by ``_refuse_pm_needed`` while it is unfinished; a finished one whose
    Developer state cannot be read leaves ``route`` without a complete run
    identity and is refused as ``IDLE_NOTE_RUN_UNREADABLE``, as before. The scan
    is reused, never taken again, and the route view is the child A one
    (``_route_view``). Reads only.
    """
    scan = idle_route_reminder._full_scan(store, False)
    if scan is None:
        raise IdleNoteRefused(PM_NEEDED_UNREADABLE, cause=SCAN_IN_DOUBT)
    if _holds_unreadable_run(store, route, sorted(scan[5])):
        raise IdleNoteRefused('IDLE_NOTE_RUN_UNREADABLE')
    return idle_route_reminder._route_view(store, scan[:5]), dict(scan[2])


def record(store, *, route, kind, reason, reference=None, pm_session=None):
    """Replace an idle route's note, bound to the route's current finished runs.

    A route that is busy, excused, not allowed or unknown is refused: no run
    need end before it becomes idle, so its note would still be valid then. A
    route that holds a blocking PM-needed Task is refused before anything is read for the
    note, and a store that cannot be scanned is refused as its own code.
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
    # Before the runs are read: a store that cannot be scanned must give its own
    # code, not IDLE_NOTE_RUN_UNREADABLE, and a PM-needed route gets no note.
    ignored = _refuse_pm_needed(store, route, pm_session)
    # Read before the note is written: a run that ends later invalidates it. The
    # scan of the check above is reused, so both come from the same read.
    view, runs = _route_state(store, route)
    if route not in runs:
        raise IdleNoteRefused('IDLE_NOTE_RUN_UNREADABLE')
    if route not in view['idle']:
        raise IdleNoteRefused('IDLE_NOTE_ROUTE_NOT_IDLE')
    note ={'kind': kind, 'reason': reason, 'reference': reference, 'run': runs[route]}

    def change(data):
        note['noted_at'] = _now().strftime(_UTC_SECONDS)
        data['notes'][route] = note
        return True

    try:
        _update(store, change)
    except (TypeError, ValueError):
        raise IdleNoteRefused(NOTES_UNREADABLE) from None
    result = {'worker': route, 'kind': kind, 'reason': reason, 'reference': reference,
              'noted_at': note['noted_at']}
    if ignored:
        result['ignored_task_ids'] = ignored
    return result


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
    parser.add_argument('--pm-session', help='caller session (defaults to runtime)')
    return parser


def run_idle_note(args, store=None, stdout=None):
    """Print the stored note, or a fixed refusal code with exit code 1."""
    stdout = sys.stdout if stdout is None else stdout
    try:
        result = record(TaskStore() if store is None else store, route=args.route,
                        kind=args.kind, reason=args.reason, reference=args.reference,
                        pm_session=getattr(args, 'pm_session', None))
        code = 0
    except LLMToolError as exc:
        result = {'code': (getattr(exc, 'idle_note_code', None) or
                           getattr(exc, 'task_store_error_code', None) or
                           'IDLE_NOTE_UNAVAILABLE')}
        cause = getattr(exc, 'idle_note_cause', None)
        if cause is not None:
            result['cause'] = cause
        if getattr(exc, 'ignored_task_ids', None):
            result['ignored_task_ids'] = exc.ignored_task_ids
        if getattr(exc, 'tasks', None):
            result['tasks'] = exc.tasks
            if exc.unattributed:
                result['unattributed'] = exc.unattributed
        code = 1
    print(json.dumps(result, ensure_ascii=True, sort_keys=True), file=stdout)
    return code
