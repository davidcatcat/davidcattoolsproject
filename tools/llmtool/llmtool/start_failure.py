"""#2188 start-failure retry: pure classification and repair-packet binding.

Design: docs/design/start-failure-retry-2188.md, sections 2 and 4 (PR 1, not
wired). Nothing here writes a Task, a D6 or the network, and nothing reads one
except unrecorded_auth_refusals (#3840), which reads Tasks only through the
caller's store. The live D6 check (section 2 check 6) is the caller's injected
``d6_unchanged`` probe.

Every check fails closed: a value that is unknown, malformed or failing makes
the record "not a start failure", and a packet that cannot be bound does not
match.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re

from .errors import LLMToolError

# Section 2 check 2. Each code below is raised by run_route before the provider
# process starts (confirmed at source 89dbd330, developer_routes/base.py:774-928):
# - CLAUDE_PROFILE_INVALID: ClaudeRoute.validate_profile (claude.py:68), called by
#   DeveloperRoute.validate_request (base.py:213), which run_route calls first
#   (base.py:799).
# - CLAUDE_REQUEST_INVALID: ClaudeRoute.validate_request (claude.py:103) and the
#   base request checks (base.py:201-234); run_route also raises it at
#   base.py:795, :797, :803, :892 and :925. All are before execute (base.py:928).
# - CLAUDE_CONFIG_INVALID: ClaudeRoute.validate_request (claude.py:105, :109),
#   inside base.py:799.
# - CLAUDE_ENV_INVALID: ClaudeRoute.build_env (claude.py:90), called at
#   base.py:916, before execute (base.py:928).
# - CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT: run_route via _git_state_refusal
#   (developer_routes/base.py), raised before the spawn on the pre-spawn snapshot
#   and Git status reads right after the D6 binding check.
# None of them is raised after base.py:928, so a record with one of them never
# had a provider process. Any code that could follow a spawn is never here.
START_FAILURE_CODES = frozenset((
    'CLAUDE_PROFILE_INVALID', 'CLAUDE_ENV_INVALID',
    'CLAUDE_REQUEST_INVALID', 'CLAUDE_CONFIG_INVALID',
    'CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
))

# Per-route pre-spawn codes for AGY (developer_routes/agy.py + base.py run_route).
AGY_START_FAILURE_CODES = frozenset((
    'AGY_PROFILE_INVALID', 'AGY_ENV_INVALID',
    'AGY_REQUEST_INVALID', 'AGY_CONFIG_INVALID',
    'AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
))

# Per-route pre-spawn codes for gw-agent (developer_routes/gw_agent.py + base.py
# run_route, stored with the DEVELOPER_ prefix by task_submission_cli.py).
GW_AGENT_START_FAILURE_CODES = frozenset((
    'DEVELOPER_GW_AGENT_CONFIG_INVALID',
    'DEVELOPER_GW_AGENT_PROFILE_INVALID',
    'DEVELOPER_GW_AGENT_REQUEST_INVALID',
    'DEVELOPER_GW_AGENT_CREDENTIAL_MISSING',
    'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE',
    'DEVELOPER_GW_AGENT_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
    'DEVELOPER_GW_AGENT_TASK_INVALID',
    'DEVELOPER_GW_AGENT_TASK_UNKNOWN_FIELDS',
    'DEVELOPER_GW_AGENT_TASK_SCHEMA_VERSION_MISSING',
    'DEVELOPER_GW_AGENT_TASK_TASK_ID_MISSING',
    'DEVELOPER_GW_AGENT_TASK_SOURCE_SHA_MISSING',
    'DEVELOPER_GW_AGENT_TASK_GOAL_MISSING',
    'DEVELOPER_GW_AGENT_TASK_ACCEPTANCE_MISSING',
    'DEVELOPER_GW_AGENT_TASK_READ_PATHS_MISSING',
    'DEVELOPER_GW_AGENT_TASK_WRITE_PATHS_MISSING',
    'DEVELOPER_GW_AGENT_TASK_EGRESS_BASIS_MISSING',
    'DEVELOPER_GW_AGENT_TASK_DATA_CLASS_MISSING',
    'DEVELOPER_GW_AGENT_TASK_BUDGETS_MISSING',
    'DEVELOPER_GW_AGENT_TASK_SCHEMA_VERSION_INVALID',
    'DEVELOPER_GW_AGENT_TASK_TASK_ID_INVALID',
    'DEVELOPER_GW_AGENT_TASK_SOURCE_SHA_INVALID',
    'DEVELOPER_GW_AGENT_TASK_GOAL_INVALID',
    'DEVELOPER_GW_AGENT_TASK_ACCEPTANCE_INVALID',
    'DEVELOPER_GW_AGENT_TASK_READ_PATHS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_WRITE_PATHS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_FINDINGS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_PATHS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_EGRESS_BASIS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_DATA_CLASS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_BUDGETS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_BUDGET_MAX_TURNS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_BUDGET_MAX_INPUT_TOKENS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_BUDGET_MAX_OUTPUT_TOKENS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_BUDGET_MAX_WALL_SECONDS_INVALID',
    'DEVELOPER_GW_AGENT_TASK_BUDGET_MAX_TOOL_RESULT_BYTES_INVALID',
    'DEVELOPER_GW_AGENT_TASK_BUDGET_MAX_SENT_BYTES_INVALID',
))

# Section 2 "Never a start failure": codes raised after a run (or possibly after
# one), and the Owner denials. Listed for review and tests; record_checks
# admits only START_FAILURE_CODES, so any other code is refused as well.
# retry_checks (task retry-start only) also admits a quota stop and a status
# failure when the stored record proves the run did no work.
NEVER_START_FAILURE_CODES = frozenset((
    'CLAUDE_RESULT_UNKNOWN', 'CLAUDE_NO_CHANGES', 'CLAUDE_WRITE_SCOPE_VIOLATION',
    'CLAUDE_OUTPUT_TOO_LARGE', 'CLAUDE_OUTPUT_INVALID', 'CLAUDE_STATUS_FAILED',
    'CLAUDE_QUOTA_EXHAUSTED', 'CLAUDE_D6_BINDING_CHANGED',
    'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT',
    'CLAUDE_DISPATCH_DENIED', 'OWNER_DISPATCH_DENIED',
))

# #3232: the one post-spawn code task retry-start also admits, only with the
# CLI's own evidence of an empty run (_status_failure_retry_checks). A run
# that answered at all has more turns than this.
STATUS_FAILURE_CODE = 'CLAUDE_STATUS_FAILED'
STATUS_FAILURE_MAX_TURNS = 1

# #3840: a Claude run whose CLI result reports API error status 401 or 403
# (developer_routes.claude.ClaudeRoute.provider_auth_refused). Like a status
# failure it is never a start failure (record_checks refuses it); retry_checks
# admits it with the same no-work evidence, and that record is an account-side
# failure, so its retry never uses up a start attempt. It also holds dispatch
# to the worker until a recovery is recorded (worker_availability_quota).
AUTH_REFUSAL_CODE = 'CLAUDE_AUTH_REFUSED'
# #3840: the kind bound into an auth refusal hold's evidence digest.
AUTH_HOLD_KIND = 'CLAUDE_AUTH_REFUSAL_HOLD'
# #3840 v91 F1: the fixed developer.error_cause of a stored auth refusal whose
# hold is known to have been in place after the refusal happened: written
# before the refusal record (task_submission_cli._persist_claude_route_refusal),
# or by a writer that read the stored refusal and then wrote or read the hold
# (worker_availability_quota.mark_auth_refusals). Only a recorded recovery
# ends that hold, so the refusal stays covered; no observation time decides it.
AUTH_HOLD_RECORDED_CAUSE = 'CLAUDE_AUTH_HOLD_RECORDED'

# #2367 P0-B: the quota stop each progress-recording route writes (AGY and
# Claude; task_store gates 'progress' to these two profiles), and the exact
# progress shape developer_routes.base records for it.
QUOTA_STOP_CODES = {'agy': 'AGY_QUOTA_EXHAUSTED', 'claude': 'CLAUDE_QUOTA_EXHAUSTED'}
QUOTA_PROGRESS_FIELDS = frozenset(('state', 'head_sha', 'changed_files',
                                   'unfinished_checks', 'session_id'))
# #3012 terminal events (active_pm_inbox._DEVELOPER_END_SOURCE and
# _DEVELOPER_END_SESSION; a test keeps the two in step).
DEVELOPER_END_SOURCE = 'DIRECT_D6_DEVELOPER'
DEVELOPER_END_SESSION = 'developer-ended:'

# Section 2 check 3: present and None, and absent.
_EMPTY_RESULT_FIELDS = ('artifact', 'artifact_sha256', 'usage')
_ABSENT_RESULT_FIELDS = ('progress', 'no_changes_diagnosis', 'blocked_reason')
# Section 2 check 4: a pre-spawn execution record has none of these.
_NO_PROCESS_FIELDS = ('native_session_id', 'process_exit_code', 'stdout_sha256')
# Section 2 check 5: none of these may hold anything. A tombstone is a compacted
# completion event, so it counts as an event (fail closed).
_NO_PROGRESS_RECORD_FIELDS = (
    'completion_events', 'completion_event_tombstones', 'review_repair_claims',
    'merge_attempt', 'abandonment', 'published_pr',
)

# Section 4: the repair packet rules of task_submission_cli._validate_repair_packet.
_PACKET_FIELDS = frozenset((
    'task', 'pr', 'executor_task', 'failed_head', 'version', 'verdict_comment_id',
    'findings_count', 'reviewer_text_excerpt_untrusted_data',
))
_PACKET_HIGH_DEBUG_FIELDS = frozenset((
    'high_debug_report_untrusted_data', 'high_debug_report_sha256',
))
_PACKET_PM_GUIDANCE_FIELDS = frozenset(('pm_guidance',))
REVIEWER_EXCERPT_MAX_CHARS = 2000
HIGH_DEBUG_EXCERPT_MAX_CHARS = 6000
PM_GUIDANCE_MAX_CHARS = 2000
# review_repair._ci_failure writes '<CI_PACKET_HEADER> check=...' (section 4).
_CI_EXCERPT_PREFIX = 'CI_CHECK_FAILURE '
# #3494: review_repair._completion_test_failure writes
# '<COMPLETION_TEST_PACKET_HEADER> task=...'; its claim stores an identity hash.
_COMPLETION_EXCERPT_PREFIX = 'COMPLETION_TEST_FAILURE '
# #2793 A13.0: a verification call that names no profile uses the default one.
_PROFILE_UNSET = object()


@dataclass(frozen=True)
class Verdict:
    """The result of a start-failure check.

    ``start_failure`` is True only when every check ran and passed.
    ``failed_check`` is the number (1-6) of the first check that did not pass,
    else None.
    """

    start_failure: bool
    failed_check: int | None = None


_START_FAILURE = Verdict(True, None)


def _not(check):
    return Verdict(False, check)


def _record_checks_for_route(record, *, provider_profile, expected_state, admitted_codes):
    """Section 2 checks 1-5 on the stored record for one route; returns a Verdict."""
    if type(record) is not dict:
        return _not(1)
    developer = record.get('developer')
    # Check 1: the route's own CLI developer record in its pre-spawn failure state.
    if not (type(developer) is dict and
            developer.get('provider_profile') == provider_profile and
            developer.get('backend_session_semantics') == 'CLI_REPORTED_SESSION_ID' and
            developer.get('state') == expected_state):
        return _not(1)
    # Check 2: a code raised before the spawn.
    code = developer.get('error_code')
    if type(code) is not str or code not in admitted_codes:
        return _not(2)
    # Check 3: no result, progress or diagnosis.
    changed_files_empty = ('changed_files' not in developer or
                           (type(developer['changed_files']) is list and
                            not developer['changed_files']))
    if not (all(field in developer and developer[field] is None
                for field in _EMPTY_RESULT_FIELDS) and
            not any(field in developer for field in _ABSENT_RESULT_FIELDS) and
            changed_files_empty):
        return _not(3)
    # Check 4: no process facts, or only a confirmed cleanup with none.
    if 'execution' not in developer:
        return _not(4)
    execution = developer['execution']
    if execution is not None and not (
            type(execution) is dict and
            all(field in execution and execution[field] is None
                for field in _NO_PROCESS_FIELDS) and
            execution.get('cleanup_status') == 'CONFIRMED'):
        return _not(4)
    # Check 5: the completion is still waiting for the executor with no result,
    # and nothing later in the Task's life has started.
    completion = record.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    if not (type(completion) is dict and completion.get('state') == 'WAITING_EXECUTOR' and
            type(evidence) is dict and 'result_head' in evidence and
            evidence['result_head'] is None):
        return _not(5)
    if not _nothing_later_started(record):
        return _not(5)
    return _START_FAILURE


def record_checks(record):
    """Section 2 checks 1-5 on the stored record only (Claude route); returns a Verdict."""
    return _record_checks_for_route(
        record,
        provider_profile='claude',
        expected_state='BLOCKED',
        admitted_codes=START_FAILURE_CODES,
    )


def agy_record_checks(record):
    """Section 2 checks 1-5 on the stored record for an AGY developer; returns a Verdict."""
    return _record_checks_for_route(
        record,
        provider_profile='agy',
        expected_state='BLOCKED',
        admitted_codes=AGY_START_FAILURE_CODES,
    )


def gw_agent_record_checks(record):
    """Section 2 checks 1-5 on the stored record for a gw-agent developer; returns a Verdict."""
    return _record_checks_for_route(
        record,
        provider_profile='gw-agent',
        expected_state='DEVELOPER_UNAVAILABLE',
        admitted_codes=GW_AGENT_START_FAILURE_CODES,
    )


def _developer_end_event(item):
    """True for a #1019 terminal event that only notifies the PM of a Developer end."""
    return (type(item) is dict and item.get('source') == DEVELOPER_END_SOURCE and
            type(item.get('session_id')) is str and
            item['session_id'].startswith(DEVELOPER_END_SESSION))


def _nothing_later_started(record):
    """Check 5's second half: no later event, claim, merge, abandonment or PR.

    #3012 records a Developer-ended terminal event the first time ``task inbox``
    reads a BLOCKED Developer. It notifies the PM; it is not progress, so it
    does not count. Any other event, and every tombstone, still does.
    """
    for field in _NO_PROGRESS_RECORD_FIELDS:
        value = record.get(field)
        if field == 'completion_events' and type(value) is list:
            value = [item for item in value if not _developer_end_event(item)]
        if value is not None and not (type(value) is list and not value):
            return False
    return True


def quota_stop_no_change(developer):
    """True only when a quota-stopped run's progress proves it changed no file (#2367).

    The route's complete shape is required: state, head_sha, changed_files,
    unfinished_checks and session_id, all consistent with each other and with
    the D6: the Developer is BLOCKED with the route's own quota code, the
    progress state is QUOTA_EXHAUSTED, head_sha is the 40-hex D6 head the run
    started from (its recorded source_sha, so the run committed nothing),
    changed_files is an empty list, unfinished_checks is a list of strings,
    and session_id is a well-formed ID that equals the execution's native
    session ID when one is recorded. A missing, partial, contradictory,
    unreadable or non-dict record is not proof.
    """
    try:
        progress = developer.get('progress')
        if type(progress) is not dict or set(progress) != QUOTA_PROGRESS_FIELDS:
            return False
        profile = developer.get('provider_profile')
        if (developer.get('state') != 'BLOCKED' or type(profile) is not str or
                QUOTA_STOP_CODES.get(profile) != developer.get('error_code') or
                progress['state'] != 'QUOTA_EXHAUSTED'):
            return False
        source_sha, head_sha = developer.get('source_sha'), progress['head_sha']
        if (type(source_sha) is not str or
                re.fullmatch(r'[0-9a-f]{40}', source_sha) is None or
                head_sha != source_sha):
            return False
        changed_files, checks = progress['changed_files'], progress['unfinished_checks']
        if (type(changed_files) is not list or changed_files or
                type(checks) is not list or
                any(type(item) is not str for item in checks)):
            return False
        session_id = progress['session_id']
        if (type(session_id) is not str or
                re.fullmatch(r'[A-Za-z0-9_-]{8,128}', session_id) is None):
            return False
        execution = developer.get('execution')
        # A quota stop is a blocked run: any other execution status (DONE,
        # SUCCEEDED, RUNNING, a missing record) contradicts it.
        if type(execution) is not dict or execution.get('status') != 'BLOCKED':
            return False
        native = execution.get('native_session_id')
        return native is None or native == session_id
    except Exception:
        return False


def _quota_stop_evidence_check(developer):
    """Return the first failing check (2, 3, 4) for a no-change quota stop, else None."""
    if (type(developer) is not dict or
            developer.get('backend_session_semantics') != 'CLI_REPORTED_SESSION_ID' or
            not quota_stop_no_change(developer)):
        return 2
    if not (all(field in developer and developer[field] is None
                for field in _EMPTY_RESULT_FIELDS) and
            all(developer.get(field) is None
                for field in ('no_changes_diagnosis', 'blocked_reason')) and
            developer.get('changed_files') in (None, [])):
        return 3
    if developer['execution'].get('cleanup_status') != 'CONFIRMED':
        return 4
    return None


def _status_failure_evidence_check(developer, code=STATUS_FAILURE_CODE):
    """Return the first failing check (1-4) for an empty status failure, else None.

    #3840: ``code`` is STATUS_FAILURE_CODE or AUTH_REFUSAL_CODE; an auth
    refusal needs exactly the same no-work evidence.
    """
    if not (type(developer) is dict and
            developer.get('provider_profile') == 'claude' and
            developer.get('backend_session_semantics') == 'CLI_REPORTED_SESSION_ID' and
            developer.get('state') == 'BLOCKED'):
        return 1
    evidence = developer.get('claude_failure_evidence')
    turns = evidence.get('num_turns') if type(evidence) is dict else None
    if (code not in (STATUS_FAILURE_CODE, AUTH_REFUSAL_CODE) or
            developer.get('error_code') != code or
            type(evidence) is not dict or evidence.get('is_error') is not True or
            type(turns) is not int or not 0 <= turns <= STATUS_FAILURE_MAX_TURNS):
        return 2
    if not (all(field in developer and developer[field] is None
                for field in _EMPTY_RESULT_FIELDS) and
            not any(developer.get(field) is not None for field in _ABSENT_RESULT_FIELDS) and
            developer.get('changed_files') in (None, [])):
        return 3
    execution = developer.get('execution')
    if not (type(execution) is dict and execution.get('status') == 'BLOCKED' and
            'native_session_id' in execution and execution['native_session_id'] is None and
            execution.get('cleanup_status') == 'CONFIRMED'):
        return 4
    return None


def is_account_side_failure(developer):
    """True only when a stored failed Developer record proves an account-side run.

    #3662: accepts exactly the shapes retry_checks admits beyond a true
    start failure (a no-change quota stop on any route in QUOTA_STOP_CODES, an
    empty status failure, or (#3840) an empty auth refusal), with the same
    evidence those checks require. Fails closed on any missing, malformed or
    unreadable record.
    """
    try:
        return (_quota_stop_evidence_check(developer) is None or
                _status_failure_evidence_check(developer) is None or
                _status_failure_evidence_check(developer, AUTH_REFUSAL_CODE) is None)
    except Exception:
        return False


def auth_hold_evidence(worker, observed_at, fresh_until):
    """#3840: the evidence digest of an auth refusal hold (pure).

    It binds only the hold kind, the worker and the entry's own two times, so
    the hold is recognised from the stored entry alone, also once it reads
    UNKNOWN. No Task, provider or account value is part of it.
    """
    return hashlib.sha256(canonical({
        'kind': AUTH_HOLD_KIND, 'worker_key': worker,
        'observed_at': observed_at, 'fresh_until': fresh_until,
    }).encode('ascii')).hexdigest()


_UTC_SECONDS = '%Y-%m-%dT%H:%M:%SZ'


def _strict_utc(value):
    """A '%Y-%m-%dT%H:%M:%SZ' stamp as an aware UTC datetime, else None."""
    if type(value) is not str:
        return None
    try:
        parsed = datetime.strptime(value, _UTC_SECONDS).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    return parsed if parsed.strftime(_UTC_SECONDS) == value else None


def auth_hold_fields(worker, observed, window):
    """#3840: the quota-layer fields of an auth refusal hold (pure).

    ``observed`` is a UTC datetime or a strict UTC stamp; the hold is fresh
    for ``window`` from it (the caller's MAX_RESET_WINDOW, within the store's
    maximum age). Only the hold's own fields; no Task or provider value.
    """
    if type(observed) is str:
        observed = _strict_utc(observed)
    observed = observed.astimezone(timezone.utc).replace(microsecond=0)
    at, until = (value.strftime(_UTC_SECONDS) for value in (observed, observed + window))
    return {'status': 'FAIL', 'observed_at': at, 'fresh_until': until,
            'source': 'LOCAL_OBSERVATION',
            'evidence_sha256': auth_hold_evidence(worker, at, until)}


def quota_entry_guards(entry):
    """#3840 F1: the store write guards that bind one quota-layer view entry (pure).

    Create-only when no entry was stored; else the exact entry expected. An
    expired entry reads UNKNOWN, so each stored status is tried.
    """
    if type(entry) is not dict or entry.get('observed_at') is None:
        return [{'create_only': True}]
    seen = entry.get('status')
    return [{'expected': dict(entry, status=status)} for status in (
        (seen,) if seen != 'UNKNOWN' else ('PASS', 'FAIL', 'UNKNOWN'))]


def _stored_developers(record):
    """The Developer records one stored Task holds: the current one and each failed start."""
    if type(record) is not dict:
        return
    yield record.get('developer')
    failures = record.get('start_failures')
    for item in failures if type(failures) is list else ():
        if type(item) is dict:
            yield item.get('failed_developer')


def scans_tasks(store):
    """#3840 v92 F1: whether the store's class lists and reads Tasks and records
    observations (a TaskStore); never consults the instance."""
    try:
        return all(callable(getattr(type(store), name, None))
                   for name in ('task_ids', 'get', 'record_worker_observation'))
    except Exception:
        return False


def unrecorded_auth_refusals(store, worker):
    """#3840 v91/v92 F1: the stored Claude auth refusals not marked as held.

    Returns a list of (task_id, developer, current) for each stored Developer
    record (the Task's current one, ``current`` True, or a failed start it
    archived) with AUTH_REFUSAL_CODE whose error_cause is not
    AUTH_HOLD_RECORDED_CAUSE. Such a refusal was stored while its hold write
    failed, so no quota entry can show it is covered: an entry recorded after
    its Developer was assigned may still predate the refusal (v91 F1). Coverage
    is the stored marker only; no observation or Task time is compared.

    The only function here that reads anything: it lists and reads Tasks
    through the caller's ``store``, and only for the Claude Developer worker
    and a store whose class lists Tasks, reads them and records observations
    (a TaskStore); for any other it is empty. A Task that cannot be read is
    skipped; a failing Task list raises to the caller. It writes nothing.
    """
    if worker != 'claude-developer' or not scans_tasks(store):
        return []
    found = []
    for task_id in store.task_ids():
        try:
            record = store.get(task_id)
        except Exception:
            continue
        current = record.get('developer') if type(record) is dict else None
        for developer in _stored_developers(record):
            if (type(developer) is dict and
                    developer.get('provider_profile') == 'claude' and
                    developer.get('error_code') == AUTH_REFUSAL_CODE and
                    developer.get('error_cause') != AUTH_HOLD_RECORDED_CAUSE):
                found.append((task_id, developer, developer is current))
    return found


def auth_refusal_unrecorded(store, worker):
    """#3840 v92 F1: whether any stored Claude auth refusal is not marked as held."""
    return bool(unrecorded_auth_refusals(store, worker))


def is_auth_hold(entry, worker):
    """#3840: True when a quota-layer view entry is the worker's auth refusal hold.

    The stored FAIL reads UNKNOWN once its fresh_until passes; it is still a
    hold, because only a recorded recovery ends it. Any other or malformed
    value is not a hold.
    """
    try:
        return (type(entry) is dict and type(worker) is str and
                entry.get('source') == 'LOCAL_OBSERVATION' and
                entry.get('status') in ('FAIL', 'UNKNOWN') and
                type(entry.get('observed_at')) is str and
                type(entry.get('fresh_until')) is str and
                entry.get('evidence_sha256') == auth_hold_evidence(
                    worker, entry['observed_at'], entry['fresh_until']))
    except Exception:
        return False


# #3662: dispatch_audit reason_code for an ALLOWED START_RETRY of an
# account-side failure, so unarchived retries (when start_failures is already at
# MAX_START_FAILURES) still do not count toward the Task's start allowance.
ACCOUNT_SIDE_RETRY_REASON_CODE = 'ACCOUNT_SIDE_START_RETRY'

_START_FAILURE_ENTRY_FIELDS = frozenset((
    'failed_developer', 'record_sha256', 'retry_assignment_id', 'd6_head',
    'retried_at', 'pm_session_id',
))
_START_FAILURE_ROUTE_STATES = {
    'claude': 'BLOCKED',
    'agy': 'BLOCKED',
    'gw-agent': 'DEVELOPER_UNAVAILABLE',
}
_DISPATCH_AUDIT_FIELDS = frozenset((
    'attempt_id', 'worker_key', 'action', 'decision', 'reason_code',
    'policy_sha256', 'at',
))
_DISPATCH_AUDIT_BINDING_FIELDS = frozenset((
    'assignment_id', 'source_sha', 'contract_digest',
))
_DISPATCH_AUDIT_PHASE_FIELDS = frozenset(('retry_phase',))
_DISPATCH_AUDIT_ACTIONS = frozenset((
    'DISPATCH', 'RETRY', 'REASSIGN', 'RECOVERY', 'REPAIR',
    'TIMEOUT_CONTINUATION', 'REVIEWER_HANDOFF', 'REVIEWER_RETRY',
    'COMMITTED_RESULT_CARRY', 'ROLE_TIMEOUT_RETRY', 'START_RETRY',
))


def _hex_n(value, length):
    return (type(value) is str and len(value) == length and
            all(ch in '0123456789abcdef' for ch in value))


def _valid_utc_seconds(value):
    if (type(value) is not str or
            re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value) is None):
        return False
    try:
        stamp = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        return False
    return stamp.strftime('%Y-%m-%dT%H:%M:%SZ') == value


def _valid_archive_entry(entry, retry_ids):
    if type(entry) is not dict or set(entry) != _START_FAILURE_ENTRY_FIELDS:
        return False
    failed = entry.get('failed_developer')
    if type(failed) is not dict:
        return False
    expected_state = _START_FAILURE_ROUTE_STATES.get(failed.get('provider_profile'))
    failed_assignment = failed.get('assignment_id')
    retry_id = entry.get('retry_assignment_id')
    return (
        expected_state is not None and
        failed.get('state') == expected_state and
        _hex_n(failed_assignment, 32) and
        _hex_n(entry.get('record_sha256'), 64) and
        _hex_n(retry_id, 32) and
        retry_id != failed_assignment and
        retry_id not in retry_ids and
        _hex_n(entry.get('d6_head'), 40) and
        _valid_utc_seconds(entry.get('retried_at')) and
        type(entry.get('pm_session_id')) is str and
        re.fullmatch(r'pm-[a-z0-9-]{1,60}', entry['pm_session_id']) is not None
    )


def _valid_audit_entry(item, seen_attempts):
    if type(item) is not dict:
        return False
    action = item.get('action')
    if type(action) is not str or action not in _DISPATCH_AUDIT_ACTIONS:
        return False
    role_retry = action == 'ROLE_TIMEOUT_RETRY'
    phase_field = _DISPATCH_AUDIT_PHASE_FIELDS if role_retry else frozenset()
    if set(item) not in (
            _DISPATCH_AUDIT_FIELDS | phase_field,
            _DISPATCH_AUDIT_FIELDS | _DISPATCH_AUDIT_BINDING_FIELDS | phase_field,
            _DISPATCH_AUDIT_FIELDS | _DISPATCH_AUDIT_BINDING_FIELDS | phase_field |
            frozenset(('authorization_id',))):
        return False
    attempt_id = item.get('attempt_id')
    if not _hex_n(attempt_id, 32) or attempt_id in seen_attempts:
        return False
    if (type(item.get('worker_key')) is not str or
            re.fullmatch(r'[a-z][a-z0-9-]{0,63}', item['worker_key']) is None or
            item.get('decision') not in ('ALLOWED', 'BLOCKED') or
            type(item.get('reason_code')) is not str or
            re.fullmatch(r'[A-Z0-9_]{1,64}', item['reason_code']) is None or
            (item.get('policy_sha256') is not None and
             not _hex_n(item.get('policy_sha256'), 64)) or
            not _valid_utc_seconds(item.get('at'))):
        return False
    if role_retry and (
            type(item.get('retry_phase')) is not str or
            item['retry_phase'] not in ('TRANSITION', 'ADAPTER') or
            ('authorization_id' in item and item['retry_phase'] != 'ADAPTER')):
        return False
    if _DISPATCH_AUDIT_BINDING_FIELDS.issubset(item) and not (
            _hex_n(item.get('assignment_id'), 32) and
            _hex_n(item.get('source_sha'), 40) and
            _hex_n(item.get('contract_digest'), 64)):
        return False
    if 'authorization_id' in item and not _hex_n(item.get('authorization_id'), 32):
        return False
    return True


def count_true_start_retries(record, *, limit):
    """Count earlier true start retries of one Task (#3662).

    Archived account-side failures (and their matching ALLOWED START_RETRY
    audit entries) do not count toward the Task's start allowance. Any
    unreadable archive entry or audit record counts as reaching ``limit``
    (fail closed).
    """
    if type(record) is not dict:
        return limit
    stored = record.get('start_failures', [])
    audit = record.get('dispatch_audit', [])
    if type(stored) is not list or type(audit) is not list:
        return limit
    stored_true = 0
    account_side_retry_ids = set()
    retry_ids = set()
    for entry in stored:
        if not _valid_archive_entry(entry, retry_ids):
            return limit
        retry_id = entry['retry_assignment_id']
        retry_ids.add(retry_id)
        if is_account_side_failure(entry['failed_developer']):
            account_side_retry_ids.add(retry_id)
        else:
            stored_true += 1
    audit_true = 0
    seen_attempts = set()
    for item in audit:
        if not _valid_audit_entry(item, seen_attempts):
            return limit
        seen_attempts.add(item['attempt_id'])
        if item['action'] == 'START_RETRY' and item['decision'] == 'ALLOWED':
            if item['reason_code'] == ACCOUNT_SIDE_RETRY_REASON_CODE:
                if not _DISPATCH_AUDIT_BINDING_FIELDS.issubset(item):
                    return limit
            elif item.get('assignment_id') not in account_side_retry_ids:
                audit_true += 1
    return max(stored_true, audit_true)


def _quota_retry_checks(record):
    """Checks 2-5 for a Claude quota stop whose stored progress proves no change.

    Such a run started but did no work, the same proof #2367 uses to leave it
    out of the repair count. Without this, a quota-stopped REPLAN or split
    child could be neither continued nor replaced (design section 1).
    """
    developer = record['developer']
    # Check 2: the route's quota code with complete no-change progress.
    if developer.get('error_code') != QUOTA_STOP_CODES['claude']:
        return _not(2)
    failed = _quota_stop_evidence_check(developer)
    if failed is not None:
        return _not(failed)
    # Check 5: as for a start failure.
    return _check_5(record)


def _status_failure_retry_checks(record):
    """Checks 2-5 for a Claude status failure whose stored record proves no work.

    #3232/#3242: a run the CLI ended at once with an error, for example a 401
    expired login, is CLAUDE_STATUS_FAILED. It is never a start failure, and
    no other command could run the repair again. It is admitted only when the
    record shows the CLI reported an error after at most one turn, with no
    usage, no native session, no progress and no result, and its process was
    cleaned up. Check 6 (the live D6 is unchanged) still applies in classify.
    #3840: an auth refusal (AUTH_REFUSAL_CODE) is admitted the same way.
    """
    developer = record['developer']
    failed = _status_failure_evidence_check(developer, developer.get('error_code'))
    if failed is not None:
        return _not(failed)
    return _check_5(record)


def _check_5(record):
    """Check 5 for a retried run: waiting for the executor, no result, nothing later."""
    completion = record.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    if not (type(completion) is dict and completion.get('state') == 'WAITING_EXECUTOR' and
            type(evidence) is dict and 'result_head' in evidence and
            evidence['result_head'] is None and _nothing_later_started(record)):
        return _not(5)
    return _START_FAILURE


def retry_checks(record):
    """Checks 1-5 for ``task retry-start``: a start failure or a run that did no work.

    A record that fails the start-failure check 2 is tried as a no-change
    quota stop, then as a status failure that proves no work (#3232); every
    other verdict is the start-failure verdict. record_checks admits neither,
    so task advance and the repair count keep their own reading of a start
    failure.
    """
    verdict = record_checks(record)
    if verdict.start_failure or verdict.failed_check != 2:
        return verdict
    if record['developer'].get('error_code') in (STATUS_FAILURE_CODE, AUTH_REFUSAL_CODE):
        return _status_failure_retry_checks(record)
    return _quota_retry_checks(record)


def _classify_with_checks(record, d6_unchanged, checks_fn):
    """Run checks 1-5 via ``checks_fn`` and then check 6 via ``d6_unchanged``."""
    verdict = checks_fn(record)
    if not verdict.start_failure:
        return verdict
    developer = record['developer']
    try:
        unchanged = d6_unchanged(developer.get('source_sha'),
                                 write_paths=developer.get('write_paths'))
    except Exception:
        return _not(6)
    if unchanged is not True:
        return _not(6)
    return _START_FAILURE


def classify(record, d6_unchanged):
    """Section 2 checks 1-6 for ``task retry-start``; returns a Verdict.

    Checks 1-5 are retry_checks. ``d6_unchanged(source_sha, write_paths=...)``
    is the caller's live D6 probe (task_submission_cli._d6_unchanged_probe).
    Only an exact True passes check 6; False, any other value or a raised
    exception does not.
    """
    return _classify_with_checks(record, d6_unchanged, retry_checks)


def agy_classify(record, d6_unchanged):
    """Section 2 checks 1-6 for an AGY developer record; returns a Verdict."""
    return _classify_with_checks(record, d6_unchanged, agy_record_checks)


def gw_agent_classify(record, d6_unchanged):
    """Section 2 checks 1-6 for a gw-agent developer record; returns a Verdict."""
    return _classify_with_checks(record, d6_unchanged, gw_agent_record_checks)


def canonical(value):
    """Section 4 encoding: the TASK_JSON and packet_sha256 serialization (pure ASCII)."""
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'))


def repair_packet_shape_ok(value):
    """The rules of task_submission_cli._validate_repair_packet, as a predicate."""
    allowed = _PACKET_FIELDS | _PACKET_HIGH_DEBUG_FIELDS | _PACKET_PM_GUIDANCE_FIELDS
    if (type(value) is not dict or not _PACKET_FIELDS.issubset(value) or
            set(value) - allowed or
            type(value.get('task')) is not str or
            type(value.get('executor_task')) is not str or
            type(value.get('pr')) is not int or
            type(value.get('failed_head')) is not str or
            len(value['failed_head']) != 40 or
            type(value.get('version')) is not int or
            type(value.get('verdict_comment_id')) is not int or
            type(value.get('findings_count')) is not int or
            type(value.get('reviewer_text_excerpt_untrusted_data')) is not str or
            len(value['reviewer_text_excerpt_untrusted_data']) > REVIEWER_EXCERPT_MAX_CHARS):
        return False
    if _PACKET_HIGH_DEBUG_FIELDS & set(value):
        if (not _PACKET_HIGH_DEBUG_FIELDS.issubset(value) or
                type(value.get('high_debug_report_untrusted_data')) is not str or
                len(value['high_debug_report_untrusted_data']) > HIGH_DEBUG_EXCERPT_MAX_CHARS or
                type(value.get('high_debug_report_sha256')) is not str or
                re.fullmatch(r'[0-9a-f]{64}', value['high_debug_report_sha256']) is None):
            return False
    if 'pm_guidance' in value:
        guidance = value['pm_guidance']
        if (type(guidance) is not str or not guidance.strip() or
                len(guidance) > PM_GUIDANCE_MAX_CHARS):
            return False
    return True


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError('invalid JSON constant')


def decode_repair_packet(text):
    """Return the packet dict stored as ``text``, or None.

    ``text`` must be ASCII, decode strictly to a dict that passes the packet
    rules, and be exactly ``canonical`` of that dict, so the stored text is the
    only encoding of the packet. The byte bound is the store's
    (task_store.REPAIR_PACKET_MAX_BYTES).
    """
    if type(text) is not str or not text.isascii():
        return None
    try:
        value = json.loads(text, object_pairs_hook=_unique_pairs,
                           parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError):
        return None
    if not repair_packet_shape_ok(value):
        return None
    try:
        if canonical(value) != text:
            return None
    except (ValueError, TypeError, RecursionError):
        return None
    return value


def _sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _ci_identity_sha256(base, profile=_PROFILE_UNSET):
    """The review_repair._ci_failure identity digest rebuilt from a CI packet, or None.

    A CI packet is bound to the exact check name that was accepted by the
    effective CI profile (#2793 A13.0). A name outside that profile, or an
    invalid or missing profile, returns None, so the packet never binds and the
    original names are never used as a fallback.
    """
    from . import review_repair
    try:
        checks = (tuple(review_repair._ci_repair_checks())
                  if profile is _PROFILE_UNSET
                  else tuple(review_repair._ci_repair_checks(profile)))
    except Exception:
        return None
    name_pattern = '(' + '|'.join(re.escape(name) for name in checks) + ')'
    header = re.compile(re.escape(review_repair.CI_PACKET_HEADER) +
                        r' check=' + name_pattern + r' run=([1-9][0-9]*)'
                        r' conclusion=failure head=([0-9a-f]{40})')
    first_line = base['reviewer_text_excerpt_untrusted_data'].split('\n', 1)[0]
    match = header.fullmatch(first_line)
    if match is None:
        return None
    name, run_id, head = match.groups()
    if head != base['failed_head']:
        return None
    identity = {'kind': 'CI', 'task': base['task'], 'pr': base['pr'],
                'executor_task': base['executor_task'], 'head': head,
                'check_name': name, 'check_run_id': int(run_id),
                'conclusion': 'failure'}
    return _sha256_text(canonical(identity))


def _completion_identity_sha256(base, root):
    """#3494: the review_repair completion test identity rebuilt for a packet, or None.

    A completion test packet carries no output digests, so the identity is
    rebuilt from root R's stored completion record, the same record the repair
    was built from: R's completion must still admit the failure for the
    packet's executor task and head, and the packet the repair step builds from
    it now must equal the packet exactly. Any miss, malformed input or error
    returns None, so the packet never binds.
    """
    from . import review_repair, task_submission_cli
    header = re.compile(re.escape(review_repair.COMPLETION_TEST_PACKET_HEADER) +
                        r' task=(\S+) executor=(\S+) head=([0-9a-f]{40})')
    first_line = base['reviewer_text_excerpt_untrusted_data'].split('\n', 1)[0]
    match = header.fullmatch(first_line)
    if match is None:
        return None
    task_id, executor_task, head = match.groups()
    if (task_id != base['task'] or task_id != root.get('task_id') or
            executor_task != base['executor_task'] or head != base['failed_head']):
        return None
    try:
        source = task_submission_cli.completion_test_failure_source(
            root, executor_task=executor_task)
        if source['head'] != head:
            return None
        packet, identity = review_repair._completion_test_failure(
            root, executor_task=executor_task, pr_number=base['pr'], source=source)
    except Exception:
        return None
    if packet != base:
        return None
    return identity


def inherited_rca(store, root, packet, *, source_task_id=None, report_sha256=None):
    """Find a related RCA with matching formal findings and run evidence."""
    from . import high_debug, lineage_counts, review_result, task_submission_cli
    try:
        members = lineage_counts.debug_lineage_members(store, root)
        if not members:
            return None
        target = review_result.diagnosis_findings(
            root, packet['failed_head'], packet['executor_task'], pr=packet['pr'],
            version=packet['version'], excerpt=packet.get('reviewer_text_excerpt_untrusted_data'))
        if target is None:
            return None
        for task_id, task in members.items():
            if (task_id == root['task_id'] or
                    source_task_id is not None and task_id != source_task_id):
                continue
            executor = (task.get('completion') or {}).get('executor_task_id')
            for entry in reversed(task.get('high_debug', [])):
                if entry.get('status') != 'RCA_CONFIRMED' or entry.get('no_pr') is True:
                    continue
                if report_sha256 is not None and entry.get('report_sha256') != report_sha256:
                    continue
                family = re.fullmatch(r'pr-([1-9][0-9]*)', entry.get('family', ''))
                if family is None:
                    continue
                head = entry['examined_sha']
                d6 = entry.get('d6', '')
                attempt = re.search(r'-hd([1-9][0-9]*)-[0-9a-f]{7}\Z', d6)
                if (not isinstance(executor, str) or attempt is None or
                        d6 != high_debug._d6_name(executor, int(attempt[1]), head)):
                    continue
                findings = review_result.diagnosis_findings(
                    task, head, executor, before=entry['recorded_at'], pr=int(family.group(1)))
                if findings != target:
                    continue
                try:
                    task_submission_cli._require_bound_high_debug_run(task, task_id, entry, executor)
                except ValueError:
                    continue
                return task_id, entry
    except (LLMToolError, AttributeError, KeyError, TypeError, ValueError):
        return None
    return None


def _matches(packet, claim, root, store, profile=_PROFILE_UNSET):
    if not (repair_packet_shape_ok(packet) and type(claim) is dict and type(root) is dict):
        return False
    # Identity: P matches the claim C and its root Task R.
    if not (packet['task'] == root.get('task_id') and
            packet['pr'] == claim.get('pr') and
            packet['executor_task'] == claim.get('executor_task') and
            packet['failed_head'] == claim.get('head_sha')):
        return False
    if 'comment_id' not in claim:
        return False
    comment_id = claim['comment_id']
    if comment_id is not None:
        # A review claim (review_repair.py: comment_id is the verdict comment).
        if (type(comment_id) is not int or packet['version'] != claim.get('version') or
                packet['verdict_comment_id'] != comment_id):
            return False
    elif packet['version'] != 0 or packet['verdict_comment_id'] != 0:
        # A test claim (EC2 remote test or CI) has version and comment 0.
        return False
    # Base digest: B is P without its High Debug and PM guidance fields.
    base = {key: value for key, value in packet.items()
            if key not in _PACKET_HIGH_DEBUG_FIELDS and
            key not in _PACKET_PM_GUIDANCE_FIELDS}
    excerpt = base['reviewer_text_excerpt_untrusted_data']
    if comment_id is None and excerpt.startswith(_CI_EXCERPT_PREFIX):
        digest = _ci_identity_sha256(base, profile)
    elif comment_id is None and excerpt.startswith(_COMPLETION_EXCERPT_PREFIX):
        digest = _completion_identity_sha256(base, root)
    else:
        digest = _sha256_text(canonical(base))
    stored_digest = claim.get('packet_sha256')
    if digest is None or type(stored_digest) is not str or digest != stored_digest:
        return False
    # Existing claims retain the PM guidance binding recorded when they were created.
    stored_guidance = claim.get('pm_guidance')
    if stored_guidance is None:
        if 'pm_guidance' in packet:
            return False
    elif (type(stored_guidance) is not dict or
          'pm_guidance' not in packet or
          _sha256_text(packet['pm_guidance']) != stored_guidance.get('sha256')):
        return False
    # Existing claims retain the RCA binding recorded when they were created.
    if 'high_debug_report_sha256' not in claim:
        return not any(field in packet for field in _PACKET_HIGH_DEBUG_FIELDS)
    report_sha256 = claim['high_debug_report_sha256']
    if (type(report_sha256) is not str or
            packet.get('high_debug_report_sha256') != report_sha256 or
            'high_debug_report_untrusted_data' not in packet):
        return False
    source_task = claim.get('high_debug_source_task')
    if source_task is not None:
        source = inherited_rca(store, root, packet, source_task_id=source_task,
                               report_sha256=report_sha256)
        return (source is not None and packet['high_debug_report_untrusted_data'] ==
                source[1]['report'][:HIGH_DEBUG_EXCERPT_MAX_CHARS])
    return bool(local_rca_entries(packet, claim, root))


def local_rca_entries(packet, claim, root):
    """Local runs that match the claim's family, digest, report and permitted HEAD."""
    family = claim.get('family', f"pr-{claim.get('pr')}")
    bound_heads = {claim.get('head_sha')}
    for earlier in root.get('review_repair_claims', []):
        if earlier.get('family', f"pr-{earlier.get('pr')}") != family:
            continue
        if earlier.get('attempt') >= claim.get('attempt', 0):
            break
        bound_heads.add(earlier.get('head_sha'))
    entries = root.get('high_debug', [])
    if type(entries) is not list:
        return []
    return [entry for entry in entries if type(entry) is dict and entry.get('family') == family and
               entry.get('no_pr') is not True and
               entry.get('status') == 'RCA_CONFIRMED' and
               entry.get('examined_sha') in bound_heads and
               entry.get('report_sha256') == claim.get('high_debug_report_sha256') and
               type(entry.get('report')) is str and
               packet['high_debug_report_untrusted_data'] ==
               entry['report'][:HIGH_DEBUG_EXCERPT_MAX_CHARS]
               ]


def repair_packet_matches(packet, claim, root, store=None, profile=_PROFILE_UNSET):
    """Section 4 "Packet binding": True only when packet P is bound to claim C of root R.

    Pure. Any miss, malformed input or error gives False; the caller refuses
    START_RETRY_REPAIR_PACKET_MISMATCH. For a CI packet the accepted check names
    come from the effective CI profile (#2793 A13.0): the default profile when
    profile is not given, else that profile.
    """
    try:
        return _matches(packet, claim, root, store, profile) is True
    except Exception:
        return False
