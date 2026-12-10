"""#4026: name the dead Developer runs that are safe to end as a group.

A Task whose Developer run ended without a stored result can stay in the PM
inbox for good when nobody ends it. This module only reads the Task records it
is given and reports which of them a later command may end together. It writes
nothing: no Task record, completion event, acknowledgement or sidecar.

A Task is named only when all of these hold:

* its Developer run has finished and stored no result. A pending or dispatching
  run is still running. A DEVELOPER_OUTCOME_UNKNOWN run is over only when its
  recorded cleanup is CONFIRMED; otherwise its outcome is unknown. A
  DEVELOPER_RESPONDED run, or any finished run holding an artifact (or an
  artifact digest), stored a result;
* it has no ``published_pr``, no ``merge_attempt`` and neither a review claim
  (``review_dispatch_claim``) nor a repair claim (``review_repair_claims``);
* no other given Task continues it (its ``continues`` names this Task), repairs
  it (its ``repair_packet`` names this Task) or lists it in its lineage as the
  Task it took over from (``lineage.replaces``);
* its lineage is absent or ended (CLOSED, DROPPED, STOPPED, FAILED_FINAL);
* it is not already ended (abandoned, merged, or a valid ``merged_into``);
* it belongs to the given PM session.

The answer is independent of input order and no input record is changed. A
record that cannot be judged is left out, counted in ``doubt``, and does not
stop the other records from being judged.

``dead_run_closure(records, pm_session)`` accepts a list of Task record dicts or
a ``{task_id: record}`` mapping and returns::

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


def _developer_reason(developer):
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
        if (type(execution) is not dict or
                execution.get('cleanup_status') != 'CONFIRMED'):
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


def _reason(record, pm_session, continued, repaired, replaced):
    """(task_id or None, reason or None) for one given record."""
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
        developer_reason = _developer_reason(record.get('developer'))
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
        if task_id in continued:
            return task_id, CONTINUED
        if task_id in repaired:
            return task_id, REPAIRED
        if task_id in replaced:
            return task_id, LINEAGE_TAKEN_OVER
        return task_id, _lineage_reason(record)
    except Exception:
        return task_id, DOUBT


def dead_run_closure(records, pm_session):
    """Name the Tasks of ``pm_session`` that are safe to end as a group."""
    if type(pm_session) is not str or not pm_session:
        raise ValueError('invalid PM session')
    given = _as_records(records)
    continued, repaired, replaced = _links(given)
    safe_to_end, left_out = [], []
    for record in given:
        task_id, reason = _reason(record, pm_session, continued, repaired, replaced)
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
