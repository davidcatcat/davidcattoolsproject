"""Durable completion inbox for a live (record-pm) PM runtime (#352 G6).

When a Developer result reaches PM_EVIDENCE_READY on a Task recorded by an
active PM runtime, one completion event is persisted in that Task's existing
TaskStore event list. The PM reads unacknowledged events for its own session
with ``task inbox`` (optionally blocking) and acknowledges them with ``task ack``.
Nothing here dispatches a Worker, calls a provider or wakes a process: the PM
runtime polls, so events survive its absence or restart.

Delivery rules:
- An event ID is derived from the Task, Run, source and evidence digest, so
  recording the same evidence twice is inert and never creates a second event.
- Unacknowledged events (PENDING or PM_CONSUMED) are returned on every read;
  ACKED events are never returned again.
- A READY Task whose event is missing (for example after a crash between the
  state write and the event write) is reconciled on the next inbox read.
- Retention: a Task keeps at most 32 events. When it is full, the oldest ACKED
  event is compacted into a tombstone (ID and stream position kept, at most
  256), so it is still never recreated. If all 32 are unacknowledged, the new
  result is reported under ``blocked`` with COMPLETION_EVENT_LIMIT; acking the
  delivered events and reading the inbox again records it. Tombstones are
  never dropped: when 256 are held, the Task records no more events and the
  result is reported with COMPLETION_EVENT_HISTORY_LIMIT (start a new Task or
  Run).

#1019 terminal events: ``task inbox`` read and wait (never peek) also record
one event for each Developer run that ends BLOCKED, unavailable, rejected or
outcome-unknown without a direct result, and one for each review claim that ends
UNKNOWN, and acknowledge it once the Task records the answer to it
(_reconcile_terminal). Event identity uses no timestamp. Developer events use
source DIRECT_D6_DEVELOPER and session ``developer-ended:<run>``; review events
use source HOST_WORKER and session ``review-unknown:<event ID>``. They are not
REVIEWER events, which are evidence that a review happened.

#1019: ``task inbox`` read and wait also report idle Developer routes under
``developer_routes`` (idle_route_reminder), computed on each read, and the
newest idle note of those routes under ``idle_route_notes`` (idle_route_notes,
present only when there is one). Neither is a completion event or acknowledged.
A wait also returns when an idle route has no valid note; each route is
reminded at most once per 30 minutes, which only read and wait record.

#3195: ``task inbox`` read and wait also report, under ``pm_needed`` (present only
when there is one), each Developer route with the Tasks that need a PM action
(idle_route_reminder.pm_needed). A Task needs the PM unless its next step is in
that module's list of automatic or already-running steps. An idle route with such
a Task stays due for a reminder even when a valid idle note exists, under the same
30-minute limit. ``pm_needed`` does not change ``status`` and is not an event.
"""

import contextlib
import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path

from . import finished_task_facts, idle_route_notes, idle_route_reminder, review_classify
from .errors import LLMToolError
from .store_fingerprint import fingerprint_directory
from .task_index import TaskStatusIndex, record_key
from .task_store import (SSH_REMOTE_TEST, completion_source,
                         PM_NATIVE_SESSION_ID, PM_SESSION_ADOPTIONS_MAX, SESSION_ID, TASK_ID,
                         TaskStoreConflict, scans_in_one_pass, valid_merged_into)

DEFAULT_WAIT_SECONDS = 540
MAX_WAIT_SECONDS = 3600
POLL_SECONDS = 2.0
_EVENT_ID_DOMAIN = b'llmtool-active-pm-completion-event-v1\0'
_ACK_DOMAIN = b'llmtool-active-pm-ack-v1\0'
_REMOTE_TEST_EVENT_DOMAIN = b'llmtool-active-pm-remote-test-event-v1\0'
_REMOTE_TEST_OUTCOME_EVENT_DOMAIN = b'llmtool-active-pm-remote-test-outcome-event-v1\0'
_DEVELOPER_RUN_DOMAIN = b'llmtool-active-pm-developer-run-v1\0'
_DEVELOPER_END_DOMAIN = b'llmtool-active-pm-developer-end-event-v1\0'
_REVIEW_UNKNOWN_DOMAIN = b'llmtool-active-pm-review-unknown-event-v1\0'
# #1019 terminal events use existing sources; the session prefix tells them apart.
_DEVELOPER_END_SOURCE = 'DIRECT_D6_DEVELOPER'
_DEVELOPER_END_SESSION = 'developer-ended:'
# Not REVIEWER: TaskStore reads a REVIEWER event for a head as review evidence
# (#1636 UNKNOWN claim settle), and so does the reviewed-head count (#2775).
_REVIEW_UNKNOWN_SOURCE = 'HOST_WORKER'
_REVIEW_UNKNOWN_SESSION = 'review-unknown:'
_TERMINAL_STATES = ('BLOCKED', 'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED',
                    'DEVELOPER_OUTCOME_UNKNOWN')
# Allowed dispatch audit actions that start a run, possibly under the same assignment.
_RUN_ACTIONS = ('DISPATCH', 'RETRY', 'TIMEOUT_CONTINUATION', 'ROLE_TIMEOUT_RETRY',
                'START_RETRY')
_TERMINAL_SOURCE_INVALID = 'TERMINAL_EVENT_SOURCE_INVALID'
_COMMIT = re.compile(r'[0-9a-f]{40}')
_TERMINAL_MEMO = '_terminal_event_memo'
_PM_SESSION_NOT_FOUND_HINT = (
    'The two usual causes are that the command runs in another directory than the one in '
    'which the session was started, or with another settings folder than the session has; '
    'for Claude Code that folder is named by CLAUDE_CONFIG_DIR, for Codex by CODEX_HOME. '
    'Run the command in the directory where the session was started and with the settings '
    'folder of that session; for llmtool task record-pm the session and its directory can '
    'also be named with --pm-session-id and --pm-cwd.')
_CLAUDE_PM_SESSION_NOT_FOUND = (
    'Claude Code PM session was not found for this directory. ' + _PM_SESSION_NOT_FOUND_HINT)
_CODEX_PM_SESSION_NOT_FOUND = (
    'Codex PM session was not found for this directory. ' + _PM_SESSION_NOT_FOUND_HINT)


def pm_session_key(value):
    """Map a supported PM native session UUID (or stored pm-* ID) to its Task binding."""
    if type(value) is str and PM_NATIVE_SESSION_ID.fullmatch(value):
        return 'pm-' + value
    if type(value) is str and SESSION_ID.fullmatch(value):
        return value
    raise LLMToolError('PM session must be a native session UUID or a pm- session ID')


def claude_session_file(native_session_id, cwd, environ=None):
    """Return where Claude Code keeps this session's transcript for ``cwd``."""
    env = os.environ if environ is None else environ
    base = env.get('CLAUDE_CONFIG_DIR')
    if not base and env.get('HOME'):
        from .role_config import resolve_role
        base = resolve_role('pm', environ=env, home=env['HOME'])['config_dir']
    if not base:
        base = os.path.join(env['HOME'], '.claude') if env.get('HOME') else None
    if base is None or not os.path.isabs(base):
        raise LLMToolError('Claude Code configuration directory is unavailable')
    encoded = ''.join(char if char.isascii() and (char.isalnum() or char == '-') else '-'
                      for char in cwd)
    return Path(base) / 'projects' / encoded / (native_session_id + '.jsonl')


def observe_claude_session(native_session_id, cwd, environ=None):
    """Fail closed unless this user's Claude Code transcript for the session exists.

    This proves the session exists locally and can be resumed with
    ``claude --resume`` in ``cwd``; it does not prove the caller is that session.
    """
    if type(native_session_id) is not str or not PM_NATIVE_SESSION_ID.fullmatch(
            native_session_id):
        raise LLMToolError('PM session ID must be a lowercase Claude Code session UUID')
    if type(cwd) is not str or not cwd:
        raise LLMToolError('PM working directory is required')
    cwd = os.path.normpath(os.path.abspath(cwd))
    if (len(cwd) > 1024 or any(ord(char) < 0x20 or ord(char) == 0x7f for char in cwd) or
            not os.path.isdir(cwd)):
        raise LLMToolError('PM working directory is invalid')
    _check_session_path(claude_session_file(native_session_id, cwd, environ),
                        allow_missing=False)
    return cwd


def claude_session_present(native_session_id, cwd, environ=None):
    """Whether this user's transcript for ``cwd`` exists; False only when it is genuinely missing.

    The components that do exist are checked exactly like
    ``observe_claude_session`` (this user's plain directories and file, no
    symlinks, without following any), so a first open may start the session
    with ``--session-id`` only when the transcript is absent from a real,
    unlinked location rather than hidden behind a symlink.
    """
    return _check_session_path(claude_session_file(native_session_id, cwd, environ),
                               allow_missing=True)


def observe_codex_session(native_session_id, cwd, environ=None):
    """Find a real Codex transcript whose session metadata binds ID to cwd."""
    if type(native_session_id) is not str or not PM_NATIVE_SESSION_ID.fullmatch(
            native_session_id):
        raise LLMToolError('PM session ID must be a lowercase Codex session UUID')
    if type(cwd) is not str or not cwd:
        raise LLMToolError('PM working directory is required')
    cwd = os.path.normpath(os.path.abspath(cwd))
    if (len(cwd) > 1024 or any(ord(char) < 0x20 or ord(char) == 0x7f for char in cwd) or
            not os.path.isdir(cwd)):
        raise LLMToolError('PM working directory is invalid')
    env = os.environ if environ is None else environ
    base = env.get('CODEX_HOME') or (os.path.join(env['HOME'], '.codex')
                                     if env.get('HOME') else None)
    if base is None or not os.path.isabs(base):
        raise LLMToolError('Codex configuration directory is unavailable')
    root = Path(base) / 'sessions'
    _check_directory_path(root)
    matches = []
    visited = 0
    for directory, dirs, files in os.walk(root, topdown=True, followlinks=False):
        current = Path(directory)
        _check_plain_user_directory(current)
        for name in dirs:
            _check_plain_user_directory(current / name)
        for name in files:
            visited += 1
            if visited > 100000:
                raise LLMToolError('Codex session store exceeds the supported size')
            candidate = current / name
            if not name.endswith('-' + native_session_id + '.jsonl'):
                continue
            info = candidate.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise LLMToolError('Codex PM session path is not a plain user file')
            if info.st_size > 16 * 1024 * 1024:
                raise LLMToolError('Codex PM session file exceeds the supported size')
            try:
                with candidate.open('r', encoding='utf-8') as stream:
                    first_line = stream.readline(65537)
                if len(first_line.encode('utf-8')) > 65536:
                    raise ValueError('metadata line too large')
                metadata = json.loads(first_line)
                payload = metadata.get('payload')
                if (type(metadata) is not dict or metadata.get('type') != 'session_meta' or
                        type(payload) is not dict or payload.get('id') != native_session_id or
                        payload.get('cwd') != cwd):
                    raise ValueError('session metadata does not match')
            except Exception:
                raise LLMToolError(
                    'Codex PM session is malformed or bound to another directory') from None
            matches.append(candidate)
    if not matches:
        raise LLMToolError(_CODEX_PM_SESSION_NOT_FOUND)
    if len(matches) > 1:
        raise LLMToolError('Codex PM session was found multiple times for this directory')
    return cwd


def _check_plain_user_directory(path):
    try:
        info = path.lstat()
    except OSError:
        raise LLMToolError('Codex PM session store is unavailable') from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise LLMToolError('Codex PM session path is not a plain user directory')


def _check_directory_path(path):
    _check_plain_user_directory(path.parent)
    _check_plain_user_directory(path)


def _check_session_path(path, *, allow_missing):
    # Every component from the configuration directory down must be this
    # user's real directory or file; a symlink anywhere is refused.  Each
    # component is inspected without following symlinks, parents first, so a
    # symlinked or dangling parent is refused before its children are judged
    # missing.  With ``allow_missing`` a genuinely absent component ends the
    # walk as "transcript not present"; a dangling symlink is still a symlink.
    for component, regular in ((path.parents[2], False), (path.parents[1], False),
                               (path.parent, False), (path, True)):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if allow_missing:
                return False
            raise LLMToolError(_CLAUDE_PM_SESSION_NOT_FOUND) from None
        except OSError:
            raise LLMToolError(_CLAUDE_PM_SESSION_NOT_FOUND) from None
        kind = stat.S_ISREG(info.st_mode) if regular else stat.S_ISDIR(info.st_mode)
        if not kind or info.st_uid != os.getuid():
            raise LLMToolError('Claude Code PM session path is not a plain user path')
    return True


def recovery(record):
    """How to reach the PM session again; None when no session was declared."""
    provenance = record.get('pm_provenance')
    if type(provenance) is not dict or 'pm_native_session_id' not in provenance:
        return None
    if provenance['pm_runtime'] == 'claude-code':
        session = provenance['pm_native_session_id']
        argv = ['claude', '--resume', session, '--disallowedTools', 'Skill']
    elif provenance['pm_runtime'] == 'codex':
        argv = ['codex', 'resume', provenance['pm_native_session_id']]
    else:
        return None
    return {'runtime': provenance['pm_runtime'], 'cwd': provenance['pm_cwd'],
            'resume_argv': argv}


def _handoff_event(record, handoff):
    developer = record['developer']
    callback = developer.get('direct_result_callback')
    if type(callback) is dict and callback.get('state') == 'PM_EVIDENCE_READY':
        source = 'DIRECT_D6_DEVELOPER'
    else:
        evidence = record['completion']['evidence']
        source = ('REVIEWER' if evidence['review_pr_ci'].get('stage') != 'EXECUTOR_RESULT'
                  else 'HOST_WORKER' if evidence.get('execution_mode') == 'HOST_WORKER'
                  else 'DIRECT_D6_DEVELOPER')
    content = json.dumps(handoff['packet'], ensure_ascii=True, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    payload_sha256 = hashlib.sha256(content).hexdigest()
    event_id = hashlib.sha256(_EVENT_ID_DOMAIN + '\0'.join((
        record['task_id'], record['run_id'], source, payload_sha256)).encode()).hexdigest()[:32]
    return {'event_id': event_id, 'run_id': record['run_id'],
            'session_id': developer['session_id'], 'source': source,
            'source_sha': developer['source_sha'], 'payload_sha256': payload_sha256}


def record_ready_event(store, task_id):
    """Persist (idempotently) the completion event for a PM_EVIDENCE_READY Task."""
    from .task_submission_cli import _active_pm_handoff

    for _ in range(3):
        record = store.get(task_id)
        handoff = _active_pm_handoff(record)
        if handoff is None:
            return None
        binding = _handoff_event(record, handoff)
        known = (record.get('completion_events', []) +
                 record.get('completion_event_tombstones', []))
        existing = next((event for event in known
                         if event['event_id'] == binding['event_id']), None)
        if existing is not None:
            return existing
        stream = [event['sequence'] for event in known
                  if (event['source'], event['session_id']) ==
                  (binding['source'], binding['session_id'])]
        try:
            return store.record_completion_event(
                task_id, sequence=max(stream) + 1 if stream else 0, **binding)['event']
        except LLMToolError as exc:
            # A concurrent writer took this sequence; reread and retry.
            if getattr(exc, 'task_store_error_code', None) not in (
                    'COMPLETION_EVENT_CONFLICT', 'COMPLETION_EVENT_SEQUENCE_INVALID'):
                raise
    error = LLMToolError('completion event could not be recorded; retry later')
    error.task_store_error_code = 'COMPLETION_EVENT_BUSY'
    raise error


def record_remote_test_event(store, task_id, receipt):
    """Deliver an already validated EC2 remote test receipt to its PM inbox."""
    record = store.get(task_id)
    from .task_submission_cli import _active_pm_runtime

    if (record.get('pm_session_id') != receipt.get('pm_session') or
            receipt.get('task_id') != task_id or receipt.get('run_id') != record.get('run_id') or
            not _active_pm_runtime(record)):
        raise LLMToolError('remote test receipt does not match this Task')
    payload = json.dumps(receipt, ensure_ascii=True, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    payload_sha256 = hashlib.sha256(payload).hexdigest()
    source_sha = receipt.get('source_sha')
    if type(source_sha) is not str or len(source_sha) != 40:
        raise LLMToolError('remote test receipt has no bound source SHA')
    session_id = 'remote-test-' + receipt['executor_task']
    event_id = hashlib.sha256(_REMOTE_TEST_EVENT_DOMAIN + '\0'.join((
        task_id, record['run_id'], source_sha,
        ','.join(receipt['modules']), receipt['receipt_digest'])).encode()).hexdigest()[:32]
    known = record.get('completion_events', []) + record.get('completion_event_tombstones', [])
    existing = next((event for event in known if event['event_id'] == event_id), None)
    if existing is not None:
        return existing
    source = 'GITHUB_REMOTE_TEST' if isinstance(receipt.get('actions'), dict) else SSH_REMOTE_TEST
    stream = [event['sequence'] for event in known
              if (completion_source(event['source']), event['session_id']) ==
              (source, session_id)]
    return store.record_completion_event(
        task_id, event_id=event_id, run_id=record['run_id'], session_id=session_id,
        source=source, source_sha=source_sha,
        sequence=max(stream) + 1 if stream else 0,
        payload_sha256=payload_sha256)['event']


def record_remote_test_outcome_event(store, task_id, outcome, counter):
    """Deliver a persisted no-receipt outcome, with a stable per-write identity."""
    record = store.get(task_id)
    from .task_submission_cli import _active_pm_runtime

    if (outcome.get('task_id') not in (None, task_id) or
            outcome.get('run_id') not in (None, record.get('run_id')) or
            not _active_pm_runtime(record) or type(counter) is not int or counter < 0):
        raise LLMToolError('remote test outcome does not match this Task')
    payload = json.dumps(outcome, ensure_ascii=True, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    payload_sha256 = hashlib.sha256(payload).hexdigest()
    # #1230 A3 B4: SHA-1 only names the event here; it is not a security use.
    source_sha = outcome.get('sha') or hashlib.sha1(payload, usedforsecurity=False).hexdigest()
    modules = outcome.get('modules', [])
    session_id = 'remote-test-' + (outcome.get('executor_task') or 'unknown')
    event_id = hashlib.sha256(_REMOTE_TEST_OUTCOME_EVENT_DOMAIN + b'\0' + b'\0'.join((
        task_id.encode(), record['run_id'].encode(), source_sha.encode(),
        ','.join(modules).encode(), outcome['result'].encode(), outcome['code'].encode(),
        str(counter).encode()))).hexdigest()[:32]
    known = record.get('completion_events', []) + record.get('completion_event_tombstones', [])
    existing = next((event for event in known if event['event_id'] == event_id), None)
    if existing is not None:
        return existing
    stream = [event['sequence'] for event in known
              if (completion_source(event['source']), event['session_id']) ==
              (SSH_REMOTE_TEST, session_id)]
    return store.record_completion_event(
        task_id, event_id=event_id, run_id=record['run_id'], session_id=session_id,
        source=SSH_REMOTE_TEST, source_sha=source_sha,
        sequence=max(stream) + 1 if stream else 0,
        payload_sha256=payload_sha256)['event']


# What the PM should do when a result or terminal state could not become an event.
_BLOCKED_ACTIONS = {
    'COMPLETION_EVENT_LIMIT': 'ACK_DELIVERED_EVENTS_THEN_READ_INBOX',
    'COMPLETION_EVENT_HISTORY_LIMIT': 'START_NEW_TASK_OR_RUN',
    _TERMINAL_SOURCE_INVALID: 'INSPECT_TASK_RECORD',
}


def _blocked_entry(record, code):
    return {'task_id': record['task_id'], 'code': code,
            'unacknowledged_event_count': sum(
                event['state'] != 'ACKED'
                for event in record.get('completion_events', [])),
            'action': _BLOCKED_ACTIONS.get(code, 'RETRY_INBOX')}


def _identity(domain, *parts):
    return hashlib.sha256(domain + '\0'.join(map(str, parts)).encode('utf-8')).hexdigest()


def _review_claims(record):
    claims = record.get('review_dispatch_claim')
    claims = [claims] if type(claims) is dict else claims
    if type(claims) is not list:
        return []
    return [claim for claim in claims if type(claim) is dict]


def _developer_session(record):
    """The event session naming the Task's current Developer run, or None in doubt.

    A run is an assignment. A role timeout retry keeps its assignment ID, so the
    count of allowed run-starting Developer dispatches of that assignment is
    included; a Reviewer dispatch of the Task never starts a Developer run.
    """
    developer = record.get('developer')
    if type(developer) is not dict:
        return None
    assignment = developer.get('assignment_id')
    if type(assignment) is not str or not assignment:
        return None
    dispatched = sum(
        1 for entry in record.get('dispatch_audit', [])
        if entry.get('decision') == 'ALLOWED' and entry.get('action') in _RUN_ACTIONS and
        not str(entry.get('worker_key')).endswith('-reviewer') and
        entry.get('assignment_id', assignment) == assignment)
    return _DEVELOPER_END_SESSION + _identity(
        _DEVELOPER_RUN_DOMAIN, record['task_id'], record['run_id'], assignment,
        dispatched)[:32]


def _review_digest(record, claim):
    """The identity of a review claim's UNKNOWN terminal event.

    The version comes from review_classify (#2680): a claim it does not
    recognise contributes the constant ``unknown``, never its own version, so
    its event still reaches the PM but nothing is built from that version.
    """
    return _identity(_REVIEW_UNKNOWN_DOMAIN, record['task_id'], claim.get('pr'),
                     review_classify.classify_item_version(claim), claim.get('head_sha'),
                     claim.get('reviewer_task') or '')


def _closed(record):
    """True for an abandoned Task or one whose lineage is CLOSED."""
    line = record.get('lineage')
    return (record.get('abandonment') is not None or
            (type(line) is dict and line.get('state') == 'CLOSED'))


def _closed_repair(record):
    """True for a repair Task closed because its work went into a merged PR (#5112)."""
    return ('repair_packet' in record and
            valid_merged_into(record.get('merged_into'), task_id=record.get('task_id')))


def _higher_formal_claim(record, claim):
    """True when a formal claim with a higher version exists on this PR and head.

    Kind and version come from review_classify (#2680). A claim whose version it
    answers ``unknown`` for has no higher claim; another claim counts only when
    it classifies formal with a known version.
    """
    version = review_classify.classify_item_version(claim)
    if version == review_classify.UNKNOWN:
        return False
    for other in _review_claims(record):
        if (review_classify.classify_item_kind(other) != review_classify.KIND_FORMAL or
                other.get('pr') != claim.get('pr') or
                other.get('head_sha') != claim.get('head_sha')):
            continue
        other_version = review_classify.classify_item_version(other)
        if other_version != review_classify.UNKNOWN and other_version > version:
            return True
    return False


def _terminal_kind(event):
    """'developer' or 'review' for a terminal event, else None."""
    session = event.get('session_id')
    if type(session) is not str:
        return None
    if (event.get('source') == _DEVELOPER_END_SOURCE and
            session.startswith(_DEVELOPER_END_SESSION)):
        return 'developer'
    if (event.get('source') == _REVIEW_UNKNOWN_SOURCE and
            session.startswith(_REVIEW_UNKNOWN_SESSION)):
        return 'review'
    return None


def _terminal_event_answered(record, event, answered):
    """True only on positive evidence that this terminal event needs no action.

    ``answered`` holds the IDs of Tasks continued by one successor or whose
    repair claim has a later retry claim.
    """
    if _closed(record) or _closed_repair(record):
        return True
    if _terminal_kind(event) == 'developer':
        if record['task_id'] in answered:
            return True
        # A new run, which includes a retry and a direct reassignment.
        current = _developer_session(record)
        return current is not None and current != event['session_id']
    matches = [claim for claim in _review_claims(record)
               if _review_digest(record, claim)[:32] == event['event_id']]
    if len(matches) != 1:
        return False
    # A claim leaves UNKNOWN only through a recovery the TaskStore admits.
    return (matches[0].get('state') in ('DISPATCHED', 'COMPLETED') or
            _higher_formal_claim(record, matches[0]))


def _terminal_bindings(record, answered):
    """The event bindings of this Task's unanswered terminal states."""
    from .task_submission_cli import _active_pm_handoff

    if _closed(record) or _closed_repair(record):
        return []
    bindings = []
    developer = record.get('developer')
    if (type(developer) is dict and developer.get('state') in _TERMINAL_STATES and
            record['task_id'] not in answered and _active_pm_handoff(record) is None):
        session = _developer_session(record)
        if session is not None:
            digest = _identity(
                _DEVELOPER_END_DOMAIN, record['task_id'], record['run_id'], session,
                developer['state'], developer.get('error_code') or '')
            bindings.append({
                'event_id': digest[:32], 'run_id': record['run_id'], 'session_id': session,
                'source': _DEVELOPER_END_SOURCE, 'source_sha': developer.get('source_sha'),
                'payload_sha256': digest})
    for claim in _review_claims(record):
        if claim.get('state') != 'UNKNOWN' or _higher_formal_claim(record, claim):
            continue
        digest = _review_digest(record, claim)
        bindings.append({
            'event_id': digest[:32], 'run_id': record['run_id'],
            'session_id': _REVIEW_UNKNOWN_SESSION + digest[:32],
            'source': _REVIEW_UNKNOWN_SOURCE, 'source_sha': claim.get('head_sha'),
            'payload_sha256': digest})
    return bindings


def _record_terminal_event(store, record, binding):
    """Persist one terminal event; False when its identity is already known."""
    source_sha = binding['source_sha']
    for _ in range(3):
        known = (record.get('completion_events', []) +
                 record.get('completion_event_tombstones', []))
        if any(event['event_id'] == binding['event_id'] for event in known):
            return False
        if type(source_sha) is not str or _COMMIT.fullmatch(source_sha) is None:
            error = LLMToolError('terminal state has no valid source commit')
            error.task_store_error_code = _TERMINAL_SOURCE_INVALID
            raise error
        stream = [event['sequence'] for event in known
                  if (event['source'], event['session_id']) ==
                  (binding['source'], binding['session_id'])]
        try:
            return store.record_completion_event(
                record['task_id'], sequence=max(stream) + 1 if stream else 0,
                **binding)['created']
        except LLMToolError as exc:
            if getattr(exc, 'task_store_error_code', None) not in (
                    'COMPLETION_EVENT_CONFLICT', 'COMPLETION_EVENT_SEQUENCE_INVALID'):
                raise
        record = store.get(record['task_id'])
    error = LLMToolError('completion event could not be recorded; retry later')
    error.task_store_error_code = 'COMPLETION_EVENT_BUSY'
    raise error


def _retried(later_claims, claim):
    """True when a later repair claim retries ``claim`` on the same failed head."""
    return type(claim.get('attempt')) is int and any(
        type(other) is dict and other.get('state') != 'FAILED' and
        all(other.get(key) == claim.get(key)
            for key in ('executor_task', 'pr', 'head_sha', 'family')) and
        type(other.get('attempt')) is int and other['attempt'] > claim['attempt']
        for other in later_claims)


def _terminal_summary(record):
    """(PM session to reconcile or None, continued Task or None, repair answers)."""
    from .task_submission_cli import _active_pm_runtime

    developer = record.get('developer')
    ended = ((type(developer) is dict and developer.get('state') in _TERMINAL_STATES) or
             any(claim.get('state') == 'UNKNOWN' for claim in _review_claims(record)))
    unacked = any(event.get('state') != 'ACKED' and _terminal_kind(event) is not None
                  for event in record.get('completion_events', []))
    candidate = ((unacked or (ended and not _closed(record) and
                              not _closed_repair(record))) and
                 record.get('schema_version') == 2 and _active_pm_runtime(record))
    continued = record.get('continues') if record.get('abandonment') is None else None
    claims = record.get('review_repair_claims', [])
    repairs = tuple(
        (claim['repair_task_id'], _retried(claims[position + 1:], claim))
        for position, claim in enumerate(claims)
        if type(claim) is dict and type(claim.get('repair_task_id')) is str)
    return (record.get('pm_session_id') if candidate else None,
            continued if type(continued) is str else None, repairs)


def _terminal_scan(store, session_key):
    """(this PM's Task IDs to reconcile, IDs of Tasks answered by another record).

    Records are parsed without full validation, and a summary is reused while the
    record file is unchanged; every candidate is read again through ``get``. An
    unreadable record is skipped here: the session scan already counts it. The
    last memo field marks a finished Task, whose summary the inbox read may keep
    for the next process (finished_task_facts, #5086).
    """
    memo = store.__dict__.setdefault(_TERMINAL_MEMO, {})
    candidates, successors, repairs = [], {}, {}
    directory = None
    try:
        for task_id in store.task_ids():
            try:
                key = record_key(store, task_id)
                cached = memo.get(task_id)
                if key is not None and cached is not None and cached[0] == key:
                    summary = cached[1]
                else:
                    if directory is None:
                        directory = store._dirfd(create=False)
                        if directory is None:
                            raise OSError('Task store root is gone')
                    record = store._read_at(directory, task_id, validate=False)
                    summary = _terminal_summary(record)
                    if key is not None and record_key(store, task_id) == key:
                        memo[task_id] = (key, summary,
                                         idle_route_reminder._is_finished(record))
                    else:
                        memo.pop(task_id, None)
                session, continued, answers = summary
                if session == session_key:
                    candidates.append(task_id)
                if continued is not None:
                    successors[continued] = successors.get(continued, 0) + 1
                for repair_id, retried in answers:
                    repairs.setdefault(repair_id, []).append(retried)
            except Exception:
                continue
    finally:
        if directory is not None:
            os.close(directory)
    # Two successors, or two claims naming one repair Task, are doubt: not answered.
    answered = {task_id for task_id, count in successors.items() if count == 1}
    answered.update(task_id for task_id, found in repairs.items() if found == [True])
    return candidates, answered


def _reconcile_terminal(store, session_key):
    """Acknowledge answered terminal events of this PM, then record missing ones.

    Returns (records changed here by Task ID, blocked entries). A failed
    acknowledgement leaves the event pending for the next read.
    """
    from .task_submission_cli import _active_pm_runtime

    try:
        candidates, answered = _terminal_scan(store, session_key)
    except (LLMToolError, OSError):
        return {}, []
    changed, blocked = {}, []
    for task_id in candidates:
        try:
            record = store.get(task_id)
        except LLMToolError:
            continue
        if record.get('pm_session_id') != session_key or not _active_pm_runtime(record):
            continue
        wrote, codes = False, set()
        for event in record.get('completion_events', []):
            if (event['state'] == 'ACKED' or _terminal_kind(event) is None or
                    not _terminal_event_answered(record, event, answered)):
                continue
            try:
                _ack_event(store, event['event_id'], session_key, record)
            except LLMToolError:
                continue
            wrote = True
        for binding in _terminal_bindings(record, answered):
            try:
                wrote = _record_terminal_event(store, record, binding) or wrote
            except LLMToolError as exc:
                codes.add(getattr(exc, 'task_store_error_code', None) or
                          'COMPLETION_EVENT_UNAVAILABLE')
        if wrote:
            try:
                record = changed[task_id] = store.get(task_id)
            except LLMToolError:
                pass
        blocked.extend(_blocked_entry(record, code) for code in sorted(codes))
    return changed, blocked


def _session_records(store, session_key, *, include_idle=False):
    from .task_submission_cli import _active_pm_runtime

    unreadable = 0
    records = []
    if scans_in_one_pass(store):
        # #3353: without the index, the full scan reads each record once.
        index = TaskStatusIndex(store)
        if not index.enabled:
            for _task_id, record, error in store.scan_records():
                if error is not None:
                    unreadable += 1
                    continue
                if record.get('pm_session_id') == session_key and _active_pm_runtime(record):
                    records.append(record)
            return records, unreadable
        task_ids = store.task_ids()
    else:
        task_ids = store.task_ids()
        index = TaskStatusIndex(store)
    if not index.enabled:
        for task_id in task_ids:
            try:
                record = store.get(task_id)
            except LLMToolError:
                unreadable += 1
                continue
            if record.get('pm_session_id') == session_key and _active_pm_runtime(record):
                records.append(record)
        return records, unreadable

    # scan_inbox() refreshes uncached or changed files and retains unreadable
    # records in its count. Once warm, only this PM's inbox-relevant Tasks
    # (or IDLE event-bearing Tasks for ack) need a validated read.
    candidates, unreadable = index.scan_inbox(
        task_ids, session_key, include_idle=include_idle)
    for record in candidates:
        if record.get('pm_session_id') == session_key and _active_pm_runtime(record):
            records.append(record)
    index.flush()
    return records, unreadable


def _handoff_already_recorded(record, handoff):
    developer = record.get('developer')
    if type(developer) is not dict:
        return None, False
    binding = _handoff_event(record, handoff)
    known = (record.get('completion_events', []) +
             record.get('completion_event_tombstones', []))
    return binding, any(event['event_id'] == binding['event_id'] for event in known)


class _Inbox(dict):
    """An inbox view; ``idle_reminders`` names the routes this read reminded about.

    The attribute is for ``wait_inbox`` only and is not part of the output.
    """

    idle_reminders = ()


def _inbox(store, session_key, *, reconcile):
    """Build an inbox view, optionally reconciling READY Tasks into events."""
    from .task_submission_cli import _active_pm_handoff

    store_code = None
    try:
        records, unreadable = _session_records(store, session_key, include_idle=False)
    except LLMToolError as exc:
        # peek keeps raising. Read and wait report the doubt instead (#1019).
        if not reconcile:
            raise
        records, unreadable = [], 0
        store_code = getattr(exc, 'task_store_error_code', None) or 'TASK_STORE_UNAVAILABLE'
    events, blocked, pending = [], [], []
    if reconcile and store_code is None:
        changed, blocked = _reconcile_terminal(store, session_key)
        records = [changed.pop(record['task_id'], record) for record in records]
        records.extend(changed.values())
    for record in records:
        if _closed_repair(record):
            # Finished together with its Task; no open work of its own.
            continue
        handoff = _active_pm_handoff(record)
        if handoff is not None:
            if not reconcile:
                binding, already_recorded = _handoff_already_recorded(record, handoff)
                if not already_recorded and binding is not None:
                    pending.append({
                        'task_id': record['task_id'], 'event_id': binding['event_id'],
                        'source': binding['source'], 'session_id': binding['session_id'],
                        'state': 'NOT_YET_RECORDED',
                    })
            else:
                try:
                    record = store.get(record['task_id'])
                    fresh_handoff = _active_pm_handoff(record)
                    if fresh_handoff is not None:
                        _binding, already_recorded = _handoff_already_recorded(
                            record, fresh_handoff)
                        if not already_recorded:
                            record_ready_event(store, record['task_id'])
                            record = store.get(record['task_id'])
                except LLMToolError as exc:
                    # Deliver what is already durable and report why the newest
                    # result has no event yet; the next read retries.
                    code = getattr(exc, 'task_store_error_code', None) or \
                        'COMPLETION_EVENT_UNAVAILABLE'
                    blocked.append(_blocked_entry(record, code))
                    try:
                        record = store.get(record['task_id'])
                    except LLMToolError:
                        continue
        unacked = [event for event in record.get('completion_events', [])
                   if event['state'] != 'ACKED']
        if unacked:
            handoff = _active_pm_handoff(record)
            current = (None if handoff is None or type(record.get('developer')) is not dict
                       else _handoff_event(record, handoff)['event_id'])
            for event in unacked:
                events.append({
                    **event,
                    'current': event['event_id'] == current,
                    'active_pm_handoff': handoff if event['event_id'] == current else None,
                    'pm_recovery': recovery(record),
                })
    events.sort(key=lambda event: (event['received_at'], event['task_id'], event['sequence']))
    unclaimed, claimed, assignments_code = _developer_assignments(store, session_key)
    # #1019: the idle Developer route reminder belongs to read and wait, not peek.
    routes, notes, reminded = (idle_route_notes.remind(
        store, unreadable_records=bool(unreadable or store_code)) if reconcile
        else (None, [], []))
    routes_code = None if routes is None else routes.get('error_code')
    # A stale run is an open Developer record the PM must close.
    routes_attention = bool(routes is not None and routes.get('stale_runs'))
    # #3195: the Tasks that need the PM. An unreadable Task never hides the
    # others: it is listed under the 'unattributed' worker. None (the store
    # cannot be scanned) shows nothing here: the route view carries its error code.
    needs = (idle_route_reminder.pm_needed(
        store, unreadable_records=bool(unreadable or store_code)) if reconcile else None)
    if needs and routes is not None:
        reminded = list(reminded) + _remind_pm_needed(store, routes, needs, reminded)
    view = _Inbox(
        {'pm_session_id': session_key,
         'status': ('ATTENTION' if blocked or unreadable or unclaimed or assignments_code
                    or store_code or routes_code or routes_attention else 'OK'),
         'events': events, 'blocked': blocked,
         'unreadable_task_count': unreadable,
         'unclaimed_assignments': unclaimed,
         'claimed_assignments': claimed,
         **({'store_error_code': store_code} if store_code else {}),
         **({'assignments_error_code': assignments_code} if assignments_code else {}),
         **({'developer_routes': routes} if reconcile else {'pending': pending}),
         **({'idle_route_notes': notes} if notes else {}),
         **({'pm_needed': [{'worker': route, 'task_ids': task_ids}
                           for route, task_ids in needs.items()]} if needs else {})})
    view.idle_reminders = tuple(reminded)
    return view


def _remind_pm_needed(store, routes, needs, reminded):
    """Remind idle routes that hold a PM-needed Task, valid idle note or not (#3195).

    ``routes`` is the route view of this read and ``reminded`` the routes it
    already reminded. The same stored reminder time and 30-minute limit as
    idle_route_notes apply, so a route is reminded once per limit, never twice.
    Returns the routes whose reminder time this call stored; a failed write
    reminds nobody. A busy, excused or unknown route is never reminded.
    """
    wanted = [route for route in routes.get('idle', ())
              if route in needs and route not in reminded]
    if not wanted or routes.get('error_code'):
        return []
    stamped = []

    def change(data):
        now = idle_route_notes._now()
        for route in wanted:
            if not idle_route_notes._limited(data['reminders'].get(route), now):
                data['reminders'][route] = now.strftime(idle_route_notes._UTC_SECONDS)
                stamped.append(route)
        return bool(stamped)

    try:
        idle_route_notes._update(store, change)
    except Exception:
        return []
    return stamped


def _pm_needed_due(store, routes):
    """True when an idle route with a PM-needed Task may be reminded now; writes nothing."""
    needs = idle_route_reminder.pm_needed(store)
    wanted = [route for route in routes.get('idle', ()) if needs and route in needs]
    if not wanted or routes.get('error_code'):
        return False
    try:
        reminders = idle_route_notes._load(store)['reminders']
        now = idle_route_notes._now()
        return any(not idle_route_notes._limited(reminders.get(route), now)
                   for route in wanted)
    except Exception:
        return False


def _developer_assignments(store, session_key):
    """#367: this PM's UNCLAIMED and CLAIMED Developer assignments (read-only view)."""
    from .developer_assignment_inbox import pm_assignments, refusal_code

    try:
        unclaimed, claimed = pm_assignments(store, session_key)
        return unclaimed, claimed, None
    except LLMToolError as exc:
        # A damaged assignment sidecar must not hide completion events.
        return [], [], refusal_code(exc) or 'ASSIGNMENTS_UNAVAILABLE'


def read_inbox(store, session_key):
    """Reconcile READY Tasks, then return every unacknowledged event of this PM.

    The reconcile also records and acknowledges the terminal events of Developer
    runs and UNKNOWN review claims (#1019, _reconcile_terminal).
    ``developer_routes`` also lists the idle Developer routes (idle_route_reminder)
    and ``idle_route_notes`` their newest notes. This read records the reminder of
    each idle route without a valid note that is due (idle_route_notes).
    When the Tasks cannot be listed, ``store_error_code`` is present and the
    status is ATTENTION: no event was read, so the empty ``events`` and the zero
    ``unreadable_task_count`` say nothing about the store.

    #5086: what the scans learned from an unchanged record is taken from and kept
    in one file beside the store (finished_task_facts); it changes no answer.
    """
    finished_task_facts.fill(store, _TERMINAL_MEMO)
    inbox = _inbox(store, session_key, reconcile=True)
    finished_task_facts.keep(store, _TERMINAL_MEMO)
    return inbox


def _refuse_adoption(code):
    error = LLMToolError('PM session adoption refused')
    error.task_store_error_code = code
    raise error


def _observe_bound_session(native_id, binding, root, environ, home):
    """Observe a bound session in its own account's directory; raise when it is not there."""
    from . import pm_session_liveness, role_config

    runtime, account, cwd = binding['runtime'], binding.get('account'), binding['cwd']
    if account is None and runtime == 'claude-code':
        observe_claude_session(native_id, cwd, environ)
        return
    if type(account) is not str:
        raise LLMToolError('PM binding has no account')
    resolved = role_config.resolve_role(
        'pm-codex-binding' if runtime == 'codex' else 'pm', environ=environ, home=home,
        cli={'account': account})
    config_dir = resolved.get('config_dir')
    if (resolved.get('account') != account or not config_dir or
            resolved.get('provider') not in (('codex',) if runtime == 'codex'
                                             else (None, 'claude'))):
        raise LLMToolError('PM binding account is not usable')
    if runtime == 'claude-code':
        observe_claude_session(native_id, cwd, {'CLAUDE_CONFIG_DIR': config_dir})
        return
    # A dedicated Codex session's transcript is named after its thread, not its binding.
    thread_id = pm_session_liveness._codex_thread_id(root, native_id, binding)
    if thread_id is None:
        raise LLMToolError('Codex PM binding has no thread')
    observe_codex_session(thread_id, cwd, {'CODEX_HOME': config_dir})


def _resolve_new_session(native_id, task_runtime, cwd, root, environ, home):
    """(runtime, account) of the replacement session, proven to exist on its own side."""
    from . import pm_runtime, pm_session_liveness

    invalid = 'PM_SESSION_ADOPTION_NEW_SESSION_INVALID'
    try:
        bound = pm_session_liveness._exists(pm_runtime._binding_path(root, native_id))
        binding = (pm_runtime.current_binding(native_id, state_root=root,
                                              resolve_legacy_account=False)
                   if bound else None)
    except (LLMToolError, OSError):
        _refuse_adoption(invalid)
    if bound and binding is None:
        _refuse_adoption(invalid)
    # Provenance keeps pm_cwd across a move, so another directory would break recovery.
    if bound and binding['cwd'] != cwd:
        _refuse_adoption('PM_SESSION_ADOPTION_CWD_MISMATCH')
    try:
        if bound:
            _observe_bound_session(native_id, binding, root, environ, home)
        elif task_runtime == 'codex':
            observe_codex_session(native_id, cwd, environ)
        else:
            observe_claude_session(native_id, cwd, environ)
    except (LLMToolError, OSError, ValueError):
        _refuse_adoption(invalid)
    return (binding['runtime'], binding.get('account')) if bound else (task_runtime, None)


def _adoption_candidates(store, old_session_key, old_native_id, cwd):
    """Every open Task of the old session and its runtime; refuse if any cannot move."""
    candidates, runtimes = [], set()
    for task_id in store.task_ids():
        record = store.get(task_id)
        if (record.get('pm_session_id') != old_session_key or
                record.get('abandonment') is not None):
            continue
        provenance = record.get('pm_provenance')
        if (type(provenance) is not dict or
                not {'pm_runtime', 'pm_native_session_id', 'pm_cwd',
                     'native_session_id_status'}.issubset(provenance) or
                provenance.get('native_session_id_status') !=
                'LOCAL_SESSION_FILE_OBSERVED' or
                provenance.get('pm_native_session_id') != old_native_id or
                provenance['pm_runtime'] not in ('claude-code', 'codex')):
            _refuse_adoption('PM_SESSION_ADOPTION_PROVENANCE_REQUIRED')
        # The caller-supplied directory is only a consistency check, and must be
        # each Task's exact canonical recorded value (normalizing here would
        # accept a trailing-slash alias).
        if type(cwd) is not str or cwd != provenance['pm_cwd']:
            _refuse_adoption('PM_SESSION_ADOPTION_CWD_MISMATCH')
        # Refused here, before the fence: a Task at its limit could never leave a
        # fenced session.
        if len(record.get('pm_session_adoptions', [])) >= PM_SESSION_ADOPTIONS_MAX:
            _refuse_adoption('PM_SESSION_ADOPTION_LIMIT')
        runtimes.add(provenance['pm_runtime'])
        candidates.append((task_id, record))
    if len(runtimes) > 1:
        _refuse_adoption('PM_SESSION_ADOPTION_PROVENANCE_REQUIRED')
    return candidates, next(iter(runtimes), None)


# #3590: at most this many ended successors may stand between the old session
# and the requester in a fence chain.
_FENCE_CHAIN_LIMIT = 8


def _fence_chain(fence, old_session_key, new_session_key, root):
    """The native IDs of the successors between a fenced old session and the requester.

    Reads fences only and writes nothing. Empty when the old session has no
    fence or its fence names the requester (the direct path, as before #3590).
    Otherwise each named session must itself carry a readable fence, and the
    chain must reach the requester within ``_FENCE_CHAIN_LIMIT`` successors. A
    chain that ends at an unfenced session other than the requester, or passes
    an unreadable fence or a key that is not a PM session, is refused as on
    main; a loop or an over-long chain has its own fixed code.
    """
    from . import pm_runtime

    if fence is None:
        return []
    successors, seen = [], {old_session_key}
    target = fence.get('new_session_key')
    while target != new_session_key:
        # An unreadable fence has no target, so it never matches.
        if (type(target) is not str or not target.startswith('pm-') or
                PM_NATIVE_SESSION_ID.fullmatch(target[3:]) is None):
            _refuse_adoption('PM_SESSION_ADOPTION_FENCED_OTHER_TARGET')
        if target in seen:
            _refuse_adoption('PM_SESSION_ADOPTION_FENCE_CHAIN_LOOP')
        if len(successors) >= _FENCE_CHAIN_LIMIT:
            _refuse_adoption('PM_SESSION_ADOPTION_FENCE_CHAIN_TOO_LONG')
        seen.add(target)
        native = target[3:]
        next_fence = pm_runtime.read_session_fence(native, root)
        if next_fence is None:
            # The chain ends at a live-or-unknown session that is not the requester.
            _refuse_adoption('PM_SESSION_ADOPTION_FENCED_OTHER_TARGET')
        successors.append(native)
        target = next_fence.get('new_session_key')
    return successors


def _successor_runtime(native_id, predecessor_runtime, root):
    """The runtime a successor's liveness is checked under; None when unknown.

    A bound successor runs under its binding's runtime. An unbound successor
    could only have taken the Tasks under its predecessor's runtime (an unbound
    new session shares the Task runtime, ``_resolve_new_session``), so it is
    checked under the runtime of the link before it, not the old Task's.
    """
    from . import pm_runtime, pm_session_liveness

    try:
        if not pm_session_liveness._exists(pm_runtime._binding_path(root, native_id)):
            return predecessor_runtime
        binding = pm_runtime.current_binding(native_id, state_root=root,
                                             resolve_legacy_account=False)
    except (LLMToolError, OSError):
        return None
    return None if binding is None else binding.get('runtime')


def _hold_ended_successors(held, successors, task_runtime, cwd, *, root, environ, home, clock,
                           process_lister):
    """Take each successor's lock and prove it STOPPED; refuse on any doubt.

    The locks stay held in ``held`` until the move ends, so no successor can
    take a driver lock meanwhile. Nothing is written apart from the lock files.
    """
    from . import pm_runtime, pm_session_liveness

    # Each link's runtime carries forward to the next unbound link.
    runtime = task_runtime
    for native_id in successors:
        try:
            held.enter_context(pm_runtime.transfer_lock(native_id, root))
        except LLMToolError as exc:
            _refuse_adoption('PM_SESSION_ADOPTION_SUCCESSOR_ACTIVE'
                             if getattr(exc, 'pm_runtime_code', None) == 'PM_SESSION_BUSY'
                             else 'PM_SESSION_ADOPTION_SUCCESSOR_LIVENESS_UNKNOWN')
        runtime = _successor_runtime(native_id, runtime, root)
        if runtime is None:
            _refuse_adoption('PM_SESSION_ADOPTION_SUCCESSOR_LIVENESS_UNKNOWN')
        liveness = pm_session_liveness.check_session(
            native_id, runtime, cwd, state_root=root, environ=environ, home=home,
            clock=clock, process_lister=process_lister, lock_held=True)
        if liveness['state'] == pm_session_liveness.ACTIVE:
            _refuse_adoption('PM_SESSION_ADOPTION_SUCCESSOR_ACTIVE')
        if liveness['state'] != pm_session_liveness.STOPPED:
            _refuse_adoption('PM_SESSION_ADOPTION_SUCCESSOR_LIVENESS_UNKNOWN')


def _adopt_under_lock(store, old_session_key, new_session_key, old_native_id, cwd, *, root,
                      environ, home, clock, process_lister):
    from . import pm_runtime, pm_session_liveness

    new_native_id = new_session_key[3:]
    fence = pm_runtime.read_session_fence(old_native_id, root)
    # #3590: a fence naming another session is followed through ended successors
    # to the requester; every other fence refuses as before.
    successors = _fence_chain(fence, old_session_key, new_session_key, root)
    if pm_runtime.read_session_fence(new_native_id, root) is not None:
        _refuse_adoption('PM_SESSION_ADOPTION_TARGET_FENCED')
    candidates, old_runtime = _adoption_candidates(store, old_session_key, old_native_id, cwd)
    if not candidates:
        return {'moved': [], 'skipped': []}
    new_runtime, new_account = _resolve_new_session(new_native_id, old_runtime, cwd, root,
                                                    environ, home)
    # The old side's binding, if any, must match this runtime and directory: a
    # mismatch reads as BINDING_INVALID, which is never STOPPED.
    liveness = pm_session_liveness.check_session(
        old_native_id, old_runtime, cwd, state_root=root, environ=environ, home=home,
        clock=clock, process_lister=process_lister, lock_held=True)
    if liveness['state'] == pm_session_liveness.ACTIVE:
        _refuse_adoption('PM_SESSION_ADOPTION_OLD_PM_ACTIVE')
    if liveness['state'] != pm_session_liveness.STOPPED:
        _refuse_adoption('PM_SESSION_ADOPTION_LIVENESS_UNKNOWN')
    with contextlib.ExitStack() as successor_locks:
        _hold_ended_successors(successor_locks, successors, old_runtime, cwd, root=root,
                               environ=environ, home=home, clock=clock,
                               process_lister=process_lister)
        at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        # After a chain adoption the old fence is left naming its first successor.
        if fence is None:
            pm_runtime.write_session_fence(old_native_id, new_session_key, at, root)
        moved, skipped = [], []
        for task_id, record in candidates:
            try:
                store.adopt_pm_session(
                    task_id, old_session_key=old_session_key,
                    new_session_key=new_session_key, at=at,
                    expected_record_sha256=record['record_sha256'],
                    old_runtime=old_runtime, new_runtime=new_runtime,
                    new_account=new_account, liveness=liveness['evidence'])
            except TaskStoreConflict:
                skipped.append(task_id)
            else:
                moved.append(task_id)
    return {'moved': moved, 'skipped': skipped}


def adopt_pm_session(store, old_session_key, new_session_key, *, old_native_id,
                     cwd, environ=None, state_root=None, clock=None, process_lister=None):
    """Move open Tasks to a replacement PM session once the old one is verified STOPPED.

    Under the old session's lock: validate every Task and both sides, check
    liveness, write the fence, then compare-and-swap each Task. The old transcript
    is never touched. A rerun with the same new session resumes an interrupted
    move. Per-Task conflicts are skipped and returned in ``skipped``; remaining
    eligible Tasks are still adopted. With no eligible Task nothing is written.

    #3590: when the old session's fence names another session, the fences are
    followed (at most ``_FENCE_CHAIN_LIMIT`` successors, no loop) to the
    requester. Each successor on the way must be fenced and, under its own
    lock, proven STOPPED; the old fence is then left as it was.
    """
    from . import pm_runtime

    if (type(old_native_id) is not str or
            PM_NATIVE_SESSION_ID.fullmatch(old_native_id) is None or
            type(old_session_key) is not str or
            SESSION_ID.fullmatch(old_session_key) is None or
            old_session_key != 'pm-' + old_native_id or
            type(new_session_key) is not str or
            SESSION_ID.fullmatch(new_session_key) is None or
            PM_NATIVE_SESSION_ID.fullmatch(new_session_key[3:]) is None):
        _refuse_adoption('PM_SESSION_ADOPTION_KEY_INVALID')
    if old_session_key == new_session_key:
        _refuse_adoption('PM_SESSION_ADOPTION_KEYS_EQUAL')
    env = os.environ if environ is None else environ
    home = env.get('HOME') or str(Path.home())
    with contextlib.ExitStack() as held:
        try:
            root = pm_runtime._session_state_root(
                state_root or Path(home) / '.local/state/llmtool/pm-runtime')
            held.enter_context(pm_runtime.transfer_lock(old_native_id, root))
        except LLMToolError as exc:
            _refuse_adoption('PM_SESSION_ADOPTION_OLD_PM_ACTIVE'
                             if getattr(exc, 'pm_runtime_code', None) == 'PM_SESSION_BUSY'
                             else 'PM_SESSION_ADOPTION_LIVENESS_UNKNOWN')
        return _adopt_under_lock(store, old_session_key, new_session_key, old_native_id, cwd,
                                 root=root, environ=environ, home=home, clock=clock,
                                 process_lister=process_lister)


def peek_inbox(store, session_key):
    """Return the PM inbox without writing; unrecorded READY results are pending."""
    return _inbox(store, session_key, reconcile=False)


def _store_fingerprint(store):
    """Return the store root directory fingerprint, or None to fail closed."""
    root = getattr(store, 'root', None)
    if root is None:
        return None
    try:
        return fingerprint_directory(root)
    except Exception:
        return None


def _has_newly_unclaimed_assignment(store, session_key, already_unclaimed):
    """True when any assignment became UNCLAIMED or assignments could not be read."""
    unclaimed, _claimed, assignments_code = _developer_assignments(store, session_key)
    if assignments_code is not None:
        return True
    return bool({item['assignment_id'] for item in unclaimed} - already_unclaimed)


def _developer_routes_changed(store, last_inbox):
    """True when an unchanged store needs a new read for the Developer routes.

    A policy edit is outside the store and an expiry only needs time to pass, so
    the store fingerprint alone shows neither: the routes or notes differ from
    the last read, or a reminder became due. Writes nothing.
    """
    last = last_inbox.get('developer_routes')
    if last is None:
        return False
    routes, notes, due = idle_route_notes.pending(store)
    return (bool(due) or routes != last or notes != last_inbox.get('idle_route_notes', [])
            or _pm_needed_due(store, routes))


def _wake_snapshot(inbox):
    """The wake-on-new baseline of one inbox read."""
    routes = inbox.get('developer_routes')
    routes = routes if type(routes) is dict else {}
    notes = inbox.get('idle_route_notes')
    notes = notes if type(notes) is list else []
    stale = set()
    for entry in routes.get('stale_runs', []):
        if type(entry) is dict and type(entry.get('worker')) is str:
            for task_id in entry.get('task_ids', []):
                if type(task_id) is str:
                    stale.add((entry['worker'], task_id))
    blocked = set()
    for entry in inbox.get('blocked', []):
        if type(entry) is dict:
            blocked.add((entry.get('task_id'), entry.get('code')))
    unclaimed = set()
    for entry in inbox.get('unclaimed_assignments', []):
        if type(entry) is dict and type(entry.get('assignment_id')) is str:
            unclaimed.add(entry['assignment_id'])
    pm_needed = set()
    for entry in inbox.get('pm_needed', []):
        if type(entry) is dict and type(entry.get('worker')) is str:
            for task_id in entry.get('task_ids', []):
                if type(task_id) is str:
                    pm_needed.add((entry['worker'], task_id))
    return {
        'event_ids': {event['event_id'] for event in inbox.get('events', [])
                      if type(event) is dict and type(event.get('event_id')) is str},
        'blocked': blocked,
        'pm_needed': pm_needed,
        'stale': stale,
        'unclaimed': unclaimed,
        'idle': set(routes.get('idle', ())),
        'notes': {note.get('worker'): note.get('valid') is True
                  for note in notes if type(note) is dict and
                  type(note.get('worker')) is str},
    }


def _wake_reason(baseline, previous, snapshot):
    """The one item that makes a --wake-on-new wait return, or None."""
    new_events = snapshot['event_ids'] - baseline['event_ids']
    if new_events:
        return {'kind': 'EVENT', 'event_id': sorted(new_events)[0]}
    new_blocked = snapshot['blocked'] - baseline['blocked']
    if new_blocked:
        task_id, code = sorted(new_blocked)[0]
        return {'kind': 'BLOCKED', 'task_id': task_id, 'code': code}
    new_stale = snapshot['stale'] - baseline['stale']
    if new_stale:
        worker, task_id = sorted(new_stale)[0]
        return {'kind': 'STALE_RUN', 'worker': worker, 'task_id': task_id}
    new_unclaimed = snapshot['unclaimed'] - baseline['unclaimed']
    if new_unclaimed:
        return {'kind': 'UNCLAIMED_ASSIGNMENT',
                'assignment_id': sorted(new_unclaimed)[0]}
    became_idle = sorted(snapshot['idle'] - previous['idle'])
    if became_idle:
        return {'kind': 'ROUTE_IDLE', 'worker': became_idle[0]}
    invalid_notes = sorted(
        worker for worker, valid in previous['notes'].items()
        if valid and worker in snapshot['idle'] and
        snapshot['notes'].get(worker) is not True)
    if invalid_notes:
        return {'kind': 'IDLE_ROUTE_NOTE_INVALID', 'worker': invalid_notes[0]}
    # #3195: last, so a route that became idle keeps its own reason.
    new_pm_needed = snapshot['pm_needed'] - baseline['pm_needed']
    if new_pm_needed:
        worker, task_id = sorted(new_pm_needed)[0]
        return {'kind': 'PM_NEEDED', 'worker': worker, 'task_id': task_id}
    return None


def wait_inbox(store, session_key, *, wait=False, timeout=DEFAULT_WAIT_SECONDS,
               poll=POLL_SECONDS, clock=time.monotonic, sleep=time.sleep,
               wake_on_new=False):
    """Read the inbox, optionally waiting for a new item (--wake-on-new).

    Without ``wake_on_new`` a wait returns at once for any unacknowledged event,
    as before. With it the first read is a baseline: standing events, blocked
    entries, stale runs, idle routes and unclaimed assignments do not wake the
    wait, and it returns only for a new event ID, a newly blocked entry, a stale
    run not listed at the start, a newly unclaimed assignment, a route that
    became idle or an idle route whose note became invalid, a Task that needs a
    PM action (#3195, ``pm_needed``) and was not listed at the start, or the
    timeout. Every unacknowledged event is still returned; ``wake_reason`` names
    the item.
    """
    if type(timeout) is not int or not 0 <= timeout <= MAX_WAIT_SECONDS:
        raise LLMToolError('inbox timeout must be 0 to %d seconds' % MAX_WAIT_SECONDS)
    deadline = clock() + timeout
    already_unclaimed = None
    last_fingerprint = None
    last_inbox = None
    baseline = None
    previous = None
    while True:
        current_fingerprint = _store_fingerprint(store) if wait else None
        if (not wait or last_inbox is None or current_fingerprint is None or
                last_fingerprint is None or current_fingerprint != last_fingerprint or
                _has_newly_unclaimed_assignment(store, session_key, already_unclaimed) or
                _developer_routes_changed(store, last_inbox)):
            inbox = read_inbox(store, session_key)
            unclaimed = {item['assignment_id'] for item in inbox['unclaimed_assignments']}
            # Wake for assignments that become UNCLAIMED during this wait only, so a
            # long-unclaimed assignment does not turn --wait into a tight loop.
            newly_unclaimed = (already_unclaimed is not None and
                               bool(unclaimed - already_unclaimed))
            already_unclaimed = unclaimed if already_unclaimed is None else already_unclaimed
            last_fingerprint = current_fingerprint
            last_inbox = inbox
            # Set only when this read stored a reminder, so it is at most once per
            # route per 30 minutes, whether or not the route was idle at the start.
            reminded = bool(getattr(inbox, 'idle_reminders', ()))
            wake_reason = None
            if wake_on_new:
                snapshot = _wake_snapshot(inbox)
                if baseline is not None:
                    wake_reason = _wake_reason(baseline, previous, snapshot)
                else:
                    baseline = snapshot
                previous = snapshot
            if not wait:
                inbox['timed_out'] = False
                return inbox
            if wake_on_new:
                if wake_reason is not None:
                    inbox['timed_out'] = False
                    inbox['wake_reason'] = wake_reason
                    return inbox
            # A wait that cannot list the Tasks sees no events, so it ends at once.
            elif (inbox['events'] or inbox['blocked'] or newly_unclaimed or reminded or
                  inbox.get('store_error_code')):
                inbox['timed_out'] = False
                return inbox
            now = clock()
            if now >= deadline:
                inbox['timed_out'] = True
                if wake_on_new:
                    inbox['wake_reason'] = {'kind': 'TIMEOUT'}
                return inbox
        else:
            now = clock()
            if now >= deadline:
                last_inbox['timed_out'] = True
                if wake_on_new:
                    last_inbox['wake_reason'] = {'kind': 'TIMEOUT'}
                return last_inbox
        sleep(max(0.0, min(poll, deadline - now)))


def ack_decision_sha256(event_id):
    return hashlib.sha256(_ACK_DOMAIN + event_id.encode('ascii')).hexdigest()


_ACK_NOT_FOUND = 'completion event not found for this PM session'


def _tombstone_ack(event_id, record):
    """The inert result for an event already compacted into this record, else None."""
    tombstone = next((item for item in record.get('completion_event_tombstones', [])
                      if item['event_id'] == event_id), None)
    if tombstone is None:
        return None
    # Compaction keeps only ACKED events: this ack already happened.
    return {'event': dict(tombstone, task_id=record['task_id'], state='ACKED',
                          compacted=True),
            'task_id': record['task_id'], 'acknowledged_now': False}


def _ack_event(store, event_id, session_key, owner):
    """Consume then ack the event in one record, exactly as the session scan does."""
    digest = ack_decision_sha256(event_id)
    event = next(event for event in owner['completion_events']
                 if event['event_id'] == event_id)
    if event['state'] == 'PENDING':
        store.consume_completion_event(owner['task_id'], event_id,
                                       pm_session_id=session_key,
                                       pm_decision_sha256=digest)
    result = store.ack_completion_event(owner['task_id'], event_id,
                                        pm_session_id=session_key,
                                        pm_decision_sha256=digest)
    return {'event': result['event'], 'task_id': owner['task_id'],
            'acknowledged_now': result['created']}


def ack(store, event_id, session_key, task_id=None):
    """Mark one of this PM session's events received; repeating it is inert.

    With ``task_id`` only that Task is read, and it must be owned by
    ``session_key`` and hold the event or its tombstone; the event steps and
    result are those of the session-scan path.
    """
    if type(event_id) is not str or len(event_id) != 32 or any(
            char not in '0123456789abcdef' for char in event_id):
        raise LLMToolError('event ID must be 32 lowercase hex characters')
    if task_id is not None:
        if type(task_id) is not str or TASK_ID.fullmatch(task_id) is None:
            raise LLMToolError('task ID must be 32 lowercase hex characters')
        try:
            record = store.get(task_id)
        except LLMToolError:
            raise LLMToolError(_ACK_NOT_FOUND) from None
        if record.get('pm_session_id') != session_key:
            raise LLMToolError(_ACK_NOT_FOUND)
        result = _tombstone_ack(event_id, record)
        if result is not None:
            return result
        owner = (record if any(event['event_id'] == event_id
                               for event in record.get('completion_events', []))
                 else None)
        if owner is None:
            raise LLMToolError(_ACK_NOT_FOUND)
        return _ack_event(store, event_id, session_key, owner)
    records, _ = _session_records(store, session_key, include_idle=True)
    for record in records:
        result = _tombstone_ack(event_id, record)
        if result is not None:
            return result
    owner = next((record for record in records
                  if any(event['event_id'] == event_id
                         for event in record.get('completion_events', []))), None)
    if owner is None:
        # Also covers an event that belongs to a different PM session.
        raise LLMToolError(_ACK_NOT_FOUND)
    return _ack_event(store, event_id, session_key, owner)
