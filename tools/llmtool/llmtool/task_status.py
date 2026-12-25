"""Read-only, conservative status summaries for durable Tasks."""

import json
import re

from . import review_classify
from .task_store import PM_NATIVE_SESSION_ID, STATES, TaskStore, valid_merged_into
from .task_index import TaskStatusIndex


# Persisted states have meaning only where explicitly listed here. In particular,
# review claims and test receipts are evidence, not a review or test PASS.
_TASK_STATES = {
    **dict.fromkeys(('PM_PENDING', 'PM_RESPONDED'), 'RUNNING'),
    'PM_UNAVAILABLE': 'UNAVAILABLE',
    **dict.fromkeys(('INPUT_REJECTED', 'PM_RESPONSE_REJECTED'), 'FAILED'),
}
assert set(_TASK_STATES) == set(STATES)
_CALLBACK_STATES = {
    **dict.fromkeys(('WAITING_EXECUTOR', 'VERIFYING_EXECUTOR', 'WAITING_PM',
                     'PM_EVIDENCE_READY', 'PM_DISPATCHING'), 'RUNNING'),
    'PM_RETURNED': 'COMPLETED',
    'PM_RESPONSE_REJECTED': 'FAILED',
    'PM_UNAVAILABLE': 'UNAVAILABLE',
    'PM_OUTCOME_UNKNOWN': 'UNKNOWN',
}
_COMPLETION_STATES = {
    **dict.fromkeys(('WAITING_EXECUTOR', 'WAITING_REVIEW', 'WAITING_CI',
                     'WAITING_PM', 'PM_EVIDENCE_READY', 'PM_DISPATCHING'), 'RUNNING'),
    'PM_RETURNED': 'COMPLETED',
    'PM_RESPONSE_REJECTED': 'FAILED',
    'PM_UNAVAILABLE': 'UNAVAILABLE',
    'PM_OUTCOME_UNKNOWN': 'UNKNOWN',
}
_DEVELOPER_STATES = {
    **dict.fromkeys(('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING',
                     'DEVELOPER_RESPONDED'), 'RUNNING'),
    'DEVELOPER_UNAVAILABLE': 'UNAVAILABLE',
    'DEVELOPER_OUTCOME_UNKNOWN': 'UNKNOWN',
    'DEVELOPER_OUTPUT_REJECTED': 'FAILED',
    'BLOCKED': 'BLOCKED',
}


# The kinds of merge record a Task can carry (merge_record_kind).
MERGE_EVENT = 'MERGE_EVENT'
MERGE_ATTEMPT = 'MERGE_ATTEMPT'
MERGED_INTO = 'MERGED_INTO'


def merge_record_kind(record):
    """The merge record that makes this Task a merged one, or None without one.

    The one place of the merge rule (#5086): derive_state and the chat screen's
    stage both ask here. An abandonment comes before a merge record; the caller
    checks it first.
    """
    if type(record) is not dict:
        return None
    events = record.get('completion_events')
    events = events if type(events) is list else []
    if any(type(event) is dict and event.get('source') == 'GITHUB' and
           event.get('marker_type') == 'merge' and event.get('marker_status') == 'MERGED'
           for event in events):
        return MERGE_EVENT
    # A task advance records a successful merge in the Task record's
    # merge_attempt before any merge completion event is imported; a persisted
    # MERGED state is completion evidence on its own.
    merge_attempt = record.get('merge_attempt')
    if type(merge_attempt) is dict and merge_attempt.get('state') == 'MERGED':
        return MERGE_ATTEMPT
    # #3308: a Task whose work went into another Task's merged PR carries a
    # merged_into marker, written by the post-merge closure. It is not a merge
    # event of this Task.
    if valid_merged_into(record.get('merged_into'), task_id=record.get('task_id')):
        return MERGED_INTO
    return None


def derive_state(record):
    """Derive only states supported by recognized persisted values."""
    if type(record) is not dict:
        return 'UNKNOWN'
    if 'abandonment' in record:
        return 'ABANDONED'
    if merge_record_kind(record) is not None:
        return 'COMPLETED'
    developer = record.get('developer')
    if type(developer) is dict:
        state = developer.get('state')
        codex_blocked = (state == 'DEVELOPER_OUTCOME_UNKNOWN' and
                         developer.get('error_code') == 'CODEX_BLOCKED')
        callback = developer.get('direct_result_callback')
        if type(callback) is dict:
            cb_state = _CALLBACK_STATES.get(callback.get('state'))
            gates = callback.get('missing_gates')
            if cb_state is None:
                return 'UNKNOWN'
            if cb_state == 'RUNNING':
                if state == 'BLOCKED' or codex_blocked:
                    return 'BLOCKED'
                if type(gates) is list and gates:
                    return 'BLOCKED'
            return cb_state
        mapped = _DEVELOPER_STATES.get(state)
        if mapped is not None:
            if codex_blocked:
                return 'BLOCKED'
            if state != 'DEVELOPER_RESPONDED':
                return mapped
        if state is not None:
            if state != 'DEVELOPER_RESPONDED':
                return 'UNKNOWN'
    completion = record.get('completion')
    if type(completion) is dict:
        mapped = _COMPLETION_STATES.get(completion.get('state'))
        return mapped if mapped is not None else 'UNKNOWN'
    mapped = _TASK_STATES.get(record.get('state'))
    if mapped is None:
        return 'UNKNOWN'
    return mapped


def _summary(record):
    developer = record.get('developer') if type(record.get('developer')) is dict else {}
    callback = developer.get('direct_result_callback')
    callback = callback if type(callback) is dict else {}
    events = record.get('completion_events')
    events = events if type(events) is list else []
    latest = events[-1] if events and type(events[-1]) is dict else None
    claim = record.get('review_dispatch_claim')
    claim_version = review_classify.UNKNOWN
    if type(claim) is list:
        # A dispute ruling claim (purpose 'dispute_ruling', #2087) is not a
        # formal review claim; drop ruling claims before picking the last
        # claim. Non-dict items and unrecognised or invalid claims stay where
        # they are, so a malformed or rejected last item still yields UNKNOWN.
        non_ruling = [
            item for item in claim
            if review_classify.classify_item_kind(item) != review_classify.KIND_RULING
        ]
        candidate = non_ruling[-1] if non_ruling else None
        if (review_classify.classify_item_kind(candidate) == review_classify.KIND_FORMAL and
                review_classify.classify_item_version(candidate) != review_classify.UNKNOWN):
            claim = candidate
            claim_version = review_classify.classify_item_version(claim)
            claim_state = claim.get('state')
        else:
            claim = None
            claim_state = 'UNKNOWN'
    elif type(claim) is dict:
        # A single ruling-claim dict or unrecognised/rejected claim is not a
        # formal claim: UNKNOWN, never NONE (NONE means no claim was recorded
        # at all).
        if (review_classify.classify_item_kind(claim) == review_classify.KIND_FORMAL and
                review_classify.classify_item_version(claim) != review_classify.UNKNOWN):
            claim_version = review_classify.classify_item_version(claim)
            claim_state = claim.get('state', 'UNKNOWN')
        else:
            claim = None
            claim_state = 'UNKNOWN'
    else:
        claim = None
        claim_state = 'NONE'
    completion = record.get('completion')
    completion = completion if type(completion) is dict else {}
    if claim_state == 'DISPATCHED' and type(claim.get('head_sha')) is str:
        claim_head = claim['head_sha']
        claim_reviewer_task = claim.get('reviewer_task')
        reviewer_event = next((event for event in reversed(events)
                               if type(event) is dict and
                               event.get('source') == 'REVIEWER' and
                               event.get('source_sha') == claim_head), None)
        if reviewer_event is not None:
            completion_evidence = completion.get('evidence')
            completion_evidence = (completion_evidence
                                   if type(completion_evidence) is dict else {})
            review_evidence = completion_evidence.get('review_pr_ci')
            if (type(review_evidence) is dict and
                    review_evidence.get('head_sha') == claim_head and
                    review_evidence.get('formal_review_state') == 'ACCEPTED' and
                    type(claim_reviewer_task) is str and claim_reviewer_task and
                    review_evidence.get('reviewer_task_id') == claim_reviewer_task):
                claim_state = review_classify.WORD_PASS
            elif (claim_version != review_classify.UNKNOWN and
                  review_classify.classify_item_version(reviewer_event) == claim_version):
                # Preserve legacy event-derived states when the event carries
                # the old version/outcome fields. A PASS still requires the
                # accepted completion evidence checked above.
                outcome = reviewer_event.get('outcome') or reviewer_event.get('state')
                if (review_classify.classify_verdict_word(
                        outcome, review_classify.PLACE_EVENT_OUTCOME) ==
                        review_classify.WORD_FAIL):
                    claim_state = outcome
    if claim is None:
        # #4139: a completion made with no formal review reads as such.
        completion_evidence = completion.get('evidence')
        review_evidence = (completion_evidence.get('review_pr_ci')
                           if type(completion_evidence) is dict else None)
        if (type(review_evidence) is dict and
                review_evidence.get('formal_review_state') == 'NOT_REQUIRED'):
            claim_state = 'NOT_REQUIRED'
    return {
        'task_id': record['task_id'],
        'pm_session_id': record.get('pm_session_id'),
        'state': derive_state(record),
        'executor_d6': callback.get('executor_task_id') or completion.get('executor_task_id'),
        'last_event': None if latest is None else {
            'state': latest.get('state') if type(latest.get('state')) is str else 'UNKNOWN',
            'received_at': latest.get('received_at') if type(latest.get('received_at')) is str else None,
        },
        'review_claim_state': claim_state if type(claim_state) is str else 'UNKNOWN',
        'pending_inbox_count': sum(1 for event in events if type(event) is dict and
                                   event.get('acked_at') is None),
    }


def task_status(*, pm_session=None, limit=20, store=None):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('limit must be between 1 and 200')
    if pm_session is not None:
        if type(pm_session) is not str:
            raise ValueError('invalid PM session')
        if PM_NATIVE_SESSION_ID.fullmatch(pm_session) is not None:
            pm_session = 'pm-' + pm_session
        elif re.fullmatch(r'pm-[a-z0-9-]{1,60}', pm_session) is None:
            raise ValueError('invalid PM session')
    store = TaskStore() if store is None else store
    index = TaskStatusIndex(store)
    task_ids = store.task_ids()

    def full_scan():
        records = []
        unreadable_count = 0
        refreshed = TaskStatusIndex(store)
        for task_id in task_ids:
            record, readable = refreshed.remember_full_scan(task_id)
            if not readable:
                unreadable_count += 1
                continue
            if pm_session is None or record.get('pm_session_id') == pm_session:
                records.append(record)
        if refreshed.changed:
            refreshed._save()
        records.sort(key=lambda item: item.get('created_at', ''), reverse=True)
        return {'tasks': [_summary(item) for item in records[:limit]],
                'unreadable': unreadable_count}

    candidates, unreadable = index.scan(task_ids)
    candidates = [item for item in candidates
                  if pm_session is None or item[2] == pm_session]
    candidates.sort(key=lambda item: item[1], reverse=True)
    records = []
    for task_id, _, _ in candidates:
        if len(records) >= limit:
            break
        try:
            record, metadata_changed = index.reread(task_id)
        except Exception:
            unreadable += 1
            continue
        if metadata_changed:
            index.discard()
            return full_scan()
        if pm_session is None or record.get('pm_session_id') == pm_session:
            records.append(record)
        elif len(records) < limit:
            # The PM-session filter changed after the index scan; this is a
            # stale-index condition just like a changed ordering timestamp.
            index.discard()
            return full_scan()
    index.flush()
    return {'tasks': [_summary(item) for item in records],
            'unreadable': unreadable}


def format_status(result, *, as_json=False):
    if as_json:
        return json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(',', ':'))
    lines = [f"Tasks: {len(result['tasks'])} (unreadable: {result['unreadable']})"]
    for item in result['tasks']:
        event = item['last_event']
        event_text = 'none' if event is None else event['state']
        lines.append(f"{item['task_id']} {item['state']} executor={item['executor_d6'] or 'unknown'} "
                     f"event={event_text} review={item['review_claim_state']} "
                     f"pending={item['pending_inbox_count']}")
    return '\n'.join(lines)
