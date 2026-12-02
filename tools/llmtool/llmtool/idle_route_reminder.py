"""#1019: which allowed Developer routes are idle, for the PM inbox read and wait.

A reminder only. ``observe`` computes the view on every call and writes
nothing: no completion event, Task record, acknowledgement or sidecar. It never
dispatches a Worker, chooses work or grants dispatch authority.

A route is idle only when all of these hold:

- ``worker_dispatch.evaluate`` allows it (the policy is read on every call);
- no Task of any PM session holds a non-terminal Developer run for it, profile
  aliases included (an abandoned Task holds none);
- no live Developer assignment names it: as
  ``developer_assignment_inbox._live`` defines it, an assignment is live only
  while its state is ASSIGNED and it has not expired, so a claimed or expired
  assignment does not hold the route;
- it has no live quota failure and no route pause or gw-agent hold.

An allowed route held by a non-terminal Developer run or a live assignment is
``busy`` (the list is present only when it has an entry). Each entry names the
route, its reason ``RUNNING`` or ``ASSIGNED`` and the Task IDs; a run is the
reason when a route has both. So every allowed route is in exactly one of
``idle``, ``busy``, ``excused`` or ``unknown``.

An allowed route that fails only the last condition is ``excused`` with its
refusal code. When the policy or the store cannot be read, or the Task records
keep changing during every scan attempt, the view carries one fixed
``error_code`` and the doubtful routes are ``unknown``: never idle.

A pending or dispatching run of a Task that is not abandoned is stale once it is
older than twice its own recorded timeout, counted from the Developer record's
creation time. The same limit covers an outcome-unknown run that is not
abandoned and whose cleanup is not confirmed, so such a run cannot hold its
route forever. A run whose creation time or timeout is missing or invalid cannot
be shown to be within that limit, so it is treated the same. An allowed route
with such a run is ``unknown``, whatever else holds it, and ``stale_runs`` names
it with ``IDLE_ROUTES_STALE_RUN`` and those Task IDs (the field is present only
when there is one). This is not a view-level ``error_code``: the other routes are
judged as usual. The age is computed on every call, also from a reused scan.
Nothing here closes a stale record; the PM does that with the Task commands.

``observe_runs`` also returns each route's finished-run identity for the idle
notes (idle_route_notes): a digest over every finished Developer run stored for
the route, or None when there is none. It changes whenever a run is added or
dispatched again, and no timestamps are ordered or compared to build it (a creation time is used
only for the age limit above). A route with a finished run that cannot be
identified has no entry.

Task records are parsed without full validation; the inbox passes
``unreadable_records`` from its own validated scan. Each TaskStore instance
keeps a per-record summary in memory, reused only while the record file's
metadata is unchanged, so a waiting inbox does not reparse unchanged records.

#3195 Tasks that need the PM (``derive_pm_needed``, ``observe_pm_needed``): a
read-only derivation from TaskStore records alone, never a process list, a
provider, a GitHub read or write or a Git command. For every Task that has a
completion record and is not abandoned, closed or merged, it calls the decision
function task advance uses (``task_advance.decide``) on snapshots built from the
record. The D6 head and the pull request are taken from what the record says
(completion result head, published PR); nothing is observed. A Task whose step is
one of these stops needs the PM, attributed to its Developer route:
DEVELOPER_ATTENTION, DEVELOPER_START_FAILED, NEEDS_ATTENTION (an exact-head
remote-test receipt of SHA_MISMATCH or NOT_EXECUTED), REPAIR_OUTCOME_UNKNOWN,
REVIEW_UNUSABLE_STOPPED, REVIEW_NO_CODE_FINDING, REVIEWER_ATTENTION and
REVIEW_NOT_POSTED (reported as REVIEW_RESULT_REFUSED). RECORD_REVIEW_RESULT is
reported the same way: task advance refuses it as REVIEW_NOT_POSTED when the
verdict cannot be posted, which records alone cannot rule out. A review repair step
(REPAIR_REVIEW or REPAIR_RETRY on a head that has a review claim) needs the PM
(REVIEW_REPAIR_PM_REQUIRED) unless the chain holds no review repair claim yet,
because an automatic review repair is refused once one exists. A repair that is
running or pending (WAITING_REPAIR) is not reported. A Task whose Developer is
pending or dispatching is running and is left to ``stale_runs``.

Doubt is never "no PM action". These count as needing the PM: a review rerun
whose eligibility needs a GitHub read (REVIEW_UNUSABLE_STOPPED with reason
REVIEW_RERUN_UNDECIDABLE, or a fixed REVIEW_RERUN_* refusal reason), more than
one review claim on one PR head, finished, live or a stored refusal
(REVIEW_CLAIMS_AMBIGUOUS), a record that
cannot be read (PM_NEEDED_RECORD_UNREADABLE), a live repair claim whose repair
Task cannot be read, whatever the claim state (REPAIR_TASK_RECORD_UNAVAILABLE), a repair chain in doubt
(REVIEW_REPAIR_PM_REQUIRED) and any exception from the decision or a malformed
record (PM_NEEDED_UNDECIDABLE). When the route scan finds a record it
cannot read, the route view carries its ``error_code`` and
``observe_pm_needed`` still judges each record on its own
(``_tolerant_pm_needed``): the unreadable one is an entry beside the others. It
returns None only when the Task IDs or the store root cannot be read at all.
Nothing here dispatches a Worker or grants authority.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import worker_availability, worker_dispatch
from .errors import LLMToolError
from .task_index import record_key
from .task_store import _developer_timeout_max_seconds

DEVELOPER_ROUTES = tuple(sorted(
    worker for worker in worker_dispatch.WORKERS if not worker.endswith('-reviewer')))
STORE_UNREADABLE = 'IDLE_ROUTES_STORE_UNREADABLE'
POLICY_UNREADABLE = 'IDLE_ROUTES_POLICY_UNREADABLE'
STALE_RUN = 'IDLE_ROUTES_STALE_RUN'
_UTC_SECONDS = '%Y-%m-%dT%H:%M:%SZ'
# The only refusals that mean "readable policy, route not ALLOWED". Any other
# refusal is doubt about the policy itself.
_NOT_ALLOWED_REASONS = frozenset(('OWNER_PAUSED', 'OWNER_ASSIGNMENT_REQUIRED'))
_RUNNING_STATES = frozenset(('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'))
_OUTCOME_UNKNOWN = 'DEVELOPER_OUTCOME_UNKNOWN'
_AGED_STATES = _RUNNING_STATES | frozenset((_OUTCOME_UNKNOWN,))
_FINISHED_STATES = frozenset((
    'DEVELOPER_RESPONDED', 'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED', 'BLOCKED'))
_GW_AGENT_FACTS = ('state', 'error_code', 'created_at')
_MEMO = '_idle_route_memo'
_SCAN_ATTEMPTS = 3
# #3195: fixed codes of the Tasks that need the PM.
PM_NEEDED_RECORD_UNREADABLE = 'PM_NEEDED_RECORD_UNREADABLE'
PM_NEEDED_UNDECIDABLE = 'PM_NEEDED_UNDECIDABLE'
REPAIR_RECORD_UNAVAILABLE = 'REPAIR_TASK_RECORD_UNAVAILABLE'
REVIEW_REPAIR_PM_REQUIRED = 'REVIEW_REPAIR_PM_REQUIRED'
REVIEW_RERUN_UNDECIDABLE = 'REVIEW_RERUN_UNDECIDABLE'
REVIEW_CLAIMS_AMBIGUOUS = 'REVIEW_CLAIMS_AMBIGUOUS'
REVIEW_UNUSABLE_STOPPED = 'REVIEW_UNUSABLE_STOPPED'
# decide() step -> reported code, for the steps that need no further check.
_PM_STEP_CODES = {
    'DEVELOPER_ATTENTION': 'DEVELOPER_ATTENTION',
    'DEVELOPER_START_FAILED': 'DEVELOPER_START_FAILED',
    'REPAIR_OUTCOME_UNKNOWN': 'REPAIR_OUTCOME_UNKNOWN',
    'REVIEW_NO_CODE_FINDING': 'REVIEW_NO_CODE_FINDING',
    'REVIEWER_ATTENTION': 'REVIEWER_ATTENTION',
    # An exact-head remote-test receipt of SHA_MISMATCH or NOT_EXECUTED.
    'NEEDS_ATTENTION': 'NEEDS_ATTENTION',
    'REVIEW_NOT_POSTED': 'REVIEW_RESULT_REFUSED',
    # Task advance records the result itself, but it refuses with REVIEW_NOT_POSTED
    # when the verdict cannot be posted. With records alone that is undecidable,
    # so a Task waiting to record a review result counts as needing the PM.
    'RECORD_REVIEW_RESULT': 'REVIEW_RESULT_REFUSED',
}
_HEX40 = re.compile(r'[0-9a-f]{40}')


def _digest(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()


def _run_identity(record, developer, route):
    """The identity of one finished run, or None when it cannot be read.

    A role timeout retry keeps its assignment ID, so the count of this route's
    allowed dispatches of the Task is part of the identity.
    """
    try:
        fields = [record['task_id'], developer['assignment_id'], developer['created_at']]
        if not all(type(value) is str and value for value in fields):
            return None
        dispatched = sum(
            1 for entry in record.get('dispatch_audit', [])
            if entry.get('decision') == 'ALLOWED' and
            worker_dispatch.stored_worker_id(entry.get('worker_key')) == route)
        return _digest(fields + [dispatched])
    except Exception:
        return None


def _handed_off_runs(record, developer):
    """(route, identity) for each run a direct reassignment moved off its route."""
    runs = []
    for entry in developer.get('direct_handoffs', []):
        route = worker_dispatch.worker_key_for(
            worker_dispatch.stored_worker_id(entry['old_profile']))
        if route not in DEVELOPER_ROUTES:
            raise ValueError('unknown handoff route')
        runs.append((route, _digest([record['task_id'], entry['old_assignment']])))
    return tuple(runs)


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _age_limit(developer):
    """(creation time, longest age before it is stale) of one run, or () when its
    creation time or recorded timeout is missing or invalid."""
    stamp, timeout = developer.get('created_at'), developer.get('timeout_seconds')
    if type(timeout) is not int or not 1 <= timeout <= _developer_timeout_max_seconds():
        return ()
    try:
        created = datetime.strptime(stamp, _UTC_SECONDS)
    except (TypeError, ValueError):
        return ()
    if created.strftime(_UTC_SECONDS) != stamp:
        return ()
    return created.replace(tzinfo=timezone.utc), timedelta(seconds=2 * timeout)


def _summarize(record):
    """(route holding a non-terminal run or None, gw-agent Developer facts or None,
    ((route, finished-run identity or None), ...), the ``_age_limit`` of a
    pending, dispatching or outcome-unknown run that holds the route, else None,
    the record itself when it can need the PM (#3195), else None).

    Raises on any shape it cannot judge.
    """
    developer = record.get('developer')
    # A Task with a completion record that is not settled is judged for the PM;
    # the parsed record is kept with the summary so it is not read again.
    held = record if type(record.get('completion')) is dict and not _settled(record) else None
    if developer is None:
        return None, None, (), None, held
    profile = worker_dispatch.stored_worker_id(developer['provider_profile'])
    route = worker_dispatch.worker_key_for(profile)
    state = developer['state']
    if route not in DEVELOPER_ROUTES:
        raise ValueError('unknown Developer route')
    if state in _RUNNING_STATES:
        live = True
    elif state == _OUTCOME_UNKNOWN:
        # The run is over only once its cleanup is confirmed.
        execution = developer.get('execution')
        live = type(execution) is not dict or execution.get('cleanup_status') != 'CONFIRMED'
    elif state in _FINISHED_STATES:
        live = False
    else:
        raise ValueError('unknown Developer state')
    facts = None
    if route == worker_availability.GW_AGENT_WORKER:
        facts = {key: developer.get(key) for key in _GW_AGENT_FACTS}
        facts['provider_profile'] = profile
    if record.get('abandonment') is not None:
        live = False
    finished = _handed_off_runs(record, developer)
    if not live:
        finished += ((route, _run_identity(record, developer, route)),)
    age = _age_limit(developer) if live and state in _AGED_STATES else None
    return route if live else None, facts, finished, age, held


def _route_runs(finished):
    """Route -> identity of its finished runs (None: no run); unreadable routes omitted."""
    runs = {}
    for route in DEVELOPER_ROUTES:
        found = finished.get(route, set())
        if None not in found:
            runs[route] = _digest(sorted(found)) if found else None
    return runs


class _Records:
    """A read-only store view over records already read (#3195).

    ``get`` raises for a record that could not be read, as a store does, so the
    chain and repair readers of task advance see the same doubt. A record that
    is not held is read through ``load`` (when there is one) the first time it
    is asked for, and an unreadable one stays unreadable.
    """

    def __init__(self, records, root=None, ids=None, load=None):
        self._records = dict(records)
        self.root = root
        self._ids = list(self._records if ids is None else ids)
        self._load = load

    def task_ids(self):
        return list(self._ids)

    def get(self, task_id):
        if task_id not in self._records and self._load is not None and task_id in self._ids:
            try:
                self._records[task_id] = self._load(task_id)
            except Exception:
                self._records[task_id] = None
        record = self._records.get(task_id)
        if type(record) is not dict:
            raise LLMToolError('Task record is unreadable')
        return record


def _no_github(_path):
    """Stands in for a GitHub read: a derivation never makes one."""
    raise OSError('no GitHub read in a PM-needed derivation')


def _record_route(record):
    """The Developer route of a record, or None when it cannot be named."""
    try:
        developer = record['developer']
        route = worker_dispatch.worker_key_for(
            worker_dispatch.stored_worker_id(developer['provider_profile']))
    except Exception:
        return None
    return route if route in DEVELOPER_ROUTES else None


def _settled(record):
    """True for an abandoned, closed or merged Task, which needs nothing more."""
    line = record.get('lineage')
    if (record.get('abandonment') is not None or
            (type(line) is dict and line.get('state') == 'CLOSED')):
        return True
    attempt = record.get('merge_attempt')
    if type(attempt) is dict and attempt.get('state') == 'MERGED':
        return True
    events = record.get('completion_events')
    return type(events) is list and any(
        type(event) is dict and event.get('source') == 'GITHUB' and
        event.get('marker_type') == 'merge' and event.get('marker_status') == 'MERGED'
        for event in events)


def _snapshots(record):
    """(D6, pull request) snapshots for decide(), taken from the record alone.

    The head is the completion result head and the pull request is the
    published one, both as the record states them; nothing is observed, so a
    clean D6 and an open PR are assumed. Either is None when the record does not
    state it, which decide() answers with a step that needs no PM.
    """
    completion = record.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    result = evidence.get('result') if type(evidence) is dict else None
    head = (result.get('result_head') if type(result) is dict
            else evidence.get('result_head') if type(evidence) is dict else None)
    if type(head) is not str or _HEX40.fullmatch(head) is None:
        return None, None
    d6 = {'result_head': head, 'recorded_result_head': head, 'dirty': False,
          'state': 'ACTIVE'}
    published = record.get('published_pr')
    if (type(published) is not dict or type(published.get('pr')) is not int or
            type(published.get('head_sha')) is not str):
        return d6, None
    return d6, {'number': published['pr'], 'head': {'sha': published['head_sha']},
                'state': 'open', 'merged': False}


def _related(view, record):
    """(decide() related snapshot, True when a live repair Task cannot be read).

    Raises on a repair claim list or claim that is malformed.
    """
    claims = record.get('review_repair_claims', [])
    if type(claims) is not list:
        raise ValueError('repair claims are malformed')
    from . import task_advance
    repairs, unreadable = [], False
    for claim in claims:
        if type(claim) is not dict:
            raise ValueError('repair claim is malformed')
        try:
            repair_id = claim.get('repair_task_id')
            if type(repair_id) is not str:
                raise ValueError('repair Task is not named')
            state = task_advance.derive_repair_state(view.get(repair_id))
        except Exception:
            # Whatever the claim state (FAILED included), a repair child that
            # cannot be read leaves the chain in doubt.
            state = 'RECORD_UNAVAILABLE'
            unreadable = True
        repairs.append(dict(claim, repair_state=state))
    events = record.get('completion_events')
    events = [event for event in events if type(event) is dict] if type(events) is list else []
    return {'events': events, 'repair_claims': repairs}, unreadable


def _claims_ambiguous(record, number, head):
    """True when more than one review claim stands on one PR head.

    A claim counts whatever its state (CLAIMED, DISPATCHED, COMPLETED, a stored
    fixed-word refusal or an UNKNOWN that may still be running), so a refused
    claim followed by a completed one is as much in doubt as two live ones. A
    single refused claim is one claim and is judged by the rerun stop.
    """
    from . import task_advance
    return sum(
        1 for claim in task_advance._non_ruling_claims(record)
        if type(claim) is dict and claim.get('pr') == number and
        claim.get('head_sha') == head) > 1


def _repair_stop(view, record, d6, pr):
    """The stop of a review repair step: needed once the chain holds a repair."""
    from . import lineage_counts, task_advance
    if type(d6) is not dict or type(pr) is not dict:
        return PM_NEEDED_UNDECIDABLE, None
    head, number = d6['result_head'], pr['number']
    if not any(type(claim) is dict and claim.get('pr') == number and
               claim.get('head_sha') == head
               for claim in task_advance._non_ruling_claims(record)):
        # A test-failure repair: task advance counts it apart from review repairs.
        return None
    used = lineage_counts.chain_review_repairs(view, record)
    if type(used) is int and used == 0:
        return None
    # An automatic review repair is refused once a claim exists; a chain in
    # doubt counts as used.
    return REVIEW_REPAIR_PM_REQUIRED, None


def _rerun_stop(view, record, d6, pr):
    """The stop of a stored review refusal, with why the rerun is not decided here."""
    from . import task_advance
    if type(d6) is not dict or type(pr) is not dict:
        return REVIEW_UNUSABLE_STOPPED, REVIEW_RERUN_UNDECIDABLE
    claim = task_advance._head_review_claim(record, pr['number'], d6['result_head'])
    try:
        # With no GitHub read the verdict can never be shown absent, so a rerun
        # is never allowed here: the answer is a fixed refusal or doubt.
        _version, code = task_advance._review_refusal_rerun(
            record, claim, d6, pr, view, _no_github)
    except Exception:
        code = None
    return REVIEW_UNUSABLE_STOPPED, code or REVIEW_RERUN_UNDECIDABLE


def _record_stop(view, record, decide):
    """(code, reason or None) when the record needs the PM, else None.

    Raises on a shape that cannot be judged; the caller counts that as needing
    the PM.
    """
    if _settled(record) or type(record.get('completion')) is not dict:
        return None
    developer = record.get('developer')
    if type(developer) is dict and developer.get('state') in _RUNNING_STATES:
        return None
    related, unreadable = _related(view, record)
    if unreadable:
        return REPAIR_RECORD_UNAVAILABLE, None
    d6, pr = _snapshots(record)
    if (type(d6) is dict and type(pr) is dict and
            _claims_ambiguous(record, pr['number'], d6['result_head'])):
        return REVIEW_CLAIMS_AMBIGUOUS, None
    step = decide(record, d6, pr, related)
    if step in ('REPAIR_REVIEW', 'REPAIR_RETRY'):
        return _repair_stop(view, record, d6, pr)
    if step in ('REVIEW_UNUSABLE_STOPPED', 'REVIEW_REDISPATCH'):
        return _rerun_stop(view, record, d6, pr)
    code = _PM_STEP_CODES.get(step)
    return None if code is None else (code, None)


def derive_pm_needed(records, *, decide=None, root=None):
    """The Tasks whose next step needs the PM, from records alone (#3195).

    ``records`` maps Task ID to its record, or to None when it could not be
    read. ``decide`` defaults to ``task_advance.decide``. Returns a list sorted
    by Task ID of ``{'task_id', 'worker', 'code'}`` (plus ``'reason'`` for an
    unusable review); ``worker`` is the Developer route, or None when the record
    names none or cannot be read. Writes nothing and never raises: any record or
    stop that cannot be decided is an entry, never an omission.
    """
    return _derive(_Records(records, root), sorted(records), decide)


def _derive(view, task_ids, decide):
    """``derive_pm_needed`` for the Tasks ``task_ids`` of a ``_Records`` view."""
    if decide is None:
        from . import task_advance
        decide = task_advance.decide
    entries = []
    for task_id in task_ids:
        try:
            record = view.get(task_id)
        except LLMToolError:
            entries.append({'task_id': task_id, 'worker': None,
                            'code': PM_NEEDED_RECORD_UNREADABLE})
            continue
        try:
            stop = _record_stop(view, record, decide)
        except Exception:
            stop = (PM_NEEDED_UNDECIDABLE, None)
        if stop is None:
            continue
        entry = {'task_id': task_id, 'worker': _record_route(record), 'code': stop[0]}
        if stop[1] is not None:
            entry['reason'] = stop[1]
        entries.append(entry)
    return entries


def group_pm_needed(entries):
    """Entries grouped per route: ``[{'worker', 'tasks': [{'task_id', 'code'...}]}]``.

    A route is None for an entry no route can be named for; it sorts last.
    """
    grouped = {}
    for entry in entries:
        grouped.setdefault(entry['worker'], []).append(
            {key: value for key, value in entry.items() if key != 'worker'})
    return [{'worker': worker, 'tasks': grouped[worker]}
            for worker in sorted(grouped, key=lambda item: (item is None, item or ''))]


def _load_record(store, task_id):
    """One record, parsed without full validation; raises when it cannot be read."""
    directory = store._dirfd(create=False)
    if directory is None:
        raise OSError('Task store root is gone')
    try:
        return store._read_at(directory, task_id, validate=False)
    finally:
        os.close(directory)


def _needed_entries(store, keys, held, memo):
    """The PM-needed entries of one scan pass, reused while no record key changed.

    ``held`` maps the Task IDs that can need the PM to the records the pass
    already parsed; any other record is read only if a repair or chain check
    asks for it.
    """
    signature = (tuple((task_id, tuple(key)) for task_id, key in sorted(keys.items()))
                 if memo is not None and all(key is not None for key in keys.values())
                 else None)
    if signature is not None and memo.get('signature') == signature:
        return memo['entries']
    view = _Records(held, getattr(store, 'root', None), ids=list(keys),
                    load=lambda task_id: _load_record(store, task_id))
    entries = _derive(view, sorted(held), None)
    if memo is not None:
        memo.update(signature=signature, entries=entries)
    return entries


def _scan_pass(store, memo):
    """One pass: (record keys taken before use, busy routes and their Task IDs,
    gw-agent facts by Task ID, finished-run identities by route, (route, age
    limit) of each pending, dispatching or outcome-unknown run by Task ID, the
    parsed records that can need the PM by Task ID)."""
    keys, busy, gw_agent, finished, running, held = {}, {}, {}, {}, {}, {}
    directory = None
    try:
        for task_id in store.task_ids():
            key = keys[task_id] = record_key(store, task_id)
            cached = memo.get(task_id)
            if key is not None and cached is not None and cached[0] == key:
                summary = cached[1]
            else:
                if directory is None:
                    directory = store._dirfd(create=False)
                    if directory is None:
                        raise OSError('Task store root is gone')
                summary = _summarize(store._read_at(directory, task_id, validate=False))
                # Keep the summary only if the file did not change around the read.
                if key is not None and record_key(store, task_id) == key:
                    memo[task_id] = (key, summary)
                else:
                    memo.pop(task_id, None)
            route, facts, runs, age, record = summary
            if record is not None:
                held[task_id] = record
            if route is not None:
                busy.setdefault(route, set()).add(task_id)
            if age is not None:
                running[task_id] = (route, age)
            if facts is not None:
                gw_agent[task_id] = facts
            for finished_route, identity in runs:
                finished.setdefault(finished_route, set()).add(identity)
    finally:
        if directory is not None:
            os.close(directory)
    return keys, busy, gw_agent, finished, running, held


def _unchanged(store, keys):
    """True when the store still holds exactly these records, each with the same key."""
    return (store.task_ids() == list(keys) and
            all(key is not None and record_key(store, task_id) == key
                for task_id, key in keys.items()))


def _scan_records(store, memo, needed_memo=None):
    """(busy routes and their Task IDs, gw-agent facts by Task ID, finished-run
    identities by route, pending, dispatching or outcome-unknown runs by Task ID,
    the PM-needed entries) over every Task of every PM session.

    A pass counts only when no Task was added, removed or changed up to its
    final check, so a summary of a replaced record is never used. Raises when
    no pass is stable.
    """
    for _ in range(_SCAN_ATTEMPTS):
        keys, busy, gw_agent, finished, running, held = _scan_pass(store, memo)
        needed = _needed_entries(store, keys, held, needed_memo)
        if _unchanged(store, keys):
            return busy, gw_agent, _route_runs(finished), running, needed
    raise OSError('Task records kept changing')


def _runs(store, unreadable_records, rescan):
    """The record scan, or None when any record cannot be read."""
    try:
        state = store.__dict__.setdefault(_MEMO, {'records': {}})
        if rescan or unreadable_records or 'scan' not in state:
            state['scan'] = None
            if not unreadable_records:
                state['scan'] = _scan_records(store, state['records'],
                                              state.setdefault('needed', {}))
        return state['scan']
    except Exception:
        # Fail closed: _scan_records left state['scan'] as None.
        return None


def _allowed_routes():
    """The routes the dispatch policy allows now, or None when it cannot be read."""
    allowed = []
    try:
        for route in DEVELOPER_ROUTES:
            decision = worker_dispatch.evaluate(route)
            if decision.allowed:
                allowed.append(route)
            elif decision.reason_code not in _NOT_ALLOWED_REASONS:
                return None
    except Exception:
        return None
    return allowed


class _Snapshot:
    """One observation read and the scanned gw-agent facts, shaped like a store reader."""

    def __init__(self, root, observations, gw_agent):
        self.root = root
        self._observations = observations
        self._gw_agent = gw_agent

    def get_worker_observations(self):
        return self._observations

    def task_ids(self):
        return list(self._gw_agent)

    def get(self, task_id):
        return {'developer': self._gw_agent[task_id]}


def _exclusion_code(snapshot, route):
    """Why quota or a pause keeps this route from being idle, else None."""
    code = worker_availability.route_pause_code(snapshot, route)
    if code is not None:
        return code
    if worker_availability.fresh_quota_fail(snapshot, route):
        return worker_availability.REFUSAL_CODE
    if route == worker_availability.GW_AGENT_WORKER:
        return worker_availability.gw_agent_refusal(snapshot)
    return None


def _stale_runs(running, routes, now):
    """The ``stale_runs`` entries of ``routes``: each run past its age limit, or
    without a readable one."""
    found = {}
    for task_id, (route, age) in running.items():
        if not age or now - age[0] > age[1]:
            found.setdefault(route, []).append(task_id)
    return [{'worker': route, 'code': STALE_RUN, 'task_ids': sorted(found[route])}
            for route in routes if route in found]


def _view(idle=(), busy=(), excused=(), unknown=(), error_code=None, stale_runs=()):
    view = {'idle': list(idle)}
    if busy:
        view['busy'] = list(busy)
    view['excused'] = list(excused)
    view['unknown'] = list(unknown)
    if stale_runs:
        view['stale_runs'] = list(stale_runs)
    if error_code is not None:
        view['error_code'] = error_code
    return view


def observe(store, *, unreadable_records=False, rescan=True):
    """The Developer route view: ``idle``, ``busy``, ``excused`` and ``unknown``
    routes, plus ``stale_runs`` when an allowed route has a stale run.

    ``unreadable_records`` says the caller already found an unreadable Task.
    ``rescan=False`` reuses this store instance's last record scan, for a caller
    that knows the store is unchanged; policy, assignments and availability are
    always read again. Never raises for an unreadable store or policy.
    """
    return observe_runs(store, unreadable_records=unreadable_records, rescan=rescan)[0]


def observe_runs(store, *, unreadable_records=False, rescan=True):
    """(``observe`` view, finished-run identity by route) from one record scan.

    The identities are empty when the Task records cannot be read.
    """
    scan = _runs(store, unreadable_records, rescan)
    runs = {} if scan is None else dict(scan[2])
    return _route_view(store, scan), runs


def observe_pm_needed(store, *, unreadable_records=False, rescan=False):
    """The Tasks that need the PM (``derive_pm_needed`` entries), or None.

    None means the Task IDs or the store root cannot be read, so nothing is
    known: the route view of the same scan carries its ``error_code``. An
    unreadable record is an entry, not a None. By default the last record
    scan of this store instance is reused, for a caller that has just made one
    (``observe_runs``) or knows the store is unchanged. Writes nothing.
    """
    scan = _runs(store, unreadable_records, rescan)
    if scan is None:
        return _tolerant_pm_needed(store, unreadable_records)
    return list(scan[4])


def _tolerant_pm_needed(store, validate):
    """The PM-needed entries when the route scan found a record it cannot read.

    The route view stays closed on such a scan, but a Task that cannot be read
    is itself a Task that needs the PM, and the readable Tasks are still judged.
    Each record is read on its own: one that cannot be read is an entry
    (PM_NEEDED_RECORD_UNREADABLE), never a reason to omit the rest; so is one
    whose shape ``_summarize`` cannot judge. ``validate``
    also reads each record with full validation, as the inbox's own scan does,
    so a record that parses but fails validation is an entry too. Returns None
    only when the Task IDs or the store root cannot be read at all.
    """
    directory = None
    try:
        task_ids = store.task_ids()
        directory = store._dirfd(create=False)
        if directory is None:
            return None
        records = {}
        for task_id in task_ids:
            try:
                record = store._read_at(directory, task_id, validate=False)
                if validate:
                    store._read_at(directory, task_id)
                # A record the route scan cannot summarize is as unreadable
                # here as one that cannot be opened.
                _summarize(record)
                records[task_id] = record
            except Exception:
                records[task_id] = None
    except Exception:
        return None
    finally:
        if directory is not None:
            os.close(directory)
    view = _Records(records, getattr(store, 'root', None), ids=task_ids)
    return _derive(view, task_ids, None)


def _live_assignments(store, now):
    """Route -> Task IDs of its live (ASSIGNED, unexpired) assignments."""
    # Imported here so this module does not join the inbox import cycle.
    from . import developer_assignment_inbox

    assigned = {}
    for item in store.get_developer_assignments():
        if not developer_assignment_inbox._live(item, now):
            continue
        route = worker_dispatch.stored_worker_id(item['worker'])
        if route not in DEVELOPER_ROUTES:
            continue
        assigned.setdefault(route, set())
        task_id = item.get('task_id')
        if type(task_id) is str and task_id:
            assigned[route].add(task_id)
    return assigned


def _route_view(store, scan):
    allowed = _allowed_routes()
    if allowed is None:
        return _view(unknown=DEVELOPER_ROUTES, error_code=POLICY_UNREADABLE)
    if scan is None:
        return _view(unknown=allowed, error_code=STORE_UNREADABLE)
    busy, gw_agent, _finished, running, _needed = scan
    now = _now()
    stale_runs = _stale_runs(running, allowed, now)
    stale = [item['worker'] for item in stale_runs]
    try:
        assigned = _live_assignments(store, now)
        snapshot = _Snapshot(getattr(store, 'root', None),
                             store.get_worker_observations(), gw_agent)
        idle, busy_routes, excused = [], [], []
        for route in allowed:
            # A stale route is busy too; it is reported as unknown instead.
            if route in stale:
                continue
            tasks = set(busy.get(route, ()))
            reason = 'RUNNING' if tasks else None
            if route in assigned:
                tasks.update(assigned[route])
                reason = reason or 'ASSIGNED'
            if reason is not None:
                busy_routes.append({'worker': route, 'reason': reason,
                                    'task_ids': sorted(tasks)})
                continue
            code = _exclusion_code(snapshot, route)
            if code is None:
                idle.append(route)
            else:
                excused.append({'worker': route, 'code': code})
    except Exception:
        return _view(unknown=allowed, error_code=STORE_UNREADABLE)
    return _view(idle, busy_routes, excused, stale, stale_runs=stale_runs)
