"""#1019: which allowed Developer routes are idle, for the PM inbox read and wait.

A reminder only. ``observe`` computes the view on every call and writes
nothing: no completion event, Task record, acknowledgement or sidecar. It never
dispatches a Worker, chooses work or grants dispatch authority. Idle notes and
reminder times are kept by idle_route_notes.

A route is idle only when all of these hold:

- ``worker_dispatch.evaluate`` allows it (the policy is read on every call);
- no Task of any PM session holds a non-terminal Developer run for it, profile
  aliases included (an abandoned Task holds none);
- no stored Developer assignment names it: unclaimed (still open or expired)
  or claimed;
- it has no live quota failure and no route pause or gw-agent hold.

An allowed route that fails only the last condition is ``excused`` with its
refusal code. When the policy or the store cannot be read, or the Task records
keep changing during every scan attempt, the view carries one fixed
``error_code`` and the doubtful routes are ``unknown``: never idle.

Task records are parsed without full validation; the inbox passes
``unreadable_records`` from its own validated scan. Each TaskStore instance
keeps a per-record summary in memory, reused only while the record file's
metadata is unchanged, so a waiting inbox does not reparse unchanged records.
"""

import os
import re

from . import worker_availability, worker_dispatch
from .task_index import record_key

DEVELOPER_ROUTES = tuple(sorted(
    worker for worker in worker_dispatch.WORKERS if not worker.endswith('-reviewer')))
STORE_UNREADABLE = 'IDLE_ROUTES_STORE_UNREADABLE'
POLICY_UNREADABLE = 'IDLE_ROUTES_POLICY_UNREADABLE'
# The only refusals that mean "readable policy, route not ALLOWED". Any other
# refusal is doubt about the policy itself.
_NOT_ALLOWED_REASONS = frozenset(('OWNER_PAUSED', 'OWNER_ASSIGNMENT_REQUIRED'))
_RUNNING_STATES = frozenset(('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'))
_OUTCOME_UNKNOWN = 'DEVELOPER_OUTCOME_UNKNOWN'
_FINISHED_STATES = frozenset((
    'DEVELOPER_RESPONDED', 'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED', 'BLOCKED'))
_GW_AGENT_FACTS = ('state', 'error_code', 'created_at')
_MEMO = '_idle_route_memo'
_SCAN_ATTEMPTS = 3
_UTC_STAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')


def _summarize(record):
    """(busy route, gw-agent Developer facts, run start), each None when absent.

    The busy route holds a non-terminal run. The run start is (route, creation
    stamp) of any recorded run. Raises on any shape it cannot judge; a missing
    creation stamp only means no run start.
    """
    developer = record.get('developer')
    if developer is None:
        return None, None, None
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
    created = developer.get('created_at')
    started = ((route, created) if type(created) is str and _UTC_STAMP.fullmatch(created)
               else None)
    return route if live else None, facts, started


def _scan_pass(store, memo):
    """One pass: record keys taken before use, then busy routes, gw-agent facts by
    Task ID and the newest run start of each route."""
    keys, busy, gw_agent, starts = {}, set(), {}, {}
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
            route, facts, started = summary
            if route is not None:
                busy.add(route)
            if facts is not None:
                gw_agent[task_id] = facts
            if started is not None:
                starts[started[0]] = max(started[1], starts.get(started[0], ''))
    finally:
        if directory is not None:
            os.close(directory)
    return keys, busy, gw_agent, starts


def _unchanged(store, keys):
    """True when the store still holds exactly these records, each with the same key."""
    return (store.task_ids() == list(keys) and
            all(key is not None and record_key(store, task_id) == key
                for task_id, key in keys.items()))


def _scan_records(store, memo):
    """(busy routes, gw-agent facts, run starts) over every Task of every PM session.

    A pass counts only when no Task was added, removed or changed up to its
    final check, so a summary of a replaced record is never used. Raises when
    no pass is stable.
    """
    for _ in range(_SCAN_ATTEMPTS):
        keys, busy, gw_agent, starts = _scan_pass(store, memo)
        if _unchanged(store, keys):
            return busy, gw_agent, starts
    raise OSError('Task records kept changing')


def _runs(store, unreadable_records, rescan):
    """The record scan, or None when any record cannot be read."""
    try:
        state = store.__dict__.setdefault(_MEMO, {'records': {}})
        if rescan or unreadable_records or 'scan' not in state:
            state['scan'] = None
            if not unreadable_records:
                state['scan'] = _scan_records(store, state['records'])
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


def _view(idle=(), excused=(), unknown=(), error_code=None):
    view = {'idle': list(idle), 'excused': list(excused), 'unknown': list(unknown)}
    if error_code is not None:
        view['error_code'] = error_code
    return view


def observe(store, *, unreadable_records=False, rescan=True):
    """The Developer route view: ``idle``, ``excused`` and ``unknown`` routes.

    ``unreadable_records`` says the caller already found an unreadable Task.
    ``rescan=False`` reuses this store instance's last record scan, for a caller
    that knows the store is unchanged; policy, assignments and availability are
    always read again. Never raises for an unreadable store or policy.
    """
    runs = _runs(store, unreadable_records, rescan)
    allowed = _allowed_routes()
    if allowed is None:
        return _view(unknown=DEVELOPER_ROUTES, error_code=POLICY_UNREADABLE)
    if runs is None:
        return _view(unknown=allowed, error_code=STORE_UNREADABLE)
    busy, gw_agent, _starts = runs
    try:
        assigned = {worker_dispatch.stored_worker_id(item['worker'])
                    for item in store.get_developer_assignments()}
        snapshot = _Snapshot(getattr(store, 'root', None),
                             store.get_worker_observations(), gw_agent)
        idle, excused = [], []
        for route in allowed:
            if route in busy or route in assigned:
                continue
            code = _exclusion_code(snapshot, route)
            if code is None:
                idle.append(route)
            else:
                excused.append({'worker': route, 'code': code})
    except Exception:
        return _view(unknown=allowed, error_code=STORE_UNREADABLE)
    return _view(idle, excused)


def run_starts(store):
    """Route -> newest run creation stamp in this store's last record scan."""
    scan = store.__dict__.get(_MEMO, {}).get('scan')
    return {} if scan is None else dict(scan[2])


def known_not_idle(view):
    """The routes a view shows as definitely not idle (unknown routes are not)."""
    return set(DEVELOPER_ROUTES) - set(view['idle']) - set(view['unknown'])
