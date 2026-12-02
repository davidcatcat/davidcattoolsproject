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

#3195: ``pm_needed`` is a second, read-only derivation over the same records: the
Tasks whose next step needs the PM, by Developer route (see there). It is no
part of the route view of ``observe``; idle_route_notes adds it to the view the
inbox shows and to the idle-note and reminder rules. It dispatches nothing and
grants no authority.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import worker_availability, worker_dispatch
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
# #3195: the steps of the advance decision after which the PM must act. A step
# that task advance performs itself (publish, review dispatch, repair retry,
# waiting for a live run) is not one of them.
PM_NEEDED_STEPS = frozenset((
    'DEVELOPER_ATTENTION', 'DEVELOPER_START_FAILED', 'REPAIR_OUTCOME_UNKNOWN',
    'REVIEW_UNUSABLE_STOPPED', 'REVIEW_NOT_POSTED', 'REVIEWER_ATTENTION',
    'REVIEW_NO_CODE_FINDING', 'NEEDS_ATTENTION'))
REVIEW_REPAIR_PM_REQUIRED = 'REVIEW_REPAIR_PM_REQUIRED'
REVIEW_RESULT_REFUSED = 'RECORD_REVIEW_RESULT_REFUSED'
RECORD_UNAVAILABLE = 'TASK_RECORD_UNAVAILABLE'
DECISION_UNAVAILABLE = 'TASK_DECISION_UNAVAILABLE'
_PM_MEMO = '_pm_needed_memo'
# Stored repair claim states that keep a repair live (review_repair._LIVE_CLAIM_STATES).
_LIVE_REPAIR_CLAIMS = ('CLAIMED', 'DISPATCHED', 'UNKNOWN')
_HEX40 = re.compile(r'[0-9a-f]{40}')
# Lineage states after which task advance takes no further step.
_FINISHED_LINEAGE = frozenset(('CLOSED', 'DROPPED'))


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
    pending, dispatching or outcome-unknown run that holds the route, else None).

    Raises on any shape it cannot judge.
    """
    developer = record.get('developer')
    if developer is None:
        return None, None, (), None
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
    return route if live else None, facts, finished, age


def _route_runs(finished):
    """Route -> identity of its finished runs (None: no run); unreadable routes omitted."""
    runs = {}
    for route in DEVELOPER_ROUTES:
        found = finished.get(route, set())
        if None not in found:
            runs[route] = _digest(sorted(found)) if found else None
    return runs


def _scan_pass(store, memo):
    """One pass: (record keys taken before use, busy routes and their Task IDs,
    gw-agent facts by Task ID, finished-run identities by route, (route, age
    limit) of each pending, dispatching or outcome-unknown run by Task ID)."""
    keys, busy, gw_agent, finished, running = {}, {}, {}, {}, {}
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
            route, facts, runs, age = summary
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
    return keys, busy, gw_agent, finished, running


def _unchanged(store, keys):
    """True when the store still holds exactly these records, each with the same key."""
    return (store.task_ids() == list(keys) and
            all(key is not None and record_key(store, task_id) == key
                for task_id, key in keys.items()))


def _scan_records(store, memo):
    """(busy routes and their Task IDs, gw-agent facts by Task ID, finished-run
    identities by route, pending, dispatching or outcome-unknown runs by Task ID)
    over every Task of every PM session.

    A pass counts only when no Task was added, removed or changed up to its
    final check, so a summary of a replaced record is never used. Raises when
    no pass is stable.
    """
    for _ in range(_SCAN_ATTEMPTS):
        keys, busy, gw_agent, finished, running = _scan_pass(store, memo)
        if _unchanged(store, keys):
            return busy, gw_agent, _route_runs(finished), running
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
    busy, gw_agent, _finished, running = scan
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


def _developer_route(developer):
    """The Developer route of a stored Developer block; raises when it names none."""
    profile = worker_dispatch.stored_worker_id(developer['provider_profile'])
    route = worker_dispatch.worker_key_for(profile)
    if route not in DEVELOPER_ROUTES:
        raise ValueError('unknown Developer route')
    return route


def _repair_ids(record):
    """The repair Task IDs named by the review repair claims of a Task record."""
    claims = record.get('review_repair_claims')
    if type(claims) is not list:
        return ()
    return tuple(sorted({claim['repair_task_id'] for claim in claims
                         if type(claim) is dict and
                         type(claim.get('repair_task_id')) is str}))


def _finished(record):
    """True for an abandoned Task or one whose lineage takes no further step."""
    line = record.get('lineage')
    return (record.get('abandonment') is not None or
            (type(line) is dict and line.get('state') in _FINISHED_LINEAGE))


def _no_github(_path):
    """The GitHub reader handed to task advance's stored-refusal check: it never reads."""
    raise OSError('the idle reminder reads no GitHub')


def _repair_claim_family(claim):
    """The family of a stored repair claim, as review_repair names it."""
    return claim.get('family', 'pr-%s' % (claim.get('pr'),))


def _repair_stops_for_pm(store, record, step, number, head):
    """True when the review repair dispatcher would stop this Task for the PM (F1).

    Reproduces, from the stored repair claims and the chain's review repair
    count alone, the conditions under which ``review_repair.repair_review`` with
    ``auto=True`` refuses ``REVIEW_REPAIR_PM_REQUIRED``. Nothing is claimed,
    locked, written or dispatched, and ``review_repair`` is not called.

    - the chain count (``lineage_counts.chain_review_repairs``: the Task, its
      predecessors and successors, every PR family except ``-ec2``) is in doubt:
      the dispatcher treats a count in doubt as used;
    - the step is a repair retry: the retried claim is itself counted, so the
      count is never 0;
    - the step is a new repair and the count is not 0, unless the head already
      holds one live claim of this Task's own PR family (CLAIMED, DISPATCHED or
      UNKNOWN) bound to the failed verdict's version, and it is the only review
      repair of the whole chain: the dispatcher then replays that claim instead
      of spending another repair. ``repair_review`` finds an existing claim of a
      versioned packet only by PR, head and the packet's version, so a live claim
      of an older version is no replay: the dispatcher refuses.

    The failed verdict's version is that of the highest-version review claim of
    the PR and head (``task_advance._head_review_claim``, the claim ``decide``
    chose), which is the claim the review repair packet names. A version that
    cannot be read, or is outside 1..9999, leaves the replay unproven, so the
    Task is listed (the cautious side). A replay of a direct-route claim whose
    dispatch boundary is still PREPARED is not exempted here either, so such a
    Task is listed too.
    """
    from . import lineage_counts, task_advance

    try:
        used = lineage_counts.chain_review_repairs(store, record)
    except Exception:
        return True
    if type(used) is not int or isinstance(used, bool):
        return True
    if used == 0:
        return False
    if step == 'REPAIR_RETRY' or used != 1:
        return True
    try:
        review = task_advance._head_review_claim(record, number, head)
    except Exception:
        return True
    version = review.get('version') if type(review) is dict else None
    if type(version) is not int or isinstance(version, bool) or not 1 <= version <= 9999:
        return True
    claims = record.get('review_repair_claims')
    family = 'pr-%s' % (number,)
    live = [claim for claim in claims if type(claim) is dict and
            claim.get('pr') == number and claim.get('head_sha') == head and
            type(claim.get('version')) is int and claim['version'] == version and
            _repair_claim_family(claim) == family and
            claim.get('state') in _LIVE_REPAIR_CLAIMS] if type(claims) is list else []
    return len(live) != 1


def _stored_refusal_stop(store, record, number, head, d6, pr):
    """(re-run version, fixed code) of a stored review refusal, from records alone (F2).

    A review claim left UNKNOWN with a fixed failure reason is a refused
    review: nothing was posted. Task advance re-runs it once, and only when the
    stored signals allow it. This asks the same ``task_advance`` check, with a
    GitHub reader that never reads, so only the signals stored in the TaskStore
    and the refusal receipt are used: the receipt (missing or invalid), a re-run
    already done, a changed Task contract, or an attempt that may still be live.

    Three answers, none of them collapsed into another:

    - (None, code): a stored signal refuses the re-run; the PM must act;
    - (version, None): the re-run is positively allowed (the check found the
      verdict absent; with the reader above this does not happen);
    - (None, None): the stored signals do not rule the re-run out, but whether a
      verdict was posted after all can only be read from GitHub. The next step
      cannot be decided from the records, so the caller must keep the Task
      listed; it is never read as "no PM action".
    """
    from . import task_advance

    claim = task_advance._head_review_claim(record, number, head)
    return task_advance._review_refusal_rerun(
        record, claim, d6, pr, store, _no_github)


def _record_decision(store, record):
    """(step, codes) that task advance would decide for this Task, from records alone."""
    step, codes, _volatile = _decide_record(store, record)
    return step, codes


def _decide_record(store, record):
    """(step, codes, volatile) that task advance would decide for this Task.

    The same ``task_advance.decide``, ``derive_repair_state`` and
    ``unknown_repair_reason`` that task advance uses, over snapshots built from
    the stored Task: no D6 is observed, no PR is read, and no Git command, GitHub
    call, provider or process list is used. The published PR, if any, is taken as
    open at its recorded head with a clean D6 at that head. A D6 that is not
    observed cannot show that an unknown repair left nothing behind, so an
    unknown repair outcome always stays one for the PM. A Developer run that is
    still pending or dispatching is live: nothing is due from the PM yet.

    Stops that task advance finds only while it acts are derived read-only
    (#3195 F1, F2): a repair the dispatcher would refuse ``REVIEW_REPAIR_PM_REQUIRED``
    (``_repair_stops_for_pm``), returned as ``STOPPED`` with that code, and a
    stored review refusal that cannot be re-run (``_stored_refusal_stop``),
    returned as ``RECORD_REVIEW_RESULT`` with its fixed code (or, when several
    claims sit on the head, as ``REVIEW_UNUSABLE_STOPPED`` with that code). When
    no stored signal refuses the re-run, the re-run is still not proven: task
    advance needs a GitHub read to show that no verdict was posted, and this
    makes none. Such a Task cannot be decided from the records, so it stays one
    for the PM: a single claim is returned as ``DECISION_UNAVAILABLE`` and
    several claims stay ``REVIEW_UNUSABLE_STOPPED`` (without a code). Only a
    positively allowed re-run is left to task advance. A refusal of
    ``review_result.record_review_result`` that leaves nothing stored in the
    TaskStore is out of scope: it cannot be told from the records.

    ``volatile`` is True when the answer also depends on records other than this
    Task and its repair Tasks (the chain's claims, the refusal receipt), so it
    must not be reused.
    """
    from . import task_advance  # imported here: task_advance is a large module

    developer = record['developer']
    if developer.get('state') in _RUNNING_STATES:
        return 'RUNNING', [], False
    published = record.get('published_pr')
    number = published.get('pr') if type(published) is dict else None
    head = published.get('head_sha') if type(published) is dict else None
    if (type(number) is int and not isinstance(number, bool) and 1 <= number <= 9999999
            and type(head) is str and _HEX40.fullmatch(head) is not None):
        pr = {'number': number, 'head': {'sha': head}, 'state': 'open', 'merged': False}
        d6 = {'dirty': False, 'state': 'CLEAN', 'result_head': head,
              'recorded_result_head': head}
    else:
        pr = d6 = None
    stored = record.get('review_repair_claims')
    repair_claims = []
    for claim in stored if type(stored) is list else []:
        if type(claim) is not dict:
            continue
        repair_record = None
        try:
            repair_record = store.get(claim['repair_task_id'])
            state = (task_advance.derive_repair_state(repair_record)
                     if type(repair_record) is dict else 'RECORD_UNAVAILABLE')
        except Exception:
            state = 'RECORD_UNAVAILABLE'
        extra = {}
        if state == 'UNKNOWN' and claim.get('state') == 'DISPATCHED':
            try:
                extra['unknown_reason'] = task_advance.unknown_repair_reason(
                    repair_record, claim, None, None)
            except Exception:
                extra['unknown_reason'] = 'REPAIR_OUTCOME_CHECK_FAILED'
        repair_claims.append(dict(claim, repair_state=state, **extra))
    related = {'events': record.get('completion_events', []),
               'repair_claims': repair_claims}
    step = task_advance.decide(record, d6, pr, related)
    if pr is None:
        return step, [], False
    if step in ('REPAIR_REVIEW', 'REPAIR_RETRY'):
        if _repair_stops_for_pm(store, record, step, number, head):
            return 'STOPPED', [REVIEW_REPAIR_PM_REQUIRED], True
        return step, [], True
    if step == 'REVIEW_REDISPATCH':
        version, code = _stored_refusal_stop(store, record, number, head, d6, pr)
        if code is not None:
            return 'RECORD_REVIEW_RESULT', [code], True
        if version is not None:
            return step, [], True
        # No stored signal refuses the re-run, but only a GitHub read could
        # allow it: the next step is undecidable from the records (F1 of v3).
        return DECISION_UNAVAILABLE, [], True
    if step == 'REVIEW_UNUSABLE_STOPPED':
        # Several claims on the head: task advance still tries the one bounded
        # re-run of the newest stored refusal (F2 of the v1 review). The stop
        # stays for the PM unless that re-run is positively allowed, which needs
        # a GitHub read this derivation never makes (F1 of v3).
        version, code = _stored_refusal_stop(store, record, number, head, d6, pr)
        if code is not None:
            return step, [code], True
        if version is not None:
            return 'REVIEW_REDISPATCH', [], True
        return step, [], True
    return step, [], False


_DEFAULT_DECISION = _record_decision


def _needed_code(step, codes):
    """The fixed code for a decision that needs the PM, else None.

    ``DECISION_UNAVAILABLE`` is the step of a decision that cannot be made from
    the records (``_decide_record``); it needs the PM like a decision that fails.
    Any other step is left to task advance.
    """
    if type(step) is not str or type(codes) is not list:
        raise ValueError('decision has no step')
    if step in PM_NEEDED_STEPS or step == DECISION_UNAVAILABLE:
        return step
    if step == 'STOPPED' and REVIEW_REPAIR_PM_REQUIRED in codes:
        return REVIEW_REPAIR_PM_REQUIRED
    if step == 'RECORD_REVIEW_RESULT' and codes:
        return REVIEW_RESULT_REFUSED
    return None


def _repair_routes(store, record):
    """The routes of the readable repair Tasks of this Task's dispatched repairs."""
    routes = set()
    stored = record.get('review_repair_claims')
    for claim in stored if type(stored) is list else []:
        if type(claim) is dict and claim.get('state') == 'DISPATCHED':
            try:
                routes.add(_developer_route(store.get(claim['repair_task_id'])['developer']))
            except Exception:
                continue
    return routes


def _outcome(store, record, decision):
    """(outcome, volatile, decided) for one Task.

    ``outcome`` is ``None`` when no PM action is due for this Task, else
    (routes or None, code). ``routes`` is None when the Task's route cannot be
    read: it then counts for every route. A decision that fails counts as needing
    the PM. ``volatile`` is True when the answer depends on more than this Task's
    record and those of its repair Tasks (see ``_decide_record``), so it is never
    cached; it is only ever True for the real decision. ``decided`` is False for
    an abandoned or closed Task and one with no Developer run: no decision was
    made for it, so it decides nothing for the repair Tasks it names.
    """
    if type(record) is not dict:
        raise ValueError('record is not an object')
    developer = record.get('developer')
    if developer is None or _finished(record):
        return None, False, False
    route = _developer_route(developer)
    volatile = False
    try:
        if decision is _DEFAULT_DECISION:
            step, codes, volatile = _decide_record(store, record)
        else:
            step, codes = decision(store, record)
        code = _needed_code(step, codes)
    except Exception:
        code = DECISION_UNAVAILABLE
        volatile = decision is _DEFAULT_DECISION
    if code is None:
        return None, volatile, True
    return ((tuple(sorted({route} | _repair_routes(store, record))), code),
            volatile, True)


def _key(store, task_id):
    """The record's file key, or None when it cannot be read (never cached)."""
    try:
        return record_key(store, task_id)
    except Exception:
        return None


def _deps_current(store, deps):
    return all(_key(store, task_id) == key for task_id, key in deps)


def _task_entry(store, directory, task_id, decision, memo):
    """(repair Task IDs, ``_outcome``, decided) of one Task; an unreadable record is
    (no repairs, (None, RECORD_UNAVAILABLE), False).

    With ``memo`` (the real decision only), the answer is reused while the record
    file and those of its repair Tasks are unchanged.
    """
    key = _key(store, task_id)
    cached = None if memo is None else memo.get(task_id)
    if (key is not None and cached is not None and cached[0] == key and
            _deps_current(store, cached[1])):
        return cached[2], cached[3], cached[4]
    try:
        record = store._read_at(directory, task_id, validate=False)
        repairs = _repair_ids(record)
        deps = tuple((repair_id, _key(store, repair_id)) for repair_id in repairs)
        outcome, volatile, decided = _outcome(store, record, decision)
    except Exception:
        if memo is not None:
            memo.pop(task_id, None)
        return (), (None, RECORD_UNAVAILABLE), False
    if memo is not None:
        if (not volatile and key is not None and all(dep[1] is not None for dep in deps) and
                _key(store, task_id) == key):
            memo[task_id] = (key, deps, repairs, outcome, decided)
        else:
            memo.pop(task_id, None)
    return repairs, outcome, decided


def pm_needed(store, *, decision=None, rescan=True):
    """Route -> [{'task_id', 'code'}, ...]: Tasks whose next step needs the PM (#3195).

    Read-only: the Task records are read and nothing is written, dispatched or
    run. A Task is listed under its own Developer route (and under the route of
    a dispatched repair), once, when the decision for it is one of
    ``PM_NEEDED_STEPS``, a repair that needs the PM (``REVIEW_REPAIR_PM_REQUIRED``)
    or a refused review-result record (``REVIEW_RESULT_REFUSED``). A Task with a
    live run or repair, an abandoned or closed Task and a Task with no Developer
    run are not listed. The repair Task of another Task is left to that Task
    only while that Task was decided (it is neither abandoned, closed nor
    unreadable); a repair Task named only by a Task that decides nothing is
    judged on its own. An unreadable repair Task is dropped only when the
    deciding Task that names it reports an outcome itself. A record that cannot
    be read, or whose decision fails or cannot be made from the records, is
    listed with ``RECORD_UNAVAILABLE`` or ``DECISION_UNAVAILABLE``, and one
    whose route is unknown under every Developer route. Only routes with an
    entry appear.

    With the default decision, ``REVIEW_REPAIR_PM_REQUIRED`` is derived from the
    stored repair claims and the chain's review repair count, and
    ``REVIEW_RESULT_REFUSED`` from a review claim stored UNKNOWN with a failure
    reason whose refusal receipt does not allow the one re-run (``_decide_record``).
    A stored refusal whose re-run only a GitHub read could allow is not left to
    task advance: it is listed with ``DECISION_UNAVAILABLE`` (a single claim) or
    ``REVIEW_UNUSABLE_STOPPED`` (several claims). Not covered, because the
    records do not show it: a refusal of the review result record that leaves
    nothing stored.

    ``decision(store, record)`` returns (step, codes); it defaults to
    ``_record_decision``. ``rescan=False`` reuses the last answer of this store
    instance, for a caller that knows the store is unchanged. Raises OSError
    when the Tasks cannot be listed.
    """
    chosen = _record_decision if decision is None else decision
    memoize = chosen is _DEFAULT_DECISION
    state = store.__dict__.setdefault(_PM_MEMO, {'records': {}})
    if not rescan and memoize and 'result' in state:
        return state['result']
    state.pop('result', None)
    task_ids = store.task_ids()
    entries, covered, reported = [], set(), set()
    directory = store._dirfd(create=False) if task_ids else None
    if task_ids and directory is None:
        raise OSError('Task store root is gone')
    try:
        for task_id in task_ids:
            repairs, outcome, decided = _task_entry(
                store, directory, task_id, chosen, state['records'] if memoize else None)
            # A repair Task is left to the Task that names it only when that Task
            # was decided (an abandoned, closed or unreadable one decides nothing).
            if decided:
                covered.update(repairs)
                if outcome is not None:
                    reported.update(repairs)
            if outcome is not None:
                entries.append((task_id, outcome))
    finally:
        if directory is not None:
            os.close(directory)
    needed = {}
    for task_id, (routes, code) in entries:
        if task_id in reported:
            continue
        # An unreadable repair Task is dropped only when the deciding Task that
        # names it reports its own outcome; otherwise nothing else shows it.
        if task_id in covered and code != RECORD_UNAVAILABLE:
            continue
        for route in DEVELOPER_ROUTES if routes is None else routes:
            needed.setdefault(route, []).append({'task_id': task_id, 'code': code})
    result = {route: sorted(items, key=lambda item: item['task_id'])
              for route, items in sorted(needed.items())}
    if memoize:
        state['result'] = result
    return result
