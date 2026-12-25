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

The Workers are shared by all projects, so in a command the scan covers every
stored record, not only those ``TaskStore.task_ids`` lists for the selected
project. A Task of another project counts only for the route it holds: the view
shows its route and its Task ID, and it is in no PM-needed list, no finished-run
identity and no gw-agent failure fact (the dispatch gate reads those for the
selected project only). Such a record that cannot be judged makes the view
doubtful like any other. A store used without the command rule has no such Task.

Task records are parsed without full validation; the inbox passes
``unreadable_records`` from its own validated scan. Each TaskStore instance
keeps a per-record summary in memory, reused only while the record file's
metadata (and that of the repair Tasks it names) is unchanged, so a waiting
inbox does not reparse unchanged records. The inbox read carries the summaries
of finished Tasks and of other projects' Tasks to the next process
(finished_task_facts, #5086); this module itself writes nothing.

#3195 PM-needed Tasks. ``pm_needed`` names, per Developer route, the Tasks that
need a PM action. It is a read-only derivation from the stored Task records and
the same decision function ``task advance`` uses (``task_advance.decide``,
``task_advance.derive_repair_state``), fed with snapshots built from the record
alone: no process list, provider, GitHub read or write, or Git command. The
rule is inverted: a Task needs the PM unless its next step is in
``AUTOMATIC_OR_RUNNING_STEPS``, the one list this module owns. Every other
outcome is PM-needed: an unknown or future step code, a missing step, a claim
in an unknown or unfinished state, an unreadable repair Task and a record that
cannot be judged. A record that cannot be read at all does not hide the other
Tasks: it is listed under ``UNATTRIBUTED``. Only a finished Task (abandoned, a
lineage in an end state, a recorded merge, or a valid merged_into marker by
``task_store.valid_merged_into``, #3424) and a Task without a Developer route
are left out. A lineage that ended as STOPPED or FAILED_FINAL is left out here
even though ``needs_pm`` stays conservative for a record it is given directly.
A Task that a newer Task continues (the newer record names it in
``continues``) is left out too. A Developer run that holds its route is already
shown by ``busy`` and ``stale_runs``, so it is a running step here, not a
PM-needed one.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import pinned_scan_once, worker_availability, worker_dispatch
from .task_index import record_key
from .task_store import _developer_timeout_max_seconds, valid_merged_into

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

# #3195: the next steps that need no PM action, because llmtool takes them by
# itself or the work is already running. This is the only list; any step that
# is not in it (including an unknown or future one, or no step at all) needs
# the PM. DEVELOPER_RUNNING is a Developer run that holds its route (pending,
# dispatching, or outcome-unknown with cleanup not confirmed); WAITING_REPAIR
# is a live repair Task that has not reported. The other steps are the ones
# ``task advance`` takes without a decision of the PM's. RECORD_REVIEW_RESULT,
# NEEDS_ATTENTION and WAITING_OWNER are deliberately not in it.
AUTOMATIC_OR_RUNNING_STEPS = frozenset((
    'DEVELOPER_RUNNING', 'WAITING_REPAIR', 'PUBLISH', 'RUN_REMOTE_TEST',
    'DISPATCH_REVIEW'))
# Steps this module names for a record it cannot trust; none is in the list above.
STEP_RECORD_UNREADABLE = 'RECORD_UNREADABLE'
# The ``pm_needed`` key of a Task that needs the PM but has no readable Developer
# route (an unreadable record). It is not a route and is never reminded.
UNATTRIBUTED = 'unattributed'
STEP_REVIEW_CLAIM_STATE_UNKNOWN = 'REVIEW_CLAIM_STATE_UNKNOWN'
STEP_REVIEW_CLAIMS_AMBIGUOUS = 'REVIEW_CLAIMS_AMBIGUOUS'
STEP_REVIEW_CLAIM_REFUSED = 'REVIEW_CLAIM_REFUSED'
STEP_REPAIR_CLAIM_NOT_LIVE = 'REPAIR_CLAIM_NOT_LIVE'
STEP_REPAIR_RECORD_UNAVAILABLE = 'REPAIR_TASK_RECORD_UNAVAILABLE'
_FINISHED_LINEAGE_STATES = ('CLOSED', 'DROPPED')
_ENDED_LINEAGE_STATES = ('STOPPED', 'FAILED_FINAL')
_REVIEW_CLAIM_STATES = ('CLAIMED', 'DISPATCHED', 'COMPLETED', 'UNKNOWN')
_HEX32 = re.compile(r'[0-9a-f]{32}')
_HEX40 = re.compile(r'[0-9a-f]{40}')
_REPAIR_NOT_VERIFIED = 'REPAIR_STATE_NOT_VERIFIED'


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


def step_needs_pm(step):
    """True unless ``step`` is in AUTOMATIC_OR_RUNNING_STEPS.

    An unknown or future code, None and a value that is not a string all need
    the PM.
    """
    return type(step) is not str or step not in AUTOMATIC_OR_RUNNING_STEPS


def _finished(record):
    """True for a Task that needs nothing more: abandoned, closed, dropped,
    merged or carrying a valid merged_into marker (#3424)."""
    from . import task_submission_cli

    if record.get('abandonment') is not None:
        return True
    # #3424: the Task store reads a valid merged_into marker (#3308) as COMPLETED,
    # so the reminder does too. The store's own rule decides validity; a marker
    # with wrong keys, the Task's own ID or a PR out of range is not finished.
    if valid_merged_into(record.get('merged_into'), task_id=record.get('task_id')):
        return True
    lineage = record.get('lineage')
    if type(lineage) is dict and lineage.get('state') in _FINISHED_LINEAGE_STATES:
        return True
    attempt = record.get('merge_attempt')
    if type(attempt) is dict and attempt.get('state') == 'MERGED':
        return True
    return task_submission_cli.recorded_github_merge(record) is not None


def _is_finished(record):
    """True only for a readable record that ``_finished`` accepts; any doubt is False."""
    try:
        return type(record) is dict and _finished(record)
    except Exception:
        return False


def _ended_lineage(record):
    """True when the lineage ended as STOPPED or FAILED_FINAL.

    ``needs_pm`` stays conservative for a record it is given directly; the PM
    inbox leaves such a Task out because its lineage has ended. Any doubt is
    False, so the Task stays visible.
    """
    try:
        lineage = record.get('lineage')
        return (type(lineage) is dict and
                lineage.get('state') in _ENDED_LINEAGE_STATES)
    except Exception:
        return False


def _continues(record):
    """The Task ID this record names in ``continues``, or None when absent or unreadable."""
    try:
        value = record.get('continues')
        if (type(value) is str and _HEX32.fullmatch(value) is not None and
                value != record.get('task_id')):
            return value
    except Exception:
        pass
    return None


def _snapshots(record):
    """(D6, PR) snapshots built from the record alone, or (None, None) when unpublished.

    The record's published PR and head stand in for what ``task advance`` reads
    from the D6 and from GitHub. Nothing is read; a published PR of a wrong
    shape raises, so the Task is judged PM-needed.
    """
    published = record.get('published_pr')
    if published is None:
        return None, None
    number = published.get('pr') if type(published) is dict else None
    head = published.get('head_sha') if type(published) is dict else None
    if (type(number) is not int or isinstance(number, bool) or not 1 <= number <= 9999999 or
            type(head) is not str or _HEX40.fullmatch(head) is None):
        raise ValueError('published PR is not readable')
    return ({'result_head': head, 'recorded_result_head': head, 'dirty': False,
             'state': 'CLEAN'},
            {'number': number, 'head': {'sha': head}, 'state': 'open', 'merged': False})


def _related(record, read_child):
    """The ``related`` argument of ``task_advance.decide``, from the record and its repair Tasks.

    A repair Task that cannot be read is RECORD_UNAVAILABLE. A repair whose
    outcome is UNKNOWN is never judged retryable here, as that needs the D6.
    """
    from . import task_advance

    # A field that was never written reads as empty; one of another type is in doubt.
    claims = [] if record.get('review_repair_claims') is None else record['review_repair_claims']
    events = [] if record.get('completion_events') is None else record['completion_events']
    if type(claims) is not list or type(events) is not list:
        raise ValueError('claims or events are not readable')
    repair_claims = []
    for claim in claims:
        if type(claim) is not dict:
            raise ValueError('repair claim is not readable')
        repair_state = 'RECORD_UNAVAILABLE'
        try:
            child = read_child(claim['repair_task_id'])
            if type(child) is dict:
                repair_state = task_advance.derive_repair_state(child)
        except Exception:
            repair_state = 'RECORD_UNAVAILABLE'
        extra = ({'unknown_reason': _REPAIR_NOT_VERIFIED}
                 if repair_state == 'UNKNOWN' and claim.get('state') == 'DISPATCHED' else {})
        repair_claims.append(dict(claim, repair_state=repair_state, **extra))
    return {'events': list(events), 'repair_claims': repair_claims}


_AMBIGUOUS = object()


def _current_review_claim(record, reviews, number, head):
    """#3419: the review claim ``decide`` judges at this head, else None or _AMBIGUOUS.

    ``reviews`` are the non-ruling claims at the published PR and head. One claim
    is the current one. With several, ``task_advance._head_review_claim`` (the
    rule ``decide`` applies: highest version) picks it, and it must be the only
    claim with that version. A claim without a readable integer version, or two
    claims sharing the deciding version, are ambiguous: fail closed.
    """
    from . import task_advance

    if not reviews:
        return None
    if len(reviews) == 1:
        return reviews[0]
    versions = [task_advance._claim_version(claim) for claim in reviews]
    if any(version is None for version in versions):
        return _AMBIGUOUS
    chosen = task_advance._head_review_claim(record, number, head)
    version = task_advance._claim_version(chosen)
    if version is None or versions.count(version) != 1:
        return _AMBIGUOUS
    return chosen


def _claim_step(record, related, d6, pr):
    """The step named by a claim this module cannot trust at the published head, else None."""
    from . import task_advance

    raw = record.get('review_dispatch_claim')
    if raw is not None and type(raw) not in (dict, list):
        return STEP_RECORD_UNREADABLE
    if any(type(claim) is not dict for claim in task_advance._claims(record)):
        return STEP_RECORD_UNREADABLE
    head = d6['result_head']
    reviews = [claim for claim in task_advance._non_ruling_claims(record)
               if claim.get('pr') == pr['number'] and claim.get('head_sha') == head]
    if any(type(claim.get('state')) is not str or
           claim['state'] not in _REVIEW_CLAIM_STATES for claim in reviews):
        return STEP_REVIEW_CLAIM_STATE_UNKNOWN
    current = _current_review_claim(record, reviews, pr['number'], head)
    if current is _AMBIGUOUS:
        return STEP_REVIEW_CLAIMS_AMBIGUOUS
    # The claim ``decide`` judges (#3419) still waiting on a Reviewer, or one that
    # ended without a verdict (UNKNOWN, or with a stored refusal), is never an
    # automatic step: ``decide`` may name RUN_REMOTE_TEST for such a head, which
    # would hide it. An older claim at the head does not decide this.
    if current is not None and (current['state'] in ('CLAIMED', 'UNKNOWN') or
                                current.get('failure_reason') is not None):
        return STEP_REVIEW_CLAIM_REFUSED
    repairs = [claim for claim in related['repair_claims'] if claim.get('head_sha') == head]
    if repairs:
        if repairs[-1].get('state') != 'DISPATCHED':
            return STEP_REPAIR_CLAIM_NOT_LIVE
        if repairs[-1]['repair_state'] == 'RECORD_UNAVAILABLE':
            return STEP_REPAIR_RECORD_UNAVAILABLE
    return None


def task_step(record, read_child):
    """The next step of an unfinished Task, from its record alone.

    ``read_child(task_id)`` returns the record of a repair Task or raises. Raises
    on a shape it cannot judge; ``needs_pm`` turns that into a PM-needed Task.
    """
    from . import task_advance

    developer = record.get('developer')
    if type(developer) is not dict:
        return STEP_RECORD_UNREADABLE
    state = developer.get('state')
    if state in _RUNNING_STATES:
        return 'DEVELOPER_RUNNING'
    if state == _OUTCOME_UNKNOWN:
        execution = developer.get('execution')
        if type(execution) is not dict or execution.get('cleanup_status') != 'CONFIRMED':
            return 'DEVELOPER_RUNNING'
    d6, pr = _snapshots(record)
    related = _related(record, read_child)
    if d6 is not None:
        step = _claim_step(record, related, d6, pr)
        if step is not None:
            return step
    return task_advance.decide(record, d6, pr, related)


def needs_pm(record, read_child):
    """True when the Task needs a PM action; any doubt counts as a need.

    False only for a finished Task, or a Task whose next step is in
    AUTOMATIC_OR_RUNNING_STEPS. A record that is not a dict, or that raises
    while it is judged, needs the PM.
    """
    try:
        if type(record) is not dict:
            return True
        if _finished(record):
            return False
        return step_needs_pm(task_step(record, read_child))
    except Exception:
        return True


def _developer_route(record):
    """The Developer route a Task is attributed to, or None (no Developer, unknown route)."""
    try:
        developer = record.get('developer')
        if type(developer) is not dict:
            return None
        route = worker_dispatch.worker_key_for(
            worker_dispatch.stored_worker_id(developer['provider_profile']))
        return route if route in DEVELOPER_ROUTES else None
    except Exception:
        return None


def _summarize_other(record):
    """``_summarize`` of another project's Task, reduced to the run holding a route."""
    route, _facts, _finished_runs, age = _summarize(record)
    return route, None, (), age


def _pm_need(store, directory, record):
    """(route or None, whether the Task needs the PM, {repair Task ID: record key}).

    The keys are taken before each repair Task is read, so the summary is reused
    only while the repair Tasks it depends on are unchanged too.
    """
    keys = {}

    def read_child(task_id):
        if type(task_id) is not str or _HEX32.fullmatch(task_id) is None:
            raise ValueError('repair Task ID is not readable')
        keys[task_id] = record_key(store, task_id)
        return store._read_at(directory, task_id, validate=False)

    route = _developer_route(record)
    needed = (route is not None and not _ended_lineage(record) and
              needs_pm(record, read_child))
    return route, needed, keys


def _children_unchanged(store, keys):
    return all(record_key(store, task_id) == key for task_id, key in keys.items())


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
    limit) of each pending, dispatching or outcome-unknown run by Task ID,
    Task IDs that need the PM by route, Task IDs the route view cannot read).

    A record that cannot be read or summarized is listed in the last set and,
    unless finished, among the Tasks that need the PM; it ends no pass. A Task
    named by a readable record's ``continues`` is left out of the PM-needed
    map, also when that newer record appeared after the previous scan. A Task of
    another project is only in the busy, running and unreadable parts."""
    keys, busy, gw_agent, finished, running, needs = {}, {}, {}, {}, {}, {}
    continued = set()
    unreadable = set()
    directory = None
    try:
        # Every stored Task, listed before the selected project's Tasks, so a Task
        # created between the two lists is never taken for one of another project.
        stored = store._all_task_ids()
        own = set(store.task_ids())
        for task_id in stored:
            other = task_id not in own
            key = keys[task_id] = record_key(store, task_id)
            cached = memo.get(task_id)
            if (key is not None and cached is not None and cached[0] == key and
                    cached[4] == other and _children_unchanged(store, cached[2][2])):
                summary, need = cached[1], cached[2]
                continues = cached[3]
            else:
                if directory is None:
                    directory = store._dirfd(create=False)
                    if directory is None:
                        raise OSError('Task store root is gone')
                memo.pop(task_id, None)
                try:
                    record = (store._read_raw_at(directory, task_id)[0] if other else
                              store._read_at(directory, task_id, validate=False))
                except Exception:
                    # An unreadable record is kept out of the route view, but it
                    # never hides the other Tasks: it is shown as needing attention.
                    unreadable.add(task_id)
                    if not other:
                        needs.setdefault(UNATTRIBUTED, set()).add(task_id)
                    continue
                need = (None, False, {}) if other else _pm_need(store, directory, record)
                continues = None if other else _continues(record)
                if continues is not None:
                    continued.add(continues)
                try:
                    summary = _summarize_other(record) if other else _summarize(record)
                except Exception:
                    # The route view cannot be trusted; the PM-needed view still
                    # shows it (under its route, else unattributed) unless finished.
                    unreadable.add(task_id)
                    if other:
                        # Never a PM-needed Task here. An idle note reads the view
                        # past unreadable records, so its route is held as doubtful.
                        route = _developer_route(record)
                        if route is not None:
                            running[task_id] = (route, ())
                        continue
                    if not _is_finished(record) and not _ended_lineage(record):
                        needs.setdefault(
                            UNATTRIBUTED if need[0] is None else need[0], set()).add(task_id)
                    continue
                # Keep the summary only if the file did not change around the read.
                if key is not None and record_key(store, task_id) == key:
                    # The last field says whether another process may use it too.
                    memo[task_id] = (key, summary, need, continues, other,
                                     other or _is_finished(record))
            if continues is not None:
                continued.add(continues)
            route, facts, runs, age = summary
            if route is not None:
                busy.setdefault(route, set()).add(task_id)
            if age is not None:
                running[task_id] = (route, age)
            if facts is not None:
                gw_agent[task_id] = facts
            for finished_route, identity in runs:
                finished.setdefault(finished_route, set()).add(identity)
            if need[1]:
                needs.setdefault(need[0], set()).add(task_id)
    finally:
        if directory is not None:
            os.close(directory)
    remaining = {}
    for route, task_ids in needs.items():
        outstanding = task_ids - continued
        if outstanding:
            remaining[route] = outstanding
    return keys, busy, gw_agent, finished, running, remaining, unreadable


def _unchanged(store, keys):
    """True when the store still holds exactly these records, each with the same key."""
    return (store._all_task_ids() == list(keys) and
            all(key is not None and record_key(store, task_id) == key
                for task_id, key in keys.items()))


def _scan_records(store, memo):
    """(busy routes and their Task IDs, gw-agent facts by Task ID, finished-run
    identities by route, pending, dispatching or outcome-unknown runs by Task ID,
    Task IDs that need the PM by route) over every Task of every PM session.

    A pass counts only when no Task was added, removed or changed up to its
    final check, so a summary of a replaced record is never used. Raises when
    no pass is stable.
    """
    with pinned_scan_once.scan():
        for _ in range(_SCAN_ATTEMPTS):
            keys, busy, gw_agent, finished, running, needs, unreadable = _scan_pass(store, memo)
            if _unchanged(store, keys):
                return busy, gw_agent, _route_runs(finished), running, needs, unreadable
    raise OSError('Task records kept changing')


def _full_scan(store, rescan):
    """The record scan with its unreadable Task IDs (the last element), or None.

    A Task that cannot be read does not fail the scan: the other Tasks are still
    judged. None only when the store itself cannot be scanned.
    """
    try:
        state = store.__dict__.setdefault(_MEMO, {'records': {}})
        if rescan or 'scan' not in state:
            state['scan'] = None
            state['scan'] = _scan_records(store, state['records'])
        return state['scan']
    except Exception:
        # Fail closed: _scan_records left state['scan'] as None.
        return None


def _runs(store, unreadable_records, rescan):
    """The record scan for the route view, or None when any record cannot be read."""
    scan = _full_scan(store, rescan)
    if scan is None or unreadable_records or scan[5]:
        return None
    return scan[:5]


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


def pm_needed(store, *, unreadable_records=False, rescan=False):
    """{route: sorted Task IDs} of the Tasks that need a PM action, or None in doubt.

    The map has an entry only for a route with such a Task. A Task whose lineage
    ended as STOPPED or FAILED_FINAL is left out, and so is a Task that a newer
    Task continues. An unreadable Task never hides the others: it
    is listed under ``UNATTRIBUTED``, a Task whose route cannot be read too. None
    only when the store itself cannot be scanned
    (a store that keeps changing): the caller must not read it as "no Task needs
    the PM". ``unreadable_records`` (the caller's own validated scan found an
    unreadable Task) does not stop the scan. ``rescan=False`` reuses this store
    instance's last scan, like ``observe``. Writes nothing.
    """
    scan = _full_scan(store, rescan)
    if scan is None:
        return None
    return {route: sorted(task_ids) for route, task_ids in sorted(scan[4].items())}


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
    busy, gw_agent, _finished, running, _needs = scan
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
