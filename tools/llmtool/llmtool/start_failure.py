"""#2188 start-failure retry: pure classification and repair-packet binding.

Design: docs/design/start-failure-retry-2188.md, sections 2 and 4 (PR 1, not
wired). Nothing here reads or writes a Task, a D6 or the network. The live D6
check (section 2 check 6) is the caller's injected ``d6_unchanged`` probe.

Every check fails closed: a value that is unknown, malformed or failing makes
the record "not a start failure", and a packet that cannot be bound does not
match.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from . import review_classify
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

# #4088: the Claude Developer route's two remote no-free-place codes. A run
# whose chosen host had no free place for it ended before anything was launched
# there and was recorded as DEVELOPER_UNAVAILABLE. That shape is never a start
# failure for record_checks (task advance and the repair count are unchanged);
# retry_checks alone admits it below.
REMOTE_HOST_BUSY = 'REMOTE_HOST_BUSY'
REMOTE_HOST_HELD = 'REMOTE_HOST_HELD'
REMOTE_NO_FREE_PLACE_CODES = frozenset((REMOTE_HOST_BUSY, REMOTE_HOST_HELD))


def is_remote_no_free_place_start(developer):
    """#4088: True only for a Claude record whose remote host had no free place.

    The one shared definition of the case the retry check, the dispatch gate
    and the store's archive validation admit: a Claude Developer record in
    DEVELOPER_UNAVAILABLE with REMOTE_HOST_BUSY or REMOTE_HOST_HELD. It says
    nothing about the later no-run checks; retry_checks makes those, and an
    archive entry was already admitted through them.
    """
    return (type(developer) is dict and
            developer.get('provider_profile') == 'claude' and
            developer.get('backend_session_semantics') == 'CLI_REPORTED_SESSION_ID' and
            developer.get('state') == 'DEVELOPER_UNAVAILABLE' and
            developer.get('error_code') in REMOTE_NO_FREE_PLACE_CODES)


# #3962: the Claude remote run's preparation step: the host refuses to obtain
# the commit or write the run directory, before anything is launched there. The
# delegate records that stop as DEVELOPER_UNAVAILABLE with the preparation
# step's own code, the unchanged-D6 cause and no execution. Like the
# no-free-place stop (#4088), retry_checks alone admits it; record_checks (task
# advance and the repair count) stays unchanged. The codes are the preparation
# step's own: its Mac-side refusals and the refusals its fixed host program can
# answer. No import of the module that holds that step is taken here.
# REMOTE_ACCOUNT_MISSING is refused even earlier, on the Mac, before any call
# to the host: the host entry names no folder for the role's account (for
# example after the role moved to another account). Nothing was launched, so
# it is retried the same way once the setting or the place is put right.
REMOTE_PREPARE_D6_UNCHANGED = 'REMOTE_D6_UNCHANGED'
REMOTE_PREPARE_CODES = frozenset((
    'ARGUMENT_INVALID', 'DIRECTORY_REFUSED', 'SSH_TIMEOUT', 'CONNECTION_FAILED',
    'HOST_FAILED', 'ANSWER_MALFORMED', 'ANSWER_TOO_LARGE', 'ROOT_REFUSED',
    'COMMIT_UNAVAILABLE', 'COMMIT_MISMATCH', 'TREE_INVALID', 'PATH_INVALID',
    'PATH_UNSUPPORTED', 'DIRECTORY_EXISTS', 'HOST_TIMEOUT', 'PREPARE_FAILED',
    'REMOTE_ACCOUNT_MISSING',
))


def is_remote_prepare_start(developer):
    """#3962: True only for a Claude record whose remote run stopped in preparation.

    The one shared definition of the case the retry check, the dispatch gate
    and the store's archive validation admit: a Claude Developer record in
    DEVELOPER_UNAVAILABLE with a code the host's preparation step can return,
    the recorded cause REMOTE_D6_UNCHANGED, and no execution. It says nothing
    about the later no-run checks; retry_checks makes those, and an archive
    entry was already admitted through them.
    """
    return (type(developer) is dict and
            developer.get('provider_profile') == 'claude' and
            developer.get('backend_session_semantics') == 'CLI_REPORTED_SESSION_ID' and
            developer.get('state') == 'DEVELOPER_UNAVAILABLE' and
            developer.get('error_code') in REMOTE_PREPARE_CODES and
            developer.get('error_cause') == REMOTE_PREPARE_D6_UNCHANGED and
            developer.get('execution') is None)


def is_claude_prepared_dispatching(developer):
    """#4378: True only for a Claude record cut while dispatching at PREPARED.

    The one shared definition of the case the retry check, the dispatch gate
    and the store's archive validation admit: a Claude CLI Developer record in
    DEVELOPER_DISPATCHING with dispatch_boundary == 'PREPARED', no error_code
    and no execution. A record at STARTING, a record with no boundary, or one
    with execution facts is refused.
    """
    return (type(developer) is dict and
            developer.get('provider_profile') == 'claude' and
            developer.get('backend_session_semantics') == 'CLI_REPORTED_SESSION_ID' and
            developer.get('state') == 'DEVELOPER_DISPATCHING' and
            developer.get('dispatch_boundary') == 'PREPARED' and
            developer.get('error_code') is None and
            'execution' in developer and
            developer.get('execution') is None)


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
# #3840: the Claude route's auth refusal (developer_routes.claude
# AUTH_REFUSAL_CODE, an API error status 401 or 403). It is an account-side
# failure read with the same empty-run evidence as a status failure, so a start
# that failed this way never uses up a retry-start attempt. It is deliberately
# not in NEVER_START_FAILURE_CODES (the status-failure retry set is pinned).
AUTH_REFUSAL_CODE = 'CLAUDE_AUTH_REFUSED'
# The developer field holding that refusal's immutable event time. The store
# (task_store.AUTH_REFUSED_AT, the same name) writes it once with the refusal.
AUTH_REFUSED_AT = 'auth_refused_at'
_EMPTY_RUN_CODES = frozenset((STATUS_FAILURE_CODE, AUTH_REFUSAL_CODE))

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
    'merge_attempt', 'abandonment', 'published_pr', 'project_check_repair',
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


def _remote_no_place_retry_checks(record):
    """Checks 1-5 for task retry-start of a Claude remote no-free-place stop.

    #4088: the remote delegate records a run whose chosen host had no free
    place as DEVELOPER_UNAVAILABLE with REMOTE_HOST_BUSY or REMOTE_HOST_HELD,
    before anything was launched there. Check 2 admits only those two codes,
    and checks 3-5 are the start-failure checks, so a usage, artifact,
    execution or later-step sign that something ran still refuses. record_checks
    never reads this shape, so task advance and the repair count stay as before.
    """
    developer = record.get('developer') if type(record) is dict else None
    if not is_remote_no_free_place_start(developer):
        return _not(1)
    return _record_checks_for_route(
        record,
        provider_profile='claude',
        expected_state='DEVELOPER_UNAVAILABLE',
        admitted_codes=REMOTE_NO_FREE_PLACE_CODES,
    )


def _remote_prepare_retry_checks(record):
    """Checks 1-5 for task retry-start of a Claude remote preparation stop.

    #3962: the remote delegate records a run whose host refused the preparation
    of its run directory (for example the commit it cannot provide) as
    DEVELOPER_UNAVAILABLE with the preparation step's own code, the
    unchanged-D6 cause and no execution, before anything was launched. Check 2
    admits only those codes with that cause, and checks 3-5 are the
    start-failure checks, so a usage, artifact, execution or later-step sign
    that something ran still refuses. record_checks never reads this shape, so
    task advance and the repair count stay as before.
    """
    developer = record.get('developer') if type(record) is dict else None
    if not is_remote_prepare_start(developer):
        return _not(1)
    return _record_checks_for_route(
        record,
        provider_profile='claude',
        expected_state='DEVELOPER_UNAVAILABLE',
        admitted_codes=REMOTE_PREPARE_CODES,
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


def quota_stop_retry_evidence_ok(developer):
    """True only when a quota stop passes retry_checks' complete no-change evidence.

    #3887: the repair-state readers use this so a record task retry-start would
    refuse (for example a non-null usage, a non-empty top-level changed_files or
    an unconfirmed cleanup) never changes a repair's derived state. Fails closed
    on any missing, malformed or unreadable record.
    """
    try:
        return _quota_stop_evidence_check(developer) is None
    except Exception:
        return False


def _status_failure_evidence_check(developer):
    """Return the first failing check (1-4) for an empty status failure, else None.

    #3840: an auth refusal (AUTH_REFUSAL_CODE) is read with exactly the same
    evidence as a status failure.
    """
    if not (type(developer) is dict and
            developer.get('provider_profile') == 'claude' and
            developer.get('backend_session_semantics') == 'CLI_REPORTED_SESSION_ID' and
            developer.get('state') == 'BLOCKED'):
        return 1
    evidence = developer.get('claude_failure_evidence')
    turns = evidence.get('num_turns') if type(evidence) is dict else None
    if (developer.get('error_code') not in _EMPTY_RUN_CODES or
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

    #3662: accepts exactly the two shapes retry_checks admits beyond a true
    start failure (a no-change quota stop on any route in QUOTA_STOP_CODES, or
    an empty status failure), with the same evidence those checks require.
    #3840: an empty auth refusal is read as an empty status failure.
    Fails closed on any missing, malformed or unreadable record.
    """
    try:
        return (_quota_stop_evidence_check(developer) is None or
                _status_failure_evidence_check(developer) is None)
    except Exception:
        return False


# #3840: the Claude Developer auth hold. An auth refusal (AUTH_REFUSAL_CODE)
# holds the Claude Developer worker until a recovery is recorded through the
# existing worker recovery command (worker_availability.record_owner_recovery).
# The hold is a FAIL in the worker's quota layer whose evidence digest is the
# fixed AUTH_HOLD_KIND digest of the worker and the entry's own observed_at, so
# it is recognised from the stored fields alone, also after the store reads it
# as expired. Nothing from the provider reply is part of it. These helpers are
# the only code here that writes, and only through the store passed in.
AUTH_HOLD_WORKER = 'claude-developer'
AUTH_HOLD_KIND = 'CLAUDE_AUTH_REFUSAL_HOLD'
AUTH_HOLD_REFUSAL_CODE = 'WORKER_AUTH_UNAVAILABLE'
_QUOTA_LAYER = 'quota'  # worker_availability.QUOTA_LAYER
_OBSERVATION_CHANGED = 'WORKER_AVAILABILITY_CHANGED'
_OBSERVATION_FIELDS = ('status', 'observed_at', 'fresh_until', 'source', 'evidence_sha256')
_GUARD_STATUSES = ('FAIL', 'PASS', 'UNKNOWN')
_GUARD_ATTEMPTS = 3


def is_auth_refusal_record(record):
    """#3840: True for a Task record whose Claude Developer ended with the auth code."""
    developer = record.get('developer') if type(record) is dict else None
    return (type(developer) is dict and developer.get('provider_profile') == 'claude' and
            developer.get('error_code') == AUTH_REFUSAL_CODE)


def auth_hold_digest(worker, observed_at):
    """The fixed evidence digest of an auth hold observed at ``observed_at``."""
    return hashlib.sha256(canonical(
        {'kind': AUTH_HOLD_KIND, 'worker_key': worker, 'observed_at': observed_at},
    ).encode('ascii')).hexdigest()


def is_auth_hold(entry, worker=AUTH_HOLD_WORKER):
    """#3840: True when a quota-layer entry of ``worker`` is a recorded auth hold.

    Only the Claude Developer is ever held. The stored fields decide: a
    LOCAL_OBSERVATION whose evidence digest is auth_hold_digest of the worker
    and the entry's own observed_at. The status is not read, so a hold the
    store reads as expired (UNKNOWN) is still a hold and never lapses into an
    allowed state (F2). Anything malformed is not a hold.
    """
    try:
        observed_at = entry.get('observed_at') if type(entry) is dict else None
        return (worker == AUTH_HOLD_WORKER and _valid_utc_seconds(observed_at) and
                entry.get('source') == 'LOCAL_OBSERVATION' and
                entry.get('evidence_sha256') == auth_hold_digest(worker, observed_at))
    except Exception:
        return False


def auth_hold_fields(observed):
    """The hold's observation fields at UTC datetime ``observed`` (whole seconds).

    fresh_until is computed here within the store's maximum observation age
    (task_store.WORKER_AVAILABILITY_MAX_AGE_DAYS after observed_at, which the
    store accepts and never corrects). The hold does not depend on it: it is
    held until a recovery, also after the store reads it as expired.
    """
    from .task_store import WORKER_AVAILABILITY_MAX_AGE_DAYS
    observed = observed.astimezone(timezone.utc).replace(microsecond=0)
    stamp = observed.strftime('%Y-%m-%dT%H:%M:%SZ')
    fresh_until = observed + timedelta(days=WORKER_AVAILABILITY_MAX_AGE_DAYS)
    return {'status': 'FAIL', 'observed_at': stamp,
            'fresh_until': fresh_until.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'source': 'LOCAL_OBSERVATION',
            'evidence_sha256': auth_hold_digest(AUTH_HOLD_WORKER, stamp)}


def record_auth_hold(store, observed):
    """Record the auth hold, replacing any entry (an auth refusal is the strongest state)."""
    store.record_worker_observation(worker_key=AUTH_HOLD_WORKER, layer=_QUOTA_LAYER,
                                    **auth_hold_fields(observed))


def expected_write_options(entry):
    """The store write options that bind a write to the view entry it was judged on.

    An absent entry (no observed_at) is the store's create-only mode. A present
    entry is the store's expected-observation condition. An entry the view
    reads as UNKNOWN may be an expired one whose stored status the view does
    not show, so each stored status is offered; the store refuses a wrong one
    and writes nothing.
    """
    if type(entry) is not dict or entry.get('observed_at') is None:
        return [{'create_only': True}]
    base = {name: entry.get(name) for name in _OBSERVATION_FIELDS}
    if base['status'] != 'UNKNOWN':
        return [{'expected': base}]
    return [{'expected': dict(base, status=status)} for status in _GUARD_STATUSES]


def write_bound(store, observation, entry):
    """One observation write bound to ``entry``; False when the store refused it as changed."""
    for options in expected_write_options(entry):
        try:
            store.record_worker_observation(**observation, **options)
            return True
        except LLMToolError as exc:
            if _OBSERVATION_CHANGED not in (
                    str(exc), getattr(exc, 'task_store_error_code', None)):
                raise
    return False


def _hold_observation(now=None):
    """The Claude Developer auth hold as one observation write, observed now (UTC)."""
    observed = now or datetime.now(timezone.utc)
    return dict(worker_key=AUTH_HOLD_WORKER, layer=_QUOTA_LAYER,
                **auth_hold_fields(observed))


def _refusal_key(task_id, record):
    developer = record['developer']
    return (task_id, developer.get('assignment_id'), developer.get('created_at'))


def auth_refusal_scan(store, entry, *, skip=frozenset()):
    """#3840: (seen, uncovered) for the stored Claude auth refusals against ``entry``.

    ``seen`` is the key of every auth refusal record read; ``uncovered`` is
    True when one of them not in ``skip`` is not covered by ``entry``
    (auth_refusal_covered). A store without a Task reader has no Tasks and
    gives (empty, False). A Task read that fails raises; callers fail closed.
    """
    task_ids = getattr(store, 'task_ids', None)
    get = getattr(store, 'get', None)
    if not callable(task_ids) or not callable(get):
        return frozenset(), False
    seen, uncovered = set(), False
    for task_id in task_ids():
        record = get(task_id)
        if not is_auth_refusal_record(record):
            continue
        key = _refusal_key(task_id, record)
        seen.add(key)
        if key not in skip and not auth_refusal_covered(entry, record):
            uncovered = True
    return frozenset(seen), uncovered


def quota_write(store, **observation):
    """Write one quota observation; a Claude Developer one never replaces an auth hold.

    F1: for the Claude Developer the hold check and the write are one guarded
    write. The write is bound (write_bound) to the view entry it was judged on,
    so a hold recorded between the read and the write makes the store refuse
    it; the entry is then read again (bounded) and a hold found is kept, with
    nothing written.

    PR 3929 F1: an ordinary observation also never replaces an entry that
    leaves a stored auth refusal uncovered (a hold write that failed after the
    Task was marked refused). The missing hold is written instead, bound to
    the same entry, and the observation is dropped. An auth refusal recorded
    after the scan but before the write is caught by a second scan of the
    refusals not seen before, judged against the entry just written; the hold
    is then written over it. A Task read that fails writes nothing (the
    dispatch gate fails closed on the same read). So an ordinary observation
    reaches the store only when every refusal it can see is covered, which is
    what lets a later ordinary observation carry a verified recovery forward
    (auth_refusal_covered). Every other worker, and a store without an
    observation reader, writes as before. Returns True when the observation
    was written.
    """
    worker = observation.get('worker_key')
    reader = getattr(store, 'get_worker_observations', None)
    if (worker != AUTH_HOLD_WORKER or observation.get('layer') != _QUOTA_LAYER or
            not callable(reader)):
        store.record_worker_observation(**observation)
        return True
    for _attempt in range(_GUARD_ATTEMPTS):
        entry = reader()[worker][_QUOTA_LAYER]
        if is_auth_hold(entry):
            return False
        try:
            seen, uncovered = auth_refusal_scan(store, entry)
        except Exception:
            return False
        if uncovered:
            if write_bound(store, _hold_observation(), entry):
                return False
            continue
        if write_bound(store, observation, entry):
            written = {name: observation.get(name) for name in _OBSERVATION_FIELDS}
            try:
                _seen, late = auth_refusal_scan(store, written, skip=seen)
                if late:
                    write_bound(store, _hold_observation(), written)
            except Exception:
                pass  # the dispatch gate still judges the written entry
            return True
    return False


def _utc(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')


def auth_refusal_covered(entry, record):
    """True only when ``entry`` proves a recovery after the stored auth refusal ``record``.

    PR 3929 F1: a source alone never covers, and nothing covers a refusal
    before it was recorded. Both covering entries must be observed strictly
    after the failed start (the developer's own ``created_at``) and strictly
    after the refusal's own event time (the developer's ``auth_refused_at``,
    task_store.AUTH_REFUSED_AT: written once by the store with the refusal and
    never changed, so a later unrelated write of the Task, which moves its
    ``updated_at``, never changes this answer; PM_SPEC_CORRECTION 1). A record
    without that time is never covered:

    - a verified recovery: an AUTHORIZED_OPERATION entry (the only source the
      worker recovery command writes, after checking its Owner relay) that is
      PASS, or PASS read as expired (UNKNOWN). A recovery recorded after the
      start but before the refusal record (another in-flight start that
      returned 401 or 403 after the recovery, and whose hold write failed)
      never covers that refusal (PR 3929 security v92 F1);
    - an ordinary LOCAL_OBSERVATION. quota_write writes such an entry only
      over an entry that covered every refusal it saw, and a refusal stored
      before the observation was taken is always seen, so it carries a
      verified recovery forward. An ordinary observation taken while the
      refusal was still unrecorded is never after the record time.

    #3918 F1: whole-second times cannot order the same second, so it never
    covers. A hold, a FAIL recovery, any other source, a missing or malformed
    time and an unreadable record are never covered (fail closed).
    """
    try:
        developer = record.get('developer')
        started = developer.get('created_at')
        recorded = developer.get(AUTH_REFUSED_AT)
        observed = entry.get('observed_at')
        if (is_auth_hold(entry) or not _valid_utc_seconds(observed) or
                not _valid_utc_seconds(started) or not _valid_utc_seconds(recorded)):
            return False
        if not (_utc(observed) > _utc(started) and _utc(observed) > _utc(recorded)):
            return False
        source = entry.get('source')
        if source == 'AUTHORIZED_OPERATION':
            return entry.get('status') in ('PASS', 'UNKNOWN')
        return source == 'LOCAL_OBSERVATION'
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


def valid_archive_state(failed):
    """True for a state an archive entry may name for this failed route (#4088).

    The stored pre-spawn failure state of the route, or the Claude remote
    no-free-place (#4088) or preparation (#3962) state: nothing was launched,
    so the retry is a start retry.
    """
    if type(failed) is not dict:
        return False
    expected_state = _START_FAILURE_ROUTE_STATES.get(failed.get('provider_profile'))
    if expected_state is None:
        return False
    if failed.get('state') == expected_state:
        return True
    return (is_remote_no_free_place_start(failed) or
            is_remote_prepare_start(failed) or
            is_claude_prepared_dispatching(failed))


# The pre-#4088 private name, kept for callers and tests that import it.
_valid_archive_state = valid_archive_state


def _valid_archive_entry(entry, retry_ids):
    if type(entry) is not dict or set(entry) != _START_FAILURE_ENTRY_FIELDS:
        return False
    failed = entry.get('failed_developer')
    if type(failed) is not dict:
        return False
    failed_assignment = failed.get('assignment_id')
    retry_id = entry.get('retry_assignment_id')
    return (
        valid_archive_state(failed) and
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
    """
    failed = _status_failure_evidence_check(record['developer'])
    if failed is not None:
        return _not(failed)
    return _check_5(record)


def _agy_quota_retry_checks(record):
    """Checks 2-5 for an AGY quota stop whose stored progress proves no change.

    #3887: the same no-change quota retry a Claude repair has (#3258), with the
    same evidence checks (_quota_stop_evidence_check and check 5). An AGY run
    stopped by quota exhaustion before it changed anything had no retry path.
    """
    developer = record['developer']
    # Check 2: the route's quota code with complete no-change progress.
    if developer.get('error_code') != QUOTA_STOP_CODES['agy']:
        return _not(2)
    failed = _quota_stop_evidence_check(developer)
    if failed is not None:
        return _not(failed)
    # Check 5: as for a start failure.
    return _check_5(record)


def agy_retry_checks(record):
    """Checks 1-5 for ``task retry-start`` of an AGY start failure or quota stop.

    #3887: a record that fails the AGY start-failure check 2 is tried as a
    no-change quota stop, exactly as retry_checks does for Claude (#3258);
    every other verdict is the start-failure verdict. agy_record_checks admits
    neither a quota stop nor a post-spawn AGY code, so task advance and the
    repair count keep their own reading of an AGY start failure.
    """
    verdict = agy_record_checks(record)
    if verdict.start_failure or verdict.failed_check != 2:
        return verdict
    return _agy_quota_retry_checks(record)


def _check_5(record):
    """Check 5 for a retried run: waiting for the executor, no result, nothing later."""
    completion = record.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    if not (type(completion) is dict and completion.get('state') == 'WAITING_EXECUTOR' and
            type(evidence) is dict and 'result_head' in evidence and
            evidence['result_head'] is None and _nothing_later_started(record)):
        return _not(5)
    return _START_FAILURE


def _prepared_dispatching_retry_checks(record):
    """Checks 1-5 for task retry-start of a cut Claude start at PREPARED (#4378)."""
    developer = record.get('developer') if type(record) is dict else None
    if not is_claude_prepared_dispatching(developer):
        return _not(1)
    changed_files_empty = ('changed_files' not in developer or
                           (type(developer['changed_files']) is list and
                            not developer['changed_files']))
    if not (all(field in developer and developer[field] is None
                for field in _EMPTY_RESULT_FIELDS) and
            not any(field in developer for field in _ABSENT_RESULT_FIELDS) and
            changed_files_empty):
        return _not(3)
    return _check_5(record)


def retry_checks(record):
    """Checks 1-5 for ``task retry-start``: a start failure or a run that did no work.

    A record that fails the start-failure check 2 is tried as a no-change
    quota stop, then as a status failure that proves no work (#3232); every
    other verdict is the start-failure verdict. record_checks admits neither,
    so task advance and the repair count keep their own reading of a start
    failure. #4088: a Claude remote no-free-place stop is admitted here, and
    only with its two codes and the later no-run checks. #3962: a Claude remote
    preparation stop is admitted the same way, with the preparation step's
    codes, the unchanged-D6 cause and the same later no-run checks. #4378: a
    Claude record cut while dispatching at PREPARED with no execution is
    admitted here and never by record_checks. #3840: an auth refusal is checked
    as a status failure; whether the worker is still held is the dispatch
    gate's decision, not this one.
    """
    verdict = record_checks(record)
    if verdict.start_failure:
        return verdict
    developer = record.get('developer') if type(record) is dict else None
    if verdict.failed_check == 1 and is_remote_no_free_place_start(developer):
        return _remote_no_place_retry_checks(record)
    if verdict.failed_check == 1 and is_remote_prepare_start(developer):
        return _remote_prepare_retry_checks(record)
    if verdict.failed_check == 1 and is_claude_prepared_dispatching(developer):
        return _prepared_dispatching_retry_checks(record)
    if verdict.failed_check != 2:
        return verdict
    if developer.get('error_code') in _EMPTY_RUN_CODES:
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
    """Section 2 checks 1-6 for an AGY record; returns a Verdict.

    #3887 F1: checks 1-5 are agy_retry_checks, the same reading ``task
    retry-start`` uses, so the dispatch gate
    (worker_dispatch._START_RETRY_CLASSIFIERS) admits an AGY no-change quota
    stop exactly as the command does. A record that is only an AGY start
    failure still passes; every other record fails as before.
    """
    return _classify_with_checks(record, d6_unchanged, agy_retry_checks)


SCOPE_STOP_CODE = 'CLAUDE_NO_CHANGES'
_SCOPE_STOP_LINEAGE_KINDS = ('child', 'replan')


def scope_stop_retry_checks(record):
    """Checks 1-5 for a Claude no-change answer of a split child or REPLAN Task (#3925).

    A child or REPLAN cannot be continued (lineage_counts.check_continues), so
    when its Developer answered with no change because the read list missed a
    file the work needs, no command could run it again with the missing file.
    Admitted only for that shape: a Claude developer record (check 1), state
    BLOCKED with CLAUDE_NO_CHANGES on a Task whose lineage kind is child or
    replan (check 2), and check 5 as for a start failure: waiting for the
    executor, no result and nothing later started. Check 6 (the live D6 is
    unchanged) runs in scope_stop_classify. Used only by ``task retry-start
    --add-read-path``; task advance and the repair count never read it.
    """
    developer = record.get('developer') if type(record) is dict else None
    if type(developer) is not dict or developer.get('provider_profile') != 'claude':
        return _not(1)
    lineage = record.get('lineage')
    if (developer.get('state') != 'BLOCKED' or
            developer.get('error_code') != SCOPE_STOP_CODE or
            type(lineage) is not dict or
            lineage.get('kind') not in _SCOPE_STOP_LINEAGE_KINDS):
        return _not(2)
    return _check_5(record)


def scope_stop_classify(record, d6_unchanged):
    """Checks 1-6 for ``task retry-start --add-read-path`` (#3925)."""
    return _classify_with_checks(record, d6_unchanged, scope_stop_retry_checks)


def agy_retry_classify(record, d6_unchanged):
    """Section 2 checks 1-6 for ``task retry-start`` of an AGY record.

    #3887: checks 1-5 are agy_retry_checks, so a no-change quota stop passes
    them, and check 6 is the caller's live D6 probe, as for Claude.
    """
    return _classify_with_checks(record, d6_unchanged, agy_retry_checks)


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
            version=review_classify.recorded_version(packet), excerpt=packet.get('reviewer_text_excerpt_untrusted_data'))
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


def check_repair_packet_matches(packet, entry, root, store=None):
    """True only when packet P is bound to the check repair entry of root R (#5112).

    The entry has no review version or verdict comment, so the packet must name
    none; the rules are those of a test-failure claim. It has no pull request
    either: the packet names 0 for a failed local check, or the pull request of R
    for a failed GitHub check (#5187), and the digest of the entry binds which.
    """
    published = root.get('published_pr') if type(root) is dict else None
    number = packet.get('pr') if type(packet) is dict else None
    if number != 0 and (type(published) is not dict or number != published.get('pr')):
        return False
    return type(entry) is dict and repair_packet_matches(
        packet, {'pr': number, 'executor_task': entry.get('executor_task'),
                 'head_sha': entry.get('head_sha'), 'comment_id': None,
                 'packet_sha256': entry.get('packet_sha256')}, root, store)
