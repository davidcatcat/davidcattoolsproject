"""#3965: end an OPEN Task as CLOSED when the Owner had its PR merged outside llmtool.

The Owner may have the independent line merge a Task's published PR. The work
is then delivered, but the only remaining lineage end reads as stopped, and a
split child that ends stopped rolls its PARKED ROOT up to FAILED_FINAL. This
module ends such a Task as CLOSED, after checking the published PR merged at
the head the Task recorded and the Owner's relayed decision link.

The Task record keeps the evidence in existing fields only: published_pr names
the PR and its head, a GITHUB merge completion event carries the merge commit,
and the CLOSED lineage reason names the PR, the merge commit and the Owner
reference. The lineage close and roll-up are the existing merged-Task close.
"""

import hashlib
import re

from .errors import LLMToolError


DELIVERED_OUTSIDE_TASK_NOT_FOUND = 'DELIVERED_OUTSIDE_TASK_NOT_FOUND'
DELIVERED_OUTSIDE_PM_SESSION_DENIED = 'DELIVERED_OUTSIDE_PM_SESSION_DENIED'
DELIVERED_OUTSIDE_TASK_ABANDONED = 'DELIVERED_OUTSIDE_TASK_ABANDONED'
DELIVERED_OUTSIDE_NOT_OPEN = 'DELIVERED_OUTSIDE_NOT_OPEN'
DELIVERED_OUTSIDE_PUBLISHED_PR_MISSING = 'DELIVERED_OUTSIDE_PUBLISHED_PR_MISSING'
DELIVERED_OUTSIDE_OWNER_REF_INVALID = 'DELIVERED_OUTSIDE_OWNER_REF_INVALID'
DELIVERED_OUTSIDE_PR_UNAVAILABLE = 'DELIVERED_OUTSIDE_PR_UNAVAILABLE'
DELIVERED_OUTSIDE_NOT_MERGED = 'DELIVERED_OUTSIDE_NOT_MERGED'
DELIVERED_OUTSIDE_HEAD_MISMATCH = 'DELIVERED_OUTSIDE_HEAD_MISMATCH'
DELIVERED_OUTSIDE_CLOSE_FAILED = 'DELIVERED_OUTSIDE_CLOSE_FAILED'

_HEX40 = re.compile(r'[0-9a-f]{40}')
_MAX_PR = 9999999


def _fail(code):
    error = LLMToolError(code)
    error.task_store_error_code = code
    raise error from None


def delivered_reason(pr, merge_sha, owner_ref):
    """The CLOSED lineage reason naming the PR, merge commit and Owner link."""
    return (f'delivered outside llmtool: PR #{pr} merged at {merge_sha}; '
            f'Owner reference {owner_ref}')


def _record_merge_event(store, record, pr, merge_sha):
    """Record the verified GITHUB merge event once; return the stored event."""
    task_id = record['task_id']
    event_id = hashlib.sha256(
        f'GITHUB\0merge\0{pr}\0{merge_sha}'.encode('utf-8')).hexdigest()[:32]
    known = [*record.get('completion_events', []),
             *record.get('completion_event_tombstones', [])]
    existing = next((item for item in known if item.get('event_id') == event_id), None)
    if existing is not None:
        return existing
    stream = f'github-{record["pm_session_id"]}-{pr}'
    events = [item for item in record.get('completion_events', [])
              if type(item) is dict and item.get('source') == 'GITHUB' and
              item.get('session_id') == stream]
    sequence = max((item['sequence'] for item in events), default=-1) + 1
    payload = hashlib.sha256(
        f'None:merge:MERGED:{merge_sha}'.encode('utf-8')).hexdigest()
    stored = store.record_completion_event(
        task_id, event_id=event_id, run_id=record['run_id'], session_id=stream,
        source='GITHUB', source_sha=merge_sha, sequence=sequence,
        payload_sha256=payload,
        github_metadata={'issue_number': pr, 'comment_id': None,
                         'marker_type': 'merge', 'marker_status': 'MERGED',
                         'merge_sha': merge_sha})
    return stored['event']


def _open_lineage(record):
    """True when the Task's lineage is absent or OPEN (the Task is still open)."""
    line = record.get('lineage')
    return line is None or (type(line) is dict and line.get('state') == 'OPEN')


def _prepare_lineage(store, record, reason):
    """Give the Task an OPEN lineage carrying the reason, ready for the close."""
    line = record.get('lineage')
    if line is None:
        from .task_store import record_lineage
        record_lineage(store, record['task_id'], {
            'lineage_id': record['task_id'], 'kind': 'root', 'parent': None,
            'replaces': [], 'state': 'OPEN', 'reason': reason, 'base_sha': None,
            'recorded_at': _now()})
    else:
        store.update(record['task_id'], lineage=dict(line, reason=reason))


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        '+00:00', 'Z')


def _published_pr(record):
    """(pr, recorded head) of the Task's published PR, or a refusal."""
    published = record.get('published_pr')
    if (type(published) is not dict or
            type(published.get('pr')) is not int or
            not 1 <= published['pr'] <= _MAX_PR or
            type(published.get('head_sha')) is not str or
            _HEX40.fullmatch(published['head_sha']) is None):
        _fail(DELIVERED_OUTSIDE_PUBLISHED_PR_MISSING)
    return published['pr'], published['head_sha']


def _github_merge(github_get, pr, head):
    """(merge_sha) of the PR merged at head, or a refusal."""
    try:
        value = github_get(f'pulls/{pr}')
    except Exception:
        _fail(DELIVERED_OUTSIDE_PR_UNAVAILABLE)
    if type(value) is not dict or value.get('number', pr) != pr:
        _fail(DELIVERED_OUTSIDE_PR_UNAVAILABLE)
    if value.get('merged') is not True:
        _fail(DELIVERED_OUTSIDE_NOT_MERGED)
    pr_head = value.get('head')
    if (type(pr_head) is not dict or type(pr_head.get('sha')) is not str or
            pr_head['sha'] != head):
        _fail(DELIVERED_OUTSIDE_HEAD_MISMATCH)
    merge_sha = value.get('merge_commit_sha')
    if type(merge_sha) is not str or _HEX40.fullmatch(merge_sha) is None:
        _fail(DELIVERED_OUTSIDE_PR_UNAVAILABLE)
    return merge_sha


def delivered_outside(store, task_id, *, pm_session, owner_ref, github_get=None):
    """End an OPEN Task as CLOSED after an Owner-authorized merge of its PR.

    The Task must belong to pm_session, not be abandoned, and its lineage must
    be absent or OPEN. The published PR must be merged at the exact recorded
    head, and owner_ref must be a valid relayed-decision link for that PR and
    head. Any refusal writes nothing. On success the verified merge event, the
    reason carrying the PR, merge commit and Owner reference, and the CLOSED
    lineage (with the PARKED ROOT roll-up) are recorded.
    """
    from . import task_advance, task_completion, task_submission_cli
    from .task_store import _TaskNotFound
    if github_get is None:
        github_get = task_completion._github_get
    try:
        record = store.get(task_id)
    except _TaskNotFound:
        _fail(DELIVERED_OUTSIDE_TASK_NOT_FOUND)
    if record.get('pm_session_id') != pm_session:
        _fail(DELIVERED_OUTSIDE_PM_SESSION_DENIED)
    if record.get('abandonment') is not None:
        _fail(DELIVERED_OUTSIDE_TASK_ABANDONED)
    if not _open_lineage(record):
        _fail(DELIVERED_OUTSIDE_NOT_OPEN)
    pr, head = _published_pr(record)
    if type(owner_ref) is not str or not owner_ref:
        _fail(DELIVERED_OUTSIDE_OWNER_REF_INVALID)
    # The merge gate's own relayed-Owner check: repo, unedited comment, Owner
    # or PM relay author, the ANSWERED marker, this PR and this exact head.
    try:
        owner_error = task_advance._owner_acceptance_code(
            owner_ref, pr, head, github_get)
    except Exception:
        owner_error = DELIVERED_OUTSIDE_OWNER_REF_INVALID
    if owner_error is not None:
        _fail(DELIVERED_OUTSIDE_OWNER_REF_INVALID)
    merge_sha = _github_merge(github_get, pr, head)
    reason = delivered_reason(pr, merge_sha, owner_ref)
    _record_merge_event(store, record, pr, merge_sha)
    _prepare_lineage(store, record, reason)
    closed = task_submission_cli.lineage_close_merged(store, task_id)
    if type(closed) is not dict or closed.get('state') != 'CLOSED':
        _fail(DELIVERED_OUTSIDE_CLOSE_FAILED)
    return {'task_id': task_id, 'state': 'CLOSED', 'pr': pr, 'head': head,
            'merge_sha': merge_sha, 'owner_ref': owner_ref,
            'lineage': {'state': 'CLOSED', 'reason': reason},
            'root': closed.get('root')}
