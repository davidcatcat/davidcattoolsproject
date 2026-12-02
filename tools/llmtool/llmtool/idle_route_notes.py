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

#3195: a route that has Tasks whose next step needs the PM (``pm_needed`` of
idle_route_reminder) is never silenced by a note. The view lists those Tasks per
route under ``pm_needed`` (present only when there is one); ``task idle-note``
for such a route is refused with IDLE_NOTE_PM_NEEDED, naming the Task IDs and
step codes, and records nothing; a note already stored for it is not valid, so
the route is due for a reminder, still at most once per 30 minutes. Routes with
no such Task are judged as before. If those Tasks cannot be listed, the view
fails closed like an unreadable note file, with PM_NEEDED_UNREADABLE.

The Tasks are also listed when the route view itself is in doubt (an unreadable
Task, a store or policy that cannot be read, or unreadable notes): every route
stays unknown and no note is written or judged, but the view keeps ``pm_needed``,
an unreadable Task counting under every route. ``task idle-note`` then refuses
IDLE_NOTE_PM_NEEDED with those Tasks, records nothing, and only when they cannot
be listed does it keep its plain refusal (IDLE_NOTE_RUN_UNREADABLE or
IDLE_NOTE_ROUTE_NOT_IDLE), naming no Task.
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
PM_NEEDED_UNREADABLE = 'IDLE_ROUTE_PM_NEEDED_UNREADABLE'
PM_NEEDED_REFUSAL = 'IDLE_NOTE_PM_NEEDED'
PM_NEEDED_UNKNOWN_REFUSAL = 'IDLE_NOTE_PM_NEEDED_UNKNOWN'
MAX_LISTED_TASKS = 50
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

    ``idle_note_tasks`` lists the Tasks that need the PM, for IDLE_NOTE_PM_NEEDED.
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


def record(store, *, route, kind, reason, reference=None):
    """Replace an idle route's note, bound to the route's current finished runs.

    A route that is busy, excused, not allowed or unknown is refused: no run
    need end before it becomes idle, so its note would still be valid then.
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
    if route not in runs or route not in view['idle']:
        # #3195: when the routes could not be observed (an unreadable Task, a
        # store or policy in doubt), the Tasks that need the PM are still named:
        # an unreadable Task needs the PM under every route. Only when they
        # cannot be listed does the plain refusal below stand.
        if 'error_code' in view:
            needed = _unobserved_needed(store).get(route, [])
            if needed:
                raise IdleNoteRefused(PM_NEEDED_REFUSAL, tasks=needed[:MAX_LISTED_TASKS])
        if route not in runs:
            raise IdleNoteRefused('IDLE_NOTE_RUN_UNREADABLE')
        raise IdleNoteRefused('IDLE_NOTE_ROUTE_NOT_IDLE')
    # #3195: a Task that needs the PM is work for this route's PM; no note may say
    # there is none. Nothing is written for a refused note.
    try:
        needed = idle_route_reminder.pm_needed(store).get(route, [])
    except Exception:
        raise IdleNoteRefused(PM_NEEDED_UNKNOWN_REFUSAL) from None
    if needed:
        raise IdleNoteRefused(PM_NEEDED_REFUSAL, tasks=needed[:MAX_LISTED_TASKS])
    note ={'kind': kind, 'reason': reason, 'reference': reference, 'run': runs[route]}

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


def _with_pm_needed(view, needed):
    """``view`` with the Tasks that need the PM per route; unchanged when there are none."""
    if not needed:
        return view
    return dict(view, pm_needed=[
        {'worker': route, 'count': len(items), 'tasks': items[:MAX_LISTED_TASKS]}
        for route, items in sorted(needed.items())])


def _unobserved_needed(store, rescan=True):
    """The Tasks that need the PM when the route view is in doubt, else ``{}``.

    The route view then carries an ``error_code`` and every route is unknown, but
    the Tasks that need the PM (an unreadable one included) are still derived and
    shown. When they cannot be listed, nothing is invented: ``{}``, and the view
    keeps its own fixed code. Read-only; never raises.
    """
    try:
        return idle_route_reminder.pm_needed(store, rescan=rescan)
    except Exception:
        return {}


def _evaluate(view, runs, data, now, needed=None):
    """(newest note of each idle route, idle or stale routes due for a reminder).

    A route in ``needed`` (it has Tasks that need the PM) has no valid note.
    """
    notes, due = [], []
    for route in view['idle']:
        note = data['notes'].get(route)
        valid = False
        if note is not None:
            valid = (route in runs and runs[route] == note['run'] and
                     route not in (needed or ()) and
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
    """The view when the notes cannot be used: an idle route becomes unknown.

    The Tasks that need the PM (#3195) stay listed: doubt about the notes hides
    no Task.
    """
    doubt = {'idle': [], 'excused': view['excused'],
             'unknown': sorted(view['unknown'] + view['idle']), 'error_code': code}
    if 'stale_runs' in view:
        doubt['stale_runs'] = view['stale_runs']
    if 'pm_needed' in view:
        doubt['pm_needed'] = view['pm_needed']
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
        # No route is idle, so no note or reminder is judged; the Tasks that need
        # the PM (an unreadable Task among them) are still shown (#3195).
        return _with_pm_needed(view, _unobserved_needed(store, rescan)), [], [], False
    try:
        needed = idle_route_reminder.pm_needed(store, rescan=rescan)
    except Exception:
        return _doubt(view, PM_NEEDED_UNREADABLE), [], [], False
    try:
        data, now = _load(store), _now()
        notes, due = _evaluate(view, runs, data, now, needed)
        ahead = bool(_ahead(data, now))
    except Exception:
        return _doubt(_with_pm_needed(view, needed), NOTES_UNREADABLE), [], [], False
    return _with_pm_needed(view, needed), notes, due, ahead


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
        needed = {}
        found, routes = [], []
        if 'error_code' not in current:
            needed = idle_route_reminder.pm_needed(store)
            found, routes = _evaluate(current, runs, data, now, needed)
        else:
            needed = _unobserved_needed(store)
        result.append((_with_pm_needed(current, needed), found, routes))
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
    """Print the stored note, or a fixed refusal code with exit code 1.

    A refusal for a route that has Tasks needing the PM also lists them as
    ``tasks``: each with its Task ID and step code.
    """
    stdout = sys.stdout if stdout is None else stdout
    try:
        result = record(TaskStore() if store is None else store, route=args.route,
                        kind=args.kind, reason=args.reason, reference=args.reference)
        code = 0
    except LLMToolError as exc:
        result = {'code': (getattr(exc, 'idle_note_code', None) or
                           getattr(exc, 'task_store_error_code', None) or
                           'IDLE_NOTE_UNAVAILABLE')}
        tasks = getattr(exc, 'idle_note_tasks', None)
        if tasks:
            result['tasks'] = tasks
        code = 1
    print(json.dumps(result, ensure_ascii=True, sort_keys=True), file=stdout)
    return code
