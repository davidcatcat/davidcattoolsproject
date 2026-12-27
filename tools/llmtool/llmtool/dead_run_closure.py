"""#4026: name the dead Developer runs that are safe to end as a group.

A Task whose Developer run ended without a stored result can stay in the PM
inbox for good when nobody ends it. This module only reads the Task records it
is given and reports which of them a later command may end together. It writes
nothing: no Task record, completion event, acknowledgement or sidecar.

A Task is named only when all of these hold:

* its Developer run has finished and stored no result. A pending or dispatching
  run is still running. A DEVELOPER_OUTCOME_UNKNOWN run is over only when its
  recorded cleanup is CONFIRMED, or when it is an old run on this machine
  whose worktree is gone (below); otherwise its outcome is unknown. A
  DEVELOPER_RESPONDED run, or any finished run holding an artifact (or an
  artifact digest), stored a result;
* it has no ``published_pr``, no ``merge_attempt`` and neither a review claim
  (``review_dispatch_claim``) nor a repair claim (``review_repair_claims``, or
  ``project_check_repair`` for a project's check repair);
* no other given Task continues it (its ``continues`` names this Task), repairs
  it (its ``repair_packet`` names this Task) or lists it in its lineage as the
  Task it took over from (``lineage.replaces``);
* it is not itself a repair run whose repaired Task has not ended;
* a record whose refusal the end-of-Task worktree cleanup keeps as evidence is
  not named (the cleanup's own ``_refusal_sensitive`` test decides that);
* its lineage is absent or ended (CLOSED, DROPPED, STOPPED, FAILED_FINAL);
* it is not already ended (abandoned, merged, or a valid ``merged_into``);
* it belongs to the given PM session.

An outcome-unknown run without a confirmed cleanup also counts as over when the
caller lists its Task in ``removed_worktrees`` and gives the time ``now``, its
record names no remote place, and it is older than the stale-run limit of
``idle_route_reminder``. A record without a ``timeout_seconds`` field (written
before the field existed) is judged by the same limit with the largest timeout a
Developer run may have, so it waits the longest; a stored timeout that is not
valid never proves the age. The caller lists a Task there only when it was named on
the command line, its PM session is another one that is shown gone, and its
worktree is recorded as removed and is absent. A fact that is missing or cannot
be read leaves the run out as RUN_OUTCOME_UNKNOWN.

The answer is independent of input order and no input record is changed. A
record that cannot be judged is left out, counted in ``doubt``, and does not
stop the other records from being judged.

``dead_run_closure(records, pm_session, removed_worktrees=(), now=None)``
accepts a list of Task record dicts or a ``{task_id: record}`` mapping and
returns::

    {'pm_session_id', 'safe_to_end', 'end', 'left_out', 'doubt', 'scanned'}

``safe_to_end`` (also ``end``) is the sorted Task IDs safe to end as a group.
``left_out`` is one ``{'task_id', 'reason'}`` entry per other record, sorted;
``doubt`` counts the entries whose reason is ``DOUBT``.
"""

import re

_LINEAGE_ENDED = frozenset(('CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL'))
_RUNNING_STATES = frozenset(('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'))
_FINISHED_STATES = frozenset((
    'DEVELOPER_RESPONDED', 'DEVELOPER_UNAVAILABLE',
    'DEVELOPER_OUTPUT_REJECTED', 'BLOCKED'))
_OUTCOME_UNKNOWN = 'DEVELOPER_OUTCOME_UNKNOWN'
_RESPONDED = 'DEVELOPER_RESPONDED'
# Fields that only a run on a remote host has.
_REMOTE_ONLY_FIELDS = ('stopped_run', 'sandbox_evidence', 'practice_repository')
# The OpenCode ends that record no place when a remote call was cut short, so
# without a recorded place they do not show a run on this machine.
_PLACE_UNSURE_CODES = frozenset((
    'OPENCODE_INTERRUPTED', 'OPENCODE_HOST_TERMINATED', 'OPENCODE_ADAPTER_UNKNOWN'))
_HOST_LINE = 'llmtool run host: '
_HEX32 = re.compile(r'[0-9a-f]{32}')

RUN_NOT_FINISHED = 'RUN_NOT_FINISHED'
RUN_OUTCOME_UNKNOWN = 'RUN_OUTCOME_UNKNOWN'
RUN_STORED_RESULT = 'RUN_STORED_RESULT'
NO_DEVELOPER = 'NO_DEVELOPER'
PUBLISHED_PR = 'PUBLISHED_PR'
MERGE_ATTEMPT = 'MERGE_ATTEMPT'
REVIEW_CLAIM = 'REVIEW_CLAIM'
REPAIR_CLAIM = 'REPAIR_CLAIM'
CONTINUED = 'CONTINUED'
REPAIRED = 'REPAIRED'
REPAIRED_TASK_NOT_ENDED = 'REPAIRED_TASK_NOT_ENDED'
# A repair run named by a repair packet whose original may not have ended.
REPAIR_ORIGINAL_NOT_ENDED = REPAIRED_TASK_NOT_ENDED
REPAIR_TASK_NOT_ENDED = REPAIRED_TASK_NOT_ENDED
REPAIR_NOT_ENDED = REPAIRED_TASK_NOT_ENDED
REFUSAL_EVIDENCE = 'REFUSAL_EVIDENCE'
# The cleanup's evidence reason, under the names callers may use for it.
KEPT_AS_EVIDENCE = REFUSAL_EVIDENCE
EVIDENCE_REFUSAL = REFUSAL_EVIDENCE
REFUSAL_KEPT = REFUSAL_EVIDENCE
LINEAGE_TAKEN_OVER = 'LINEAGE_TAKEN_OVER'
LINEAGE_NOT_ENDED = 'LINEAGE_NOT_ENDED'
ALREADY_ENDED = 'ALREADY_ENDED'
OTHER_PM_SESSION = 'OTHER_PM_SESSION'
DOUBT = 'DOUBT'


def _hex32(value):
    return type(value) is str and _HEX32.fullmatch(value) is not None


def _as_records(records):
    """The given records as a list, without changing the caller's value."""
    if records is None:
        return []
    if isinstance(records, dict):
        return list(records.values())
    return list(records)


def _repair_original(record):
    """The original Task ID named by a repair packet, or None when unreadable."""
    if 'repair_packet' not in record:
        return None
    try:
        from .start_failure import decode_repair_packet
        packet = decode_repair_packet(record.get('repair_packet'))
    except Exception:
        return None
    original = packet.get('task') if type(packet) is dict else None
    return original if _hex32(original) else None


def _links(records):
    """(continued IDs, repaired IDs, lineage-takeover IDs) from every given record."""
    continued, repaired, replaced = set(), set(), set()
    for record in records:
        if type(record) is not dict:
            continue
        previous = record.get('continues')
        if type(previous) is str:
            continued.add(previous)
        lineage = record.get('lineage')
        if type(lineage) is dict:
            targets = lineage.get('replaces')
            for target in targets if type(targets) is list else ():
                if type(target) is str:
                    replaced.add(target)
        original = _repair_original(record)
        if original is not None:
            repaired.add(original)
    return continued, repaired, replaced


def _ran_on_this_machine(developer):
    """True when the run's record names no remote place.

    A recorded place decides alone. A record without one (written before the
    field existed, or by an end that could not tell) must carry no other sign
    of a remote run.
    """
    from . import developer_run_place
    if developer_run_place.FIELD in developer:
        return developer[developer_run_place.FIELD] == developer_run_place.mac()
    if any(name in developer for name in _REMOTE_ONLY_FIELDS):
        return False
    code = developer.get('error_code')
    if type(code) is str and (code.startswith('REMOTE_') or code in _PLACE_UNSURE_CODES):
        return False
    excerpt = developer.get('stderr_excerpt')
    return not (type(excerpt) is str and excerpt.startswith(_HOST_LINE) and
                not excerpt.startswith(_HOST_LINE + 'the Mac'))


def _old_local_run(developer, now):
    """True when the run was on this machine and is past the stale-run limit."""
    try:
        from .idle_route_reminder import _age_limit
        if 'timeout_seconds' not in developer:
            from .task_store import _developer_timeout_max_seconds
            developer = dict(developer, timeout_seconds=_developer_timeout_max_seconds())
        age = _age_limit(developer)
        return (bool(age) and now - age[0] > age[1] and
                _ran_on_this_machine(developer))
    except Exception:
        return False


def _developer_reason(developer, worktree_removed=False, now=None):
    """The reason the Developer side is not a dead finished run, or None."""
    if developer is None:
        return NO_DEVELOPER
    if type(developer) is not dict:
        return DOUBT
    state = developer.get('state')
    if state in _RUNNING_STATES:
        return RUN_NOT_FINISHED
    if state == _OUTCOME_UNKNOWN:
        execution = developer.get('execution')
        if ((type(execution) is not dict or
                execution.get('cleanup_status') != 'CONFIRMED') and
                not (worktree_removed and _old_local_run(developer, now))):
            return RUN_OUTCOME_UNKNOWN
    elif state not in _FINISHED_STATES:
        return DOUBT
    if state == _RESPONDED:
        return RUN_STORED_RESULT
    artifact = developer.get('artifact')
    if artifact not in (None, ''):
        return RUN_STORED_RESULT
    if artifact is not None and type(artifact) is not str:
        return DOUBT
    if developer.get('artifact_sha256') is not None:
        return RUN_STORED_RESULT
    return None


def _claim_reason(value, code):
    """The claim code for a present claim, None for no claim, DOUBT for a bad shape."""
    if value is None:
        return None
    if type(value) in (dict, list):
        return code if value else None
    return DOUBT


def _already_ended(record):
    if record.get('abandonment') is not None:
        return True
    from . import task_status
    return task_status.derive_state(record) == 'COMPLETED'


def _lineage_reason(record):
    lineage = record.get('lineage')
    if lineage is None:
        return None
    if type(lineage) is not dict:
        return DOUBT
    state = lineage.get('state')
    if not isinstance(state, str):
        return DOUBT
    return None if state in _LINEAGE_ENDED else LINEAGE_NOT_ENDED


def _task_ended(record):
    """True when the cleanup would treat this record as an ended Task."""
    if type(record) is not dict:
        return False
    lineage = record.get('lineage')
    if type(lineage) is dict and lineage.get('state') in _LINEAGE_ENDED:
        return True
    try:
        from . import task_end_worktrees
        return bool(task_end_worktrees._record_ended(record))
    except Exception:
        return False


def _repair_original_not_ended(record, records_by_id):
    """True when the Task a repair packet names has not ended (or is unknown)."""
    original = _repair_original(record)
    if original is None:
        return False
    return not _task_ended(records_by_id.get(original))


def _refusal_evidence(record):
    """True when the cleanup keeps this record's refusal as evidence."""
    try:
        from . import task_end_worktrees
        return bool(task_end_worktrees._refusal_sensitive(record))
    except Exception:
        return False


def _reason(record, pm_session, continued, repaired, replaced, records_by_id=None,
            removed_worktrees=(), now=None):
    """(task_id or None, reason or None) for one given record."""
    records_by_id = records_by_id or {}
    if type(record) is not dict:
        return None, DOUBT
    task_id = record.get('task_id')
    if not _hex32(task_id):
        return None, DOUBT
    if record.get('pm_session_id') != pm_session:
        return task_id, OTHER_PM_SESSION
    try:
        if _already_ended(record):
            return task_id, ALREADY_ENDED
        if _refusal_evidence(record):
            return task_id, REFUSAL_EVIDENCE
        developer_reason = _developer_reason(
            record.get('developer'), task_id in removed_worktrees, now)
        if developer_reason is not None:
            return task_id, developer_reason
        if record.get('published_pr') is not None:
            return task_id, PUBLISHED_PR
        if record.get('merge_attempt') is not None:
            return task_id, MERGE_ATTEMPT
        review_reason = _claim_reason(record.get('review_dispatch_claim'), REVIEW_CLAIM)
        if review_reason is not None:
            return task_id, review_reason
        repair_reason = _claim_reason(record.get('review_repair_claims'), REPAIR_CLAIM)
        if repair_reason is not None:
            return task_id, repair_reason
        if 'project_check_repair' in record:
            # #5112: any stored value holds the Task back, a damaged one too.
            return task_id, REPAIR_CLAIM
        if task_id in continued:
            return task_id, CONTINUED
        if task_id in repaired:
            return task_id, REPAIRED
        if task_id in replaced:
            return task_id, LINEAGE_TAKEN_OVER
        if _repair_original_not_ended(record, records_by_id):
            return task_id, REPAIRED_TASK_NOT_ENDED
        return task_id, _lineage_reason(record)
    except Exception:
        return task_id, DOUBT


def dead_run_closure(records, pm_session, removed_worktrees=(), now=None):
    """Name the Tasks of ``pm_session`` that are safe to end as a group.

    ``removed_worktrees`` and ``now`` are the caller's facts for an old
    outcome-unknown run on this machine (see the module text).
    """
    if type(pm_session) is not str or not pm_session:
        raise ValueError('invalid PM session')
    given = _as_records(records)
    continued, repaired, replaced = _links(given)
    records_by_id = {}
    for record in given:
        if type(record) is dict:
            task_id = record.get('task_id')
            if _hex32(task_id):
                records_by_id.setdefault(task_id, record)
    safe_to_end, left_out = [], []
    for record in given:
        task_id, reason = _reason(record, pm_session, continued, repaired,
                                  replaced, records_by_id, removed_worktrees, now)
        if reason is None:
            safe_to_end.append(task_id)
        else:
            left_out.append({'task_id': task_id, 'reason': reason})
    safe_to_end.sort()
    left_out.sort(key=lambda item: (item['task_id'] is None,
                                    item['task_id'] or '', item['reason']))
    return {
        'pm_session_id': pm_session,
        'safe_to_end': safe_to_end,
        'end': list(safe_to_end),
        'left_out': left_out,
        'doubt': sum(1 for item in left_out if item['reason'] == DOUBT),
        'scanned': len(given),
    }


# Short aliases for callers that name the report instead of the module.
classify = dead_run_closure
select_dead_runs = dead_run_closure
dead_run_candidates = dead_run_closure
