"""Owner-private durable storage for llmtool PM-intake tasks.

This is a local task record store, not an execution queue or authorization
ledger. A task's logical PM session is an llmtool identifier; it is not a claim
that the selected provider exposes a resumable native session.
"""

import contextlib
import copy
import errno
import fcntl
import hashlib
import importlib
import inspect
import json
import math
import os
import re
import secrets
import stat
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .action_contract import TaskBinding
from . import ci_profile
from .diagnostics import validate_provider_usage
from .errors import LLMToolError
from . import file_ops
from . import project_key
from . import trust
from .task_project_binding import BindingCode, resolve_task_project_binding
from . import repair_policy, review_classify, run_budget
from . import start_failure
from . import developer_run_place
from . import claude_run_commands
from . import developer_stopped_run
from . import remote_sandbox_evidence
from .opencode_direct_developer import is_free_model, is_valid_model
from .remote_log_path import is_valid_remote_log_path
from .developer_stderr import DEVELOPER_STDERR_EXCERPT_MAX_BYTES
from .role_config import _NAME
from .task_verification import parse_task_contract
from .test_output_excerpts import _emitted_sensitive
from .task_completion import validate_host_worker_receipt
from . import validated_read_cache, validated_read_digest


def _added_diff_content(value):
    """Return added unified-diff hunk lines, excluding file headers."""
    added = []
    in_hunk = False
    previous = None
    for line in value.splitlines():
        if line.startswith('diff --git '):
            in_hunk = False
        elif line.startswith('@@ '):
            in_hunk = True
        elif (not in_hunk and line.startswith('+++ ') and previous is not None and
                previous.startswith('--- ')):
            pass
        elif in_hunk and line.startswith('+'):
            added.append(line[1:])
        previous = line
    return '\n'.join(added)


# #3833 F2: the admission of a Developer artifact that the plain screen refuses
# but the Developer diff screen releases. It is decided once, when the Task is
# written, from worktree evidence bound to the dispatched source revision, and
# is recorded as this optional top-level field bound to the artifact digest. A
# later read checks only that binding, so a Task stays readable with the same
# verdict after its D6 worktree is moved or removed. Callers never write it:
# it is not in FIELDS, and TaskStore._write sets or drops it itself.
_ARTIFACT_ADMISSION = 'artifact_admission'
_ARTIFACT_ADMISSION_FIELDS = frozenset(('artifact_sha256', 'source_sha', 'basis'))
_ARTIFACT_ADMISSION_BASIS = 'DEVELOPER_DIFF_SCREEN_RELEASE'


def _artifact_admission_bound(admission, developer):
    """True only when ``admission`` binds this developer's exact artifact.

    The artifact digest itself is checked against the artifact text by
    _validate; this checks only the recorded binding to that digest and to the
    dispatched source revision.
    """
    return (type(admission) is dict and set(admission) == _ARTIFACT_ADMISSION_FIELDS and
            admission['basis'] == _ARTIFACT_ADMISSION_BASIS and
            type(developer) is dict and type(developer.get('artifact')) is str and
            type(admission['artifact_sha256']) is str and
            re.fullmatch(r'[0-9a-f]{64}', admission['artifact_sha256']) is not None and
            admission['artifact_sha256'] == developer.get('artifact_sha256') and
            type(admission['source_sha']) is str and
            re.fullmatch(r'[0-9a-f]{40}', admission['source_sha']) is not None and
            admission['source_sha'] == developer.get('source_sha'))


def _admission_root(executor_task_id, source_sha):
    """A worktree holding the dispatched source revision, or None.

    The registered D6 root comes first; the current directory is the
    fallback. Either is used only if ``source_sha`` is a commit there, and the
    pre-image is then read at that exact revision, so the evidence is bound to
    the dispatched source revision whichever worktree holds it.
    """
    from . import task_completion
    try:
        cwd = os.getcwd()
    except OSError:
        return None
    candidates = []
    if _safe_identifier(executor_task_id, D6_TASK_ID):
        try:
            common = task_completion._rev_parse(
                cwd, 'admission_common_dir', '--path-format=absolute', '--git-common-dir')
            candidates.append(task_completion.read_d6_registration(
                executor_task_id, common).root)
        except Exception:
            pass
    candidates.append(cwd)
    for candidate in candidates:
        try:
            task_completion._git(candidate, ('cat-file', '-e', source_sha + '^{commit}'),
                                 limit=1)
            return candidate
        except Exception:
            continue
    return None


def _admission_sources(developer):
    """Pre-image reader at the developer's dispatched source revision.

    The Developer diff screen calls it only when a Python release needs proof,
    so the worktree is looked up only then. Returns None when the record names
    no valid source revision; a reader whose worktree cannot be found raises,
    and the screen then keeps the refusal (fail closed).
    """
    source_sha = developer.get('source_sha') if type(developer) is dict else None
    if type(source_sha) is not str or re.fullmatch(r'[0-9a-f]{40}', source_sha) is None:
        return None
    executor_task_id = developer.get('executor_task_id')
    resolved = []

    def read(path):
        from . import task_completion
        if not resolved:
            resolved.append(_admission_root(executor_task_id, source_sha))
        if resolved[0] is None:
            raise LookupError('dispatched source revision unavailable')
        raw = task_completion._git(
            resolved[0], ('show', f'{source_sha}:{path}'), limit=8 * 1024 * 1024)
        return raw.decode('utf-8', 'strict')
    return read


def _artifact_released(developer):
    """True only when the Developer diff screen releases every plain-screen match.

    This is the Developer route's own screen (developer_diff_sensitive with the
    same strict diff parser) over the same artifact and the pre-image at the
    dispatched source revision, so the route and the store reach the same
    decision at persistence. Any error keeps the refusal.
    """
    from .developer_diff_screen import developer_diff_sensitive
    from .test_output_excerpts import _emitted_sensitive as shared_screen
    try:
        from .task_submission_cli import _patch_paths
        artifact = developer['artifact']
        added = _added_diff_content(artifact)
        # A release removes only proven matches of the shared screen. With no
        # shared match there is nothing to release, so the store screen's
        # refusal stands.
        if not shared_screen(added):
            return False
        return developer_diff_sensitive(
            artifact, added, _patch_paths, _admission_sources(developer)) is False
    except Exception:
        return False


def _artifact_refused_at_write(developer):
    """The store's persistence decision for an artifact with no recorded admission."""
    artifact = developer.get('artifact') if type(developer) is dict else None
    if type(artifact) is not str:
        return False
    if not _emitted_sensitive(_added_diff_content(artifact)):
        return False
    return not _artifact_released(developer)


def _admit_developer_artifact(record, *, create):
    """Decide, once at write, whether the record's Developer artifact is admitted.

    A caller never supplies the admission: it is dropped from a created record
    and, on update, the stored one is kept only while it still binds the same
    artifact digest and source revision. Otherwise an artifact the plain screen
    refuses is judged now, from worktree evidence, and an admitted one gets a
    binding. A refused one gets none, so _validate refuses the write with
    TASK_STORE_ARTIFACT_SENSITIVE.
    """
    if type(record) is not dict:
        return record
    record = dict(record)
    prior = record.pop(_ARTIFACT_ADMISSION, None)
    if create:
        prior = None
    developer = record.get('developer')
    if type(developer) is not dict:
        return record
    artifact = developer.get('artifact')
    artifact_sha = developer.get('artifact_sha256')
    if type(artifact) is not str or type(artifact_sha) is not str:
        return record
    try:
        if hashlib.sha256(artifact.encode('utf-8')).hexdigest() != artifact_sha:
            return record  # _validate refuses the digest mismatch.
    except UnicodeError:
        return record
    if prior is not None and _artifact_admission_bound(prior, developer):
        # Decided when this artifact was written; never judged again.
        record[_ARTIFACT_ADMISSION] = prior
        return record
    if not _emitted_sensitive(_added_diff_content(artifact)):
        return record
    if _artifact_released(developer):
        record[_ARTIFACT_ADMISSION] = {
            'artifact_sha256': artifact_sha,
            'source_sha': developer.get('source_sha'),
            'basis': _ARTIFACT_ADMISSION_BASIS,
        }
    return record


SCHEMA_VERSION = 2
# #2281 (Owner 2026-11-21): the record ceiling holds the 5 MiB request, reply,
# diff and repair-packet bounds even at the worst-case 2x JSON escaping.
MAX_RECORD_BYTES = 48 * 1024 * 1024
# #2281: a Developer diff is stored whole at the 5 MiB route ceiling. Same
# value as developer_routes.base.HARD_MAX_DIFF_BYTES.
MAX_ARTIFACT_BYTES = 5 * 1024 * 1024
# #2281 (Owner 2026-11-19): a Developer Task lists at most this many read paths
# and this many write paths; a direct run's source_file_count (one entry per
# read path) has the same bound. Same value as
# task_submission_cli.DEVELOPER_TASK_MAX_PATHS.
DEVELOPER_TASK_MAX_PATHS = 1024
# Completion and direct-result evidence of a remote-receipt route holds one
# deferred test entry per test path (about 330 bytes each), so a Task near the
# path bound above needs far more than the earlier 64 KiB (PR 4648: 257 test
# paths, 86,924 bytes, refused at every task complete). Same value as
# task_submission_cli.ACTIVE_PM_PACKET_MAX_BYTES, the bound a live-runtime PM's
# completion packet is screened at.
MAX_EVIDENCE_BYTES = 1024 * 1024
MAX_TASK_ISSUE = 2 ** 31 - 1
TASK_ID =re.compile(r'[0-9a-f]{32}')
D6_TASK_ID = re.compile(r'[a-z0-9][a-z0-9-]{0,95}')
SESSION_ID = re.compile(r'pm-[a-z0-9-]{1,60}')
DEV_SESSION_ID = re.compile(r'dev-[a-z0-9-]{1,60}')
STATES = frozenset(('PM_PENDING', 'PM_RESPONDED', 'PM_UNAVAILABLE',
                     'INPUT_REJECTED', 'PM_RESPONSE_REJECTED'))
_FIELDS_V1 = frozenset((
    'schema_version', 'task_id', 'run_id', 'pm_session_id',
    'pm_provider_profile', 'pm_provider_type', 'pm_model',
    'backend_session_semantics', 'native_session_id', 'state',
    'created_at', 'updated_at', 'task_contract', 'task_binding',
    'request', 'request_sha256', 'response', 'usage', 'error_code',
    'record_sha256',
))
_FIELDS_V2 = _FIELDS_V1 | frozenset(('developer', 'pm_assignment'))
_FIELDS_V2_ROUTE = _FIELDS_V2 | frozenset(('pm_route_binding',))
_FIELDS_V2_COMPLETION = _FIELDS_V2 | frozenset(('completion',))
_FIELDS_V2_ROUTE_COMPLETION = _FIELDS_V2_ROUTE | frozenset(('completion',))
_V2_FIELD_SHAPES = (_FIELDS_V2_ROUTE, _FIELDS_V2_ROUTE_COMPLETION)
_FIELDS_V2_WITH_PROVENANCE = tuple(shape | frozenset(('pm_provenance',))
                                   for shape in _V2_FIELD_SHAPES)
_V2_BASE_SHAPES = (_FIELDS_V2, _FIELDS_V2_COMPLETION, _FIELDS_V2_ROUTE,
                   _FIELDS_V2_ROUTE_COMPLETION, *_FIELDS_V2_WITH_PROVENANCE)
_FIELDS_V2_WITH_DISPATCH_AUDIT = tuple(
    shape | frozenset(('dispatch_audit',)) for shape in _V2_BASE_SHAPES)
_V2_SHAPES = (_FIELDS_V2, _FIELDS_V2_COMPLETION, _FIELDS_V2_ROUTE,
              _FIELDS_V2_ROUTE_COMPLETION, *_FIELDS_V2_WITH_PROVENANCE,
              *_FIELDS_V2_WITH_DISPATCH_AUDIT)
_V2_REMOTE_TEST_SHAPES = tuple(shape | frozenset(('remote_test_receipts',))
                               for shape in _V2_SHAPES)
_V2_REMOTE_OUTCOME_SHAPES = tuple(shape | frozenset(('remote_test_outcomes',))
                                  for shape in _V2_SHAPES)
_V2_REMOTE_RECEIPT_OUTCOME_SHAPES = tuple(shape | frozenset((
    'remote_test_receipts', 'remote_test_outcomes')) for shape in _V2_SHAPES)
_V2_REMOTE_DISPATCH_SHAPES = tuple(shape | frozenset(('remote_test_dispatches',))
                                   for shape in _V2_SHAPES)
_V2_REMOTE_TEST_DISPATCH_SHAPES = tuple(shape | frozenset((
    'remote_test_receipts', 'remote_test_dispatches')) for shape in _V2_SHAPES)
_V2_REMOTE_OUTCOME_DISPATCH_SHAPES = tuple(shape | frozenset((
    'remote_test_outcomes', 'remote_test_dispatches')) for shape in _V2_SHAPES)
_V2_REMOTE_RECEIPT_OUTCOME_DISPATCH_SHAPES = tuple(shape | frozenset((
    'remote_test_receipts', 'remote_test_outcomes', 'remote_test_dispatches'))
    for shape in _V2_SHAPES)
FIELDS = _FIELDS_V2_ROUTE_COMPLETION | frozenset((
    'dispatch_audit', 'completion_events', 'completion_event_tombstones',
    'remote_test_receipts', 'remote_test_outcomes', 'remote_test_dispatches',
    'review_dispatch_claim', 'review_repair_claims', 'high_debug',
    'abandonment', 'pm_session_adoptions', 'pm_provenance', 'merge_attempt',
    'published_pr', 'repair_cap_override', 'publish_operations',
    'review_exception', 'lineage', 'review_disputes', 'waiting', 'continues',
    'file_ops', 'file_ops_evidence', 'file_ops_reservation',
    'start_failures', 'repair_packet', 'read_scope_advice', 'issue', 'merged_into',
    'project_check_repair'))
# #3560: the optional project binding the A13.1 binding rule
# (task_project_binding.resolve_task_project_binding) reads: the project the
# Task belongs to, the binding digest of that project's trust and the audit
# digest of the trust file. All three are given together when the Task is
# created and never at any other time; a record without them is unchanged.
# They are not in FIELDS, so no update can write them.
PROJECT_BINDING_FIELDS = frozenset(('project_id', 'trust_binding_sha256', 'trust_sha256'))
_PROJECT_BINDING_DIGEST_FIELDS = ('trust_binding_sha256', 'trust_sha256')
TASK_PROJECT_BINDING_INVALID = 'TASK_PROJECT_BINDING_INVALID'
TASK_PROJECT_BINDING_IMMUTABLE = 'TASK_PROJECT_BINDING_IMMUTABLE'


def _valid_project_binding(record):
    """True when ``record`` carries no project binding or a whole, well-formed one.

    A binding is all three fields: a project key the strict project key check
    accepts and two 64-character lower-case hexadecimal digests. A partial
    binding, a null, a wrong type or a malformed value is refused.
    """
    present = PROJECT_BINDING_FIELDS & set(record)
    if not present:
        return True
    if present != PROJECT_BINDING_FIELDS:
        return False
    try:
        project_key.check_key(record['project_id'])
    except project_key.ProjectKeyError:
        return False
    return all(type(record[key]) is str and
               re.fullmatch(r'[0-9a-f]{64}', record[key]) is not None
               for key in _PROJECT_BINDING_DIGEST_FIELDS)


# #3308: optional marker on a Task whose work went into another Task's merged PR.
_MERGED_INTO_FIELDS = frozenset(('task_id', 'pr'))
MAX_MERGED_INTO_PR = 9999999
# #2188 design section 3 / #3495 B1: the append-only archive of failed starts.
MAX_START_FAILURES = 2
_START_FAILURE_ROUTE_STATES = start_failure._START_FAILURE_ROUTE_STATES
_START_FAILURE_ENTRY_FIELDS = frozenset((
    'failed_developer', 'record_sha256', 'retry_assignment_id', 'd6_head',
    'retried_at', 'pm_session_id'))
# #2188 design section 4: the persisted repair packet is the ASCII string
# start_failure.canonical(P). #2281 (Owner 2026-11-21) raises its byte bound
# to the same 5 MiB ceiling as the Claude prompt it is copied into.
REPAIR_PACKET_MAX_BYTES = 5 * 1024 * 1024
# Owner-exception merge evidence (#1253, #1519). Only this one exception type
# is persisted; its evidence is the exact owner_exception.verify() result.
_REVIEW_EXCEPTION_TYPE = 'OWNER_EXCEPTION_DETERMINISTIC_REDACTION'
_REVIEW_EXCEPTION_SLOTS = ('S2a', 'S2b')
_REVIEW_EXCEPTION_FIELDS = frozenset(('type', 'url', 'evidence'))
_REVIEW_EXCEPTION_EVIDENCE_FIELDS = frozenset((
    'type', 'slot', 'url', 'pr', 'base', 'head', 'files'))
MAX_REVIEW_EXCEPTION_FILES = 256
_FILE_OPS_FIELDS = frozenset({'ops', 'ops_sha256', 'contract_digest'})
_FILE_OPS_EVIDENCE_FIELDS = frozenset({
    'state', 'isolate', 'task_id', 'run_id', 'executor_task', 'root',
    'branch', 'head', 'ops_sha256', 'plan_sha256', 'status_sha256',
    'recorded_at',
})
_FILE_OPS_RESERVATION_FIELDS = frozenset({'executor_task', 'reserved_at'})
# One bounded record per publish refusal after this publish's own gh pr create
# (#1139). Values are only int, bool, null or short strings; no command output.
MAX_PUBLISH_OPERATIONS = 8
_PUBLISH_OPERATION_VALUE_BYTES = 512
_PUBLISH_OPERATION_FIELDS = frozenset((
    'task_id', 'repository', 'branch', 'pr', 'creation_url', 'expected_head',
    'observed_head', 'recheck', 'close_attempted', 'record_comment', 'outcome',
    'next_action'))
_REVIEW_DISPATCH_CLAIM_FIELDS = frozenset((
    'executor_task', 'pr', 'head_sha', 'version', 'state', 'reviewer_task',
    'native_session_id', 'account_mode', 'claimed_at', 'updated_at'))
_REVIEW_DISPATCH_CLAIM_ACCOUNT_FIELDS = (
    _REVIEW_DISPATCH_CLAIM_FIELDS | frozenset(('account',)))
_REVIEW_DISPATCH_RESULT_FIELDS = frozenset((
    'task_id', 'run_id', 'contract_digest', 'head', 'verdict', 'review_text'))
# #2970: the classified Claude FAIL comment a DISPATCHED claim holds.
_REVIEW_COMMENT_RESULT_FIELDS = _REVIEW_DISPATCH_RESULT_FIELDS | frozenset((
    'comment_id', 'event_id', 'recorded_at'))
# #3899: the stored result of a COMPLETED ordinary formal Claude Reviewer claim:
# the posted verdict's comment id and the transcript source it was read from.
_REVIEW_CLAUDE_RESULT_FIELDS = _REVIEW_DISPATCH_RESULT_FIELDS | frozenset((
    'comment_id', 'source'))
_REVIEW_CLAUDE_SOURCE_KIND = 'CLAUDE_TRANSCRIPT'
_CLAUDE_JSON_FIELDS = _REVIEW_DISPATCH_RESULT_FIELDS | {'source'}
# #3899 (security v91 F1): the Reviewer route review dispatch records on an
# ordinary claim it makes to the Claude Reviewer. ROLES and EXPLICIT are shared
# with other routes, so only this marker, or an account mode only the Claude
# Reviewer ever used, shows that a claim was dispatched to claude-reviewer.
REVIEW_CLAIM_ROUTE_CLAUDE = 'claude-reviewer'
_REVIEW_CLAUDE_ONLY_ACCOUNT_MODES = frozenset((
    'EXPLICIT_CLAUDE_CONFIG_DIR', 'DEFAULT_SECOND_ACCOUNT'))


def claude_reviewer_claim(item):
    """#3899: True only for an ordinary formal claim dispatched to the Claude Reviewer.

    A ruling claim, a security claim (out of scope, security v93 F2), a claim
    of unknown kind, a Codex claim, and a claim with neither the recorded
    Claude route nor a Claude-only account mode is never one. The kind comes
    from review_classify only (#2680): a claim with a ``purpose`` key is never
    ``formal``.
    """
    return (type(item) is dict and
            review_classify.classify_item_kind(item) == review_classify.KIND_FORMAL and
            item.get('account_mode') != 'CODEX_CLI' and
            (item.get('reviewer_route') == REVIEW_CLAIM_ROUTE_CLAUDE or
             ('reviewer_route' not in item and
              item.get('account_mode') in _REVIEW_CLAUDE_ONLY_ACCOUNT_MODES)))


_REVIEW_CLAUDE_VERDICT_MARKER = re.compile(
    r'<!-- activity: type=review_verdict actor=Claude target=PM status=(PASS|FIX|FAIL) -->\Z')
# #3899 (security v93 F1): the status and binding lines of a stored Claude
# verdict text, the same shapes review_result reads from the posted comment.
_REVIEW_CLAUDE_STATUS_LINE = re.compile(
    r'Verdict: (PASS|FIX|FAIL|BLOCKED) \| Version: v([1-9][0-9]{0,3}) \| HEAD: ([0-9a-f]{40})\Z')
_REVIEW_CLAUDE_BINDING_LINE = re.compile(
    r'LLMTOOL-REVIEW-BINDING v1 task=([0-9a-f]{32}) run=([0-9a-f]{32}) '
    r'contract=([0-9a-f]{64}) head=([0-9a-f]{40})\Z')
# Any line starting with this prefix counts as a binding line (as the
# transcript reader counts them, review_transcript), well formed or not.
_REVIEW_CLAUDE_BINDING_PREFIX = 'LLMTOOL-REVIEW-BINDING'
_REVIEW_CLAUDE_RESULT_WORDS = frozenset((
    review_classify.WORD_PASS, review_classify.WORD_FIX, review_classify.WORD_FAIL))
# The REVIEWER event outcomes a stored Claude result can bind (event_outcome
# place of review_classify, inventory section 3).
_REVIEW_CLAUDE_PASS_EVENT = 'REVIEW_PASS'
_REVIEW_CLAUDE_FAIL_EVENT = 'REVIEW_FAIL'


def _claude_reviewer_result_outcome(record, item):
    """#3899 (security v93 F1, F3): the event outcome a stored Claude result's own text gives.

    ``item`` is an ordinary formal Claude Reviewer claim holding a
    ``review_result`` of the Claude transcript shape. The result must name
    this record's Task, run and contract and the claim's head, carry a Claude
    transcript source and a posted comment id, and its text must be a Claude
    verdict whose status line names the claim's own version and head, whose
    status word equals the stored verdict word, and which holds exactly one
    binding line, naming this Task, run, contract and head, for every verdict
    word (PR 3941 security v91 F1). A PASS must also be the
    strict formal Claude PASS (PASS marker and the formal accept shape), as the
    completed-result reader requires. Returns the REVIEWER event outcome the
    text gives, or None for anything else.

    Kind, version and every verdict word come from review_classify (#2680);
    nothing here reads them from the claim or the result directly.
    """
    if type(record) is not dict or not claude_reviewer_claim(item):
        return None
    version = review_classify.classify_item_version(item)
    result = item.get('review_result')
    binding = record.get('task_binding')
    if (version == review_classify.UNKNOWN or type(result) is not dict or
            set(result) != _REVIEW_CLAUDE_RESULT_FIELDS or type(binding) is not dict):
        return None
    head = item.get('head_sha')
    text = result.get('review_text')
    source = result.get('source')
    comment_id = result.get('comment_id')
    expected = (record.get('task_id'), record.get('run_id'),
                binding.get('contract_digest'), head)
    if (type(head) is not str or result.get('head') != head or
            result.get('task_id') != expected[0] or
            result.get('run_id') != expected[1] or
            result.get('contract_digest') != expected[2] or
            type(source) is not dict or
            set(source) != frozenset(('kind', 'output_sha256')) or
            source.get('kind') != _REVIEW_CLAUDE_SOURCE_KIND or
            not _hex64(source.get('output_sha256')) or
            type(comment_id) is not int or comment_id < 1 or
            type(text) is not str or not text or
            len(text.encode('utf-8', 'replace')) > 65536 or
            # The source digest is that of this exact text (review_text_digest).
            hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest() !=
            source.get('output_sha256')):
        return None
    return _claude_formal_text_outcome(item, text, version, expected)


def _claude_formal_text_outcome(item, text, version, expected, *, foreground=False):
    head = expected[3]
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    marker = _REVIEW_CLAUDE_VERDICT_MARKER.fullmatch(lines[0])
    status = _REVIEW_CLAUDE_STATUS_LINE.fullmatch(lines[1])
    if marker is None or status is None:
        return None
    marker_word = review_classify.classify_verdict_word(
        marker.group(1), review_classify.PLACE_MARKER_STATUS)
    status_word = review_classify.classify_verdict_word(
        status.group(1), review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
    stored_word = review_classify.classify_stored_verdict(item)
    if foreground:
        # The structured contract displays FAIL for every non-PASS answer.
        if stored_word == review_classify.UNKNOWN:
            return None
        if stored_word != review_classify.WORD_PASS:
            if marker_word != review_classify.WORD_FIX:
                return None
            stored_word = review_classify.WORD_FAIL
    if (status_word not in _REVIEW_CLAUDE_RESULT_WORDS or
            stored_word != status_word or
            int(status.group(2)) != version or
            status.group(3) != head):
        return None
    # PR 3941 security v91 F1: every verdict word, FAIL and FIX included,
    # needs exactly one binding line, and it must name this Task, run,
    # contract and head. No binding, a malformed binding, a duplicate or a
    # mismatch is refused, so a stored text always binds the claim's own Task.
    binding_lines = [line.strip() for line in lines[1:]
                     if line.strip().startswith(_REVIEW_CLAUDE_BINDING_PREFIX)]
    if len(binding_lines) != 1:
        return None
    bound = _REVIEW_CLAUDE_BINDING_LINE.fullmatch(binding_lines[0])
    if bound is None or bound.groups() != expected:
        return None
    if not review_classify.eligible_to_pass(status_word):
        return _REVIEW_CLAUDE_FAIL_EVENT
    from . import task_completion
    try:
        formal_pass = (
            marker_word == review_classify.WORD_PASS and
            task_completion.is_formal_claude_pass(
                text, task_id=expected[0], run_id=expected[1],
                contract_digest=expected[2], result_sha=head) is True)
    except Exception:
        return None
    # A malformed PASS is a REVIEW_FAIL event the stored PASS word disagrees
    # with, which the completed-result reader refuses; it is never stored.
    return _REVIEW_CLAUDE_PASS_EVENT if formal_pass else None


def _valid_claude_json_result(record, item):
    """The caller has checked the task, run, contract and head fields."""
    result = item['review_result']
    source = result.get('source')
    text = result['review_text']
    if (item.get('reviewer_route') != REVIEW_CLAIM_ROUTE_CLAUDE or
            not claude_reviewer_claim(item) or
            set(result) != _CLAUDE_JSON_FIELDS or
            type(source) is not dict or source != {
                'kind': 'CLAUDE_JSON',
                'output_sha256': hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()
            } or len(text.encode('utf-8', 'replace')) > 65536):
        return False
    if not text:
        return review_classify.formal_result_word(result) == review_classify.WORD_BLOCKED
    expected = (record['task_id'], record['run_id'],
                record['task_binding']['contract_digest'], item['head_sha'])
    return _claude_formal_text_outcome(
        item, text, review_classify.classify_item_version(item), expected,
        foreground=True) is not None


def _claude_reviewer_completion_transition(current, before, after):
    """#3899: True only for the one DISPATCHED to COMPLETED step of a Claude Reviewer claim.

    Bounded like the dispute-ruling step: an ordinary formal claim made to the
    Claude Reviewer (``claude_reviewer_claim``) with its session and Reviewer
    task, holding no result or FAIL comment, changes only its state and gains
    only a ``review_result`` that ``_claude_reviewer_result_outcome`` accepts.
    Every other field, its usage included, stays unchanged. The event the
    stored text itself gives (security v93 F1), for the claim's own head,
    version and comment, must already be recorded as a REVIEWER event (or its
    tombstone). The caller checks that no other claim changes.
    """
    if (type(current) is not dict or type(before) is not dict or type(after) is not dict or
            before.get('state') != 'DISPATCHED' or after.get('state') != 'COMPLETED' or
            not claude_reviewer_claim(before) or
            type(before.get('native_session_id')) is not str or
            type(before.get('reviewer_task')) is not str or
            'comment_result' in before or 'review_result' in before or
            set(after) != set(before) | {'review_result'} or
            any(before.get(key) != after.get(key) for key in before if key != 'state')):
        return False
    outcome = _claude_reviewer_result_outcome(current, after)
    if outcome is None:
        return False
    from .review_result import verdict_event_id
    head = before.get('head_sha')
    event_id = verdict_event_id(
        current.get('task_id'), current.get('run_id'), head,
        review_classify.classify_item_version(before), outcome,
        after['review_result'].get('comment_id'))
    return (any(type(event) is dict and
                event.get('event_id') == event_id and
                event.get('source') == 'REVIEWER' and
                event.get('source_sha') == head
                for event in current.get('completion_events') or ()) or
            # An acknowledged event compacted to a tombstone keeps no
            # source_sha; its id binds the head.
            any(type(event) is dict and
                event.get('event_id') == event_id and
                event.get('source') == 'REVIEWER'
                for event in current.get('completion_event_tombstones') or ()))
_REVIEW_USAGE_UNKNOWN_REASONS = frozenset((
    'TRANSCRIPT_UNAVAILABLE', 'USAGE_ABSENT', 'STREAM_USAGE_ABSENT',
    'CAUSE_NOT_ESTABLISHED'))
_REVIEW_REPAIR_CLAIM_FIELDS = frozenset((
    'executor_task', 'pr', 'head_sha', 'version', 'attempt', 'state',
    'comment_id', 'packet_sha256', 'claimed_at'))
_REVIEW_REPAIR_OPTIONAL_FIELDS = frozenset(('repair_task_id', 'family',
                                             'high_debug_report_sha256', 'high_debug_source_task',
                                             'pm_guidance'))
_REVIEW_REPAIR_GUIDANCE_FIELDS = frozenset(('pm_session_id', 'recorded_at', 'sha256'))
# #5112, #5187: the one repair of a project's Task after a failed check, a declared
# local one or a required GitHub one, recorded before its Developer starts. One
# entry, never a list, so a second repair of either kind has no place to be written.
PROJECT_CHECK_REPAIR_INVALID = 'PROJECT_CHECK_REPAIR_INVALID'
PROJECT_CHECK_REPAIR_TRANSITION_INVALID = 'PROJECT_CHECK_REPAIR_TRANSITION_INVALID'
_PROJECT_CHECK_REPAIR_FIELDS = frozenset((
    'executor_task', 'head_sha', 'check', 'trust_digest', 'repair_task_id',
    'packet_sha256', 'state', 'claimed_at'))
# What a repeated start may write again while no Developer was started: the
# user's trust file, and with it the failed check, can change in between.
_PROJECT_CHECK_REPAIR_REFRESHED = frozenset(('check', 'trust_digest', 'packet_sha256'))
_PROJECT_CHECK_NAME_MAX = 1024
# #2367: the claims one repair family may store, numbered 1..N by 'attempt':
# the policy repair bound (run_budget.MAX_REPAIR_ATTEMPTS, from policy.json)
# plus one replaced (FAILED) retry claim. The floor keeps every record written
# under the earlier bound of 3 readable unchanged, even with an unreadable policy.
_LEGACY_REPAIR_CLAIMS_PER_FAMILY = 3
REPAIR_CLAIMS_PER_FAMILY_MAX = max(_LEGACY_REPAIR_CLAIMS_PER_FAMILY,
                                   run_budget.MAX_REPAIR_ATTEMPTS + 1)
_V2_REPAIR_BASES = (*_V2_SHAPES, *_V2_REMOTE_TEST_SHAPES,
                    *_V2_REMOTE_OUTCOME_SHAPES,
                    *_V2_REMOTE_RECEIPT_OUTCOME_SHAPES,
                    *_V2_REMOTE_DISPATCH_SHAPES,
                    *_V2_REMOTE_TEST_DISPATCH_SHAPES,
                    *_V2_REMOTE_OUTCOME_DISPATCH_SHAPES,
                    *_V2_REMOTE_RECEIPT_OUTCOME_DISPATCH_SHAPES)
_V2_REPAIR_OPTIONAL_BASES = (
    *_V2_REPAIR_BASES,
    *(shape | frozenset(('completion_events',)) for shape in _V2_REPAIR_BASES),
    *(shape | frozenset(('completion_events', 'completion_event_tombstones'))
      for shape in _V2_REPAIR_BASES),
    *(shape | frozenset(('review_dispatch_claim',)) for shape in _V2_REPAIR_BASES),
    *(shape | frozenset(('completion_events', 'review_dispatch_claim'))
      for shape in _V2_REPAIR_BASES),
    *(shape | frozenset(('completion_events', 'completion_event_tombstones',
                         'review_dispatch_claim')) for shape in _V2_REPAIR_BASES),
)
_V2_REPAIR_SHAPES = tuple(shape | frozenset(('review_repair_claims',))
                          for shape in _V2_REPAIR_OPTIONAL_BASES)
_HIGH_DEBUG_VALID_SHAPES = tuple(shape | frozenset(('high_debug',)) for shape in (
    *_V2_REPAIR_OPTIONAL_BASES, *_V2_REPAIR_SHAPES))
_REPAIR_CAP_OVERRIDE_VALID_SHAPES = tuple(
    shape | frozenset(('repair_cap_override',)) for shape in (
        *_V2_REPAIR_OPTIONAL_BASES, *_V2_REPAIR_SHAPES, *_HIGH_DEBUG_VALID_SHAPES))
# #3900: the fixed reason codes a High Debug entry with UNKNOWN usage carries.
HIGH_DEBUG_USAGE_REASON_PROVIDER_NOT_STARTED = 'PROVIDER_NOT_STARTED'
HIGH_DEBUG_USAGE_REASON_USAGE_ABSENT = 'PROVIDER_USAGE_ABSENT'
HIGH_DEBUG_USAGE_REASON_OUTPUT_UNREADABLE = 'PROVIDER_OUTPUT_UNREADABLE'
HIGH_DEBUG_USAGE_REASON_REFUSED_BEFORE_OUTPUT = 'PROVIDER_REFUSED_BEFORE_OUTPUT'
HIGH_DEBUG_USAGE_REASON_RESERVATION_NOT_FINISHED = 'RESERVATION_NOT_FINISHED'
HIGH_DEBUG_USAGE_REASONS = frozenset((
    HIGH_DEBUG_USAGE_REASON_PROVIDER_NOT_STARTED,
    HIGH_DEBUG_USAGE_REASON_USAGE_ABSENT,
    HIGH_DEBUG_USAGE_REASON_OUTPUT_UNREADABLE,
    HIGH_DEBUG_USAGE_REASON_REFUSED_BEFORE_OUTPUT,
    HIGH_DEBUG_USAGE_REASON_RESERVATION_NOT_FINISHED,
))
_HIGH_DEBUG_FIELDS = frozenset(('family', 'failed_corrections', 'early_reason', 'examined_sha',
    'd6', 'model_requested', 'model_observed', 'effort_observed', 'status',
    'report_sha256', 'report', 'usage', 'recorded_at'))
# #1502 WP-D O7: a RESERVED entry keeps these values and gets one of these statuses.
_HIGH_DEBUG_IDENTITY = ('family', 'failed_corrections', 'early_reason', 'examined_sha',
                        'd6', 'model_requested', 'rules_sha256', 'no_pr', 'diagnosis_issue')
_HIGH_DEBUG_FINAL_STATUSES = ('RCA_CONFIRMED', 'RCA_UNCONFIRMED', 'BLOCKED',
                              'REPORT_INVALID', 'RUN_FAILED')


def _check_high_debug_finalize(old, new, index):
    """Only entries[index] changes, from RESERVED to a final entry of the same identity."""
    if (type(old) is not list or type(new) is not list or len(new) != len(old) or
            type(index) is not int or not 0 <= index < len(old) or
            new[:index] != old[:index] or new[index + 1:] != old[index + 1:]):
        _fail('HIGH_DEBUG_IMMUTABLE')
    before, after = old[index], new[index]
    missing = object()
    if (type(before) is not dict or before.get('status') != 'RESERVED' or
            type(after) is not dict or
            type(after.get('status')) is not str or
            after['status'] not in _HIGH_DEBUG_FINAL_STATUSES or
            any(before.get(key, missing) != after.get(key, missing)
                for key in _HIGH_DEBUG_IDENTITY)):
        _fail('HIGH_DEBUG_IMMUTABLE')


MAX_COMPLETION_EVENTS = 32
# Retention: when the event list is full, the oldest ACKED event is compacted
# into a tombstone that keeps its identity and stream position, so an acked
# event is never recreated or re-delivered. Only unacknowledged events can
# fill the list; that is the visible COMPLETION_EVENT_LIMIT state. Tombstones
# are never dropped: once they are full, the Task records no further events
# (COMPLETION_EVENT_HISTORY_LIMIT) and later results need a new Task or Run.
MAX_COMPLETION_TOMBSTONES = 256
_COMPLETION_TOMBSTONE_FIELDS = frozenset((
    'event_id', 'source', 'session_id', 'sequence', 'acked_at',
))
_COMPLETION_EVENT_FIELDS = frozenset((
    'event_id', 'task_id', 'run_id', 'pm_session_id', 'session_id', 'source', 'source_sha',
    'sequence', 'payload_sha256', 'state', 'received_at', 'consumed_at',
    'pm_decision_sha256', 'acked_at', 'dispatch_intent',
))
# Only a REVIEWER event may add these. #2970: review_text_sha256 is the digest of
# the exact verdict text a claim may hold; compaction keeps it on the tombstone.
_REVIEWER_EVENT_OPTIONAL_FIELDS = frozenset(('review_kind', 'review_text_sha256'))
_GITHUB_EVENT_FIELDS = frozenset(('issue_number', 'comment_id', 'marker_type',
                                  'marker_status', 'merge_sha'))
_COMPLETION_INTENT_FIELDS = frozenset((
    'intent_id', 'intent_sha256', 'state', 'persisted_at',
    'receipt_sha256', 'confirmed_at',
))
# #4203 option B: the source of an SSH exact-head test run.
SSH_REMOTE_TEST = 'SSH_REMOTE_TEST'
# #4203: earlier stored name -> current name. Stored records are never
# rewritten; every reader treats an earlier name as its current source.
_EARLIER_COMPLETION_SOURCE_NAMES = {'EC2_REMOTE_TEST': SSH_REMOTE_TEST}
_COMPLETION_SOURCES = frozenset(('DIRECT_D6_DEVELOPER', 'HOST_WORKER', 'REVIEWER',
                                 SSH_REMOTE_TEST, 'GITHUB', 'HIGH_DEBUG',
                                 'GITHUB_REMOTE_TEST')) | frozenset(
                                     _EARLIER_COMPLETION_SOURCE_NAMES)


def completion_source(source):
    """The current name of a stored completion source (#4203); else unchanged."""
    if type(source) is str:
        return _EARLIER_COMPLETION_SOURCE_NAMES.get(source, source)
    return source
_REMOTE_TEST_RECEIPT_FIELDS = frozenset((
    'result', 'exit_code', 'source_sha', 'tree', 'fetch_head', 'modules',
    'identity', 'started_at', 'ended_at', 'elapsed_s', 'ran_total', 'final',
    'failures', 'log_bytes', 'log_sha256', 'remote_log_path', 'task_id',
    'run_id', 'executor_task', 'pm_session', 'command_digest', 'receipt_digest'))
_REMOTE_TEST_RECEIPT_FIELDS_WITH_EXCERPT = (
    _REMOTE_TEST_RECEIPT_FIELDS | frozenset(('failure_excerpt',)))
_REMOTE_TEST_RECEIPT_FIELDS_WITH_ACTIONS = (
    _REMOTE_TEST_RECEIPT_FIELDS | frozenset(('actions',)))
_REMOTE_TEST_RECEIPT_FIELDS_WITH_EXCERPT_AND_ACTIONS = (
    _REMOTE_TEST_RECEIPT_FIELDS_WITH_EXCERPT | frozenset(('actions',)))
_REMOTE_TEST_RECEIPT_BASE_SHAPES = (
    _REMOTE_TEST_RECEIPT_FIELDS, _REMOTE_TEST_RECEIPT_FIELDS_WITH_EXCERPT,
    _REMOTE_TEST_RECEIPT_FIELDS_WITH_ACTIONS,
    _REMOTE_TEST_RECEIPT_FIELDS_WITH_EXCERPT_AND_ACTIONS)
# #3920: an EC2 receipt recorded since #3920 names its host and carries the
# local (this machine's clock) stamp it was recorded at, always together.
# Hosted and local place ids do not carry the SSH clock stamp.
_REMOTE_TEST_HOST_FIELDS = frozenset(('host', 'recorded_at'))
REMOTE_TEST_HOST_NAME = re.compile(r'ec2-[1-9][0-9]{0,2}\Z')
_REMOTE_TEST_RECORDED_AT = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z')
_REMOTE_TEST_RECEIPT_BASE_SHAPES += (
    _REMOTE_TEST_RECEIPT_FIELDS | _REMOTE_TEST_HOST_FIELDS,
    _REMOTE_TEST_RECEIPT_FIELDS_WITH_EXCERPT | _REMOTE_TEST_HOST_FIELDS)
# Local and hosted attempts keep their original clock and add only the place id.
_REMOTE_TEST_RECEIPT_BASE_SHAPES += tuple(
    shape | {'host'} for shape in _REMOTE_TEST_RECEIPT_BASE_SHAPES if 'host' not in shape)
# #2119 design section 3: each shape may also carry the optional per-module
# evidence. A receipt without it is checked exactly as before.
_REMOTE_TEST_RECEIPT_SHAPES = (
    *_REMOTE_TEST_RECEIPT_BASE_SHAPES,
    *(shape | frozenset(('module_results',))
      for shape in _REMOTE_TEST_RECEIPT_BASE_SHAPES))


_REMOTE_TEST_ATTEMPT_RESULTS = frozenset(('TIMEOUT', 'UNAVAILABLE', 'UNKNOWN'))
# #4070: an append that would put an older hosted run after a newer receipt of
# its head is refused here, so the hosted command records its stale outcome.
REMOTE_TEST_RECEIPT_STALE = 'REMOTE_TEST_RECEIPT_STALE'


def _remote_test_local_stamp(value):
    if type(value) is not str or _REMOTE_TEST_RECORDED_AT.fullmatch(value) is None:
        return None
    try:
        return datetime.fromisoformat(value[:-1] + '+00:00')
    except ValueError:
        return None


def _remote_test_receipt_stamp(receipt):
    """When a receipt was recorded: its local stamp, or a hosted/local run's end.

    Only an EC2 receipt since #3920 carries ``recorded_at``. A GitHub-hosted or
    local receipt is ordered by its own ``ended_at``: that clock is GitHub's or
    this machine's, never an EC2 host's. Any other receipt has no usable stamp.
    """
    if 'recorded_at' in receipt:
        return _remote_test_local_stamp(receipt.get('recorded_at'))
    # Loaded on use only: it lazily loads remote_test, which imports this module.
    from . import selfdev_test_backend
    if selfdev_test_backend.attempt_backend(receipt) == selfdev_test_backend.BACKEND_SSH:
        return None
    ended = receipt.get('ended_at')
    if type(ended) is not str or not ended.endswith('Z'):
        return None
    try:
        return datetime.fromisoformat(ended[:-1] + '+00:00')
    except ValueError:
        return None


def _remote_test_receipt_is_stale(receipt, receipts):
    """#4070: True when ``receipt`` ends before a receipt already stored for its head.

    Only a hosted receipt (one carrying its ``actions`` block) is judged: its
    stamp is the run's own end. Every stored receipt of the same head is read
    through the same ``_remote_test_receipt_stamp``, so a hosted receipt and an
    EC2 receipt compare by one rule. An unreadable stamp cannot prove the new
    receipt older, so it does not refuse.
    """
    if type(receipt) is not dict or type(receipt.get('actions')) is not dict:
        return False
    ended = _remote_test_receipt_stamp(receipt)
    if ended is None:
        return False
    head = receipt.get('source_sha')
    for existing in receipts:
        if type(existing) is not dict or existing.get('source_sha') != head:
            continue
        recorded = _remote_test_receipt_stamp(existing)
        if recorded is not None and recorded > ended:
            return True
    return False


def later_remote_test_host_outcome(record, receipt, *, executor_task, sha):
    """#3920: the newest exact-head EC2 host outcome not proven older than ``receipt``.

    Receipts and outcomes are separate lists, so their order is known only
    from stamps that are never the EC2 host's clock: an outcome's ``at`` and
    the receipt's own stamp (_remote_test_receipt_stamp), so a hosted or local
    PASS that ended after an EC2 failure counts. An outcome counts only when it names
    its host (every EC2 attempt since #3920 does) and is a TIMEOUT, UNAVAILABLE
    or UNKNOWN result for the same executor and SHA. It is returned unless the
    receipt was recorded strictly after it: a missing, malformed or equal stamp
    cannot establish the order and returns the outcome (fail closed). An
    outcome without a host name predates every host receipt, so a receipt and
    outcome pair from before #3920 keeps its original handling. Outcomes are
    appended in order, so the first older one ends the search.
    """
    outcomes = record.get('remote_test_outcomes') if type(record) is dict else None
    if type(outcomes) is not list or type(receipt) is not dict:
        return None
    recorded = _remote_test_receipt_stamp(receipt)
    for outcome in reversed(outcomes):
        host = outcome.get('host') if type(outcome) is dict else None
        if (not valid_remote_test_host(host) or
                outcome.get('executor_task') != executor_task or outcome.get('sha') != sha or
                outcome.get('result') not in _REMOTE_TEST_ATTEMPT_RESULTS):
            continue
        at = _remote_test_local_stamp(outcome.get('at'))
        if recorded is not None and at is not None and recorded > at:
            return None
        return outcome
    return None


def valid_remote_test_host(name):
    if _valid_host_name(name):
        return True
    from . import test_place_selection
    return test_place_selection.recorded_kind(name) == 'ssh'


def _valid_remote_test_host_fields(receipt):
    """#3920: a receipt's optional host name and local stamp are well formed."""
    if 'host' not in receipt:
        return 'recorded_at' not in receipt
    if 'recorded_at' not in receipt:
        from . import selfdev_test_backend as backend, test_place_selection
        kind = test_place_selection.recorded_kind(receipt['host'])
        return ((kind == 'ci' and 'actions' in receipt) or
                (kind == 'local' and backend.attempt_backend(receipt) == backend.BACKEND_LOCAL))
    return (valid_remote_test_host(receipt['host']) and
            type(receipt.get('recorded_at')) is str and
            _REMOTE_TEST_RECORDED_AT.fullmatch(receipt['recorded_at']) is not None)


# PR 3945 security v91 F1: a host name, once used, names one machine for good.
# The Mac keeps every name it has seen with its SSH endpoint (user and host) in
# a private file beside the config. A config that gives a recorded name another
# endpoint, or a recorded endpoint another name, is refused with the config
# refusal before any SSH call, so an older receipt's name never comes to mean
# another machine and a removed host's number is never given to a new one.
# The host config reader and this history are kept here (not in remote_test)
# for the #2281 remote_test part size limit; remote_test imports them.
REMOTE_TEST_DEFAULT_HOST = 'ec2-1'
REMOTE_TEST_HOST_KEYS = frozenset(('host', 'user', 'repo_path', 'python'))
REMOTE_TEST_HOST_OPTIONS = {'connect_timeout': (1, 120), 'keepalive_interval': (5, 300)}
_REMOTE_TEST_CONFIG_BAD = 'ADMISSION_DENIED: remote test config is missing or invalid'


def check_remote_test_host(value, keys):
    """#3920: one host entry's SSH values, as strictly as the original host."""
    if (type(value) is not dict or
            not keys <= set(value) <= keys | set(REMOTE_TEST_HOST_OPTIONS) or
            any(type(value[k]) is not str or not value[k] for k in REMOTE_TEST_HOST_KEYS)):
        raise LLMToolError(_REMOTE_TEST_CONFIG_BAD)
    if (re.fullmatch(r'[A-Za-z0-9.-]{1,253}', value['host']) is None or
            re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,31}', value['user']) is None or
            re.fullmatch(r'/[A-Za-z0-9._/-]{1,512}', value['repo_path']) is None or
            '..' in value['repo_path'].split('/') or
            re.fullmatch(r'/[A-Za-z0-9._/-]{1,256}', value['python']) is None or
            '..' in value['python'].split('/') or
            any(type(value[k]) is not int or not low <= value[k] <= high
                for k, (low, high) in REMOTE_TEST_HOST_OPTIONS.items() if k in value)):
        raise LLMToolError('ADMISSION_DENIED: remote test config is invalid')


def read_remote_test_hosts(path=None):
    """Return the ordered exact-head SSH hosts, or the original unpaired answer."""
    from . import test_place_selection
    choice = test_place_selection.read(path)
    if choice is None:
        raise LLMToolError(_REMOTE_TEST_CONFIG_BAD)
    if choice.names[0] not in choice.hosts:
        raise LLMToolError('REMOTE_HOST_NOT_SSH')
    return choice.names[0], choice.hosts


REMOTE_TEST_HOST_HISTORY_NAME = 'remote-test-host-names.json'
_HOST_HISTORY_LIMIT = 16384
_HOST_HISTORY_MAX_NAMES = 999


def remote_test_host_history_path(config_path):
    return Path(config_path).parent / REMOTE_TEST_HOST_HISTORY_NAME


def _host_history_refused():
    return LLMToolError('ADMISSION_DENIED: remote test config is invalid')


def _valid_host_name(value):
    return type(value) is str and REMOTE_TEST_HOST_NAME.fullmatch(value) is not None


def _host_endpoint(entry):
    return [entry['user'], entry['host']]


def _check_host_history_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
            stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
            info.st_size > _HOST_HISTORY_LIMIT):
        raise _host_history_refused()


def _parse_host_history(raw):
    try:
        value = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError):
        raise _host_history_refused() from None
    names = value.get('hosts') if type(value) is dict else None
    # The schema key is 'format', not 'version': this file is not a review
    # claim, and the #2680 guard reserves reads of 'version' for those.
    if (type(value) is not dict or set(value) != {'format', 'hosts'} or
            type(value['format']) is not int or value['format'] != 1 or
            type(names) is not dict or
            len(names) > _HOST_HISTORY_MAX_NAMES):
        raise _host_history_refused()
    for name, endpoint in names.items():
        if (not _valid_host_name(name) or type(endpoint) is not list or len(endpoint) != 2 or
                any(type(part) is not str or not part for part in endpoint)):
            raise _host_history_refused()
    if len({tuple(endpoint) for endpoint in names.values()}) != len(names):
        raise _host_history_refused()
    return names


def _check_against_host_history(names, hosts):
    """Refuse a config that moves a recorded name or endpoint; return the new names.

    A name not yet recorded must also be numbered above every recorded name,
    so a further host takes a new number and never an earlier, unused one.
    """
    added = {}
    highest = max((int(name[4:]) for name in names), default=0)
    for name, entry in hosts.items():
        endpoint = _host_endpoint(entry)
        if name in names:
            if names[name] != endpoint:
                raise _host_history_refused()
            continue
        if (int(name[4:]) <= highest or
                any(recorded == endpoint for recorded in names.values())):
            raise _host_history_refused()
        added[name] = endpoint
    return added


def _read_host_history(path):
    """The recorded ``{name: [user, host]}``; {} when there is no history file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return {}
    except OSError:
        raise _host_history_refused() from None
    try:
        _check_host_history_file(os.fstat(fd))
        raw = b''
        while len(raw) <= _HOST_HISTORY_LIMIT:
            chunk = os.read(fd, _HOST_HISTORY_LIMIT + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
    except OSError:
        raise _host_history_refused() from None
    finally:
        os.close(fd)
    if not raw or len(raw) > _HOST_HISTORY_LIMIT:
        raise _host_history_refused()
    return _parse_host_history(raw)


def bind_remote_test_host_names(config_path, hosts, *, record):
    """Check ``hosts`` against the name history; with ``record``, add new names.

    The history only grows: a recorded name is never removed or changed. It
    is replaced atomically under an exclusive lock file. Fails closed: an
    unreadable, unsafe or malformed history, or a failed write, refuses with
    the existing config refusal.
    """
    path = remote_test_host_history_path(config_path)
    if not record:
        _check_against_host_history(_read_host_history(path), hosts)
        return
    lock_path = path.with_name(REMOTE_TEST_HOST_HISTORY_NAME + '.lock')
    try:
        lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        raise _host_history_refused() from None
    try:
        try:
            info = os.fstat(lock)
            if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                    stat.S_IMODE(info.st_mode) != 0o600):
                os.fchmod(lock, 0o600)   # a umask may narrow a new lock file
                info = os.fstat(lock)
            _check_host_history_file(info)
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            raise _host_history_refused() from None
        names = _read_host_history(path)
        added = _check_against_host_history(names, hosts)
        if not added:
            return
        data = json.dumps({'format': 1, 'hosts': dict(names, **added)},
                          sort_keys=True, separators=(',', ':')).encode('utf-8')
        if len(data) > _HOST_HISTORY_LIMIT or len(names) + len(added) > _HOST_HISTORY_MAX_NAMES:
            raise _host_history_refused()
        temporary = path.with_name('.%s.%s' % (REMOTE_TEST_HOST_HISTORY_NAME,
                                               secrets.token_hex(8)))
        try:
            fd = os.open(temporary,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600)
            try:
                os.fchmod(fd, 0o600)
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporary, path)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise _host_history_refused() from None
    finally:
        os.close(lock)


_REMOTE_TEST_MODULE_RESULT_FIELDS = frozenset(('module', 'ran', 'skipped', 'final'))
_REMOTE_TEST_FAILURE_EXCERPT_LIMIT = 4096
_REMOTE_TEST_FAILURE_EXCERPT_LINES = 40
# GitHub Actions provenance of a hosted remote test run (#1257).
_REMOTE_TEST_ACTIONS_FIELDS = frozenset((
    'run_id', 'run_attempt', 'job_id', 'check_run_id', 'workflow_path',
    'workflow_sha', 'labels', 'runner_group', 'nonce'))
_REMOTE_TEST_ACTIONS_WORKFLOW_PATH = ci_profile.HOSTED_TEST_WORKFLOW_PATH
_REMOTE_TEST_ACTIONS_LABELS = (ci_profile.HOSTED_TEST_RUNNER_LABEL,)
_REMOTE_TEST_ACTIONS_RUNNER_GROUP = 'GitHub Actions'
_REMOTE_TEST_ACTIONS_ID_MAX = 2 ** 53
_REMOTE_TEST_ACTIONS_ATTEMPT_MAX = 100


def _valid_remote_test_failure_excerpt(value):
    if type(value) is not str or len(value.splitlines()) > _REMOTE_TEST_FAILURE_EXCERPT_LINES:
        return False
    try:
        return len(value.encode('utf-8')) <= _REMOTE_TEST_FAILURE_EXCERPT_LIMIT
    except UnicodeError:
        return False


def _valid_remote_test_module_results(value):
    """Return whether ``value`` is a structurally valid ``module_results`` list.

    Structure only (#2119 design section 3): a non-empty list of exact
    ``{module, ran, skipped, final}`` entries. The cross-field rules (order
    against ``modules``, ``final`` and ``ran_total``) belong to the producer's
    validator in remote_test.py, which this module must not import.
    """
    if type(value) is not list or not value:
        return False
    for item in value:
        if (type(item) is not dict or set(item) != _REMOTE_TEST_MODULE_RESULT_FIELDS or
                type(item['module']) is not str or not item['module'] or
                type(item['ran']) is not int or item['ran'] < 0 or
                type(item['skipped']) is not int or item['skipped'] < 0 or
                type(item['final']) is not str):
            return False
    return True


def _valid_remote_test_actions(value):
    """Return whether ``value`` is one exact GitHub Actions provenance block."""
    if type(value) is not dict or set(value) != _REMOTE_TEST_ACTIONS_FIELDS:
        return False
    for field in ('run_id', 'job_id', 'check_run_id'):
        if (type(value[field]) is not int or
                not 1 <= value[field] <= _REMOTE_TEST_ACTIONS_ID_MAX):
            return False
    labels = value['labels']
    return (type(value['run_attempt']) is int and
            1 <= value['run_attempt'] <= _REMOTE_TEST_ACTIONS_ATTEMPT_MAX and
            type(value['workflow_path']) is str and
            value['workflow_path'] == _REMOTE_TEST_ACTIONS_WORKFLOW_PATH and
            type(value['workflow_sha']) is str and
            re.fullmatch(r'[0-9a-f]{40}', value['workflow_sha']) is not None and
            type(labels) is list and
            all(type(item) is str for item in labels) and
            tuple(labels) == _REMOTE_TEST_ACTIONS_LABELS and
            type(value['runner_group']) is str and
            value['runner_group'] == _REMOTE_TEST_ACTIONS_RUNNER_GROUP and
            type(value['nonce']) is str and
            re.fullmatch(r'[0-9a-f]{32}', value['nonce']) is not None)
MAX_REMOTE_TEST_OUTCOMES = 32
_REMOTE_TEST_OUTCOME_FIELDS = frozenset((
    'result', 'code', 'executor_task', 'sha', 'modules', 'at'))
# #3920: an EC2 attempt outcome since #3920 also names its host.
_REMOTE_TEST_OUTCOME_SHAPES = (_REMOTE_TEST_OUTCOME_FIELDS,
                               _REMOTE_TEST_OUTCOME_FIELDS | frozenset(('host',)))
# Bounded SSH timeout progress: fixed phase/stage words and small whole numbers.
_REMOTE_TIMEOUT_STAGES = {
    'NONE': ('NONE',),
    'PREPARATION': ('WORKSPACE', 'ARCHIVE', 'VENV', 'REQUIREMENTS', 'PACKAGE'),
    'TESTS': ('TESTS',),
    'CLEANUP_OR_RECEIPT': ('CLEANUP', 'RECEIPT'),
}


def _valid_remote_test_timeout_diagnostic(diagnostic):
    if type(diagnostic) is not dict:
        return False
    keys = set(diagnostic)
    if not {'phase', 'stage'} <= keys:
        return False
    phase, stage = diagnostic['phase'], diagnostic['stage']
    if type(phase) is not str or type(stage) is not str:
        return False
    if stage not in _REMOTE_TIMEOUT_STAGES.get(phase, ()):
        return False
    if 'module_stage' not in diagnostic:
        return keys == {'phase', 'stage'}
    if phase != 'TESTS' or stage != 'TESTS':
        return False
    if diagnostic['module_stage'] == 'INVALID':
        return keys == {'phase', 'stage', 'module_stage'}
    if diagnostic['module_stage'] != 'STARTED':
        return False
    if keys != {'phase', 'stage', 'module_stage', 'module_ordinal', 'module_total'}:
        return False
    ordinal = diagnostic['module_ordinal']
    total = diagnostic['module_total']
    return (type(ordinal) is int and type(total) is int and
            1 <= ordinal <= total <= 1024)


def _valid_remote_test_outcome_shape(outcome):
    if type(outcome) is not dict:
        return False
    core = set(outcome)
    if 'diagnostic' in core:
        if (outcome.get('result') != 'TIMEOUT' or
                not _valid_remote_test_timeout_diagnostic(outcome['diagnostic'])):
            return False
        core = core - {'diagnostic'}
    if core not in _REMOTE_TEST_OUTCOME_SHAPES:
        return False
    if 'host' not in outcome or _valid_host_name(outcome['host']):
        return True
    from . import test_place_selection
    return test_place_selection.recorded_kind(outcome['host']) in ('ssh', 'ci', 'local')
MAX_REMOTE_TEST_DISPATCHES = 32
_REMOTE_TEST_DISPATCH_FIELDS = frozenset((
    'nonce', 'sha', 'executor_task', 'modules', 'dispatched_at', 'run_id', 'state'))
_REMOTE_TEST_DISPATCH_STATES = frozenset((
    'DISPATCHED', 'RUN_FOUND', 'RECORDED', 'ABANDONED'))
_REMOTE_TEST_DISPATCH_RUN_ID_MAX = 2 ** 53
_USAGE_FIELDS = frozenset(('prompt_tokens', 'completion_tokens', 'total_tokens'))
_OPTIONAL_USAGE_FIELDS = frozenset((
    'cached_prompt_tokens', 'reasoning_tokens', 'tool_calls', 'served_model'))
_SERVED_MODEL = re.compile(r'[A-Za-z0-9_./:-]{1,128}')
_DISPATCH_AUDIT_FIELDS = frozenset((
    'attempt_id', 'worker_key', 'action', 'decision', 'reason_code',
    'policy_sha256', 'at',
))
_DISPATCH_AUDIT_BINDING_FIELDS = frozenset((
    'assignment_id', 'source_sha', 'contract_digest',
))
# #1019 A11 row 41: the phase of a ROLE_TIMEOUT_RETRY entry, on no other action.
_DISPATCH_AUDIT_PHASE_FIELDS = frozenset(('retry_phase',))
# Design section 3.5 part 2: a write that is not the stored audit unchanged
# followed by zero or more new entries is refused with this code.
AUDIT_NOT_APPEND_ONLY = 'TASK_STORE_AUDIT_NOT_APPEND_ONLY'
_LEGACY_DEVELOPER_FIELDS = frozenset((
    'assignment_id', 'selection_source', 'state', 'provider_profile',
    'provider_type', 'model', 'backend_session_semantics', 'session_id',
    'source_sha', 'source_sha_binding', 'read_paths', 'write_paths', 'acceptance', 'context_sha256',
    'egress_basis', 'input_bytes', 'max_tokens',
    'artifact_format', 'artifact', 'artifact_sha256', 'usage', 'error_code',
    'created_at',
))
_DEVELOPER_FIELDS = _LEGACY_DEVELOPER_FIELDS | frozenset(('execution',))
_DEVELOPER_REPORTED_FIELDS = frozenset(('tests', 'summary', 'self_review'))
DEVELOPER_MARKER_CODES = {
    'opencode': 'OPENCODE_BLOCKED_RESULT',
    'agy': 'AGY_BLOCKED_RESULT',
    'gw-agent': 'GW_AGENT_BLOCKED_RESULT',
    'codex': 'CODEX_BLOCKED_RESULT',
}
_DEVELOPER_EXECUTOR_TASK_FIELDS = frozenset(('executor_task_id',))
_DEVELOPER_INVALID_FINAL_FIELDS = frozenset(('result_status', 'final_answer'))
_CLAUDE_RESULT_FIELDS = frozenset(('claude_result',))
_DEVELOPER_CALLBACK_FIELDS = _DEVELOPER_FIELDS | frozenset(('direct_result_callback',))
_DEVELOPER_GW_AUDIT_FIELDS = frozenset((
    'audit_sha256', 'audit_copy_path_sha256', 'changed_files'))
# #1815: resolved Developer run timeout, optional on every developer shape.
_DEVELOPER_TIMEOUT_FIELDS = frozenset(('timeout_seconds',))


def _developer_timeout_max_seconds():
    """#2281: the persisted Developer timeout ceiling is the route hard cap.

    The value is developer_routes.HARD_TIMEOUT_CAP_SECONDS (18000 s), read on
    use so there is no second hard-coded copy and this module keeps importing
    developer_routes lazily.
    """
    from .developer_routes import HARD_TIMEOUT_CAP_SECONDS
    return HARD_TIMEOUT_CAP_SECONDS

# The data class a gw-agent delegate validated at dispatch, optional on every
# developer shape so a review repair can reuse it (legacy records omit it).
_DEVELOPER_DATA_CLASS_FIELDS = frozenset(('data_class',))
_DEVELOPER_DATA_CLASSES = frozenset(('SYNTHETIC', 'PUBLIC_REPO'))
# #1824: a Claude CLI run that ended CLAUDE_NO_CHANGES may keep a bounded, screened
# diagnosis. Optional on every developer shape; legacy records omit it.
_DEVELOPER_NO_CHANGES_FIELDS = frozenset(('no_changes_diagnosis',))
_NO_CHANGES_DIAGNOSIS_FIELDS = frozenset(('reason', 'write_attempted', 'num_turns'))
_NO_CHANGES_REASON_MAX_CHARS = 200
_NO_CHANGES_MAX_TURNS = 1_000_000
# #2275: a Claude CLI run that failed after launch, or ended CLAUDE_NO_CHANGES, may
# keep structured evidence only: enum, bool and bounded int values, never text.
# Optional on every developer shape; legacy records omit it. Each key is present
# only when the run observed it.
_DEVELOPER_CLAUDE_FAILURE_EVIDENCE_FIELDS = frozenset(('claude_failure_evidence',))
CLAUDE_FAILURE_EVIDENCE_KEYS = frozenset((
    'subtype', 'is_error', 'num_turns', 'duration_ms', 'process_exit_code'))
# The Claude CLI result subtypes; any other subtype string is stored as OTHER.
CLAUDE_CLI_SUBTYPES = frozenset((
    'SUCCESS', 'ERROR_MAX_TURNS', 'ERROR_DURING_EXECUTION', 'ERROR_MAX_BUDGET_USD',
    'ERROR_MAX_STRUCTURED_OUTPUT_RETRIES', 'OTHER'))
CLAUDE_FAILURE_MAX_TURNS = _NO_CHANGES_MAX_TURNS
CLAUDE_FAILURE_MAX_DURATION_MS = 86_400_000
CLAUDE_FAILURE_EXIT_CODE_RANGE = (-255, 255)
_DIRECT_DISPATCH_PROFILES = frozenset(('opencode', 'agy'))
# Claude records launch authority but is not a direct reassignment target.
_DISPATCH_BOUNDARY_PROFILES = _DIRECT_DISPATCH_PROFILES | {'claude'}
_DIRECT_DISPATCH_SOURCE_PROFILES = _DIRECT_DISPATCH_PROFILES | frozenset(('claude', 'gw-agent'))
_DIRECT_REASSIGN_SOURCE_STATES = frozenset((
    'DEVELOPER_DISPATCHING', 'DEVELOPER_PENDING', 'DEVELOPER_OUTCOME_UNKNOWN',
    'BLOCKED', 'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED',
))
_DIRECT_REASSIGN_FAILED_STATES = frozenset((
    'BLOCKED', 'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED',
))
_DIRECT_DISPATCH_BOUNDARY = 'dispatch_boundary'
_DIRECT_HANDOFF_HISTORY = 'direct_handoffs'
# #2503: optional bounded, screened tail of the Developer CLI's stderr
# (Developer-runtime, unverified), kept for the PM on any recorded outcome.
_DEVELOPER_STDERR_FIELDS = frozenset(('stderr_excerpt',))
# #2532: optional fixed code of the failure behind a coarse error_code (for
# example the TaskStore code behind OPENCODE_RESULT_EVIDENCE_UNKNOWN). A code
# only, never free text. #4016: error_cause_detail keeps the store/refusal
# code when error_cause is overwritten by GW_AGENT_D6_DIRTY_AFTER_FAILURE.
_DEVELOPER_ERROR_CAUSE_FIELDS = frozenset(('error_cause', 'error_cause_detail'))
_ERROR_CAUSE = re.compile(r'[A-Z][A-Z0-9_]{0,63}')
# #2302 part 1: the model a Claude, AGY or gw-agent Developer run used: requested
# model, resolved model, where the request came from, the model family read from
# the id, and the model the provider reported (None when it reported none).
# Optional on every developer shape; legacy records omit it.
_DEVELOPER_MODEL_PROVENANCE_FIELDS = frozenset(('model_provenance',))
_MODEL_PROVENANCE_KEYS = frozenset((
    'requested_model', 'resolved_model', 'model_source', 'model_family', 'provider_model'))
_MODEL_PROVENANCE_SOURCES = frozenset(('repo_default', 'roles', 'env', 'cli', 'UNKNOWN'))
_MODEL_PROVENANCE_PROFILES = frozenset(('agy', 'claude', 'gw-agent'))
_MODEL_FAMILY_NAME = re.compile(r'[a-z0-9][a-z0-9._-]{0,31}|UNKNOWN')
# #1502 WP-F design section 2.7: the optional per-assignment card delivery
# binding. PREPARED is a reservation; only commit_card_delivery() writes
# DELIVERED. A gw-agent record carries the recorded exemption instead.
_DEVELOPER_CARD_DELIVERY_FIELDS = frozenset(('card_delivery',))
_CARD_DELIVERY_FIELDS = frozenset((
    'route', 'pin_commit', 'prefix_sha256', 'session_id', 'prepared_id', 'state'))
_CARD_DELIVERY_EXEMPTION_FIELDS = frozenset(('route', 'state'))
_CARD_DELIVERY_ROUTES = frozenset(('claude', 'agy', 'opencode'))
_CARD_DELIVERY_STATES = ('PREPARED', 'DELIVERED')
# #1019 A11c G2: the worker availability basis of one dispatch decision: the
# quota layer entry the dispatch gate read, or the one fixed UNKNOWN reason.
# Optional on every developer shape; legacy records omit it.
_DEVELOPER_QUOTA_BASIS_FIELDS = frozenset(('quota_basis',))
_QUOTA_BASIS_KEYS = frozenset(('worker_key', 'status', 'observation', 'unknown_reason'))
QUOTA_BASIS_OBSERVATION_KEYS = frozenset((
    'observed_at', 'fresh_until', 'source', 'evidence_sha256'))
QUOTA_BASIS_UNKNOWN_REASON = 'QUOTA_GATE_READ_UNAVAILABLE'
# #3000: metadata-only outside-read observation of a Claude Developer run,
# bounded exactly as the Claude route bounds it (developer_routes/claude.py).
_DEVELOPER_OUTSIDE_READS_FIELDS = frozenset(('outside_reads',))
# #3484: whether the D6 worktree holds partial work after ROUTE_OUTPUT_TOO_LARGE.
_DEVELOPER_PARTIAL_WORK_FIELDS = frozenset(('d6_partial_work',))
# #3963: where a Developer run went, the Mac or a named host; a Codex, AGY or
# home LLM record only the Mac (developer_run_place). Optional; a record
# written before it omits it.
_DEVELOPER_RUN_PLACE_FIELDS = frozenset((developer_run_place.FIELD,))
# #4139: the commands a Claude or OpenCode host run started and how each ended
# (claude_run_commands). Optional; a record written before it omits it.
# #4202: a home LLM (gw-agent) record keeps the same field in its own shape
# (valid_gw_agent_commands).
_DEVELOPER_COMMANDS_FIELDS = frozenset((claude_run_commands.FIELD,))
# #4950: that a Claude host run had a practice repository (only True), and how
# many started commands its full list does not hold. Optional and never a text;
# a record written before them omits them, and nothing writes them yet.
_DEVELOPER_PRACTICE_FIELDS = frozenset((claude_run_commands.PRACTICE_FIELD,
                                        claude_run_commands.NOT_LISTED_FIELD))
# #4199: the test-request record of a Claude or OpenCode Developer run
# (test_request_record). Optional; a record written before it omits it, and
# nothing writes it yet.
_DEVELOPER_TEST_REQUESTS_FIELDS = frozenset(('test_requests',))
# #4139: the sandbox evidence a Claude or OpenCode host run's supervisor
# received: the four points as True or False and the digest, exactly as
# remote_sandbox_evidence parses them. Optional; only a host run whose evidence
# arrived has it, and nothing decides anything from it.
SANDBOX_EVIDENCE_FIELD = 'sandbox_evidence'
SANDBOX_EVIDENCE_INVALID = 'DEVELOPER_SANDBOX_EVIDENCE_INVALID'
_DEVELOPER_SANDBOX_EVIDENCE_FIELDS = frozenset((SANDBOX_EVIDENCE_FIELD,))
# #5086: how a finished Claude Developer run came to its usage, as whole numbers
# only: its turns, its Read calls, the different files read, and its Glob and
# Grep calls together. A count the run did not report is absent, never zero.
# Optional; a record written before it omits it.
RUN_COUNTS_FIELD = 'run_counts'
RUN_COUNTS_KEYS = frozenset(('turns', 'read_calls', 'files_read', 'search_calls'))
MAX_RUN_COUNT = 1_000_000
RUN_COUNTS_INVALID = 'DEVELOPER_RUN_COUNTS_INVALID'
_DEVELOPER_RUN_COUNTS_FIELDS = frozenset((RUN_COUNTS_FIELD,))
MAX_OUTSIDE_READ_TARGETS = 64
MAX_OUTSIDE_READ_TARGET_CHARS = 256
MAX_OUTSIDE_READ_COUNT = 1_000_000
# #3840 (PM_SPEC_CORRECTION 1): the immutable event time of one Claude
# Developer assignment's auth refusal (start_failure.AUTH_REFUSAL_CODE). Only
# the store writes it, once, in the write that first records the refusal for
# that assignment, at that write's own time; it is never changed or removed
# while the assignment stays, so later unrelated writes never move it.
AUTH_REFUSED_AT = start_failure.AUTH_REFUSED_AT
_DEVELOPER_AUTH_REFUSAL_FIELDS = frozenset((AUTH_REFUSED_AT,))
AUTH_REFUSAL_TIME_IMMUTABLE = 'DEVELOPER_AUTH_REFUSAL_TIME_IMMUTABLE'
_DEVELOPER_OPTIONAL_FIELDS = (frozenset((_DIRECT_DISPATCH_BOUNDARY, _DIRECT_HANDOFF_HISTORY)) |
                              _DEVELOPER_AUTH_REFUSAL_FIELDS |
                              _DEVELOPER_DATA_CLASS_FIELDS | _DEVELOPER_NO_CHANGES_FIELDS |
                              _DEVELOPER_CLAUDE_FAILURE_EVIDENCE_FIELDS |
                              _DEVELOPER_STDERR_FIELDS | _DEVELOPER_ERROR_CAUSE_FIELDS |
                              _DEVELOPER_MODEL_PROVENANCE_FIELDS |
                              _DEVELOPER_CARD_DELIVERY_FIELDS |
                              _DEVELOPER_QUOTA_BASIS_FIELDS |
                              _DEVELOPER_OUTSIDE_READS_FIELDS |
                              _DEVELOPER_PARTIAL_WORK_FIELDS |
                              _DEVELOPER_RUN_PLACE_FIELDS |
                              _DEVELOPER_COMMANDS_FIELDS |
                              _DEVELOPER_PRACTICE_FIELDS |
                              _DEVELOPER_TEST_REQUESTS_FIELDS |
                              _DEVELOPER_SANDBOX_EVIDENCE_FIELDS |
                              _DEVELOPER_RUN_COUNTS_FIELDS |
                              {developer_stopped_run.FIELD})


def valid_sandbox_evidence(value):
    """#4139: True only for evidence exactly as remote_sandbox_evidence parses it.

    A dict with exactly the four points (each True or False) and the digest
    (64 lowercase hex characters), and no other key. Never raises.
    """
    if type(value) is not dict:
        return False
    try:
        raw = json.dumps(value, ensure_ascii=True, sort_keys=True,
                         separators=(',', ':')).encode('ascii')
        return remote_sandbox_evidence.parse_evidence(raw) == value
    except Exception:
        return False


def valid_run_counts(value):
    """#5086: strict value of developer.run_counts.

    A non-empty dict with only RUN_COUNTS_KEYS, each a whole number from 0 to
    MAX_RUN_COUNT. bool is never accepted as a number.
    """
    return (type(value) is dict and bool(value) and set(value) <= RUN_COUNTS_KEYS and
            all(type(count) is int and 0 <= count <= MAX_RUN_COUNT
                for count in value.values()))


def _check_developer_run_counts(developer):
    """#5086: refuse developer.run_counts in any but its exact shape.

    A record without the field (any record written before it) passes. The
    field is accepted only on a record of the Claude route, run by its CLI.
    """
    if RUN_COUNTS_FIELD not in developer:
        return
    if (developer.get('provider_profile') != 'claude' or
            developer.get('backend_session_semantics') != 'CLI_REPORTED_SESSION_ID' or
            not valid_run_counts(developer[RUN_COUNTS_FIELD])):
        _fail(RUN_COUNTS_INVALID)


def valid_outside_reads(value):
    """#3000: strict value of developer.outside_reads.

    Exactly a positive count and its bounded, distinct repository-relative
    targets. Only metadata: no tool result, content or credential-shaped text.
    """
    if type(value) is not dict or set(value) != {'count', 'targets'}:
        return False
    count, targets = value['count'], value['targets']
    if (type(count) is not int or not 1 <= count <= MAX_OUTSIDE_READ_COUNT or
            type(targets) not in (list, tuple) or
            len(targets) > MAX_OUTSIDE_READ_TARGETS or count < len(targets)):
        return False
    seen = set()
    for item in targets:
        if (type(item) is not str or not 1 <= len(item) <= MAX_OUTSIDE_READ_TARGET_CHARS or
                not item.isprintable() or _emitted_sensitive(item) or item in seen):
            return False
        seen.add(item)
    return True


def _check_developer_run_place(developer):
    """#3963: refuse developer.run_place in any but its exact forms.

    A record without the field (any record written before it) passes. A Claude
    or OpenCode record may carry any form developer_run_place.valid accepts, a
    Codex, AGY or home LLM record only the local form; anything else refuses
    with the fixed developer_run_place.RUN_PLACE_INVALID.
    """
    if developer_run_place.FIELD not in developer:
        return
    if not developer_run_place.allowed(developer.get('provider_profile'),
                                       developer[developer_run_place.FIELD]):
        _fail(developer_run_place.RUN_PLACE_INVALID)


def valid_gw_agent_commands(value):
    """#4202: True only for the home LLM (gw-agent) shape of developer.commands.

    A list of at most claude_run_commands.MAX_COMMANDS records, each exactly
    {'command', 'truncated'}: a printable, stripped command text of 1 to
    claude_run_commands.MAX_COMMAND_CHARS characters that the sensitive screen
    does not flag (claude_run_commands.WITHHELD in its place), and a plain
    bool. An empty list is accepted. Never raises; a screen that fails refuses.
    """
    try:
        if type(value) is not list or len(value) > claude_run_commands.MAX_COMMANDS:
            return False
        for item in value:
            if type(item) is not dict or set(item) != {'command', 'truncated'}:
                return False
            command = item['command']
            if (type(command) is not str or
                    not 1 <= len(command) <= claude_run_commands.MAX_COMMAND_CHARS or
                    not command.isprintable() or command != command.strip() or
                    type(item['truncated']) is not bool):
                return False
            if command != claude_run_commands.WITHHELD and _emitted_sensitive(command):
                return False
        return True
    except Exception:
        return False


def _check_developer_commands(developer):
    """#4139: refuse developer.commands in any but its stated bounded shape.

    A record without the field (any record written before it) passes. The
    field is accepted on a Claude or OpenCode record only as a list that
    claude_run_commands.valid_commands accepts, and (#4202) on a home LLM
    (gw-agent) record only as a list valid_gw_agent_commands accepts (an
    empty list included in both); anything else refuses with the fixed
    claude_run_commands.COMMANDS_INVALID.
    """
    if claude_run_commands.FIELD not in developer:
        return
    profile = developer.get('provider_profile')
    try:
        if profile in ('claude', 'opencode'):
            valid = claude_run_commands.valid_commands(developer[claude_run_commands.FIELD])
        elif profile == 'gw-agent':
            valid = valid_gw_agent_commands(developer[claude_run_commands.FIELD])
        else:
            valid = False
    except Exception:
        valid = False
    if not valid:
        _fail(claude_run_commands.COMMANDS_INVALID)


def _check_developer_practice(developer):
    """#4950: refuse the practice repository fact and the number of commands
    not listed in any but their exact shape and place.

    A record without the fields (any record written before them) passes. The
    first is accepted only as True on a Claude record whose run_place names a
    remote host, else the fixed claude_run_commands.PRACTICE_INVALID. The
    second is accepted only as a whole number of 1 to
    claude_run_commands.MAX_NOT_LISTED on a Claude record whose list of
    commands is full, else the fixed claude_run_commands.NOT_LISTED_INVALID.
    The place and the list themselves are checked by their own checks.
    """
    is_claude = developer.get('provider_profile') == 'claude'
    if claude_run_commands.PRACTICE_FIELD in developer:
        place = developer.get(developer_run_place.FIELD)
        if (not is_claude or developer[claude_run_commands.PRACTICE_FIELD] is not True or
                not developer_run_place.valid(place) or
                place['where'] != developer_run_place.WHERE_HOST):
            _fail(claude_run_commands.PRACTICE_INVALID)
    if claude_run_commands.NOT_LISTED_FIELD in developer:
        number = developer[claude_run_commands.NOT_LISTED_FIELD]
        listed = developer.get(claude_run_commands.FIELD)
        if (not is_claude or type(number) is not int or
                not 1 <= number <= claude_run_commands.MAX_NOT_LISTED or
                type(listed) is not list or
                len(listed) != claude_run_commands.MAX_COMMANDS):
            _fail(claude_run_commands.NOT_LISTED_INVALID)


def _check_developer_sandbox_evidence(developer):
    """#4139: refuse developer.sandbox_evidence in any but its exact shape.

    A record without the field (any record written before it) passes. The
    field is accepted only on a Claude or OpenCode record and only as
    valid_sandbox_evidence accepts it; anything else refuses with the fixed
    SANDBOX_EVIDENCE_INVALID.
    """
    if SANDBOX_EVIDENCE_FIELD not in developer:
        return
    if (developer.get('provider_profile') not in ('claude', 'opencode') or
            not valid_sandbox_evidence(developer[SANDBOX_EVIDENCE_FIELD])):
        _fail(SANDBOX_EVIDENCE_INVALID)


def _check_developer_test_requests(developer):
    """#4199: refuse developer.test_requests in any but its exact record.

    A record without the field (any record written before it) passes. The
    field is accepted only on a Claude or OpenCode record and only as the
    record test_request_record.validate_test_request_record accepts (an empty
    record included); anything else refuses with the fixed
    test_request_record.RECORD_ERROR_CODE.
    """
    if 'test_requests' not in developer:
        return
    # The field is optional, so the record module is loaded only when it is
    # present; this also keeps the store's import graph unchanged for records
    # written before #4199.
    record = importlib.import_module('.test_request_record', __package__)
    try:
        valid = (developer.get('provider_profile') in ('claude', 'opencode') and
                 record.validate_test_request_record(developer['test_requests']))
    except Exception:
        valid = False
    if not valid:
        _fail(record.RECORD_ERROR_CODE)


def valid_quota_basis(basis, provider_profile):
    """#1019: strict value of developer.quota_basis for this provider profile.

    Exactly the keys worker_key, status, observation and unknown_reason, and
    worker_key is the profile's dispatch worker. FAIL (a fresh failure) and OK
    carry the observation identity; NO_OBSERVATION carries none. UNKNOWN carries
    only QUOTA_BASIS_UNKNOWN_REASON.
    """
    if type(basis) is not dict or set(basis) != _QUOTA_BASIS_KEYS:
        return False
    from . import worker_dispatch
    worker = basis['worker_key']
    if type(worker) is not str or worker != worker_dispatch.worker_key_for(provider_profile):
        return False
    status = basis['status']
    observation = basis['observation']
    if status == 'UNKNOWN':
        return observation is None and basis['unknown_reason'] == QUOTA_BASIS_UNKNOWN_REASON
    if basis['unknown_reason'] is not None:
        return False
    if status == 'NO_OBSERVATION':
        return observation is None
    return (status in ('FAIL', 'OK') and type(observation) is dict and
            set(observation) == QUOTA_BASIS_OBSERVATION_KEYS and
            _valid_utc_seconds(observation['observed_at']) and
            _valid_utc_seconds(observation['fresh_until']) and
            type(observation['source']) is str and
            observation['source'] in WORKER_OBSERVATION_SOURCES and
            _policy_digest(observation['evidence_sha256']))


def _model_text_ok(value):
    """A recorded model id: a printable str of 1 to 256 characters."""
    return (type(value) is str and 1 <= len(value) <= 256 and value.isprintable() and
            value == value.strip())


def valid_model_provenance(developer):
    """#2302 part 1: strict shape of developer.model_provenance.

    Exactly the keys requested_model, resolved_model, model_source,
    model_family and provider_model. The three model fields are printable ids
    (provider_model may also be None), model_source is one of repo_default,
    roles, env, cli or UNKNOWN, and model_family is a short lower-case family
    name or UNKNOWN. Only agy, claude and gw-agent records carry it.
    """
    provenance = developer.get('model_provenance') if type(developer) is dict else None
    return (type(provenance) is dict and set(provenance) == _MODEL_PROVENANCE_KEYS and
            developer.get('provider_profile') in _MODEL_PROVENANCE_PROFILES and
            _model_text_ok(provenance['requested_model']) and
            _model_text_ok(provenance['resolved_model']) and
            (provenance['provider_model'] is None or _model_text_ok(provenance['provider_model'])) and
            type(provenance['model_source']) is str and
            provenance['model_source'] in _MODEL_PROVENANCE_SOURCES and
            type(provenance['model_family']) is str and
            _MODEL_FAMILY_NAME.fullmatch(provenance['model_family']) is not None)


def _valid_card_delivery(developer):
    """#1502 WP-F section 2.7: strict card_delivery shape for one Developer."""
    binding = developer.get('card_delivery')
    if type(binding) is not dict:
        return False
    if set(binding) == _CARD_DELIVERY_EXEMPTION_FIELDS:
        return (binding['route'] == 'gw-agent' and
                binding['state'] == 'NOT_DELIVERED' and
                developer.get('provider_profile') == 'gw-agent')
    if set(binding) != _CARD_DELIVERY_FIELDS:
        return False
    route = binding['route']
    return (type(route) is str and route in _CARD_DELIVERY_ROUTES and
            developer.get('provider_profile') == route and
            type(binding['pin_commit']) is str and
            re.fullmatch(r'[0-9a-f]{40}', binding['pin_commit']) is not None and
            _policy_digest(binding['prefix_sha256']) and
            binding['session_id'] == developer.get('session_id') and
            _safe_identifier(binding['session_id'], DEV_SESSION_ID) and
            _hex32(binding['prepared_id']) and
            binding['state'] in _CARD_DELIVERY_STATES)


def _new_assignment_card_delivery_allowed(developer):
    """Only a reservation, the gw-agent exemption or no binding is new.

    A malformed binding is left to the strict shape check so it is refused with
    CARD_DELIVERY_INVALID rather than a transition code.
    """
    binding = developer.get('card_delivery')
    if binding is None or not _valid_card_delivery(developer):
        return True
    return (binding.get('state') == 'PREPARED' or
            (binding.get('route') == 'gw-agent' and
             binding.get('state') == 'NOT_DELIVERED'))


def _valid_direct_handoffs(entries):
    # #3830 T5: old_profile may equal new_profile. A same-route handoff is
    # written only while single-AI mode allows it (checked at the write in
    # _update_record); at rest it stays valid in both modes.
    fields ={'old_assignment', 'new_assignment', 'old_profile', 'new_profile',
              'old_session_ref', 'executor_task', 'source_sha', 'old_record_sha256',
              'reason', 'recorded_at'}
    optional_fields = fields | {'pm_reason'}
    return (type(entries) is list and 0 < len(entries) <= 8 and
            all(type(entry) is dict and set(entry) in (fields, optional_fields) and
                all(_safe_identifier(entry[key], TASK_ID)
                    for key in ('old_assignment', 'new_assignment')) and
                entry['old_assignment'] != entry['new_assignment'] and
                entry['old_profile'] in _DIRECT_DISPATCH_SOURCE_PROFILES and
                entry['new_profile'] in _DIRECT_DISPATCH_PROFILES and
                type(entry['old_session_ref']) is str and
                0 < len(entry['old_session_ref']) <= 256 and
                not any(ord(c) < 32 or ord(c) == 127 for c in entry['old_session_ref']) and
                _safe_identifier(entry['executor_task'], D6_TASK_ID) and
                type(entry['source_sha']) is str and
                re.fullmatch(r'[0-9a-f]{40}', entry['source_sha']) is not None and
                _policy_digest(entry['old_record_sha256']) and
                entry['reason'] in ('PENDING', 'NOT_STARTED_CONFIRMED', 'STOPPED_CONFIRMED',
                                    'FAILED_CONFIRMED') and
                ('pm_reason' not in entry or (
                    type(entry['pm_reason']) is str and 0 < len(entry['pm_reason']) <= 512 and
                    bool(entry['pm_reason'].strip()) and entry['pm_reason'].isprintable() and
                    not _emitted_sensitive(entry['pm_reason']))) and
                _valid_utc_seconds(entry['recorded_at']) for entry in entries))


def valid_claude_failure_evidence(evidence):
    """#2275: strict value of developer.claude_failure_evidence.

    A non-empty dict whose keys are a subset of CLAUDE_FAILURE_EVIDENCE_KEYS:
    subtype from CLAUDE_CLI_SUBTYPES, is_error a bool, num_turns and
    duration_ms bounded non-negative ints, process_exit_code a bounded int.
    bool is never accepted as an int.
    """
    if (type(evidence) is not dict or not evidence or
            not set(evidence) <= CLAUDE_FAILURE_EVIDENCE_KEYS):
        return False
    low, high = CLAUDE_FAILURE_EXIT_CODE_RANGE
    for key, value in evidence.items():
        if key == 'subtype':
            valid = type(value) is str and value in CLAUDE_CLI_SUBTYPES
        elif key == 'is_error':
            valid = type(value) is bool
        elif key == 'num_turns':
            valid = type(value) is int and 0 <= value <= CLAUDE_FAILURE_MAX_TURNS
        elif key == 'duration_ms':
            valid = type(value) is int and 0 <= value <= CLAUDE_FAILURE_MAX_DURATION_MS
        else:
            valid = type(value) is int and low <= value <= high
        if not valid:
            return False
    return True


def valid_claude_failure_evidence_record(developer):
    """#2275: claude_failure_evidence rides only on a blocked Claude CLI record.

    The record needs a CLAUDE_* error code and a BLOCKED execution, and its
    claude_failure_evidence must pass valid_claude_failure_evidence."""
    if type(developer) is not dict:
        return False
    execution = developer.get('execution')
    error_code = developer.get('error_code')
    return (developer.get('provider_profile') == 'claude' and
            developer.get('backend_session_semantics') == 'CLI_REPORTED_SESSION_ID' and
            developer.get('state') == 'BLOCKED' and
            type(error_code) is str and
            re.fullmatch(r'CLAUDE_[A-Z0-9_]{1,57}', error_code) is not None and
            type(execution) is dict and execution.get('status') == 'BLOCKED' and
            valid_claude_failure_evidence(developer.get('claude_failure_evidence')))


def _is_auth_refusal_developer(developer):
    """#3840: a Claude Developer record ended with the auth refusal code.

    The same reading as start_failure.is_auth_refusal_record, so every record
    the dispatch gate counts as a refusal carries its event time.
    """
    return start_failure.is_auth_refusal_record({'developer': developer})


def _valid_auth_refusal_time(developer):
    """#3840: auth_refused_at rides only on an auth refusal, as whole UTC seconds."""
    return (_is_auth_refusal_developer(developer) and
            _valid_utc_seconds(developer.get(AUTH_REFUSED_AT)))


def _with_auth_refusal_time(old, new, now):
    """#3840: ``new`` with the store-owned auth refusal event time, or refuse.

    The time is set once, to ``now`` (this write's own time), in the write that
    first records an auth refusal for an assignment. While the assignment stays
    the same, a stored time is carried forward unchanged: a write that names a
    different time, or that turns the refusal into another outcome, is refused
    (AUTH_REFUSAL_TIME_IMMUTABLE). A caller never supplies a time of its own. A
    new assignment starts without one. Returns ``new`` itself when nothing is
    added, else a new dict.
    """
    if type(new) is not dict:
        return new
    same = type(old) is dict and old.get('assignment_id') == new.get('assignment_id')
    stored = old.get(AUTH_REFUSED_AT) if same else None
    if stored is not None:
        if (not _is_auth_refusal_developer(new) or
                new.get(AUTH_REFUSED_AT, stored) != stored):
            _fail(AUTH_REFUSAL_TIME_IMMUTABLE)
        return new if AUTH_REFUSED_AT in new else dict(new, **{AUTH_REFUSED_AT: stored})
    if AUTH_REFUSED_AT in new:
        _fail(AUTH_REFUSAL_TIME_IMMUTABLE)
    if _is_auth_refusal_developer(new):
        return dict(new, **{AUTH_REFUSED_AT: now})
    return new


def _valid_no_changes_diagnosis(developer):
    """#1824: strict shape of developer.no_changes_diagnosis (Claude CLI, CLAUDE_NO_CHANGES)."""
    diagnosis = developer.get('no_changes_diagnosis')
    execution = developer.get('execution')
    if (developer.get('provider_profile') != 'claude' or
            developer.get('backend_session_semantics') != 'CLI_REPORTED_SESSION_ID' or
            developer.get('state') != 'BLOCKED' or
            developer.get('error_code') != 'CLAUDE_NO_CHANGES' or
            type(execution) is not dict or execution.get('status') != 'BLOCKED' or
            type(diagnosis) is not dict or set(diagnosis) != _NO_CHANGES_DIAGNOSIS_FIELDS):
        return False
    reason = diagnosis['reason']
    if (type(reason) is not str or not reason or reason != reason.strip() or
            len(reason) > _NO_CHANGES_REASON_MAX_CHARS or
            not all(char.isprintable() for char in reason) or
            any(unicodedata.category(char) == 'Cf' for char in reason) or
            (reason != 'UNKNOWN' and _emitted_sensitive(reason))):
        return False
    if diagnosis['write_attempted'] not in ('YES', 'NO', 'UNKNOWN'):
        return False
    turns = diagnosis['num_turns']
    return (turns == 'UNKNOWN' if type(turns) is str else
            type(turns) is int and 0 <= turns <= _NO_CHANGES_MAX_TURNS)


_DEVELOPER_UNTIMED_SHAPES = (
    _LEGACY_DEVELOPER_FIELDS, _DEVELOPER_FIELDS, _DEVELOPER_CALLBACK_FIELDS,
    _LEGACY_DEVELOPER_FIELDS | frozenset(('owner_assignment_ref',)),
    _DEVELOPER_FIELDS | frozenset(('owner_assignment_ref',)),
    _DEVELOPER_CALLBACK_FIELDS | frozenset(('owner_assignment_ref',)),
    *(_shape | frozenset(('account',)) for _shape in (
        _LEGACY_DEVELOPER_FIELDS, _DEVELOPER_FIELDS, _DEVELOPER_CALLBACK_FIELDS,
        _LEGACY_DEVELOPER_FIELDS | frozenset(('owner_assignment_ref',)),
        _DEVELOPER_FIELDS | frozenset(('owner_assignment_ref',)),
        _DEVELOPER_CALLBACK_FIELDS | frozenset(('owner_assignment_ref',)),
    )),
    *(_shape | _DEVELOPER_GW_AUDIT_FIELDS for _shape in (
        _LEGACY_DEVELOPER_FIELDS, _DEVELOPER_FIELDS, _DEVELOPER_CALLBACK_FIELDS,
        _LEGACY_DEVELOPER_FIELDS | frozenset(('owner_assignment_ref',)),
        _DEVELOPER_FIELDS | frozenset(('owner_assignment_ref',)),
        _DEVELOPER_CALLBACK_FIELDS | frozenset(('owner_assignment_ref',)),
    )),
)
# Legacy records omit timeout_seconds; every shape also exists with it.
_DEVELOPER_SHAPES = (
    *_DEVELOPER_UNTIMED_SHAPES,
    *(shape | _DEVELOPER_TIMEOUT_FIELDS for shape in _DEVELOPER_UNTIMED_SHAPES),
)
_DEVELOPER_TASK_ID_SHAPES = tuple(
    shape | _DEVELOPER_EXECUTOR_TASK_FIELDS for shape in _DEVELOPER_SHAPES
)
_DEVELOPER_BASE_SHAPES = (*_DEVELOPER_SHAPES, *_DEVELOPER_TASK_ID_SHAPES)
_DEVELOPER_EXTENSION_SHAPES = tuple(
    shape | extension for shape in _DEVELOPER_BASE_SHAPES
    for extension in (frozenset(('normalizations',)),
                      frozenset(('rejected_output_capture',)),
                      frozenset(('normalizations', 'rejected_output_capture')))
)
_DEVELOPER_BLOCKED_REASON_SHAPES = tuple(
    shape | frozenset(('blocked_reason',))
    for shape in (*_DEVELOPER_BASE_SHAPES, *_DEVELOPER_EXTENSION_SHAPES)
)
_DEVELOPER_PROGRESS_SHAPES = tuple(
    shape | frozenset(('progress',))
    for shape in (*_DEVELOPER_BASE_SHAPES, *_DEVELOPER_EXTENSION_SHAPES,
                  *_DEVELOPER_BLOCKED_REASON_SHAPES)
)
_DEVELOPER_CLAUDE_RESULT_SHAPES = tuple(
    shape | _CLAUDE_RESULT_FIELDS for shape in
    (*_DEVELOPER_BASE_SHAPES, *_DEVELOPER_EXTENSION_SHAPES,
     *_DEVELOPER_BLOCKED_REASON_SHAPES, *_DEVELOPER_PROGRESS_SHAPES)
)
_DEVELOPER_INVALID_FINAL_SHAPES = tuple(
    shape | _DEVELOPER_INVALID_FINAL_FIELDS for shape in (
        *_DEVELOPER_BASE_SHAPES, *_DEVELOPER_EXTENSION_SHAPES,
        *_DEVELOPER_BLOCKED_REASON_SHAPES, *_DEVELOPER_PROGRESS_SHAPES,
        *_DEVELOPER_CLAUDE_RESULT_SHAPES)
)
_DEVELOPER_REPORTED_SHAPES = tuple(
    shape | frozenset(('reported',)) for shape in (
        *_DEVELOPER_BASE_SHAPES, *_DEVELOPER_EXTENSION_SHAPES,
        *_DEVELOPER_BLOCKED_REASON_SHAPES, *_DEVELOPER_PROGRESS_SHAPES,
        *_DEVELOPER_CLAUDE_RESULT_SHAPES, *_DEVELOPER_INVALID_FINAL_SHAPES)
)
_DEVELOPER_ALL_SHAPES = (*_DEVELOPER_BASE_SHAPES, *_DEVELOPER_EXTENSION_SHAPES,
                         *_DEVELOPER_BLOCKED_REASON_SHAPES,
                         *_DEVELOPER_PROGRESS_SHAPES,
                         *_DEVELOPER_CLAUDE_RESULT_SHAPES,
                         *_DEVELOPER_INVALID_FINAL_SHAPES,
                         *_DEVELOPER_REPORTED_SHAPES)
_DEVELOPER_REJECTION_DETAIL_SHAPES = tuple(
    shape | frozenset(('rejection_detail',)) for shape in _DEVELOPER_ALL_SHAPES)
# Every accepted developer record key set, for a constant-time shape check.
_DEVELOPER_RECORD_SHAPES = frozenset((*_DEVELOPER_ALL_SHAPES,
                                      *_DEVELOPER_REJECTION_DETAIL_SHAPES))
_DIRECT_EXECUTION_FIELDS = frozenset((
    'status', 'native_session_id', 'process_exit_code', 'stdout_sha256',
    'elapsed_ms', 'cleanup_status', 'usage_source', 'source_bytes',
    'source_file_count', 'source_manifest_sha256',
))
_DIRECT_EXECUTION_BINDING_FIELDS = _DIRECT_EXECUTION_FIELDS | frozenset((
    'native_session_binding',
))
_DIRECT_EXECUTION_CHILD_FIELDS = frozenset((
    'child_pid', 'child_start_time', 'child_pgid',
))
_DIRECT_EXECUTION_LAUNCH_FIELDS = _DIRECT_EXECUTION_FIELDS | _DIRECT_EXECUTION_CHILD_FIELDS
_DEVELOPER_EXECUTION_DIFF_FIELDS = frozenset(('diff_sha256', 'diff_base_sha'))
_DEVELOPER_EXECUTION_DIFF_SHAPES = (
    _DIRECT_EXECUTION_FIELDS | _DEVELOPER_EXECUTION_DIFF_FIELDS,
    _DIRECT_EXECUTION_BINDING_FIELDS | _DEVELOPER_EXECUTION_DIFF_FIELDS,
)
# Design c6876861575 items 1-2: optional developer.execution.provider_evidence.
# Exactly {basis, accepted: True} or {condition}; enums only, no free text.
# Each direct route has one basis; codex and company-gw never carry evidence.
PROVIDER_EVIDENCE_BASES = {
    'claude': 'CLI_USAGE', 'opencode': 'STEP_USAGE',
    'agy': 'AGY_STATUS', 'gw-agent': 'GATEWAY_USAGE',
}
PROVIDER_EVIDENCE_CONDITIONS = {
    'claude': frozenset(('QUOTA_EXHAUSTED',)),
    'opencode': frozenset(('QUOTA_EXHAUSTED', 'RATE_LIMITED')),
    'agy': frozenset(('QUOTA_EXHAUSTED',)),
    'gw-agent': frozenset(('QUOTA_EXHAUSTED',)),
}


def valid_provider_evidence(evidence, provider_profile):
    """Whether evidence is a strict provider_evidence value for this profile."""
    if type(evidence) is not dict or type(provider_profile) is not str:
        return False
    keys = set(evidence)
    if keys == {'basis', 'accepted'}:
        return (type(evidence['basis']) is str and evidence['accepted'] is True and
                PROVIDER_EVIDENCE_BASES.get(provider_profile) == evidence['basis'])
    if keys == {'condition'}:
        return (type(evidence['condition']) is str and
                evidence['condition'] in PROVIDER_EVIDENCE_CONDITIONS.get(
                    provider_profile, frozenset()))
    return False


def _execution_without_provider_evidence(execution, provider_profile):
    """Return execution with a valid provider_evidence removed, or fail.

    A record without provider_evidence (every legacy record) is returned as is.
    Evidence rides only on the plain direct execution shape: never with Codex
    binding, launch or diff fields.
    """
    if type(execution) is not dict or 'provider_evidence' not in execution:
        return execution
    stripped = {key: value for key, value in execution.items()
                if key != 'provider_evidence'}
    if (set(stripped) != _DIRECT_EXECUTION_FIELDS or
            not valid_provider_evidence(execution['provider_evidence'], provider_profile)):
        _fail()
    return stripped


_DEVELOPER_REJECTION_CODES = frozenset((
    'DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_INVALID_ENVELOPE',
    'DEVELOPER_OUTPUT_INVALID_DIFF', 'DEVELOPER_OUTPUT_OUT_OF_SCOPE',
    'DEVELOPER_OUTPUT_SENSITIVE', 'DEVELOPER_OUTPUT_INVALID_TEXT',
    'DEVELOPER_OUTPUT_TOO_LARGE', 'DEVELOPER_OUTPUT_IGNORED_FILES',
    'DEVELOPER_OUTPUT_APPLY_FAILED',
))
_PM_ASSIGNMENT_FIELDS = frozenset(('schema_version', 'route', 'risk', 'goal', 'acceptance'))
_PM_PROVENANCE_FIELDS = frozenset((
    'source', 'provider_invoked', 'native_session_id_status', 'usage_status',
    'session_restored', 'automatic_callback',
))
# Recovery identity of the live PM runtime that recorded a Task (#352 G6).
_PM_SESSION_FIELDS = frozenset(('pm_runtime', 'pm_native_session_id', 'pm_cwd'))
PM_NATIVE_SESSION_ID = re.compile(
    r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


def _valid_pm_session_binding(record, provenance):
    """A declared PM session must be a well-formed observed supported session."""
    if not _PM_SESSION_FIELDS.issubset(provenance):
        return provenance['native_session_id_status'] == 'UNAVAILABLE'
    native = provenance['pm_native_session_id']
    cwd = provenance['pm_cwd']
    runtime = provenance['pm_runtime']
    return (runtime in ('claude-code', 'codex') and
            provenance['native_session_id_status'] == 'LOCAL_SESSION_FILE_OBSERVED' and
            type(native) is str and PM_NATIVE_SESSION_ID.fullmatch(native) is not None and
            record['pm_session_id'] == 'pm-' + native and
            type(cwd) is str and 1 <= len(cwd) <= 1024 and cwd.startswith('/') and
            os.path.normpath(cwd) == cwd and
            not any(ord(char) < 0x20 or ord(char) == 0x7f for char in cwd))


# An adoption audit entry: the original three fields, or those plus each side's
# runtime, the new account and the liveness evidence the move relied on (#683).
# #4109: every PM switch adds one entry to every open Task of the old session, so
# a small bound was reached by age alone (32 switches in five weeks) and then
# refused the whole switch. Old entries cannot be dropped instead: remote test
# receipts stay bound to earlier sessions through this chain. An entry is about
# 320 bytes, so this bound costs a record about 330 KiB at most.
PM_SESSION_ADOPTIONS_MAX = 1024
_PM_ADOPTION_FIELDS = frozenset(('old_session_key', 'new_session_key', 'at'))
_PM_ADOPTION_AUDIT_FIELDS = _PM_ADOPTION_FIELDS | frozenset((
    'old_runtime', 'new_runtime', 'new_account', 'liveness'))
# The STOPPED evidence pm_session_liveness gives the old session under the
# adoption lock, by old runtime: (required codes, optional codes).
_PM_STOPPED_EVIDENCE = {
    'claude-code': (frozenset(('PROCESS_CLEAN', 'LOCK_FREE', 'REGISTRY_CLEAN')),
                    frozenset(('TRANSCRIPT_QUIET',))),
    'codex': (frozenset(('PROCESS_CLEAN', 'LOCK_FREE')), frozenset()),
}


def _valid_pm_adoption_audit(item):
    """The added fields name real runtimes and the old runtime's STOPPED evidence."""
    account = item['new_account']
    liveness = item['liveness']
    old_runtime = item['old_runtime']
    if (type(old_runtime) is not str or old_runtime not in _PM_STOPPED_EVIDENCE or
            type(liveness) is not list or
            not all(type(code) is str for code in liveness) or
            len(liveness) != len(set(liveness))):
        return False
    required, optional = _PM_STOPPED_EVIDENCE[old_runtime]
    return (item['new_runtime'] in ('claude-code', 'codex') and
            (account is None or (type(account) is str and _NAME.fullmatch(account) is not None)) and
            required <= set(liveness) <= required | optional)


# R5 technical observations live inside the existing TaskStore root. They are
# evidence only: this registry is deliberately separate from worker-dispatch.json
# and never participates in dispatch authorization.
WORKER_AVAILABILITY_SCHEMA_VERSION = 1
WORKER_AVAILABILITY_NAME = '.worker-availability.json'
WORKER_AVAILABILITY_LOCK_NAME = '.worker-availability.lock'
WORKER_AVAILABILITY_MAX_BYTES = 32 * 1024
WORKER_AVAILABILITY_MAX_AGE_DAYS = 30
# #2532: parallel Developer routes contend for the same per-Task and sidecar
# locks. Measured on the Owner Mac (2026-11-22, real 264 KB record): one update
# holds its lock 0.27-0.32 s; with 3 writers on one lock the longest wait was
# 1.38 s, so 2 s left no margin. 10 s matches LINEAGE_LOCK_TIMEOUT_SECONDS and
# stays bounded: a holder past it still fails closed TASK_STORE_BUSY.
TASK_UPDATE_LOCK_TIMEOUT_SECONDS = 10.0
TASK_UPDATE_LOCK_POLL_SECONDS = 0.01
# An unlocked read reopens a record replaced under it at most this many times.
TASK_READ_ATTEMPTS = 3
# #2602 item (r): a per-TaskStore set of (record-byte digest, repository-config
# token) pairs already validated by this process. The byte digest is the exact
# file content, so a changed record is validated again; the token changes when
# a record with an owner_assignment_ref could validate differently. The set is
# in memory only, per instance and never persisted.
TASK_READ_MEMO_MAX = 50000
# #4380 piece 4b (Owner-accepted option 1, PM-relayed record on #4380): a
# persistent cache of record reads that already passed the read-time
# validation, on only when the user setting of validated_read_cache says so.
# The document and its own lock live in the store root; a leading dot keeps
# both names out of the Task listing. Any doubt about the document is an empty
# cache, never a refusal; a failed write is skipped.
VALIDATED_READ_CACHE_NAME = '.validated-read-cache.json'
VALIDATED_READ_CACHE_LOCK_NAME = '.validated-read-cache.lock'
_VALIDATED_READ_CACHE_CODE = 'VALIDATED_READ_CACHE'
# The rule value that follows a bound read from the policy data file at import.
_VALIDATED_READ_RULE_NAME = 'REPAIR_CLAIMS_PER_FAMILY_MAX'
# The place history file the remote test host check reads: owner-only, one
# link, at most this many bytes; anything else is not read safely here and
# the read is validated in full.
_PLACE_HISTORY_READ_MAX_BYTES = 64 * 1024
_PLACE_HISTORY_MEMO_MAX = 16
_PLACE_HISTORY_DOUBT = object()
_TASK_STORE_CONTENTION_ERRNOS = frozenset(
    value for value in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EBUSY, errno.EINTR,
                        errno.ENOLCK)
    if value is not None)
# #1816: gw-agent is a worker key; 'quota' holds Developer outcome observations
# (worker_availability.observe). company-gw stays readable but is never written.
# #3407/#3826: claude-reviewer and codex-reviewer hold formal Reviewer quota
# observations (worker_availability.observe_reviewer).
WORKER_KEYS = frozenset((
    'codex-developer', 'claude-developer', 'opencode-developer', 'agy',
    'company-gw', 'gw-agent', 'claude-reviewer', 'codex-reviewer',
))
WORKER_LAYERS = frozenset((
    'runtime', 'endpoint', 'authentication', 'inference', 'task_acceptance', 'quota',
))
WORKER_OBSERVATION_STATUSES = frozenset(('PASS', 'FAIL', 'UNKNOWN'))
WORKER_OBSERVATION_SOURCES = frozenset((
    'LOCAL_OBSERVATION', 'AUTHORIZED_OPERATION', 'TEST_FIXTURE',
))
# #2622: the AGY and OpenCode route-failure streak is kept as ordinary
# observation fields, never inside a digest field.
ROUTE_FAILURE_COUNT_MAX = 10000
_WORKER_ROUTE_FIELDS = frozenset(('route_failure_count', 'route_paused'))
_WORKER_ROUTE_WORKERS = frozenset(('agy', 'opencode-developer'))
_WORKER_OBSERVATION_FIELDS = frozenset((
    'worker_key', 'layer', 'status', 'observed_at', 'fresh_until', 'source',
    'evidence_sha256',
))
_WORKER_OBSERVATION_ROUTE_FIELDS = (
    _WORKER_OBSERVATION_FIELDS | _WORKER_ROUTE_FIELDS)
_WORKER_AVAILABILITY_FIELDS = frozenset((
    'schema_version', 'observations', 'record_sha256',
))

# #1081 One writer per D6. Every commit that gains a live D6 first appends a
# claim to this bounded journal under the binding lock, so a binder's locked
# check reads only the claims made since its unlocked scan began, never the
# finished Tasks. See TaskStore._d6_commit.
D6_BINDING_LOCK_NAME = '.claude-d6-binding.lock'
D6_BINDING_JOURNAL_NAME = '.d6-binding-journal.json'
D6_BINDING_JOURNAL_SCHEMA_VERSION = 1
D6_BINDING_JOURNAL_MAX_BYTES = 32 * 1024
D6_BINDING_JOURNAL_MAX_ENTRIES = 128
D6_BINDING_ATTEMPTS = 4
_D6_BINDING_JOURNAL_FIELDS = frozenset((
    'schema_version', 'epoch', 'entries', 'record_sha256',
))
_D6_BINDING_ENTRY_FIELDS = frozenset(('epoch', 'd6_sha256', 'task_id'))
# #1133 Claims come only from the binding lock, never from a caller's changes.
_D6_CLAIM_ARGUMENTS = frozenset(('_d6_claims', 'd6_claims'))

# #367 Developer assignment inbox: PM -> Developer ASSIGNED events and their
# one-time claim receipts, in one locked sidecar inside the TaskStore root so
# every account that shares the store sees the same assignments. Each one is
# bound to a registered ACTIVE D6 task and its HEAD (``source_sha``) and
# expires within ASSIGNMENT_EXPIRY_MAX_SECONDS. Only ASSIGNED -> CLAIMED and
# ASSIGNED -> EXPIRED transitions exist.
ASSIGNMENTS_SCHEMA_VERSION = 1
ASSIGNMENTS_NAME = '.developer-assignments.json'
ASSIGNMENTS_LOCK_NAME = '.developer-assignments.lock'
# #1781: per-Task advance lease sidecar, '.<task_id>.json.advance.lock'.
ADVANCE_LEASE_SUFFIX = '.advance.lock'
# #1019: per-Task driver lock sidecar, '.<task_id>.json.driver.lock'. One
# `task advance` or `task drive` process drives a Task at a time.
DRIVER_LOCK_SUFFIX = '.driver.lock'
# #1502 WP-D L1 phase 2: record-pm --continues checks and creates under one
# store-wide lock; a review repair reads chain counts and writes its claim
# under the chain lock '.<oldest_task_id>.json.chain.lock'.
CONTINUES_LOCK_NAME = '.task-continues.lock'
# Continuation check cost: a summary of the write-once continues links of the
# stored Tasks, kept beside them in the store root. Each entry binds one
# record file's identity (device, inode, size, mtime and ctime in ns) to the
# link read from that file when its record_sha256 matched. A file whose
# identity differs (a new, replaced or changed record) is read again; a
# missing, unreadable, malformed or digest-stale summary is rebuilt from a
# read of every record. It is replaced only while its own lock is held, and
# only by a caller that holds the continues lock (shared or exclusive).
CONTINUES_SUMMARY_NAME = '.task-continues-summary.json'
CONTINUES_SUMMARY_LOCK_NAME = '.task-continues-summary.lock'
CONTINUES_SUMMARY_SCHEMA_VERSION = 1
CONTINUES_SUMMARY_MAX_TASKS = 20000
CONTINUES_SUMMARY_MAX_BYTES = 8 * 1024 * 1024
# #3353: the lock file also holds the holder's Task ID (or pending) and start
# time while the lock is held; the metadata is cleared before the lock release.
CONTINUES_LOCK_HOLDER_PENDING = 'pending'
# #3353 timing: once check_continues starts, the record also names the part of
# the locked work in progress ('part') and the seconds each finished part took
# ('parts'), in this order. A record with only holder and started_at (written
# before this change, or before the first part) reads as before.
CONTINUES_LOCK_PARTS = ('list_store', 'read_predecessor', 'scan_successors',
                        'walk_chain', 'create')
_CONTINUES_LOCK_METADATA_MAX_BYTES = 256
_CONTINUES_LOCK_TIMED_MAX_BYTES = 512
# The clock that times the parts; a test replaces it with a stand-in clock.
_continues_part_clock = time.monotonic


def _continues_lock_parts(value):
    """{part: seconds} for finished parts in CONTINUES_LOCK_PARTS order, or None.

    Only known part names and finite seconds >= 0 are kept; anything else is
    doubt (None). Never carries anything but part names and seconds.
    """
    if type(value) is not dict or any(name not in CONTINUES_LOCK_PARTS for name in value):
        return None
    parts = {}
    for name in CONTINUES_LOCK_PARTS:
        if name not in value:
            continue
        seconds = value[name]
        if (type(seconds) not in (int, float) or not math.isfinite(seconds) or
                seconds < 0):
            return None
        parts[name] = seconds
    return parts
# The continues lock fd and start time of the lock this thread currently holds,
# so check_continues can name its Task in the metadata without a caller change.
_CONTINUES_LOCK_STATE = threading.local()
_CONTINUES_STATE_FIELDS = ('store', 'fd', 'started_at', 'holder', 'part',
                           'part_since', 'parts')
# Security review v93 F1: the stores whose continues lock this thread holds
# shared (continues_read_lock). Only a thread holding that lock, shared or
# exclusive, may create or replace the links summary.
_CONTINUES_READ_STATE = threading.local()
CHAIN_LOCK_SUFFIX = '.chain.lock'
LINEAGE_LOCK_TIMEOUT_SECONDS = 10.0
ASSIGNMENTS_MAX_BYTES = 256 * 1024
MAX_ASSIGNMENTS = 128
MAX_ASSIGNMENT_AUDIT = 16
ASSIGNMENT_EXPIRY_MAX_SECONDS = 900
_ASSIGNMENTS_FIELDS = frozenset(('schema_version', 'assignments', 'record_sha256'))
_ASSIGNMENT_FIELDS = frozenset((
    'assignment_id', 'event', 'worker', 'd6_task_id', 'common_dir', 'd6_root',
    'source_sha', 'pm_session_id', 'task_id', 'owner_assignment_ref', 'assigned_at',
    'expires_at', 'dispatch', 'state', 'claim', 'audit',
))
_ASSIGNMENT_DISPATCH_FIELDS = frozenset(('decision', 'reason_code', 'policy_sha256'))
_ASSIGNMENT_CLAIM_FIELDS = frozenset(('session_id', 'claimed_at', 'account_dir_label'))
_ASSIGNMENT_AUDIT_FIELDS = frozenset((
    'action', 'decision', 'reason_code', 'policy_sha256', 'at',
))
_UTC_SECONDS = '%Y-%m-%dT%H:%M:%SZ'


def _valid_utc_seconds(value):
    if type(value) is not str:
        return False
    try:
        return datetime.strptime(value, _UTC_SECONDS).strftime(_UTC_SECONDS) == value
    except ValueError:
        return False


def _valid_github_comment_url_shape(value):
    if type(value) is not str or len(value) > 2048:
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == 'https' and parsed.netloc == 'github.com' and
                parsed.username is None and parsed.password is None and
                parsed.port is None and not parsed.query and
                (re.fullmatch(
                    r'/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}/issues/[1-9][0-9]*/comments/[1-9][0-9]*',
                    parsed.path) is not None and not parsed.fragment or
                 re.fullmatch(
                    r'/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}/issues/[1-9][0-9]*',
                    parsed.path) is not None and
                 re.fullmatch(r'issuecomment-[1-9][0-9]*', parsed.fragment) is not None))
    except ValueError:
        return False


def _utc_seconds(value):
    return datetime.strptime(value, _UTC_SECONDS).replace(tzinfo=timezone.utc)


def _plain_absolute_path(value):
    return (type(value) is str and 1 < len(value) <= 1024 and value.startswith('/') and
            os.path.normpath(value) == value and
            not any(ord(char) < 0x20 or ord(char) == 0x7f for char in value))


def _reason_code(value):
    return type(value) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', value) is not None


def _policy_digest(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _validate_assignment_audit(entry):
    if (type(entry) is not dict or set(entry) != _ASSIGNMENT_AUDIT_FIELDS or
            entry['action'] not in ('ASSIGN', 'CLAIM') or
            entry['decision'] not in ('ALLOWED', 'BLOCKED') or
            not _reason_code(entry['reason_code']) or
            (entry['policy_sha256'] is not None and
             not _policy_digest(entry['policy_sha256'])) or
            not _valid_utc_seconds(entry['at'])):
        _fail('ASSIGNMENTS_INVALID')
    return entry


def _validate_assignment(item):
    if type(item) is not dict or set(item) != _ASSIGNMENT_FIELDS:
        _fail('ASSIGNMENTS_INVALID')
    dispatch = item['dispatch']
    claim = item['claim']
    ref = item['owner_assignment_ref']
    audit = item['audit']
    if (not _safe_identifier(item['assignment_id'], TASK_ID) or
            item['event'] != 'ASSIGNED' or
            type(item['worker']) is not str or
            re.fullmatch(r'[a-z][a-z0-9-]{0,63}', item['worker']) is None or
            not _safe_identifier(item['d6_task_id'], D6_TASK_ID) or
            not _plain_absolute_path(item['common_dir']) or
            not item['common_dir'].endswith('/.git') or
            not _plain_absolute_path(item['d6_root']) or
            type(item['source_sha']) is not str or
            re.fullmatch(r'[0-9a-f]{40}', item['source_sha']) is None or
            not _safe_identifier(item['pm_session_id'], SESSION_ID) or
            (item['task_id'] is not None and not _safe_identifier(item['task_id'], TASK_ID)) or
            (ref is not None and (type(ref) is not str or not 0 < len(ref) <= 512 or
                                  any(ord(char) <= 0x20 or ord(char) >= 0x7f
                                      for char in ref))) or
            not _valid_utc_seconds(item['assigned_at']) or
            not _valid_utc_seconds(item['expires_at']) or
            not 0 < (_utc_seconds(item['expires_at']) -
                     _utc_seconds(item['assigned_at'])).total_seconds()
            <= ASSIGNMENT_EXPIRY_MAX_SECONDS or
            type(dispatch) is not dict or set(dispatch) != _ASSIGNMENT_DISPATCH_FIELDS or
            dispatch['decision'] != 'ALLOWED' or
            not _reason_code(dispatch['reason_code']) or
            not _policy_digest(dispatch['policy_sha256']) or
            item['state'] not in ('ASSIGNED', 'CLAIMED', 'EXPIRED') or
            (item['state'] == 'CLAIMED') != (claim is not None) or
            type(audit) is not list or not 0 < len(audit) <= MAX_ASSIGNMENT_AUDIT):
        _fail('ASSIGNMENTS_INVALID')
    for entry in audit:
        _validate_assignment_audit(entry)
    if claim is not None and (
            type(claim) is not dict or set(claim) != _ASSIGNMENT_CLAIM_FIELDS or
            not _safe_identifier(claim['session_id'], PM_NATIVE_SESSION_ID) or
            type(claim['account_dir_label']) is not str or
            re.fullmatch(r'[0-9a-f]{16}', claim['account_dir_label']) is None or
            not _valid_utc_seconds(claim['claimed_at']) or
            _utc_seconds(claim['claimed_at']) >= _utc_seconds(item['expires_at'])):
        _fail('ASSIGNMENTS_INVALID')
    return item


def _validate_assignments(record):
    if (type(record) is not dict or set(record) != _ASSIGNMENTS_FIELDS or
            type(record['schema_version']) is not int or
            record['schema_version'] != ASSIGNMENTS_SCHEMA_VERSION or
            type(record['assignments']) is not list or
            len(record['assignments']) > MAX_ASSIGNMENTS):
        _fail('ASSIGNMENTS_INVALID')
    seen = set()
    for item in record['assignments']:
        _validate_assignment(item)
        if item['assignment_id'] in seen:
            _fail('ASSIGNMENTS_INVALID')
        seen.add(item['assignment_id'])
    if record['record_sha256'] != _digest(record):
        _fail('ASSIGNMENTS_INVALID')
    return record


def _refusal_place():
    """Return the store source position (file:function:line) of a _fail() call."""
    frame = inspect.currentframe()
    try:
        caller = frame.f_back if frame is not None else None
        if caller is not None and caller.f_code.co_name == '_fail':
            caller = caller.f_back
        if caller is None:
            return None
        return f'{Path(caller.f_code.co_filename).name}:{caller.f_code.co_name}:{caller.f_lineno}'
    finally:
        del frame


def _fail(code='TASK_STORE_INVALID', *, holder_task_id=None):
    safe_code = code if (type(code) is str and
                         re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', code)) else 'TASK_STORE_INVALID'
    if safe_code == 'TASK_STORE_BUSY':
        category = 'BUSY'
    elif safe_code == 'TASK_STORE_CONFLICT':
        category = 'CONFLICT'
    elif safe_code.endswith('UNAVAILABLE'):
        category = 'UNAVAILABLE'
    else:
        category = 'INVALID'
    # #2532: the fixed code is shown (it is a validated constant, never data);
    # other details stay omitted.
    message = f'task store unavailable: {safe_code}; details omitted'
    if safe_code == 'TASK_D6_ALREADY_BOUND' and _safe_identifier(holder_task_id, TASK_ID):
        message = f'{safe_code}: D6 is held by Task {holder_task_id}'
    error = LLMToolError(message)
    error.task_store_code = category
    error.task_store_error_code = safe_code
    if safe_code == 'TASK_STORE_INVALID':
        error.task_store_refusal_place = _refusal_place()
    raise error from None


def _audit_entry_text(entry):
    return json.dumps(entry, ensure_ascii=True, sort_keys=True, separators=(',', ':'),
                      allow_nan=False)


def _check_audit_append_only(stored, proposed):
    """#1019 A11 row 41, design section 3.5 part 2: the dispatch audit is append-only.

    proposed must be the stored audit, every entry unchanged and in order,
    followed by zero or more new entries. Any rewrite, reorder, removal or
    trim is refused with AUDIT_NOT_APPEND_ONLY; entries compare as canonical
    JSON, so a retyped value (1 for True) is a change too."""
    if (type(stored) is not list or type(proposed) is not list or
            len(proposed) < len(stored)):
        _fail(AUDIT_NOT_APPEND_ONLY)
    try:
        unchanged = all(_audit_entry_text(before) == _audit_entry_text(after)
                        for before, after in zip(stored, proposed))
    except (TypeError, ValueError):
        unchanged = False
    if not unchanged:
        _fail(AUDIT_NOT_APPEND_ONLY)


_REPORTED_TEXT_DISALLOWED_ASCII = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def _valid_reported_text(value, limit):
    if type(value) is not str or not value.strip():
        return False
    if value.isascii():
        if len(value) > limit or _REPORTED_TEXT_DISALLOWED_ASCII.search(value) is not None:
            return False
        return not _emitted_sensitive(value)
    try:
        if len(value.encode('utf-8')) > limit:
            return False
    except UnicodeError:
        return False
    return (not any((ord(char) < 32 and char not in '\t\n\r') or
                    127 <= ord(char) <= 159 or
                    unicodedata.category(char) == 'Cf' for char in value) and
            not _emitted_sensitive(value))


def _is_contention_error(error):
    return error.errno in _TASK_STORE_CONTENTION_ERRNOS


def _validate_usage(value):
    fields = set(value) if type(value) is dict else set()
    if (type(value) is not dict or not _USAGE_FIELDS.issubset(fields) or
            not fields.issubset(_USAGE_FIELDS | _OPTIONAL_USAGE_FIELDS)):
        raise ValueError('invalid usage fields')
    for name in _OPTIONAL_USAGE_FIELDS & fields:
        if name == 'served_model':
            if (type(value[name]) is not str or
                    _SERVED_MODEL.fullmatch(value[name]) is None):
                raise ValueError('invalid served model')
            continue
        if type(value[name]) is not int or value[name] < 0:
            raise ValueError('invalid optional usage count')
    validate_provider_usage({name: value[name] for name in _USAGE_FIELDS})


# The Gateway's BUDGET_EXCEEDED reasons, exactly as its contract lists them
# (tools/api-agent-gateway/README.md and that package's contract.py). The
# TaskStore exception is this list only: a new or lookalike reason, or any
# other unavailable error code, still refuses usage (#2812).
_GW_AGENT_BUDGET_REASONS = frozenset((
    'TURN_BUDGET_EXCEEDED',
    'INPUT_TOKEN_BUDGET_EXCEEDED',
    'OUTPUT_TOKEN_BUDGET_EXCEEDED',
    'OUTPUT_TRUNCATED',
    'WALL_TIME_EXCEEDED',
    'SENT_BYTES_EXCEEDED',
    'TOOL_RESULT_BYTES_EXCEEDED',
    'CONTEXT_EXHAUSTED',
))


def _gw_agent_budget_usage_allowed(developer, usage):
    """#2812: only a listed gw-agent budget result may keep usage.

    The record's fixed budget error code must name one of the Gateway's
    BUDGET_EXCEEDED reasons, and its execution must report that the usage came
    from the provider. Any other unavailable record, route, error code or
    usage source refuses usage.
    """
    if usage is None:
        return False
    budget_code = 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED'
    error_code = developer.get('error_code')
    reason = (error_code[len(budget_code) + 1:]
              if type(error_code) is str and error_code.startswith(budget_code + '_')
              else None)
    execution = developer.get('execution')
    return (developer.get('provider_profile') == 'gw-agent' and
            reason in _GW_AGENT_BUDGET_REASONS and
            type(execution) is dict and
            execution.get('status') == 'UNKNOWN' and
            execution.get('usage_source') == 'CLI_REPORTED')


class TaskStoreConflict(LLMToolError):
    """A compare-and-update precondition lost to another task writer."""

    def __init__(self, message='developer assignment already exists; duplicate dispatch refused'):
        super().__init__(message)
        self.task_store_code = 'CONFLICT'
        self.task_store_error_code = 'TASK_STORE_CONFLICT'


class _TaskNotFound(LLMToolError):
    """No record exists for this Task ID; any other read failure is not this."""


class _D6ClaimRequired(LLMToolError):
    """A commit would gain a live D6 that the binding lock has not cleared."""

    def __init__(self, claims):
        super().__init__('D6 claim needs the binding lock')
        self.claims = frozenset(claims)


def new_id():
    return uuid.uuid4().hex


def default_root():
    return Path.home() / '.local' / 'state' / 'llmtool' / 'tasks'


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8') + b'\n'


def _digest(record):
    value = {key: item for key, item in record.items() if key != 'record_sha256'}
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _d6_digest(executor_task_id):
    return hashlib.sha256(executor_task_id.encode('utf-8')).hexdigest()


def _safe_identifier(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _completion_timestamp(value):
    if type(value) is not str:
        _fail('COMPLETION_EVENT_INVALID')
    try:
        stamp = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        _fail('COMPLETION_EVENT_INVALID')
    if stamp.strftime('%Y-%m-%dT%H:%M:%SZ') != value:
        _fail('COMPLETION_EVENT_INVALID')
    return stamp


def _validate_completion_events(record):
    events = record['completion_events']
    if (record['schema_version'] != 2 or type(events) is not list or
            len(events) > MAX_COMPLETION_EVENTS):
        _fail('COMPLETION_EVENT_INVALID')
    ids, sequences, last_sequence = set(), set(), {}
    for event in events:
        github_fields = (set(event) & _GITHUB_EVENT_FIELDS) if type(event) is dict else set()
        is_valid_shape = (
            set(event) == _COMPLETION_EVENT_FIELDS or
            (set(event) == _COMPLETION_EVENT_FIELDS | _GITHUB_EVENT_FIELDS and
             event.get('source') == 'GITHUB') or
            (set(event) - _REVIEWER_EVENT_OPTIONAL_FIELDS == _COMPLETION_EVENT_FIELDS and
             event.get('source') == 'REVIEWER')
        ) if type(event) is dict else False
        if (type(event) is not dict or
                not is_valid_shape or
                ('review_text_sha256' in event and
                 not _hex64(event['review_text_sha256'])) or
                not review_classify.valid_recorded_kind(event) or
                not _safe_identifier(event['event_id'], TASK_ID) or
                event['event_id'] in ids or
                event['task_id'] != record['task_id'] or
                event['run_id'] != record['run_id'] or
                event['pm_session_id'] != record['pm_session_id'] or
                type(event['session_id']) is not str or
                re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:_-]{0,127}',
                             event['session_id']) is None or
                type(event['source']) is not str or
                event['source'] not in _COMPLETION_SOURCES or
                type(event['source_sha']) is not str or
                re.fullmatch(r'[0-9a-f]{40}', event['source_sha']) is None or
                type(event['sequence']) is not int or
                not 0 <= event['sequence'] <= 10**9 or
                type(event['payload_sha256']) is not str or
                re.fullmatch(r'[0-9a-f]{64}', event['payload_sha256']) is None or
                event['state'] not in ('PENDING', 'PM_CONSUMED', 'ACKED')):
            _fail('COMPLETION_EVENT_INVALID')
        if github_fields and (type(event.get('issue_number')) is not int or
                not 1 <= event['issue_number'] <= 9999999 or
                (event.get('comment_id') is not None and
                 (type(event['comment_id']) is not int or event['comment_id'] <= 0)) or
                type(event.get('marker_type')) is not str or
                re.fullmatch(r'[a-z][a-z0-9_]{0,63}', event['marker_type']) is None or
                type(event.get('marker_status')) is not str or
                re.fullmatch(r'[A-Z][A-Z0-9_]{0,31}', event['marker_status']) is None or
                (event.get('merge_sha') is not None and
                 re.fullmatch(r'[0-9a-f]{40}', event['merge_sha']) is None)):
            _fail('COMPLETION_EVENT_INVALID')
        ids.add(event['event_id'])
        sequence_key = (completion_source(event['source']), event['session_id'],
                        event['sequence'])
        if sequence_key in sequences:
            _fail('COMPLETION_EVENT_INVALID')
        sequences.add(sequence_key)
        stream = (completion_source(event['source']), event['session_id'])
        if event['sequence'] <= last_sequence.get(stream, -1):
            _fail('COMPLETION_EVENT_INVALID')
        last_sequence[stream] = event['sequence']
        received_at = _completion_timestamp(event['received_at'])
        if event['state'] == 'PENDING':
            if (event['consumed_at'] is not None or
                    event['pm_decision_sha256'] is not None or
                    event['acked_at'] is not None or
                    event['dispatch_intent'] is not None):
                _fail('COMPLETION_EVENT_INVALID')
        else:
            consumed_at = _completion_timestamp(event['consumed_at'])
            if consumed_at < received_at:
                _fail('COMPLETION_EVENT_INVALID')
            if (type(event['pm_decision_sha256']) is not str or
                    re.fullmatch(r'[0-9a-f]{64}', event['pm_decision_sha256']) is None):
                _fail('COMPLETION_EVENT_INVALID')
            if event['state'] == 'ACKED':
                if _completion_timestamp(event['acked_at']) < consumed_at:
                    _fail('COMPLETION_EVENT_INVALID')
            elif event['acked_at'] is not None:
                _fail('COMPLETION_EVENT_INVALID')
        intent = event['dispatch_intent']
        if intent is not None:
            if (type(intent) is not dict or set(intent) != _COMPLETION_INTENT_FIELDS or
                    not _safe_identifier(intent['intent_id'], TASK_ID) or
                    type(intent['intent_sha256']) is not str or
                    re.fullmatch(r'[0-9a-f]{64}', intent['intent_sha256']) is None or
                    intent['state'] not in ('UNKNOWN', 'CONFIRMED')):
                _fail('COMPLETION_EVENT_INVALID')
            persisted_at = _completion_timestamp(intent['persisted_at'])
            if persisted_at < consumed_at:
                _fail('COMPLETION_EVENT_INVALID')
            if intent['state'] == 'UNKNOWN':
                if (intent['receipt_sha256'] is not None or
                        intent['confirmed_at'] is not None):
                    _fail('COMPLETION_EVENT_INVALID')
            else:
                if (type(intent['receipt_sha256']) is not str or
                        re.fullmatch(r'[0-9a-f]{64}', intent['receipt_sha256']) is None):
                    _fail('COMPLETION_EVENT_INVALID')
                if _completion_timestamp(intent['confirmed_at']) < persisted_at:
                    _fail('COMPLETION_EVENT_INVALID')
        if (event['state'] == 'ACKED' and intent is not None and
                intent['state'] != 'CONFIRMED'):
            _fail('COMPLETION_EVENT_INVALID')
        if (event['state'] == 'ACKED' and intent is not None and
                _completion_timestamp(event['acked_at']) <
                _completion_timestamp(intent['confirmed_at'])):
            _fail('COMPLETION_EVENT_INVALID')


def _validate_completion_tombstones(record):
    tombstones = record.get('completion_event_tombstones', [])
    if (type(tombstones) is not list or len(tombstones) > MAX_COMPLETION_TOMBSTONES or
            ('completion_event_tombstones' in record and not tombstones)):
        _fail('COMPLETION_EVENT_INVALID')
    live = {event['event_id'] for event in record['completion_events']}
    positions = {(completion_source(event['source']), event['session_id'], event['sequence'])
                 for event in record['completion_events']}
    for tombstone in tombstones:
        if (type(tombstone) is not dict or
                set(tombstone) - frozenset(('review_text_sha256',)) !=
                _COMPLETION_TOMBSTONE_FIELDS or
                ('review_text_sha256' in tombstone and
                 (tombstone['source'] != 'REVIEWER' or
                  not _hex64(tombstone['review_text_sha256']))) or
                not _safe_identifier(tombstone['event_id'], TASK_ID) or
                tombstone['event_id'] in live or
                tombstone['source'] not in _COMPLETION_SOURCES or
                type(tombstone['session_id']) is not str or
                re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:_-]{0,127}',
                             tombstone['session_id']) is None or
                type(tombstone['sequence']) is not int or
                not 0 <= tombstone['sequence'] <= 10**9):
            _fail('COMPLETION_EVENT_INVALID')
        _completion_timestamp(tombstone['acked_at'])
        position = (completion_source(tombstone['source']), tombstone['session_id'],
                    tombstone['sequence'])
        if position in positions:
            _fail('COMPLETION_EVENT_INVALID')
        live.add(tombstone['event_id'])
        positions.add(position)


def _verified_earlier_pm_sessions(record):
    """Earlier PM session keys of a verified adoption chain, else an empty set.

    Verified: a non-empty list whose entries each continue from the previous
    entry's new session, the last ending at the record's current session.
    """
    adoptions = record.get('pm_session_adoptions')
    if (type(adoptions) is not list or not adoptions or
            any(type(item) is not dict or
                type(item.get('old_session_key')) is not str or
                type(item.get('new_session_key')) is not str for item in adoptions)):
        return frozenset()
    for previous, item in zip(adoptions, adoptions[1:]):
        if item['old_session_key'] != previous['new_session_key']:
            return frozenset()
    if adoptions[-1]['new_session_key'] != record.get('pm_session_id'):
        return frozenset()
    return frozenset(item['old_session_key'] for item in adoptions)


def _validate_remote_test_receipts(record):
    receipts = record.get('remote_test_receipts', [])
    if type(receipts) is not list or len(receipts) > 32:
        _fail('REMOTE_TEST_RECEIPT_INVALID')
    # A receipt stays bound to the PM session that ran the test; after adoption
    # that session is accepted only through the record's verified chain.
    earlier_sessions = _verified_earlier_pm_sessions(record)
    for receipt in receipts:
        if (type(receipt) is not dict or set(receipt) not in _REMOTE_TEST_RECEIPT_SHAPES or
                not _valid_remote_test_host_fields(receipt) or
                ('module_results' in receipt and
                 not _valid_remote_test_module_results(receipt['module_results'])) or
                ('actions' in receipt and
                 (not _valid_remote_test_actions(receipt['actions']) or
                  receipt.get('remote_log_path') is not None)) or
                ('failure_excerpt' in receipt and
                 (receipt.get('result') == 'PASS' or
                  not _valid_remote_test_failure_excerpt(
                      receipt['failure_excerpt']))) or
                receipt.get('result') not in ('PASS', 'FAIL', 'TIMEOUT', 'SHA_MISMATCH',
                                              'ADMISSION_DENIED', 'UNAVAILABLE', 'UNKNOWN') or
                type(receipt.get('exit_code')) not in (int, type(None)) or
                (receipt.get('exit_code') is not None and
                 not -127 <= receipt['exit_code'] <= 255) or
                receipt.get('task_id') != record.get('task_id') or
                receipt.get('run_id') != record.get('run_id') or
                type(receipt.get('executor_task')) is not str or
                re.fullmatch(r'[a-z0-9][a-z0-9-]{0,95}', receipt['executor_task']) is None or
                (receipt.get('pm_session') != record.get('pm_session_id') and
                 (type(receipt.get('pm_session')) is not str or
                  receipt['pm_session'] not in earlier_sessions)) or
                type(receipt.get('modules')) is not list or
                not receipt['modules'] or
                any(type(item) is not str or
                    re.fullmatch(r'test_[a-z0-9_]{1,80}', item) is None
                    for item in receipt['modules']) or
                receipt['modules'] != sorted(set(receipt['modules'])) or
                type(receipt.get('identity')) is not dict or
                set(receipt['identity']) != {'uid'} or
                (receipt['identity']['uid'] is not None and
                 (type(receipt['identity']['uid']) is not int or
                  receipt['identity']['uid'] < 0)) or
                any(type(receipt.get(field)) is not str or
                    re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', receipt[field]) is None
                    for field in ('started_at', 'ended_at')) or
                type(receipt.get('elapsed_s')) not in (int, float) or
                not math.isfinite(receipt['elapsed_s']) or receipt['elapsed_s'] < 0 or
                type(receipt.get('ran_total')) is not int or receipt['ran_total'] < 0 or
                type(receipt.get('final')) is not list or
                any(type(item) is not str or len(item) > 512 for item in receipt['final']) or
                type(receipt.get('failures')) is not list or len(receipt['failures']) > 10 or
                any(item not in receipt['modules'] for item in receipt['failures']) or
                type(receipt.get('log_bytes')) is not int or
                not 0 <= receipt['log_bytes'] <= 20_000_000 or
                type(receipt.get('log_sha256')) is not str or
                re.fullmatch(r'[0-9a-f]{64}', receipt['log_sha256']) is None or
                not is_valid_remote_log_path(receipt.get('remote_log_path')) or
                type(receipt.get('command_digest')) is not str or
                re.fullmatch(r'[0-9a-f]{64}', receipt['command_digest']) is None or
                type(receipt.get('receipt_digest')) is not str or
                re.fullmatch(r'[0-9a-f]{64}', receipt['receipt_digest']) is None):
            _fail('REMOTE_TEST_RECEIPT_INVALID')
        for field in ('source_sha', 'fetch_head', 'tree'):
            if receipt[field] is not None and (type(receipt[field]) is not str or
                    re.fullmatch(r'[0-9a-f]{40}', receipt[field]) is None):
                _fail('REMOTE_TEST_RECEIPT_INVALID')
        digest_input = dict(receipt)
        claimed = digest_input.pop('receipt_digest')
        digest = hashlib.sha256(_json_bytes(digest_input)).hexdigest()
        if claimed != digest:
            _fail('REMOTE_TEST_RECEIPT_INVALID')
        if (receipt['result'] == 'PASS' and
                (receipt['exit_code'] != 0 or receipt['fetch_head'] != receipt['source_sha'] or
                 type(receipt['identity'].get('uid')) is not int or receipt['identity']['uid'] == 0 or
                 receipt['ran_total'] <= 0 or receipt['failures'] or
                 receipt['tree'] is None or len(receipt['final']) < len(receipt['modules']) or
                 any(not (line.endswith('OK') or
                          re.fullmatch(r'OK \(skipped=[1-9][0-9]{0,5}\)', line))
                     for line in receipt['final'])) or
                (receipt['result'] == 'SHA_MISMATCH' and
                 receipt['fetch_head'] == receipt['source_sha'])):
            _fail('REMOTE_TEST_RECEIPT_INVALID')


def _validate_remote_test_outcomes(record):
    outcomes = record.get('remote_test_outcomes', [])
    if type(outcomes) is not list or len(outcomes) > MAX_REMOTE_TEST_OUTCOMES:
        _fail('REMOTE_TEST_OUTCOME_INVALID')
    for outcome in outcomes:
        if (not _valid_remote_test_outcome_shape(outcome) or
                outcome.get('result') not in ('ADMISSION_DENIED', 'TIMEOUT', 'UNAVAILABLE', 'UNKNOWN') or
                type(outcome.get('code')) is not str or
                re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', outcome['code']) is None or
                (outcome.get('executor_task') is not None and
                 (type(outcome['executor_task']) is not str or
                  D6_TASK_ID.fullmatch(outcome['executor_task']) is None)) or
                (outcome.get('sha') is not None and
                 (type(outcome['sha']) is not str or
                  re.fullmatch(r'[0-9a-f]{40}', outcome['sha']) is None)) or
                type(outcome.get('modules')) is not list or len(outcome['modules']) > 32 or
                any(type(module) is not str or
                    re.fullmatch(r'test_[a-z0-9_]{1,80}', module) is None
                    for module in outcome['modules']) or
                outcome['modules'] != sorted(set(outcome['modules'])) or
                type(outcome.get('at')) is not str or
                re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?Z', outcome['at']) is None):
            _fail('REMOTE_TEST_OUTCOME_INVALID')


def _valid_remote_test_dispatch_entry(entry):
    if type(entry) is not dict or set(entry) != _REMOTE_TEST_DISPATCH_FIELDS:
        return False
    nonce = entry.get('nonce')
    if type(nonce) is not str or re.fullmatch(r'[0-9a-f]{32}', nonce) is None:
        return False
    sha = entry.get('sha')
    if type(sha) is not str or re.fullmatch(r'[0-9a-f]{40}', sha) is None:
        return False
    executor_task = entry.get('executor_task')
    if type(executor_task) is not str or D6_TASK_ID.fullmatch(executor_task) is None:
        return False
    modules = entry.get('modules')
    if (type(modules) is not list or not modules or
            any(type(m) is not str or re.fullmatch(r'test_[a-z0-9_]{1,80}', m) is None for m in modules) or
            modules != sorted(set(modules))):
        return False
    dispatched_at = entry.get('dispatched_at')
    if (type(dispatched_at) is not str or
            re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?Z', dispatched_at) is None):
        return False
    state = entry.get('state')
    if state not in _REMOTE_TEST_DISPATCH_STATES:
        return False
    run_id = entry.get('run_id')
    if run_id is not None:
        if (type(run_id) is not int or isinstance(run_id, bool) or
                not 1 <= run_id <= _REMOTE_TEST_DISPATCH_RUN_ID_MAX):
            return False
    elif state in ('RUN_FOUND', 'RECORDED'):
        return False
    return True


def _validate_remote_test_dispatches(record):
    dispatches = record.get('remote_test_dispatches', [])
    if type(dispatches) is not list or len(dispatches) > MAX_REMOTE_TEST_DISPATCHES:
        _fail('REMOTE_TEST_DISPATCH_INVALID')
    seen_nonces = set()
    for item in dispatches:
        if not _valid_remote_test_dispatch_entry(item) or item['nonce'] in seen_nonces:
            _fail('REMOTE_TEST_DISPATCH_INVALID')
        seen_nonces.add(item['nonce'])


def _valid_publish_operation(item):
    """Return whether item is one publish operation record of the fixed fields."""
    if type(item) is not dict or set(item) != _PUBLISH_OPERATION_FIELDS:
        return False
    for value in item.values():
        if value is None or type(value) in (int, bool):
            continue
        if type(value) is not str:
            return False
        if len(value.encode('utf-8', 'surrogatepass')) > _PUBLISH_OPERATION_VALUE_BYTES:
            return False
    return True


def _validate_publish_operations(record):
    operations = record.get('publish_operations')
    if (type(operations) is not list or len(operations) > MAX_PUBLISH_OPERATIONS or
            any(not _valid_publish_operation(item) for item in operations)):
        _fail('TASK_PUBLISH_OPERATION_INVALID')


def _completion_docs_paths(result):
    """Return the paths a completion docs-only test is checked against (#1169).

    Same rule as _attributed_paths in task_submission_cli.py: the Developer-
    attributed developer_changed_paths when that key is present, else
    changed_paths. Files that only a clean main merge brought in stay in
    changed_paths and are not Developer changes. _validate calls this for
    every completion record it checks. A present developer_changed_paths
    must be a non-empty list of unique, non-empty strings, and changed_paths
    must then be a list; anything else fails. Its entries need not appear
    in changed_paths: Developer attribution (#1177) can name paths outside
    the net diff, such as a rename-conflict source or a file added and
    later deleted.
    """
    if 'developer_changed_paths' not in result:
        return result.get('changed_paths', [])
    paths = result['developer_changed_paths']
    if (type(paths) is not list or not paths or
            any(type(path) is not str or not path for path in paths) or
            len(set(paths)) != len(paths) or
            type(result.get('changed_paths')) is not list):
        _fail()
    return paths


def _known_review_failure_reason(value):
    """Return whether ``value`` is one fixed unusable-review reason name."""
    # Imported here, like worker_dispatch: the store must not load the
    # dispatcher at import time. The dispatcher owns the one fixed set.
    from .review_dispatch import REVIEW_FAILURE_REASONS
    return type(value) is str and value in REVIEW_FAILURE_REASONS


def _known_bind_failure_reason(value):
    from .review_dispatch import REVIEWER_BIND_FAILURE_REASONS
    return type(value) is str and value in REVIEWER_BIND_FAILURE_REASONS


def _known_review_unknown_reason(value):
    """Return whether ``value`` is one fixed unknown-claim reason name."""
    from .review_dispatch import UNKNOWN_CLAIM_REASONS
    return type(value) is str and value in UNKNOWN_CLAIM_REASONS


def _known_arbiter_session_status(value):
    """Return whether ``value`` is one fixed arbiter UNKNOWN session status."""
    from .review_dispatch import ARBITER_UNKNOWN_SESSION_STATUSES
    return type(value) is str and value in ARBITER_UNKNOWN_SESSION_STATUSES


_REVIEW_EXIT_FACT_KEYS = frozenset(('exit_code', 'session_seen', 'elapsed_seconds'))


def _valid_review_exit_facts(facts):
    """#3253: exactly an exit code, a session-seen flag and whole elapsed seconds.

    Facts only; the shape has no place for output text.
    """
    if type(facts) is not dict or set(facts) != _REVIEW_EXIT_FACT_KEYS:
        return False
    code = facts['exit_code']
    seconds = facts['elapsed_seconds']
    return (type(code) is int and -255 <= code <= 255 and
            type(facts['session_seen']) is bool and
            type(seconds) is int and 0 <= seconds <= 604800)


_BINDING_MISMATCH_KEY_NAMES = frozenset(('task_id', 'run_id', 'head'))


def _valid_binding_mismatch_keys(item):
    """Return whether a review claim's binding_mismatch_keys field is allowed.

    Only an UNKNOWN claim refused with VERDICT_BINDING_MISMATCH may carry it,
    as a non-empty list of distinct JSON key names. It never holds a value.
    """
    keys = item.get('binding_mismatch_keys')
    return (item.get('state') == 'UNKNOWN' and
            item.get('failure_reason') == 'VERDICT_BINDING_MISMATCH' and
            type(keys) is list and bool(keys) and
            all(type(key) is str and key in _BINDING_MISMATCH_KEY_NAMES
                for key in keys) and
            len(set(keys)) == len(keys))


# #5190: why the text of a formal or security review was withheld. The entry
# holds a fixed kind and, for a sensitive pattern, rule names and line numbers
# only; it has no place for the refused text, its length or its digest.
WITHHELD_SENSITIVE_PATTERN = 'SENSITIVE_PATTERN'
WITHHELD_CONTROL_CHARACTER = 'CONTROL_CHARACTER'
WITHHELD_TEXT_TOO_LARGE = 'TEXT_TOO_LARGE'
WITHHELD_TEXT_EMPTY = 'TEXT_EMPTY'
WITHHELD_TEXT_INVALID = 'TEXT_INVALID'
WITHHELD_UNKNOWN = 'UNKNOWN'
_WITHHELD_PLAIN_KINDS = frozenset((
    WITHHELD_CONTROL_CHARACTER, WITHHELD_TEXT_TOO_LARGE, WITHHELD_TEXT_EMPTY,
    WITHHELD_TEXT_INVALID, WITHHELD_UNKNOWN))
# The rule names high_debug._screen_hits gives. They are listed here so that a
# stored claim stays valid when that module drops a rule.
WITHHELD_RULES = frozenset((
    'private_key', 'cloud_key', 'provider_key', 'git_host_key', 'chat_key',
    'auth_scheme', 'keyword_assign', 'unclassified', 'jwt', 'url_userinfo'))
WITHHELD_PLACE_LIMIT = 32
# A review text has at most 65536 bytes, so it has at most that many lines.
_WITHHELD_MAX_LINE = 65536


def valid_withheld_cause(entry):
    """#5190: whether ``entry`` is one exact, text-free withheld-review cause.

    A sensitive pattern holds ``places`` (at most WITHHELD_PLACE_LIMIT pairs of
    rule name and line) and ``total``, the count before that limit. No places
    with total 0 says that the pattern was refused but no place was found.
    """
    if type(entry) is not dict or type(entry.get('kind')) is not str:
        return False
    if entry['kind'] in _WITHHELD_PLAIN_KINDS:
        return set(entry) == {'kind'}
    if (entry['kind'] != WITHHELD_SENSITIVE_PATTERN or
            set(entry) != {'kind', 'places', 'total'}):
        return False
    places, total = entry['places'], entry['total']
    return (type(places) is list and type(total) is int and
            0 <= total <= len(WITHHELD_RULES) * _WITHHELD_MAX_LINE and
            len(places) == min(total, WITHHELD_PLACE_LIMIT) and
            all(type(place) is list and len(place) == 2 and
                type(place[0]) is str and place[0] in WITHHELD_RULES and
                type(place[1]) is int and 1 <= place[1] <= _WITHHELD_MAX_LINE
                for place in places))


def _valid_review_withheld_cause(item):
    """#5190: only a COMPLETED formal or security claim, BLOCKED with empty text.

    A COMPLETED claim never changes again, so the entry can only be written
    together with its result and stays as written.
    """
    result = item.get('review_result')
    return (item.get('state') == 'COMPLETED' and
            review_classify.classify_item_kind(item) in (
                review_classify.KIND_FORMAL, review_classify.KIND_SECURITY) and
            type(result) is dict and result.get('review_text') == '' and
            review_classify.classify_stored_verdict(item) == review_classify.WORD_BLOCKED and
            valid_withheld_cause(item['withheld_cause']))


def _valid_review_comment_result(record, item):
    """#2970: only a DISPATCHED formal non-Codex claim holds its own FAIL comment."""
    result = item.get('comment_result')
    binding = record.get('task_binding')
    if (item.get('state') != 'DISPATCHED' or review_classify.has_purpose(item) or
            review_classify.names_security(item) or
            item.get('account_mode') == 'CODEX_CLI' or
            type(result) is not dict or set(result) != _REVIEW_COMMENT_RESULT_FIELDS or
            type(binding) is not dict):
        return False
    text = result['review_text']
    return (result['task_id'] == record.get('task_id') and
            result['run_id'] == record.get('run_id') and
            result['contract_digest'] == binding.get('contract_digest') and
            result['head'] == item.get('head_sha') and
            review_classify.classify_result_word(result, review_classify.PLACE_COMMENT_RESULT) !=
            review_classify.UNKNOWN and
            type(text) is str and bool(text) and
            len(text.encode('utf-8', 'replace')) <= 65536 and
            type(result['comment_id']) is int and result['comment_id'] >= 0 and
            type(result['event_id']) is str and
            re.fullmatch(r'[0-9a-f]{32}', result['event_id']) is not None and
            _valid_utc_seconds(result['recorded_at']))


def _review_comment_result_transition(current, before, after):
    """#2970: whether one claim change only sets or drops its stored FAIL comment.

    Dropping is always allowed. Setting or replacing needs the REVIEWER
    completion event recorded for this head, version and comment, holding the
    digest of exactly this text; nothing else may change.
    """
    if (type(before) is not dict or type(after) is not dict or
            review_classify.has_purpose(before) or review_classify.has_purpose(after) or
            before.get('state') != 'DISPATCHED' or after.get('state') != 'DISPATCHED' or
            review_classify.names_security(before) or
            before.get('comment_result') == after.get('comment_result') or
            ({key: value for key, value in before.items() if key != 'comment_result'} !=
             {key: value for key, value in after.items() if key != 'comment_result'})):
        return False
    if 'comment_result' not in after:
        return True
    result = after['comment_result']
    if type(result) is not dict:
        return False
    # Imported here: the store must not load the collector at import time.
    from .review_result import comment_text_recorded, verdict_event_id
    event_id = verdict_event_id(
        current.get('task_id'), current.get('run_id'), before.get('head_sha'),
        review_classify.recorded_version(before), 'REVIEW_FAIL', result.get('comment_id'))
    if result.get('event_id') != event_id:
        return False
    return comment_text_recorded(current, before.get('head_sha'), event_id,
                                 result.get('review_text'))


def _review_comment_result_changes(current, changes):
    """#2970: turn one targeted set or drop into a review_dispatch_claim change.

    The caller names one claim and its new comment_result (None drops it). Every
    other claim field comes from the record read under the task lock, never from
    the caller's copy. The claim transition and record checks still apply.
    """
    item = changes['review_comment_result']
    identity = ('executor_task', 'pr', 'version', 'head_sha')
    stored = current.get('review_dispatch_claim')
    claims = [stored] if type(stored) is dict else stored
    if (set(changes) != {'review_comment_result'} or type(item) is not dict or
            set(item) != {*identity, 'result'} or type(claims) is not list):
        _fail('REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID')
    matching = [index for index, claim in enumerate(claims)
                if type(claim) is dict and not review_classify.has_purpose(claim) and
                not review_classify.names_security(claim) and
                all(claim.get(key) == item[key] for key in identity)]
    if len(matching) != 1:
        _fail('REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID')
    index = matching[0]
    claim = {key: value for key, value in claims[index].items() if key != 'comment_result'}
    if item['result'] is not None:
        claim['comment_result'] = item['result']
    updated = list(claims)
    updated[index] = claim
    return {'review_dispatch_claim': updated}


def _valid_review_exception_file(item):
    return (type(item) in (list, tuple) and len(item) == 3 and
            type(item[0]) is str and 0 < len(item[0]) <= 1024 and
            not item[0].startswith('/') and '\x00' not in item[0] and
            type(item[1]) is str and re.fullmatch(r'[0-9a-f]{64}', item[1]) is not None and
            type(item[2]) is int and 1 <= item[2] <= 1000000)


def _validate_review_exception(item):
    evidence = item.get('evidence') if type(item) is dict else None
    files = evidence.get('files') if type(evidence) is dict else None
    if (type(item) is not dict or set(item) != _REVIEW_EXCEPTION_FIELDS or
            item.get('type') != _REVIEW_EXCEPTION_TYPE or
            not _valid_github_comment_url_shape(item.get('url')) or
            type(evidence) is not dict or
            set(evidence) != _REVIEW_EXCEPTION_EVIDENCE_FIELDS or
            evidence.get('type') != _REVIEW_EXCEPTION_TYPE or
            evidence.get('url') != item.get('url') or
            evidence.get('slot') not in _REVIEW_EXCEPTION_SLOTS or
            type(evidence.get('pr')) is not int or
            not 1 <= evidence['pr'] <= 9999999 or
            type(evidence.get('base')) is not str or
            re.fullmatch(r'[0-9a-f]{40}', evidence['base']) is None or
            type(evidence.get('head')) is not str or
            re.fullmatch(r'[0-9a-f]{40}', evidence['head']) is None or
            type(files) not in (list, tuple) or
            not 1 <= len(files) <= MAX_REVIEW_EXCEPTION_FILES or
            not all(_valid_review_exception_file(entry) for entry in files) or
            len({entry[0] for entry in files}) != len(files)):
        _fail('TASK_REVIEW_EXCEPTION_INVALID')


# #1502 WP-D (spec 3-2, 3-3, 7): a Task's place in its lineage. A Task without
# this field is the ROOT of its own lineage. kind, lineage_id and parent never
# change; state only moves forward to an end state.
_LINEAGE_FIELDS = frozenset(('lineage_id', 'kind', 'parent', 'replaces', 'state',
                             'reason', 'base_sha', 'recorded_at'))
_LINEAGE_END_STATES = ('CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL')
# Owner B (#1502, PR #1768): a split child is first written PENDING, bound to its
# split op ('split_op'); it becomes OPEN only after the ROOT PARKED commit records
# that op with the full child list ('splits'). Both keys are optional, so a
# lineage written before Owner B keeps its exact shape.
_LINEAGE_STATES = ('OPEN', 'PARKED', 'PENDING') + _LINEAGE_END_STATES
_LINEAGE_SPLIT_FIELDS = frozenset(('split_op', 'splits'))
_SPLIT_ENTRY_FIELDS = frozenset(('op_id', 'children'))
MAX_SPLIT_CHILDREN = 64
SPLIT_ACTIONS = ('RESERVE', 'COMMIT', 'FINALIZE', 'RELEASE')


def _hex32(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{32}', value) is not None


def _valid_splits(item):
    """A ROOT's committed splits: unique op ids, each with 1+ distinct children."""
    splits = item.get('splits')
    if type(splits) is not list or not 1 <= len(splits) <= MAX_SPLIT_CHILDREN:
        return False
    ops, children = set(), set()
    for entry in splits:
        if (type(entry) is not dict or set(entry) != _SPLIT_ENTRY_FIELDS or
                not _hex32(entry['op_id']) or entry['op_id'] in ops or
                type(entry['children']) is not list or not entry['children']):
            return False
        ops.add(entry['op_id'])
        for child in entry['children']:
            if not _hex32(child) or child in children or child == item.get('lineage_id'):
                return False
            children.add(child)
    return len(children) <= MAX_SPLIT_CHILDREN


def _validate_lineage(record):
    item = record.get('lineage')
    hex32 = lambda value: type(value) is str and re.fullmatch(r'[0-9a-f]{32}', value)
    if (type(item) is not dict or not _LINEAGE_FIELDS <= set(item) or
            set(item) - _LINEAGE_FIELDS - _LINEAGE_SPLIT_FIELDS or
            ('split_op' in item and not hex32(item['split_op'])) or
            ('splits' in item and not _valid_splits(item)) or
            item.get('kind') not in ('root', 'child', 'replan') or
            not hex32(item.get('lineage_id')) or item.get('state') not in _LINEAGE_STATES or
            type(item.get('replaces')) is not list or len(item['replaces']) > 3 or
            not all(hex32(value) for value in item['replaces']) or
            len(set(item['replaces'])) != len(item['replaces']) or
            record.get('task_id') in item['replaces'] or
            (item.get('reason') is not None and
             (type(item['reason']) is not str or not 1 <= len(item['reason']) <= 500)) or
            (item['state'] == 'DROPPED' and item.get('reason') is None) or
            (item.get('base_sha') is not None and
             (type(item['base_sha']) is not str or
              re.fullmatch(r'[0-9a-f]{40}', item['base_sha']) is None)) or
            not _valid_utc_seconds(item.get('recorded_at'))):
        _fail('TASK_LINEAGE_INVALID')
    if item['kind'] == 'root':
        # Only a split ROOT (never OPEN again) records committed splits.
        valid = (item['lineage_id'] == record.get('task_id') and item['parent'] is None and
                 not item['replaces'] and item['state'] != 'PENDING' and
                 'split_op' not in item and
                 ('splits' not in item or item['state'] != 'OPEN'))
    else:
        valid = (item['parent'] == item['lineage_id'] != record.get('task_id') and
                 item['state'] != 'PARKED' and 'splits' not in item and
                 ('split_op' not in item or item['kind'] == 'child') and
                 (item['state'] != 'PENDING' or 'split_op' in item) and
                 (item['kind'] != 'replan' or bool(item['replaces'])))
    if not valid:
        _fail('TASK_LINEAGE_INVALID')


def _check_lineage_transition(old, new, split_action=None):
    """Refuse a non-forward lineage write; the store calls this on every write path.

    Owner B: a PENDING split reservation is written only by RESERVE onto a Task
    without lineage, leaves PENDING only by FINALIZE (to OPEN) or RELEASE, and a
    ROOT's committed splits only grow by one op, through COMMIT.
    """
    if old is None:
        # A malformed new lineage is left to the validator (TASK_LINEAGE_INVALID).
        if type(new) is dict and (
                (new.get('state') == 'PENDING' or 'split_op' in new) !=
                (split_action == 'RESERVE') or
                ('splits' in new) != (split_action == 'COMMIT')):
            _fail('TASK_LINEAGE_TRANSITION_INVALID')
        if type(new) is not dict and split_action is not None:
            _fail('TASK_LINEAGE_TRANSITION_INVALID')
        return
    if type(new) is not dict:
        _fail('TASK_LINEAGE_TRANSITION_INVALID')
    old_splits, new_splits = old.get('splits', []), new.get('splits', [])
    grown = (type(new_splits) is list and len(new_splits) == len(old_splits) + 1 and
             new_splits[:-1] == old_splits)
    if (any(old.get(key) != new.get(key)
            for key in ('lineage_id', 'kind', 'parent', 'replaces', 'base_sha', 'split_op')) or
            old.get('state') in _LINEAGE_END_STATES or
            (old.get('state') == 'PARKED' and new.get('state') == 'OPEN') or
            new.get('state') == 'PENDING' or
            (old.get('state') == 'PENDING') != (split_action == 'FINALIZE') or
            not (grown if split_action == 'COMMIT' else new_splits == old_splits)):
        _fail('TASK_LINEAGE_TRANSITION_INVALID')


def split_op_children(root_lineage, op_id):
    """The children a ROOT lineage committed for op_id, or None (Owner B)."""
    if type(root_lineage) is not dict or type(root_lineage.get('splits')) is not list:
        return None
    for entry in root_lineage['splits']:
        if type(entry) is dict and entry.get('op_id') == op_id:
            return list(entry.get('children') or ())
    return None


def split_op_committed(root_lineage, child_id, op_id):
    """True only when the ROOT's PARKED commit bound op_id and listed child_id."""
    children = split_op_children(root_lineage, op_id)
    return children is not None and child_id in children


def record_lineage(store, task_id, lineage):
    """Write a Task's lineage; kind, lineage_id and parent are fixed once set."""
    return store.update(task_id, lineage=dict(lineage))


# #1502 WP-D D13 (section 4 items 1-12, E10): PM disputes of formal review
# findings. An entry is appended OPEN (a dispute) or DEFERRED (a Low or
# Advisory finding put off); an OPEN entry moves once to RULED, carrying the
# arbiter's ruling, or to WITHDRAWN. Nothing else changes. At most one ruling
# exists per (pr, finding_id). A ruling never replaces the formal PASS.
_REVIEW_DISPUTE_FIELDS = frozenset(('finding_id', 'pr', 'head_sha', 'review_version',
                                    'severity', 'state', 'evidence_ref', 'opened_at'))
_REVIEW_DISPUTE_OPTIONAL_FIELDS = frozenset(('ruling', 'arbiter_claim', 'history'))
_REVIEW_DISPUTE_RULING_FIELDS = frozenset(('outcome', 'head_sha', 'reviewer', 'reviewer_task',
                                           'reviewer_session', 'evidence_ref', 'ruled_at'))
_REVIEW_DISPUTE_RULING_EVIDENCE_FIELDS = frozenset((
    'path', 'finding_id', 'review_version', 'arbiter_claim_version',
    'rules_sha256', 'review_text_sha256', 'claim_sha256', 'source_kind',
    'output_sha256', 'comment_id', 'contract_digest', 'run_id',
))
_REVIEW_DISPUTE_CLAIM_DISPUTE_FIELDS = frozenset((
    'pr', 'finding_id', 'head_sha', 'review_version', 'dispute_text_sha256',
))
_REVIEW_DISPUTE_HISTORY_FIELDS = frozenset(('event', 'at', 'actor', 'head_sha', 'refs'))
_REVIEW_DISPUTE_HISTORY_EVENTS = frozenset((
    'OPENED', 'DEFERRED', 'WITHDRAWN', 'ARBITER_CLAIMED', 'ARBITER_DISPATCHED',
    'ARBITER_COMPLETED', 'ARBITER_UNKNOWN', 'ARBITER_WITHHELD', 'ARBITER_RECOVERED',
    'ARBITER_SET_ASIDE', 'RULED',
))
_REVIEW_DISPUTE_HISTORY_REF_FIELDS = frozenset((
    'reviewer_task', 'version', 'comment_id', 'claim_sha256',
    'review_text_sha256', 'output_sha256', 'source_sha',
))
_REVIEW_DISPUTE_SOURCE_KINDS = frozenset(('CODEX_JSONL', 'CLAUDE_TRANSCRIPT', 'CLAUDE_JSON'))
REVIEW_DISPUTE_STATES = ('OPEN', 'RULED', 'DEFERRED', 'WITHDRAWN')
# Severity words of formal verdict Finding lines (formal-verdict.md, #1502 4.12).
REVIEW_DISPUTE_SEVERITIES = ('Blocker', 'Blocking', 'Critical', 'High', 'Medium',
                             'Low', 'Advisory')
REVIEW_DISPUTE_DEFERRABLE = ('Low', 'Advisory')
REVIEW_DISPUTE_OUTCOMES = ('UPHELD', 'WITHDRAWN')
REVIEW_DISPUTE_REVIEWERS = ('claude-reviewer', 'codex-reviewer')
MAX_REVIEW_DISPUTES = 64
# Evidence and rulings are Issue or PR conversation comments of one repository.
# The store has no trusted repository of its own, so it checks the URL shape and
# that every evidence URL of a Task names the same repository. The dispute
# commands pass the trusted repository slug in and refuse any other one; no
# owner or repository name is written into this module (owner literal guard).
_REVIEW_DISPUTE_REPOSITORY = (r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/'
                              r'(?!\.{1,2}(?:/|$))[A-Za-z0-9._-]{1,100}')
REVIEW_DISPUTE_REPOSITORY = re.compile(_REVIEW_DISPUTE_REPOSITORY)
_REVIEW_DISPUTE_REF = re.compile(
    r'https://github\.com/(' + _REVIEW_DISPUTE_REPOSITORY + r')/(?:issues|pull)/'
    r'([1-9][0-9]{0,8})#issuecomment-([1-9][0-9]{0,19})')
REVIEW_DISPUTE_FINDING_ID = re.compile(r'F[1-9][0-9]{0,3}')


def _review_dispute_ref_match(value):
    """The URL match of a screened Issue or PR comment URL of any repository, else None."""
    if type(value) is not str:
        return None
    match = _REVIEW_DISPUTE_REF.fullmatch(value)
    if match is None or _emitted_sensitive(value):
        return None
    return match


def valid_review_dispute_ref(value, repository):
    """A screened comment URL of exactly the caller's trusted repository slug.

    repository is the trusted owner/name slug the caller read from its
    trust source; a missing or malformed slug refuses every URL.
    """
    return review_dispute_ref_parts(value, repository) is not None


def review_dispute_ref_parts(value, repository):
    """(issue_or_pr_number, comment_id) of a valid URL of repository, else None."""
    if type(repository) is not str or REVIEW_DISPUTE_REPOSITORY.fullmatch(repository) is None:
        return None
    match = _review_dispute_ref_match(value)
    if match is None or match.group(1) != repository:
        return None
    return int(match.group(2)), int(match.group(3))


def valid_review_dispute_session(value):
    """A bounded printable Reviewer session id that passes the sensitive screen."""
    return (type(value) is str and 1 <= len(value) <= 256 and
            all(0x20 < ord(char) < 0x7f for char in value) and
            not _emitted_sensitive(value))


def _hex64(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _canonical_claim_sha256(claim):
    payload = json.dumps(claim, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def _valid_review_dispute_ruling(item):
    ruling = item.get('ruling')
    if type(ruling) is not dict:
        return False
    keys = set(ruling)
    if keys not in (_REVIEW_DISPUTE_RULING_FIELDS,
                    _REVIEW_DISPUTE_RULING_FIELDS | _REVIEW_DISPUTE_RULING_EVIDENCE_FIELDS):
        return False
    if not (ruling['outcome'] in REVIEW_DISPUTE_OUTCOMES and
            ruling['head_sha'] == item['head_sha'] and
            ruling['reviewer'] in REVIEW_DISPUTE_REVIEWERS and
            _safe_identifier(ruling['reviewer_task'], D6_TASK_ID) and
            valid_review_dispute_session(ruling['reviewer_session']) and
            _review_dispute_ref_match(ruling['evidence_ref']) is not None and
            ruling['evidence_ref'] != item['evidence_ref'] and
            _valid_utc_seconds(ruling['ruled_at']) and
            ruling['ruled_at'] >= item['opened_at']):
        return False
    if keys == _REVIEW_DISPUTE_RULING_FIELDS:
        return True
    return (ruling['path'] == 'arbitrate' and
            _safe_identifier(ruling['finding_id'], REVIEW_DISPUTE_FINDING_ID) and
            type(ruling['review_version']) is int and 1 <= ruling['review_version'] <= 9999 and
            type(ruling['arbiter_claim_version']) is int and
            1 <= ruling['arbiter_claim_version'] <= 9999 and
            _hex64(ruling['rules_sha256']) and
            _hex64(ruling['review_text_sha256']) and
            _hex64(ruling['claim_sha256']) and
            ruling['source_kind'] in _REVIEW_DISPUTE_SOURCE_KINDS and
            _hex64(ruling['output_sha256']) and
            type(ruling['comment_id']) is int and ruling['comment_id'] >= 1 and
            _hex64(ruling['contract_digest']) and
            _safe_identifier(ruling['run_id'], TASK_ID))


def _valid_review_dispute_history(history):
    if type(history) is not list or len(history) > 64:
        return False
    for event in history:
        if type(event) is not dict or set(event) != _REVIEW_DISPUTE_HISTORY_FIELDS:
            return False
        actor = event['actor']
        actor_ok = (actor == 'llmtool' or
                    (type(actor) is str and actor.startswith('pm:') and
                     _safe_identifier(actor[3:], SESSION_ID)))
        refs = event['refs']
        if (event['event'] not in _REVIEW_DISPUTE_HISTORY_EVENTS or
                not _valid_utc_seconds(event['at']) or
                not actor_ok or
                type(event['head_sha']) is not str or
                re.fullmatch(r'[0-9a-f]{40}', event['head_sha']) is None or
                type(refs) is not dict or
                not set(refs).issubset(_REVIEW_DISPUTE_HISTORY_REF_FIELDS)):
            return False
        for key, value in refs.items():
            if key == 'source_sha' and (type(value) is not str or re.fullmatch(r'[0-9a-f]{40}', value) is None):
                return False
            if key == 'reviewer_task' and not _safe_identifier(value, D6_TASK_ID):
                return False
            if key == 'version' and (type(value) is not int or not 1 <= value <= 9999):
                return False
            if key == 'comment_id' and (type(value) is not int or value < 1):
                return False
            if (key in ('claim_sha256', 'review_text_sha256', 'output_sha256') and
                    not _hex64(value)):
                return False
    return True


def _normalized_review_claims(record):
    claim = record.get('review_dispatch_claim')
    if claim is None:
        return []
    return [claim] if type(claim) is dict else claim if type(claim) is list else []


def _matching_arbiter_claims(claims, item):
    ac = item.get('arbiter_claim')
    if type(ac) is not dict:
        return []
    return [
        c for c in claims
        if type(c) is dict and
        review_classify.names_ruling(c) and
        c.get('reviewer_task') == ac.get('reviewer_task') and
        review_classify.recorded_version(c) == review_classify.recorded_version(ac) and
        type(c.get('dispute')) is dict and
        c['dispute'].get('pr') == item.get('pr') and
        c['dispute'].get('finding_id') == item.get('finding_id') and
        c['dispute'].get('head_sha') == item.get('head_sha') and
        c['dispute'].get('review_version') == item.get('review_version')
    ]


def _valid_arbitrate_ruling_binding(record, item):
    ruling = item['ruling']
    if 'arbiter_claim' not in item:
        return False
    matching = _matching_arbiter_claims(_normalized_review_claims(record), item)
    if len(matching) != 1:
        return False
    claim = matching[0]
    result = claim.get('review_result')
    dispute = claim.get('dispute')
    task_binding = record.get('task_binding')
    if (claim.get('state') != 'COMPLETED' or
            type(result) is not dict or review_classify.ruling_result_word(result) != review_classify.WORD_RULING or
            type(dispute) is not dict or type(task_binding) is not dict):
        return False
    return (dispute.get('pr') == item['pr'] and
            dispute.get('head_sha') == item['head_sha'] == ruling['head_sha'] and
            dispute.get('review_version') == item['review_version'] == ruling['review_version'] and
            dispute.get('finding_id') == item['finding_id'] == ruling['finding_id'] and
            review_classify.recorded_version(claim) == ruling['arbiter_claim_version'] == review_classify.recorded_version(item['arbiter_claim']) and
            claim.get('reviewer_task') == ruling['reviewer_task'] == item['arbiter_claim']['reviewer_task'] and
            claim.get('native_session_id') == ruling['reviewer_session'] and
            claim.get('reviewer') == ruling['reviewer'] and
            result.get('outcome') == ruling['outcome'] and
            result.get('source') == {'kind': ruling['source_kind'],
                                     'output_sha256': ruling['output_sha256']} and
            hashlib.sha256(result['review_text'].encode('utf-8')).hexdigest() ==
            ruling['review_text_sha256'] and
            claim.get('rules_sha256') == ruling['rules_sha256'] and
            _canonical_claim_sha256(claim) == ruling['claim_sha256'] and
            ruling['contract_digest'] == task_binding.get('contract_digest') and
            ruling['run_id'] == record.get('run_id'))


def _validate_review_disputes(record):
    items = record.get('review_disputes')
    if type(items) is not list or len(items) > MAX_REVIEW_DISPUTES:
        _fail('REVIEW_DISPUTE_INVALID')
    claims = _normalized_review_claims(record)
    ruled, live, open_keys, open_heads, repositories = set(), set(), set(), set(), set()
    for item in items:
        if (type(item) is not dict or
                not _REVIEW_DISPUTE_FIELDS.issubset(item) or
                set(item) - _REVIEW_DISPUTE_FIELDS - _REVIEW_DISPUTE_OPTIONAL_FIELDS or
                not _safe_identifier(item['finding_id'], REVIEW_DISPUTE_FINDING_ID) or
                type(item['pr']) is not int or not 1 <= item['pr'] <= 9999999 or
                type(item['head_sha']) is not str or
                re.fullmatch(r'[0-9a-f]{40}', item['head_sha']) is None or
                type(item['review_version']) is not int or
                not 1 <= item['review_version'] <= 9999 or
                type(item['severity']) is not str or
                item['severity'] not in REVIEW_DISPUTE_SEVERITIES or
                type(item['state']) is not str or item['state'] not in REVIEW_DISPUTE_STATES or
                _review_dispute_ref_match(item['evidence_ref']) is None or
                not _valid_utc_seconds(item['opened_at']) or
                ('ruling' in item) != (item['state'] == 'RULED') or
                (item['state'] == 'RULED' and not _valid_review_dispute_ruling(item)) or
                (item['state'] == 'RULED' and 'path' in item['ruling'] and
                 not _valid_arbitrate_ruling_binding(record, item)) or
                (item['state'] == 'DEFERRED' and
                 item['severity'] not in REVIEW_DISPUTE_DEFERRABLE) or
                ('history' in item and not _valid_review_dispute_history(item['history']))):
            _fail('REVIEW_DISPUTE_INVALID')
        if 'arbiter_claim' in item:
            ac = item['arbiter_claim']
            if (type(ac) is not dict or set(ac) != frozenset(('reviewer_task', 'version')) or
                    not _safe_identifier(ac['reviewer_task'], D6_TASK_ID) or
                    type(review_classify.recorded_version(ac)) is not int or not 1 <= review_classify.recorded_version(ac) <= 9999 or
                    len(_matching_arbiter_claims(claims, item)) != 1):
                _fail('REVIEW_DISPUTE_INVALID')
        repositories.add(_review_dispute_ref_match(item['evidence_ref']).group(1))
        if item['state'] == 'RULED':
            repositories.add(_review_dispute_ref_match(item['ruling']['evidence_ref']).group(1))
        # All dispute evidence of one Task is in one repository.
        if len(repositories) != 1:
            _fail('REVIEW_DISPUTE_INVALID')
        # #4152: reviewers number findings per verdict, so a finding is one id
        # of one verdict (PR and review version); F1 of a later verdict is
        # another finding. A verdict's finding stays settled once ruled,
        # whatever head a later entry of it names. Records written before
        # #4152 hold at most one RULED entry per PR and id and one live entry
        # per head, so they still pass these per-verdict checks.
        key = (item['pr'], item['finding_id'], item['head_sha'], item['review_version'])
        finding = (item['pr'], item['finding_id'], item['review_version'])
        if item['state'] == 'RULED':
            if finding in ruled:
                _fail('REVIEW_DISPUTE_INVALID')
            ruled.add(finding)
        if item['state'] == 'OPEN':
            # One OPEN dispute per finding id and head, whatever the verdict.
            if key[:3] in open_heads:
                _fail('REVIEW_DISPUTE_INVALID')
            open_heads.add(key[:3])
            open_keys.add(finding)
        if item['state'] != 'WITHDRAWN':
            if key in live:
                _fail('REVIEW_DISPUTE_INVALID')
            live.add(key)
    # A finding with a ruling can never be ruled again, so it is never OPEN again.
    if ruled & open_keys:
        _fail('REVIEW_DISPUTE_INVALID')


def _arbiter_claim_transition_matches(event_name, arbiter_claim, old_claims, new_claims):
    """Verify an ARBITER_* history event has its matching claim state change in this write."""
    if (type(arbiter_claim) is not dict or
            type(old_claims) is not list or type(new_claims) is not list):
        return False
    rt = arbiter_claim.get('reviewer_task')
    ver = review_classify.recorded_version(arbiter_claim)
    if event_name == 'ARBITER_CLAIMED':
        if len(new_claims) != len(old_claims) + 1 or new_claims[:-1] != old_claims:
            return False
        added = new_claims[-1]
        return (type(added) is dict and
                review_classify.names_ruling(added) and
                added.get('state') == 'CLAIMED' and
                added.get('reviewer_task') == rt and
                review_classify.recorded_version(added) == ver)
    if len(new_claims) != len(old_claims):
        return False
    changed = [(b, a) for b, a in zip(old_claims, new_claims) if b != a]
    if len(changed) != 1:
        return False
    before, after = changed[0]
    if (type(before) is not dict or type(after) is not dict or
            not review_classify.names_ruling(before) or
            before.get('reviewer_task') != rt or
            review_classify.recorded_version(before) != ver):
        return False
    b_state, a_state = before.get('state'), after.get('state')
    if event_name == 'ARBITER_DISPATCHED':
        return b_state == 'CLAIMED' and a_state == 'DISPATCHED'
    if event_name == 'ARBITER_UNKNOWN':
        return b_state == 'CLAIMED' and a_state == 'UNKNOWN'
    if event_name == 'ARBITER_COMPLETED':
        return (b_state in ('CLAIMED', 'DISPATCHED') and a_state == 'COMPLETED' and
                type(after.get('review_result')) is dict and
                review_classify.ruling_result_word(after['review_result']) == review_classify.WORD_RULING)
    if event_name == 'ARBITER_WITHHELD':
        return (b_state in ('CLAIMED', 'DISPATCHED') and a_state == 'COMPLETED' and
                type(after.get('review_result')) is dict and
                review_classify.ruling_result_word(after['review_result']) == review_classify.WORD_BLOCKED)
    return False


def _check_review_disputes_transition(old, new, *, old_claims=None, new_claims=None,
                                     trusted_arbiter_recovery=False):
    """Append one OPEN or DEFERRED entry, or advance one OPEN entry."""
    old = [] if old is None else old
    old_claims = [] if old_claims is None else old_claims
    new_claims = [] if new_claims is None else new_claims
    if (type(old) is not list or type(new) is not list or
            type(old_claims) is not list or type(new_claims) is not list):
        _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    if len(new) == len(old) + 1:
        added = new[-1]
        if (new[:-1] != old or type(added) is not dict or
                added.get('state') not in ('OPEN', 'DEFERRED') or
                'ruling' in added or 'arbiter_claim' in added):
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        if 'history' in added:
            hist = added['history']
            expected_ev = 'OPENED' if added.get('state') == 'OPEN' else 'DEFERRED'
            if (type(hist) is not list or len(hist) != 1 or
                    type(hist[0]) is not dict or hist[0].get('event') != expected_ev):
                _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        return
    changed = [index for index, (before, after) in enumerate(zip(old, new))
               if before != after]
    if len(new) != len(old) or len(changed) != 1:
        _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    before, after = old[changed[0]], new[changed[0]]
    if (type(before) is not dict or type(after) is not dict or
            before.get('state') != 'OPEN' or
            after.get('state') not in ('OPEN', 'RULED', 'WITHDRAWN') or
            any(before.get(key) != after.get(key)
                for key in _REVIEW_DISPUTE_FIELDS - {'state'})):
        _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    last_event = (after.get('history') or [{}])[-1].get('event')
    # #4146: a set-aside takes an UNKNOWN claim whose started run was proved
    # ended; a no-start recovery takes one that never had a session.
    set_aside = last_event == 'ARBITER_SET_ASIDE'
    recovery = last_event == 'ARBITER_RECOVERED' or set_aside
    if recovery:
        matching = _matching_arbiter_claims(old_claims, before)
        event = after['history'][-1]
        refs = event.get('refs') if type(event.get('refs')) is dict else {}
        session = matching[0].get('native_session_id') if len(matching) == 1 else None
        if (not trusted_arbiter_recovery or
                len(matching) != 1 or
                not (matching[0].get('state') == 'UNKNOWN' or
                     # A dispatched Claude run whose ended session holds no
                     # readable ruling is set aside the same way.
                     (set_aside and matching[0].get('state') == 'DISPATCHED' and
                      matching[0].get('reviewer') == 'claude-reviewer')) or
                (set_aside and (type(session) is not str or not session or
                                matching[0].get('unknown_reason') == 'QUOTA_OR_USAGE_LIMIT' or
                                refs.get('reviewer_task') != before['arbiter_claim'].get('reviewer_task') or
                                review_classify.recorded_version(refs) !=
                                review_classify.recorded_version(before['arbiter_claim']))) or
                (not set_aside and session is not None) or
                old_claims != new_claims or 'arbiter_claim' in after or
                after.get('state') != 'OPEN' or
                event.get('refs', {}).get('claim_sha256') != _canonical_claim_sha256(matching[0]) or
                type(event.get('refs', {}).get('comment_id')) is not int or
                not _hex64(event.get('refs', {}).get('output_sha256'))):
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    # A proved no-start recovery or a set-aside of a proved-ended run preserves
    # the original claim and removes only its pointer.
    if 'arbiter_claim' in before:
        if not recovery and after.get('arbiter_claim') != before['arbiter_claim']:
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    elif 'arbiter_claim' in after:
        if (after.get('state') != 'OPEN' or
                not _arbiter_claim_transition_matches(
                    'ARBITER_CLAIMED', after['arbiter_claim'], old_claims, new_claims)):
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    # ruling is added only on OPEN -> RULED; new writes require the arbitrate key set (#2087 PR A4).
    if after.get('state') == 'RULED':
        if 'ruling' not in after or 'ruling' in before:
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        if type(after['ruling']) is dict and set(after['ruling']) == _REVIEW_DISPUTE_RULING_FIELDS:
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    elif 'ruling' in after or 'ruling' in before:
        _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    # history is append-only (exactly +1 event when present on after).
    if 'history' in after:
        old_hist = before.get('history', [])
        new_hist = after['history']
        if (type(old_hist) is not list or type(new_hist) is not list or
                len(new_hist) != len(old_hist) + 1 or new_hist[:-1] != old_hist or
                type(new_hist[-1]) is not dict):
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        ev_name = new_hist[-1].get('event')
        if ev_name in ('OPENED', 'DEFERRED'):
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        if ev_name == 'RULED' and after.get('state') != 'RULED':
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        if (ev_name == 'WITHDRAWN') != (after.get('state') == 'WITHDRAWN'):
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        if type(ev_name) is str and ev_name.startswith('ARBITER_') and not recovery:
            if (after.get('state') != 'OPEN' or
                    not _arbiter_claim_transition_matches(
                        ev_name, after.get('arbiter_claim'), old_claims, new_claims)):
                _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
    elif 'history' in before or after.get('state') == 'OPEN':
        _fail('REVIEW_DISPUTE_TRANSITION_INVALID')


# #1502 WP-D D12 (spec 3-4, E5): a Task that cannot go on until something outside
# it changes (login, quota, a route, a Reviewer, ...) is WAITING. A Task without
# this field, or with it cleared to None, is not WAITING. Waiting for an Owner
# answer is waiting_owner, a different thing, so no reason may name the Owner.
# The clock starts on entry and restarts only through clear_waiting (progress).
_WAITING_FIELDS = frozenset(('waiting_since', 'resume_condition', 'reason'))
WAITING_REASON = re.compile(r'[A-Z0-9_]{1,64}')
WAITING_RESUME_MAX = 500


def _validate_waiting(item):
    if item is None:
        return
    reason = item.get('reason') if type(item) is dict else None
    resume = item.get('resume_condition') if type(item) is dict else None
    if (type(item) is not dict or set(item) != _WAITING_FIELDS or
            not _valid_utc_seconds(item.get('waiting_since')) or
            type(reason) is not str or WAITING_REASON.fullmatch(reason) is None or
            'OWNER' in reason or
            type(resume) is not str or not 1 <= len(resume) <= WAITING_RESUME_MAX or
            not resume.strip() or not all(char.isprintable() for char in resume) or
            _emitted_sensitive(resume)):
        _fail('TASK_WAITING_INVALID')


def valid_waiting(item):
    """True only for a WAITING record TaskStore would store; it never raises.

    Readers that show a Task file's WAITING record (the monitor) use this same
    rule, including the sensitive-content screen, before showing any of it.
    None (not WAITING) is not a WAITING record, so it is False here.
    """
    if item is None:
        return False
    try:
        _validate_waiting(item)
    except LLMToolError:
        return False
    return True


def _check_waiting_transition(old, new):
    """While a Task stays WAITING its clock never moves; only a clear restarts it."""
    if (type(old) is dict and type(new) is dict and
            new.get('waiting_since') != old.get('waiting_since')):
        _fail('TASK_WAITING_TRANSITION_INVALID')


# #2503: advisory scope findings shown to the PM before a dispatch; never a gate.
_SCOPE_ADVICE_ENTRY_FIELDS = frozenset(('at', 'items', 'pm_reason', 'source_sha'))
_SCOPE_ADVICE_ITEM_FIELDS = frozenset(('kind', 'path', 'note'))
_SCOPE_ADVICE_KIND = re.compile(r'[A-Z][A-Z0-9_]{0,63}')
SCOPE_ADVICE_MAX_ENTRIES = 16
SCOPE_ADVICE_MAX_ITEMS = 64


def _scope_advice_text(value, limit):
    if type(value) is not str or not 1 <= len(value) <= limit or value != value.strip():
        return False
    if value.isascii():
        return value.isprintable() and not _emitted_sensitive(value)
    return (all(char.isprintable() for char in value) and
            not any(unicodedata.category(char) == 'Cf' for char in value) and
            not _emitted_sensitive(value))


def _validate_read_scope_advice(value):
    """The append-only read_scope_advice list (#2503); any defect is TASK_SCOPE_ADVICE_INVALID."""
    if type(value) is not list or not 1 <= len(value) <= SCOPE_ADVICE_MAX_ENTRIES:
        _fail('TASK_SCOPE_ADVICE_INVALID')
    for entry in value:
        items = entry.get('items') if type(entry) is dict else None
        reason = entry.get('pm_reason') if type(entry) is dict else None
        sha = entry.get('source_sha') if type(entry) is dict else None
        if (type(entry) is not dict or set(entry) != _SCOPE_ADVICE_ENTRY_FIELDS or
                not _valid_utc_seconds(entry['at']) or
                type(items) is not list or len(items) > SCOPE_ADVICE_MAX_ITEMS or
                (reason is not None and not _scope_advice_text(reason, 500)) or
                (sha is not None and (type(sha) is not str or
                                      re.fullmatch(r'[0-9a-f]{40}', sha) is None))):
            _fail('TASK_SCOPE_ADVICE_INVALID')
        for item in items:
            path = item.get('path') if type(item) is dict else None
            note = item.get('note') if type(item) is dict else None
            if (type(item) is not dict or set(item) != _SCOPE_ADVICE_ITEM_FIELDS or
                    type(item['kind']) is not str or
                    _SCOPE_ADVICE_KIND.fullmatch(item['kind']) is None or
                    (path is not None and (
                        not _scope_advice_text(path, 256) or path.startswith('/') or
                        '..' in path.split('/'))) or
                    (note is not None and not _scope_advice_text(note, 300))):
                _fail('TASK_SCOPE_ADVICE_INVALID')


def _check_read_scope_advice_transition(old, new):
    """read_scope_advice only grows: every stored entry stays, in order."""
    old = [] if old is None else old
    if type(new) is not list or new[:len(old)] != old or len(new) <= len(old):
        _fail('TASK_SCOPE_ADVICE_TRANSITION_INVALID')


def is_waiting(record):
    """True only for a Task with a recorded WAITING; waiting_owner is not WAITING."""
    return type(record) is dict and type(record.get('waiting')) is dict


def enter_waiting(store, task_id, *, reason, resume_condition, now=None):
    """Put a Task in WAITING. Entering again while WAITING keeps the clock running.

    now is a UTC '%Y-%m-%dT%H:%M:%SZ' string; it defaults to the current time.
    The write is refused TASK_STORE_CONFLICT if the WAITING record changed since
    it was read, so a concurrent clear is never silently undone.
    """
    current = store.get(task_id)
    old = current.get('waiting')
    since = (old['waiting_since'] if type(old) is dict else
             datetime.now(timezone.utc).strftime(_UTC_SECONDS) if now is None else now)
    waiting = {'waiting_since': since, 'resume_condition': resume_condition,
               'reason': reason}
    _validate_waiting(waiting)
    return store.compare_and_update(task_id, expected={'waiting': old}, waiting=waiting)


def clear_waiting(store, task_id):
    """Progress: leave WAITING. A Task that is not WAITING is left unchanged."""
    current = store.get(task_id)
    old = current.get('waiting')
    if old is None:
        return current
    return store.compare_and_update(task_id, expected={'waiting': old}, waiting=None)


def _check_lineage_merge_claim(current, changes):
    """#1502 D10c2 (security v91): no new merge claim on a PARKED or ended Task.

    Runs under the task lock with the lineage write gate in _update_record, so a
    split that parks the ROOT and a task advance that claims its merge cannot
    both succeed: whichever commits first makes the other one refuse.

    PR #1758 v91 (CWE-841): both the persisted lineage and the lineage this
    same update proposes are checked, so one write that carries a merge claim
    together with a PARKED (or ended) lineage is refused as a whole.
    """
    proposed = changes.get('merge_attempt')
    if type(proposed) is not dict or proposed.get('state') != 'CLAIMED':
        return
    lines = [current.get('lineage')]
    if 'lineage' in changes:
        lines.append(changes['lineage'])
    for line in lines:
        if line is not None and (type(line) is not dict or line.get('state') != 'OPEN'):
            _fail('MERGE_ROOT_PARKED' if type(line) is dict and line.get('state') == 'PARKED'
                  else 'MERGE_LINEAGE_ENDED')


def park_lineage_root(store, task_id, lineage):
    """#1502 D10c2: PARK a ROOT in one locked compare-and-set (security v91).

    Under the task lock the store refuses unless the ROOT's lineage is OPEN or
    PARKED (an end state fails SPLIT_ROOT_NOT_OPEN) and it has no merge_attempt
    (SPLIT_ROOT_MERGE_STARTED). The caller records child Tasks only after this.
    PR #1794 v91 F1: the park honours the ROOT's advance lease
    (SPLIT_ROOT_ADVANCING).
    """
    if (type(lineage) is not dict or lineage.get('kind') != 'root' or
            lineage.get('state') != 'PARKED' or lineage.get('lineage_id') != task_id):
        _fail('TASK_LINEAGE_INVALID')
    try:
        return _with_root_advance_lease(
            store, task_id, lambda: store.update(task_id, lineage=dict(lineage)))
    except LLMToolError as exc:
        if getattr(exc, 'task_store_error_code', None) == 'TASK_LINEAGE_TRANSITION_INVALID':
            _fail('SPLIT_ROOT_NOT_OPEN')
        raise


# Owner B prepare/commit (#1502 c6860817605, PR #1768). The four trusted split
# writes below are the only way into or out of a PENDING split reservation. The
# central gate in TaskStore._update_record refuses every other write to a
# PENDING Task (TASK_LINEAGE_PENDING), so dispatch, repair, review, merge,
# abandonment and lineage ends can never use an uncommitted child.

def split_reserved(record):
    """True for a PENDING split reservation (uncommitted or not yet finalized)."""
    line = record.get('lineage') if type(record) is dict else None
    return type(line) is dict and line.get('state') == 'PENDING'


def lineage_ended(record):
    """True for a Task whose lineage ended (DROPPED, STOPPED, FAILED_FINAL, CLOSED)."""
    line = record.get('lineage') if type(record) is dict else None
    return type(line) is dict and line.get('state') in _LINEAGE_END_STATES


def external_action_refusal(record):
    """I4 as an allowlist (PR #1794 v91 F1, CWE-362): None, or the refusal code.

    Only a Task with no lineage, or whose own lineage is OPEN, may take an
    external action (publish, commit, push, PR, review dispatch, merge, recovery
    close). Every other state is refused: PENDING (TASK_LINEAGE_PENDING), PARKED
    (TASK_LINEAGE_PARKED), an end state (TASK_LINEAGE_ENDED) and anything else,
    a malformed lineage or an unknown state included (TASK_LINEAGE_UNKNOWN).
    """
    if not isinstance(record, dict):
        return 'TASK_LINEAGE_UNKNOWN'
    if 'lineage' not in record:
        return None
    line = record['lineage']
    state = line.get('state') if type(line) is dict else None
    if state == 'OPEN':
        return None
    if state == 'PENDING':
        return 'TASK_LINEAGE_PENDING'
    if state == 'PARKED':
        return 'TASK_LINEAGE_PARKED'
    if state in _LINEAGE_END_STATES:
        return 'TASK_LINEAGE_ENDED'
    return 'TASK_LINEAGE_UNKNOWN'


def _with_root_advance_lease(store, task_id, write):
    """PR #1794 v91 F1: run one ROOT PARKED write under the ROOT's advance lease.

    The lease is taken exclusively without waiting: an advance or drive of the
    ROOT holds it shared for its whole run, so the park refuses
    SPLIT_ROOT_ADVANCING and writes nothing. It is kept across the locked write,
    so no advance of the ROOT starts while the park lands; one that starts after
    reads PARKED and refuses every external action (TASK_LINEAGE_PARKED).
    """
    take = getattr(store, '_take_advance_lease_exclusive', None)
    if not callable(take):
        _fail('TASK_ADVANCE_LEASE_UNAVAILABLE')  # fail closed: no lease, no park
    lease = take(task_id, busy_code='SPLIT_ROOT_ADVANCING')
    try:
        return write()
    finally:
        store._unlock_sidecar(lease)


def end_lineage(store, task_id, lineage):
    """PR #1789 v91 F1 (CWE-841): record a lineage end under the Task's advance lease.

    The lease is taken exclusively without waiting, as a split reservation does:
    an advance or drive of the Task holds it shared for its whole run, so the end
    refuses LINEAGE_TASK_ADVANCING and writes nothing. The lease is kept across
    the locked write, so no advance starts while it lands; an advance that starts
    after it reads the end and refuses (TASK_LINEAGE_ENDED). A merge's own CLOSED
    write runs inside that advance and uses record_lineage, not this.
    """
    if type(lineage) is not dict or lineage.get('state') not in _LINEAGE_END_STATES:
        _fail('TASK_LINEAGE_INVALID')
    take = getattr(store, '_take_advance_lease_exclusive', None)
    if not callable(take):
        _fail('TASK_ADVANCE_LEASE_UNAVAILABLE')  # fail closed: no lease, no end
    lease = take(task_id, busy_code='LINEAGE_TASK_ADVANCING')
    try:
        return record_lineage(store, task_id, lineage)
    finally:
        store._unlock_sidecar(lease)


# #1781 (security v91): a split child must not have started. These Developer
# states mean a provider was launched or answered; a completion, a published PR
# or a merge claim means the Task already left the Developer step.
_SPLIT_STARTED_DEVELOPER_STATES = frozenset((
    'DEVELOPER_DISPATCHING', 'DEVELOPER_RESPONDED', 'DEVELOPER_OUTCOME_UNKNOWN',
    'DEVELOPER_OUTPUT_REJECTED'))


def split_child_started(record):
    """True when a Task has a Developer launch or result, a completion, a published
    PR or a merge claim, so it can no longer become a split child."""
    if type(record) is not dict:
        return True
    developer = record.get('developer')
    return (record.get('merge_attempt') is not None or
            record.get('published_pr') is not None or
            record.get('completion') is not None or
            (type(developer) is dict and
             developer.get('state') in _SPLIT_STARTED_DEVELOPER_STATES))


def reserve_split_child(store, task_id, lineage, *, expected_sha256):
    """Prepare: write one child PENDING, bound to its split op.

    Under the child's lock the store refuses unless the record still has the
    digest the caller checked, no lineage, no merge_attempt, no abandonment and
    nothing started (split_child_started: SPLIT_CHILD_STARTED).

    #1781 (security v91): first the child's advance lease is taken exclusively
    without waiting; an advance or drive of the child holds it shared for its
    whole run, so the reservation refuses SPLIT_CHILD_ADVANCING. The lease is
    kept across the locked write, so no advance starts while it is written; an
    advance that starts after it reads PENDING and refuses.
    """
    if (type(lineage) is not dict or lineage.get('kind') != 'child' or
            lineage.get('state') != 'PENDING' or not _hex32(lineage.get('split_op'))):
        _fail('TASK_LINEAGE_INVALID')
    lease = store._take_advance_lease_exclusive(task_id)
    try:
        return store._update(task_id, expected={'record_sha256': expected_sha256},
                             changes={'lineage': dict(lineage)}, trusted_split='RESERVE')
    finally:
        store._unlock_sidecar(lease)


def commit_split_root(store, task_id, lineage, *, child_max, expected):
    """Commit: PARK the ROOT in one locked compare-and-update bound to the op.

    lineage is the ROOT's PARKED lineage whose last 'splits' entry is the new
    op and its full child list. Under the ROOT lock the store re-checks the ROOT
    (OPEN or PARKED, no merge_attempt), that every listed child is still PENDING
    for this op, and child_max over every committed child of the ROOT.

    PR #1794 v91 F1 (CWE-362): the commit first takes the ROOT's advance lease
    exclusively without waiting and keeps it across the locked write
    (_with_root_advance_lease), so a split never commits PARKED while an advance
    or drive of the ROOT runs (SPLIT_ROOT_ADVANCING, nothing written to the ROOT).
    """
    if (type(lineage) is not dict or lineage.get('kind') != 'root' or
            lineage.get('state') != 'PARKED' or lineage.get('lineage_id') != task_id or
            type(lineage.get('splits')) is not list or not lineage['splits'] or
            type(child_max) is not int or child_max < 0):
        _fail('TASK_LINEAGE_INVALID')
    try:
        return _with_root_advance_lease(store, task_id, lambda: store._update(
            task_id, expected=expected, changes={'lineage': dict(lineage)},
            trusted_split='COMMIT', split_child_max=child_max))
    except LLMToolError as exc:
        if getattr(exc, 'task_store_error_code', None) == 'TASK_LINEAGE_TRANSITION_INVALID':
            _fail('SPLIT_ROOT_NOT_OPEN')
        raise


def finalize_split_child(store, task_id):
    """Make a committed PENDING child OPEN; the store re-reads the ROOT commit."""
    current = store.get(task_id)
    line = current.get('lineage')
    if type(line) is not dict or line.get('state') != 'PENDING':
        _fail('SPLIT_RESERVATION_INVALID')
    return store._update(task_id, expected={'lineage': line},
                         changes={'lineage': dict(line, state='OPEN')},
                         trusted_split='FINALIZE')


def release_split_child(store, task_id, *, op_id):
    """Remove an uncommitted PENDING reservation of op_id; never a committed child.

    The ROOT's own task lock is held across the child write, so the ROOT commit
    (which takes that lock) cannot land between the check and the removal.
    """
    current = store.get(task_id)
    line = current.get('lineage')
    if (type(line) is not dict or line.get('state') != 'PENDING' or
            line.get('split_op') != op_id or not _hex32(line.get('lineage_id'))):
        _fail('SPLIT_RESERVATION_INVALID')
    directory = store._dirfd()
    try:
        root_lock = store._lock_sidecar(directory, '.' + store._name(line['lineage_id']) +
                                        '.lock', exclusive=True, code='TASK_STORE')
    finally:
        os.close(directory)
    try:
        return store._update(task_id, expected={'lineage': line},
                             changes={'lineage': None}, trusted_split='RELEASE')
    finally:
        store._unlock_sidecar(root_lock)


def _validate_file_ops(record):
    item = record.get('file_ops')
    if (type(item) is not dict or set(item) != _FILE_OPS_FIELDS or
            type(item.get('ops')) is not list or
            'pm_provenance' not in record):
        _fail('TASK_FILE_OPS_INVALID')
    try:
        if item['ops'] != file_ops.parse_ops(item['ops']):
            _fail('TASK_FILE_OPS_INVALID')
        if item.get('ops_sha256') != file_ops.ops_sha256(item['ops']):
            _fail('TASK_FILE_OPS_INVALID')
    except Exception:
        _fail('TASK_FILE_OPS_INVALID')
    contract_digest = item.get('contract_digest')
    task_binding = record.get('task_binding')
    if (type(contract_digest) is not str or
            re.fullmatch(r'[0-9a-f]{64}', contract_digest) is None or
            type(task_binding) is not dict or
            contract_digest != task_binding.get('contract_digest')):
        _fail('TASK_FILE_OPS_INVALID')


def _validate_file_ops_evidence(record):
    item = record.get('file_ops_evidence')
    if (type(item) is not dict or set(item) != _FILE_OPS_EVIDENCE_FIELDS or
            'file_ops' not in record or type(record.get('file_ops')) is not dict):
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    state = item.get('state')
    isolate = item.get('isolate')
    if state not in ('VERIFIED', 'FAILED') or isolate is not (state == 'FAILED'):
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    if item.get('task_id') != record.get('task_id') or item.get('run_id') != record.get('run_id'):
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    if not _safe_identifier(item.get('executor_task'), D6_TASK_ID):
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    root = item.get('root')
    if type(root) is not str or not 1 <= len(root) <= 4096 or not root.startswith('/'):
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    branch = item.get('branch')
    if type(branch) is not str or not 1 <= len(branch) <= 255:
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    head = item.get('head')
    if type(head) is not str or re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', head) is None:
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    ops_sha256 = item.get('ops_sha256')
    if type(ops_sha256) is not str or ops_sha256 != record['file_ops'].get('ops_sha256'):
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    plan_sha256 = item.get('plan_sha256')
    if type(plan_sha256) is not str or re.fullmatch(r'[0-9a-f]{64}', plan_sha256) is None:
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    status_sha256 = item.get('status_sha256')
    if status_sha256 is None:
        if state != 'FAILED':
            _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    elif type(status_sha256) is not str or re.fullmatch(r'[0-9a-f]{64}', status_sha256) is None:
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')
    if not _valid_utc_seconds(item.get('recorded_at')):
        _fail('TASK_FILE_OPS_EVIDENCE_INVALID')


def _validate_file_ops_reservation(record):
    item = record.get('file_ops_reservation')
    if (type(item) is not dict or set(item) != _FILE_OPS_RESERVATION_FIELDS or
            'file_ops' not in record or type(record.get('file_ops')) is not dict):
        _fail('TASK_FILE_OPS_RESERVATION_INVALID')
    if not _safe_identifier(item.get('executor_task'), D6_TASK_ID):
        _fail('TASK_FILE_OPS_RESERVATION_INVALID')
    if not _valid_utc_seconds(item.get('reserved_at')):
        _fail('TASK_FILE_OPS_RESERVATION_INVALID')
    if 'file_ops_evidence' in record:
        evidence = record.get('file_ops_evidence')
        if type(evidence) is not dict or evidence.get('executor_task') != item.get('executor_task'):
            _fail('TASK_FILE_OPS_RESERVATION_INVALID')


def _validate_start_failures(record):
    """#2188 design section 3 / #3495 B1: 1..MAX_START_FAILURES exact archive entries."""
    entries = record.get('start_failures')
    if type(entries) is not list or not 1 <= len(entries) <= MAX_START_FAILURES:
        _fail('START_RETRY_INVALID')
    retry_ids = set()
    for item in entries:
        failed = item.get('failed_developer') if type(item) is dict else None
        if (type(item) is not dict or set(item) != _START_FAILURE_ENTRY_FIELDS or
                type(failed) is not dict or
                not start_failure.valid_archive_state(failed) or
                not _hex32(failed.get('assignment_id')) or
                type(item['record_sha256']) is not str or
                re.fullmatch(r'[0-9a-f]{64}', item['record_sha256']) is None or
                not _hex32(item['retry_assignment_id']) or
                item['retry_assignment_id'] == failed['assignment_id'] or
                item['retry_assignment_id'] in retry_ids or
                type(item['d6_head']) is not str or
                re.fullmatch(r'[0-9a-f]{40}', item['d6_head']) is None or
                not _valid_utc_seconds(item['retried_at']) or
                not _safe_identifier(item['pm_session_id'], SESSION_ID)):
            _fail('START_RETRY_INVALID')
        retry_ids.add(item['retry_assignment_id'])


def valid_merged_into(value, *, task_id=None):
    """#3308: True for {'task_id': 32 hex, 'pr': 1..MAX_MERGED_INTO_PR}, never the Task itself.

    The marker names the merged Task whose PR carried this Task's work. It is
    not a merge event of this Task: derive_state reads it as COMPLETED, while
    the merge-evidence readers (recorded_github_merge, a MERGED merge_attempt)
    never see it.
    """
    return (type(value) is dict and set(value) == _MERGED_INTO_FIELDS and
            _hex32(value['task_id']) and value['task_id'] != task_id and
            type(value['pr']) is int and 1 <= value['pr'] <= MAX_MERGED_INTO_PR)


def _validate_repair_packet_text(value):
    """#2188 design section 4: the stored text is canonical(P) of a valid packet P."""
    if (type(value) is not str or not value.isascii() or
            not 1 <= len(value) <= REPAIR_PACKET_MAX_BYTES or
            start_failure.decode_repair_packet(value) is None):
        _fail('REPAIR_PACKET_INVALID')


def _check_repair_packet_write(current, changes):
    """#2188 design section 4: repair_packet is set once, with the first developer."""
    if 'repair_packet' not in changes:
        return
    if ('repair_packet' in current or current.get('developer') is not None or
            type(changes.get('developer')) is not dict):
        _fail('REPAIR_PACKET_IMMUTABLE')


def _check_start_failures_write(current, changes):
    """#2188 design section 3 / #3495 B1: start_failures changes only by one START_RETRY append.

    Runs after the dispatch gate, so this write's START_RETRY was ALLOWED
    there. The appended entry must archive the stored developer and name the
    new assignment; anything else is refused START_RETRY_INVALID."""
    if 'start_failures' not in changes:
        return
    from . import worker_dispatch
    stored = current.get('start_failures', [])
    proposed = changes['start_failures']
    new_developer = changes.get('developer')
    old_developer = current.get('developer')
    expected_worker = (worker_dispatch.worker_key_for(old_developer.get('provider_profile'))
                       if type(old_developer) is dict else None)
    if (type(stored) is not list or type(proposed) is not list or
            len(proposed) != len(stored) + 1 or len(proposed) > MAX_START_FAILURES or
            proposed[:-1] != stored or type(proposed[-1]) is not dict or
            type(old_developer) is not dict or
            expected_worker is None or
            proposed[-1].get('failed_developer') != old_developer or
            type(new_developer) is not dict or
            proposed[-1].get('retry_assignment_id') != new_developer.get('assignment_id') or
            (expected_worker, 'START_RETRY') not in
            worker_dispatch.task_store_attempts(current, changes)):
        _fail('START_RETRY_INVALID')


def _claude_start_retry_boundary_admitted(current, changes, old, new, before, after):
    """Only a Claude START_RETRY may drop its boundary for a fresh assignment.

    The dispatch gate below checks the full retry evidence, including the
    D6 probe and the archive append (or a full archive).
    """
    from . import worker_dispatch
    return (before in ('PREPARED', 'STARTING') and after is None and
            _DIRECT_DISPATCH_BOUNDARY not in new and
            old.get('provider_profile') == new.get('provider_profile') == 'claude' and
            new.get('state') == 'DEVELOPER_PENDING' and
            ('claude-developer', 'START_RETRY') in
            worker_dispatch.task_store_attempts(current, changes))


def _agy_start_retry_boundary_admitted(current, changes, old, new, before, after):
    """#3699: admit PREPARED -> None only for an AGY START_RETRY replacement."""
    if not (before == 'PREPARED' and after is None and
            _DIRECT_DISPATCH_BOUNDARY not in new and
            old.get('provider_profile') == 'agy' and
            old.get('state') == 'BLOCKED' and
            type(old.get('error_code')) is str and
            old['error_code'] in start_failure.AGY_START_FAILURE_CODES and
            new.get('state') == 'DEVELOPER_PENDING' and
            'start_failures' in changes):
        return False
    stored = current.get('start_failures', [])
    proposed = changes['start_failures']
    return (type(stored) is list and type(proposed) is list and
            len(proposed) == len(stored) + 1 and
            proposed[:-1] == stored and
            type(proposed[-1]) is dict and
            proposed[-1].get('failed_developer') == old and
            proposed[-1].get('retry_assignment_id') == new.get('assignment_id'))


def _agy_quota_start_retry_boundary_admitted(current, changes, old, new, before, after):
    """#4475: admit STARTING -> None only for an AGY quota START_RETRY."""
    from . import worker_dispatch
    return (before == 'STARTING' and after is None and
            _DIRECT_DISPATCH_BOUNDARY not in new and
            old.get('provider_profile') == new.get('provider_profile') == 'agy' and
            old.get('state') == 'BLOCKED' and
            old.get('error_code') == start_failure.QUOTA_STOP_CODES['agy'] and
            new.get('state') == 'DEVELOPER_PENDING' and
            ('agy', 'START_RETRY') in
            worker_dispatch.task_store_attempts(current, changes))


def _validate_abandonment(item, pm_session_id):
    """The abandonment mark rule of _validate, shared with continues_links."""
    if (type(item) is not dict or set(item) !=
            frozenset(('reason', 'abandoned_at', 'pm_session_id'))):
        _fail('TASK_ABANDONMENT_INVALID')
    reason = item['reason']
    abandoned_at = item['abandoned_at']
    try:
        parsed_time = (datetime.strptime(abandoned_at, '%Y-%m-%dT%H:%M:%SZ')
                       if type(abandoned_at) is str and re.fullmatch(
                           r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z',
                           abandoned_at) else None)
    except (TypeError, ValueError):
        parsed_time = None
    if (type(reason) is not str or not 1 <= len(reason) <= 500 or
            not reason.strip() or not all(char.isprintable() for char in reason) or
            _emitted_sensitive(reason) or parsed_time is None or
            not _safe_identifier(item['pm_session_id'], SESSION_ID) or
            item['pm_session_id'] != pm_session_id):
        _fail('TASK_ABANDONMENT_INVALID')


def project_check_repair(record):
    """The recorded check repair of this Task, or None when it has none (#5112).

    Every reader goes through here. An entry that is not exactly one well-formed
    entry is refused, so damage never reads as "no repair".
    """
    if type(record) is not dict:
        _fail(PROJECT_CHECK_REPAIR_INVALID)
    if 'project_check_repair' not in record:
        return None
    entry = record['project_check_repair']
    if (type(entry) is not dict or set(entry) != _PROJECT_CHECK_REPAIR_FIELDS or
            type(record.get('project_id')) is not str or
            type(entry['executor_task']) is not str or
            re.fullmatch(r'[a-z0-9][a-z0-9-]{0,95}', entry['executor_task']) is None or
            type(entry['head_sha']) is not str or
            re.fullmatch(r'[0-9a-f]{40}', entry['head_sha']) is None or
            type(entry['check']) is not str or not entry['check'].strip() or
            len(entry['check']) > _PROJECT_CHECK_NAME_MAX or
            not entry['check'].isprintable() or
            not _hex64(entry['trust_digest']) or not _hex64(entry['packet_sha256']) or
            not _hex32(entry['repair_task_id']) or
            entry['repair_task_id'] == record.get('task_id') or
            entry['state'] not in ('CLAIMED', 'DISPATCHED') or
            not _valid_utc_seconds(entry['claimed_at'])):
        _fail(PROJECT_CHECK_REPAIR_INVALID)
    return entry


def check_repair_at_head(record):
    """The check repair entry of the head this Task stands at now, or None.

    For display only: the first result before a pull request exists, or the
    published head (#5187). None once the pull request stands at another head or
    has its review repair. The entry is not judged here.
    """
    entry, published = record.get('project_check_repair'), record.get('published_pr')
    if type(entry) is not dict or published is None:
        return entry if type(entry) is dict else None
    return (entry if type(published) is dict and not record.get('review_repair_claims') and
            entry.get('head_sha') == published.get('head_sha') else None)


def _check_project_check_repair_write(current, changes):
    """Admit only the first entry, its refresh before the start, and the start.

    After a pull request exists the first entry must name its published head, and
    no merge of it may have been started (#5187).
    """
    if 'project_check_repair' not in changes:
        return
    old = project_check_repair(current)
    new = project_check_repair(dict(current, **changes))
    if old is None:
        published = current.get('published_pr')
        at_head = ('published_pr' not in current or
                   type(published) is dict and published.get('head_sha') == new['head_sha'] and
                   current.get('merge_attempt') is None)
        allowed = (new['state'] == 'CLAIMED' and at_head and
                   not current.get('review_repair_claims') and
                   current.get('abandonment') is None)
    else:
        changed = {key for key in _PROJECT_CHECK_REPAIR_FIELDS if old[key] != new[key]}
        allowed = (not changed or old['state'] == 'CLAIMED' and (
            changed == {'state'} or changed <= _PROJECT_CHECK_REPAIR_REFRESHED))
    if not allowed:
        _fail(PROJECT_CHECK_REPAIR_TRANSITION_INVALID)


def _validate_review_repair_claims(record):
    if 'review_repair_claims' in record:
        claims = record['review_repair_claims']
        if type(claims) is not list or not 1 <= len(claims) <= 64:
            _fail('REVIEW_REPAIR_CLAIM_INVALID')
        identities = set()
        families = {}
        for item in claims:
            if (type(item) is not dict or
                    not _REVIEW_REPAIR_CLAIM_FIELDS.issubset(item) or
                    set(item) - _REVIEW_REPAIR_CLAIM_FIELDS - _REVIEW_REPAIR_OPTIONAL_FIELDS or
                    type(item.get('executor_task')) is not str or
                    not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,95}', item['executor_task']) or
                    type(item.get('pr')) is not int or not 1 <= item['pr'] <= 999999999 or
                    type(item.get('head_sha')) is not str or
                    re.fullmatch(r'[0-9a-f]{40}', item['head_sha']) is None or
                    type(review_classify.recorded_version(item)) is not int or not 1 <= review_classify.recorded_version(item) <= 9999 or
                    type(item.get('attempt')) is not int or
                    not 1 <= item['attempt'] <= REPAIR_CLAIMS_PER_FAMILY_MAX or
                    ('family' in item and
                     (type(item['family']) is not str or
                      re.fullmatch(r'[a-z0-9._-]{1,64}', item['family']) is None)) or
                    ('high_debug_report_sha256' in item and
                     (type(item['high_debug_report_sha256']) is not str or
                      re.fullmatch(r'[0-9a-f]{64}', item['high_debug_report_sha256']) is None)) or
                    ('high_debug_source_task' in item and
                     ('high_debug_report_sha256' not in item or
                      type(item['high_debug_source_task']) is not str or
                      re.fullmatch(r'[0-9a-f]{32}', item['high_debug_source_task']) is None or
                      item['high_debug_source_task'] == record['task_id'])) or
                    ('pm_guidance' in item and
                     (type(item['pm_guidance']) is not dict or
                      set(item['pm_guidance']) != _REVIEW_REPAIR_GUIDANCE_FIELDS or
                      not _safe_identifier(item['pm_guidance'].get('pm_session_id'), SESSION_ID) or
                      not _valid_utc_seconds(item['pm_guidance'].get('recorded_at')) or
                      not _hex64(item['pm_guidance'].get('sha256')))) or
                    item.get('state') not in ('CLAIMED', 'DISPATCHED', 'UNKNOWN', 'FAILED') or
                    (item.get('comment_id') is not None and
                     (type(item['comment_id']) is not int or item['comment_id'] < 0)) or
                    type(item.get('packet_sha256')) is not str or
                    re.fullmatch(r'[0-9a-f]{64}', item['packet_sha256']) is None or
                    type(item.get('claimed_at')) is not str or
                    re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ',
                                 item['claimed_at']) is None or
                    ('repair_task_id' in item and
                     (type(item['repair_task_id']) is not str or
                      not re.fullmatch(r'[0-9a-f]{32}', item['repair_task_id'])))):
                _fail('REVIEW_REPAIR_CLAIM_INVALID')
            identity = (item['pr'], item['head_sha'], review_classify.recorded_version(item), item['attempt'])
            if identity in identities:
                _fail('REVIEW_REPAIR_CLAIM_INVALID')
            identities.add(identity)
            family = item.get('family', f"pr-{item['pr']}")
            families.setdefault(family, []).append(item)
        for family_claims in families.values():
            if len(family_claims) > REPAIR_CLAIMS_PER_FAMILY_MAX:
                _fail('REVIEW_REPAIR_CLAIM_INVALID')
            if any(item.get('attempt') != index
                   for index, item in enumerate(family_claims, 1)):
                _fail('REVIEW_REPAIR_CLAIM_INVALID')
            # #1502 WP-D (D1): repair #2 may bind the RCA_CONFIRMED Debug on its
            # HEAD. #2367: one RCA_CONFIRMED of the family covers the family's
            # later repairs, so a claim that binds a report digest must name an
            # RCA_CONFIRMED entry of its family examined at its own HEAD or at
            # the HEAD of an earlier claim of the family. An old record (the
            # second claim on its HEAD, a third claim with a Debug on its HEAD)
            # meets this rule unchanged. A review claim (comment_id set, not an
            # '-ec2' family) from the fourth on must bind one.
            seen_heads = set()
            for position, item in enumerate(family_claims, 1):
                seen_heads.add(item['head_sha'])
                if (position > repair_policy.REVIEW_REPAIRS_WITHOUT_DEBUG and
                        item.get('comment_id') is not None and
                        not item.get('family', f"pr-{item['pr']}").endswith('-ec2') and
                        'high_debug_report_sha256' not in item):
                    _fail('REVIEW_REPAIR_CLAIM_INVALID')
                if ('high_debug_report_sha256' in item and
                        'high_debug_source_task' not in item and
                        not any(type(entry) is dict and entry.get('family') ==
                                item.get('family', f"pr-{item['pr']}") and
                                entry.get('no_pr') is not True and
                                entry.get('status') == 'RCA_CONFIRMED' and
                                entry.get('examined_sha') in seen_heads and
                                entry.get('report_sha256') ==
                                item['high_debug_report_sha256']
                                for entry in record.get('high_debug', []))):
                    _fail('REVIEW_REPAIR_CLAIM_INVALID')


def _validate(record, *, strict=True, repository_pattern=None):
    keys = set(record) - {'abandonment'} if type(record) is dict else set()
    merge_attempt = record.get('merge_attempt') if type(record) is dict else None
    published_pr = record.get('published_pr') if type(record) is dict else None
    keys.discard('merge_attempt')
    keys.discard('published_pr')
    keys.discard('publish_operations')
    keys.discard('review_exception')
    if 'lineage' in keys:
        keys.discard('lineage')
        _validate_lineage(record)
    if 'review_disputes' in keys:
        keys.discard('review_disputes')
        _validate_review_disputes(record)
    if 'waiting' in keys:
        keys.discard('waiting')
        _validate_waiting(record['waiting'])
    if 'continues' in keys:
        # #1502 WP-D L1: the optional predecessor Task; a record without it stays valid.
        keys.discard('continues')
        if not _hex32(record['continues']) or record['continues'] == record.get('task_id'):
            _fail('TASK_CONTINUES_INVALID')
    if 'issue' in keys:
        # #1817 W2a F1: optional host-recorded GitHub Issue number; records without it stay valid.
        keys.discard('issue')
        if type(record['issue']) is not int or not 1 <= record['issue'] <= MAX_TASK_ISSUE:
            _fail('TASK_ISSUE_INVALID')
    if PROJECT_BINDING_FIELDS & keys:
        # #3560: optional; a record without the binding stays valid and reads as before.
        keys -= PROJECT_BINDING_FIELDS
        if not _valid_project_binding(record):
            _fail(TASK_PROJECT_BINDING_INVALID)
    if 'merged_into' in keys:
        # #3308: optional; a record without it stays valid and reads exactly as before.
        keys.discard('merged_into')
        if not valid_merged_into(record['merged_into'], task_id=record.get('task_id')):
            _fail('TASK_MERGED_INTO_INVALID')
    if 'project_check_repair' in keys:
        # #5112: optional; a record without it stays valid and reads as before.
        keys.discard('project_check_repair')
        project_check_repair(record)
    if 'file_ops' in keys:
        keys.discard('file_ops')
        _validate_file_ops(record)
    if 'file_ops_evidence' in keys:
        keys.discard('file_ops_evidence')
        _validate_file_ops_evidence(record)
    if 'file_ops_reservation' in keys:
        keys.discard('file_ops_reservation')
        _validate_file_ops_reservation(record)
    if 'start_failures' in keys:
        # #2188: optional; a record without it stays valid.
        keys.discard('start_failures')
        _validate_start_failures(record)
    if 'read_scope_advice' in keys:
        # #2503: optional; a record without it stays valid.
        keys.discard('read_scope_advice')
        _validate_read_scope_advice(record['read_scope_advice'])
    if 'repair_packet' in keys:
        # #2188: optional; a record without it stays valid.
        keys.discard('repair_packet')
        _validate_repair_packet_text(record['repair_packet'])
    if type(record) is dict and 'pm_session_adoptions' in record:
        keys.discard('pm_session_adoptions')
    if _ARTIFACT_ADMISSION in keys:
        # #3833 F2: optional; a record without it reads exactly as before. Its
        # binding is checked with the artifact below; one that binds no
        # Developer artifact is refused here.
        keys.discard(_ARTIFACT_ADMISSION)
        if (record.get('schema_version') != 2 or
                not _artifact_admission_bound(record[_ARTIFACT_ADMISSION],
                                              record.get('developer'))):
            _fail('TASK_STORE_ARTIFACT_SENSITIVE')
    if (type(record) is not dict or
            (record.get('schema_version') == 1 and keys != _FIELDS_V1) or
            (record.get('schema_version') == 2 and keys not in
             (*_V2_REPAIR_OPTIONAL_BASES, *_V2_REPAIR_SHAPES, *_HIGH_DEBUG_VALID_SHAPES,
             *_REPAIR_CAP_OVERRIDE_VALID_SHAPES)) or
            record.get('schema_version') not in (1, 2)):
        _fail()
    if merge_attempt is not None:
        if (type(merge_attempt) is not dict or
                set(merge_attempt) != frozenset(('pr', 'head_sha', 'state', 'claimed_at')) or
                type(merge_attempt.get('pr')) is not int or
                not 1 <= merge_attempt['pr'] <= 9999999 or
                type(merge_attempt.get('head_sha')) is not str or
                re.fullmatch(r'[0-9a-f]{40}', merge_attempt['head_sha']) is None or
                merge_attempt.get('state') not in ('CLAIMED', 'UNKNOWN', 'MERGED') or
                type(merge_attempt.get('claimed_at')) is not str):
            _fail('TASK_MERGE_ATTEMPT_INVALID')
    if published_pr is not None:
        if (type(published_pr) is not dict or
                set(published_pr) != frozenset(('pr', 'head_sha', 'recorded_at')) or
                type(published_pr.get('pr')) is not int or
                not 1 <= published_pr['pr'] <= 9999999 or
                type(published_pr.get('head_sha')) is not str or
                re.fullmatch(r'[0-9a-f]{40}', published_pr['head_sha']) is None or
                not _valid_utc_seconds(published_pr.get('recorded_at'))):
            _fail('TASK_PUBLISHED_PR_INVALID')
    if 'publish_operations' in record:
        _validate_publish_operations(record)
    if 'review_exception' in record:
        _validate_review_exception(record['review_exception'])
    if (type(record['schema_version']) is not int or record['schema_version'] not in (1, 2) or
            not _safe_identifier(record['task_id'], TASK_ID) or
            not _safe_identifier(record['run_id'], TASK_ID) or
            not _safe_identifier(record['pm_session_id'], SESSION_ID) or
            type(record['state']) is not str or record['state'] not in STATES or
            type(record['created_at']) is not str or type(record['updated_at']) is not str):
        _fail()
    if 'abandonment' in record:
        _validate_abandonment(record['abandonment'], record['pm_session_id'])
    if 'pm_session_adoptions' in record:
        adoptions = record['pm_session_adoptions']
        if type(adoptions) is not list or len(adoptions) > PM_SESSION_ADOPTIONS_MAX:
            _fail('PM_SESSION_ADOPTION_INVALID')
        for item in adoptions:
            if (type(item) is not dict or
                    set(item) not in (_PM_ADOPTION_FIELDS, _PM_ADOPTION_AUDIT_FIELDS) or
                    not _safe_identifier(item.get('old_session_key'), SESSION_ID) or
                    not _safe_identifier(item.get('new_session_key'), SESSION_ID) or
                    (set(item) == _PM_ADOPTION_AUDIT_FIELDS and
                     not _valid_pm_adoption_audit(item))):
                _fail('PM_SESSION_ADOPTION_INVALID')
            try:
                stamp = datetime.strptime(item.get('at'), '%Y-%m-%dT%H:%M:%SZ')
            except (TypeError, ValueError):
                _fail('PM_SESSION_ADOPTION_INVALID')
            if stamp.strftime('%Y-%m-%dT%H:%M:%SZ') != item['at']:
                _fail('PM_SESSION_ADOPTION_INVALID')
    if 'completion_events' in record:
        _validate_completion_events(record)
        _validate_completion_tombstones(record)
    if 'high_debug' in record:
        entries = record['high_debug']
        if type(entries) is not list or len(entries) > 8:
            _fail('HIGH_DEBUG_INVALID')
        for item in entries:
            # #1502 WP-F: rules_sha256 is optional so older entries stay valid.
            # #3900: usage_reason is optional too, so entries written before it
            # (and legacy fixtures) stay valid without a migration.
            if (type(item) is not dict or
                set(item) - {'rules_sha256', 'no_pr', 'diagnosis_issue',
                             'usage_reason'} != _HIGH_DEBUG_FIELDS or
                ('diagnosis_issue' in item and
                 (item.get('no_pr') is not True or item.get('family') != 'no-pr' or
                  type(item['diagnosis_issue']) is not int or
                  not 1 <= item['diagnosis_issue'] <= 9999999)) or
                ('no_pr' in item and item['no_pr'] is not True) or
                ('rules_sha256' in item and
                 (type(item['rules_sha256']) is not str or
                  re.fullmatch(r'[0-9a-f]{64}', item['rules_sha256']) is None)) or
                # #3900: a reason only explains UNKNOWN usage and is one fixed code.
                ('usage_reason' in item and
                 (item.get('usage') != 'UNKNOWN' or
                  type(item['usage_reason']) is not str or
                  item['usage_reason'] not in HIGH_DEBUG_USAGE_REASONS)) or
                type(item.get('family')) is not str or re.fullmatch(r'[a-z0-9._-]{1,64}', item['family']) is None or
                type(item.get('examined_sha')) is not str or re.fullmatch(r'[0-9a-f]{40}', item['examined_sha']) is None or
                type(item.get('d6')) is not str or re.fullmatch(r'[a-z0-9][a-z0-9-]{0,95}', item['d6']) is None or
                type(item.get('model_requested')) is not str or type(item.get('model_observed')) is not str or
                type(item.get('effort_observed')) is not str or
                (item.get('failed_corrections') is not None and
                 (type(item['failed_corrections']) is not int or item['failed_corrections'] < 2)) or
                (item.get('early_reason') is not None and
                 (type(item['early_reason']) is not str or not 1 <= len(item['early_reason']) <= 300)) or
                ((item.get('failed_corrections') is None) == (item.get('early_reason') is None)) or
                type(item.get('report')) is not str or
                len(item['report'].encode('utf-8')) > 16384 or _emitted_sensitive(item['report']) or
                type(item.get('report_sha256')) is not str or re.fullmatch(r'[0-9a-f]{64}', item['report_sha256']) is None or
                hashlib.sha256(item['report'].encode('utf-8')).hexdigest() != item['report_sha256'] or
                (item.get('usage') != 'UNKNOWN' and type(item.get('usage')) is not dict) or
                type(item.get('recorded_at')) is not str or
                item.get('status') not in ('RCA_CONFIRMED', 'RCA_UNCONFIRMED', 'BLOCKED', 'REPORT_INVALID',
                                        'RUN_FAILED', 'RESERVED')):
                _fail('HIGH_DEBUG_INVALID')
    if 'repair_cap_override' in record:
        # #1502 WP-D D7: nothing writes this field any more and nothing reads
        # it to raise a cap; old records stay valid with the same shape check.
        item = record['repair_cap_override']
        if (type(item) is not dict or set(item) !=
                frozenset(('ref', 'rounds', 'recorded_at')) or
                not _valid_github_comment_url_shape(item.get('ref')) or
                type(item.get('rounds')) is not int or item['rounds'] < 3 or
                not _valid_utc_seconds(item.get('recorded_at'))):
            _fail('TASK_REPAIR_CAP_OVERRIDE_INVALID')
    if 'review_dispatch_claim' in record:
        claim = record['review_dispatch_claim']
        claims = [claim] if type(claim) is dict else claim
        if type(claims) is not list or not claims:
            _fail('REVIEW_DISPATCH_CLAIM_INVALID')
        identities = set()
        for item in claims:
            ruling_keys_count = sum(1 for key in ('purpose', 'dispute', 'reviewer') if key in item) if type(item) is dict else 0
            if (type(item) is not dict or
                    set(item) - frozenset(('failure_reason', 'binding_mismatch_keys',
                                           'rules_sha256', 'bind_failure_reason',
                                           'unknown_reason', 'exit_facts',
                                           'session_status',
                                           'review_kind', 'purpose', 'dispute',
                                           'reviewer', 'launch_refusal',
                                           'usage', 'usage_unknown',
                                           'comment_result', 'reviewer_route',
                                           'withheld_cause')) not in (
                        _REVIEW_DISPATCH_CLAIM_FIELDS,
                        _REVIEW_DISPATCH_CLAIM_FIELDS | frozenset(('review_result',)),
                        _REVIEW_DISPATCH_CLAIM_ACCOUNT_FIELDS,
                        _REVIEW_DISPATCH_CLAIM_ACCOUNT_FIELDS |
                        frozenset(('review_result',))) or
                    ruling_keys_count not in (0, 3) or
                    # #3899: only an ordinary formal non-Codex claim names the
                    # Claude route (security v93 F2: never a security claim).
                    ('reviewer_route' in item and
                     (item['reviewer_route'] != REVIEW_CLAIM_ROUTE_CLAUDE or
                      not claude_reviewer_claim(item))) or
                    ('launch_refusal' in item and
                     (not review_classify.names_ruling(item) or
                      item.get('state') != 'UNKNOWN' or
                      item.get('native_session_id') is not None or
                      type(item['launch_refusal']) is not dict or
                      set(item['launch_refusal']) != {'result', 'reason'} or
                      item['launch_refusal'].get('result') != 'REJECTED' or
                      item['launch_refusal'].get('reason') not in
                      ('OWNER_ASSIGNMENT_REQUIRED', 'OWNER_PAUSED'))) or
                    ('failure_reason' in item and
                     not _known_review_failure_reason(item['failure_reason'])) or
                    # #1909 item 1 (security v91): only an UNKNOWN claim, never with failure_reason.
                    ('bind_failure_reason' in item and
                     (not _known_bind_failure_reason(item['bind_failure_reason']) or
                      item.get('state') != 'UNKNOWN' or
                      'failure_reason' in item)) or
                    # #1019 C2: only an UNKNOWN claim without failure_reason or bind_failure_reason.
                    ('unknown_reason' in item and
                     (not _known_review_unknown_reason(item['unknown_reason']) or
                      item.get('state') != 'UNKNOWN' or
                      'failure_reason' in item or
                      'bind_failure_reason' in item)) or
                    # #3614: only an UNKNOWN dispute_ruling claim with no native_session_id.
                    ('session_status' in item and
                     (not _known_arbiter_session_status(item['session_status']) or
                      not review_classify.names_ruling(item) or
                      item.get('state') != 'UNKNOWN' or
                      item.get('native_session_id') is not None)) or
                    ('binding_mismatch_keys' in item and
                     not _valid_binding_mismatch_keys(item)) or
                    # #3253: only an UNKNOWN claim that carries an unknown_reason.
                    ('exit_facts' in item and
                     (not _valid_review_exit_facts(item['exit_facts']) or
                      item.get('state') != 'UNKNOWN' or
                      'unknown_reason' not in item)) or
                    # #1502 WP-F: sha256 of the exact Reviewer rule prefix sent.
                    ('rules_sha256' in item and
                     (type(item['rules_sha256']) is not str or
                      re.fullmatch(r'[0-9a-f]{64}', item['rules_sha256']) is None)) or
                    not review_classify.valid_recorded_kind(item) or
                    ('account' in item and
                     (type(item['account']) is not str or
                      _NAME.fullmatch(item['account']) is None)) or
                    type(item.get('executor_task')) is not str or
                    not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,95}', item['executor_task']) or
                    type(item.get('pr')) is not int or not 1 <= item['pr'] <= 999999999 or
                    type(item.get('head_sha')) is not str or
                    re.fullmatch(r'[0-9a-f]{40}', item['head_sha']) is None or
                    type(review_classify.recorded_version(item)) is not int or not 1 <= review_classify.recorded_version(item) <= 9999 or
                    item.get('state') not in ('CLAIMED', 'DISPATCHED', 'COMPLETED', 'UNKNOWN') or
                    (item.get('reviewer_task') is not None and
                     (type(item['reviewer_task']) is not str or
                      not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,95}', item['reviewer_task']))) or
                    (item.get('native_session_id') is not None and
                     (type(item['native_session_id']) is not str or
                      not 1 <= len(item['native_session_id']) <= 256 or
                      any(ord(c) < 0x20 or ord(c) == 0x7f for c in item['native_session_id']))) or
                    item.get('account_mode') not in ('EXPLICIT_CLAUDE_CONFIG_DIR',
                                                      'DEFAULT_SECOND_ACCOUNT',
                                                      'CODEX_CLI', 'ROLES',
                                                      'EXPLICIT', 'LEGACY',
                                                      'BUILTIN_DEFAULT') or
                    type(item.get('claimed_at')) is not str or
                    type(item.get('updated_at')) is not str or
                    (item['state'] == 'CLAIMED' and
                     (item['reviewer_task'] is None or item['native_session_id'] is not None)) or
                    (item['state'] == 'DISPATCHED' and
                     (item['reviewer_task'] is None or item['native_session_id'] is None)) or
                    (item['state'] == 'COMPLETED' and
                     (item['reviewer_task'] is None or item['native_session_id'] is None or
                      'review_result' not in item)) or
                    (item['state'] != 'COMPLETED' and 'review_result' in item)):
                _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            if 'usage' in item and 'usage_unknown' in item:
                _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            if 'comment_result' in item and not _valid_review_comment_result(record, item):
                _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            if 'withheld_cause' in item and not _valid_review_withheld_cause(item):
                _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            if 'usage' in item:
                try:
                    _validate_usage(item['usage'])
                except Exception:
                    _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            if 'usage_unknown' in item:
                unknown = item['usage_unknown']
                if (type(unknown) is not dict or set(unknown) != {'reason'} or
                        unknown['reason'] not in _REVIEW_USAGE_UNKNOWN_REASONS):
                    _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            if review_classify.has_purpose(item):
                dispute = item['dispute']
                disputes = record.get('review_disputes')
                if (not review_classify.names_ruling(item) or
                        type(item['reviewer']) is not str or
                        item['reviewer'] not in REVIEW_DISPUTE_REVIEWERS or
                        type(dispute) is not dict or
                        set(dispute) != _REVIEW_DISPUTE_CLAIM_DISPUTE_FIELDS or
                        type(dispute['pr']) is not int or dispute['pr'] != item['pr'] or
                        not _safe_identifier(dispute['finding_id'], REVIEW_DISPUTE_FINDING_ID) or
                        type(dispute['head_sha']) is not str or
                        dispute['head_sha'] != item['head_sha'] or
                        type(dispute['review_version']) is not int or
                        not 1 <= dispute['review_version'] <= 9999 or
                        not _hex64(dispute['dispute_text_sha256']) or
                        type(disputes) is not list or
                        not any(type(entry) is dict and
                                entry.get('pr') == dispute['pr'] and
                                entry.get('finding_id') == dispute['finding_id'] and
                                entry.get('head_sha') == dispute['head_sha'] and
                                entry.get('review_version') == dispute['review_version']
                                for entry in disputes)):
                    _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            if item['state'] == 'COMPLETED':
                result = item['review_result']
                task_binding = record.get('task_binding')
                if (type(result) is not dict or
                        result.get('task_id') != record.get('task_id') or
                        result.get('run_id') != record.get('run_id') or
                        type(task_binding) is not dict or
                        result.get('contract_digest') != task_binding.get('contract_digest') or
                        result.get('head') != item['head_sha'] or
                        type(result.get('review_text')) is not str):
                    _fail('REVIEW_DISPATCH_CLAIM_INVALID')
                if review_classify.has_purpose(item):
                    source = result.get('source')
                    expected_kinds = (('CODEX_JSONL',) if item['reviewer'] == 'codex-reviewer'
                                      else ('CLAUDE_TRANSCRIPT', 'CLAUDE_JSON'))
                    if (type(source) is not dict or
                            set(source) != frozenset(('kind', 'output_sha256')) or
                            source.get('kind') not in expected_kinds or
                            not _hex64(source.get('output_sha256'))):
                        _fail('REVIEW_DISPATCH_CLAIM_INVALID')
                    verdict = review_classify.ruling_result_word(result)
                    if verdict == review_classify.WORD_RULING:
                        if (set(result) != _REVIEW_DISPATCH_RESULT_FIELDS |
                                frozenset(('outcome', 'source')) or
                                result.get('outcome') not in REVIEW_DISPUTE_OUTCOMES or
                                not result['review_text'] or
                                len(result['review_text'].encode('utf-8', 'replace')) > 65536):
                            _fail('REVIEW_DISPATCH_CLAIM_INVALID')
                    elif verdict == review_classify.WORD_BLOCKED:
                        if (set(result) != _REVIEW_DISPATCH_RESULT_FIELDS |
                                frozenset(('source',)) or
                                result['review_text'] != ''):
                            _fail('REVIEW_DISPATCH_CLAIM_INVALID')
                    else:
                        _fail('REVIEW_DISPATCH_CLAIM_INVALID')
                elif set(result) == _CLAUDE_JSON_FIELDS:
                    if not _valid_claude_json_result(record, item):
                        _fail('REVIEW_DISPATCH_CLAIM_INVALID')
                elif set(result) == _REVIEW_CLAUDE_RESULT_FIELDS:
                    # #3899: an ordinary formal Claude Reviewer claim completed from
                    # its posted verdict and its own session transcript. Security
                    # v93 F1: its text must name the claim's own version and head
                    # and give the stored verdict word (read via review_classify).
                    if ('comment_result' in item or
                            _claude_reviewer_result_outcome(record, item) is None):
                        _fail('REVIEW_DISPATCH_CLAIM_INVALID')
                else:
                    if (set(result) != _REVIEW_DISPATCH_RESULT_FIELDS or
                            review_classify.formal_result_word(result) == review_classify.UNKNOWN or
                            len(result['review_text'].encode('utf-8', 'replace')) > 65536):
                        _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            identity = (item['pr'], item['head_sha'], review_classify.recorded_version(item))
            if identity in identities:
                _fail('REVIEW_DISPATCH_CLAIM_INVALID')
            identities.add(identity)
    _validate_review_repair_claims(record)
    if 'remote_test_receipts' in record:
        _validate_remote_test_receipts(record)
    if 'remote_test_outcomes' in record:
        _validate_remote_test_outcomes(record)
    if 'remote_test_dispatches' in record:
        _validate_remote_test_dispatches(record)
    for key in ('created_at', 'updated_at'):
        try:
            stamp = datetime.strptime(record[key], '%Y-%m-%dT%H:%M:%SZ')
        except (TypeError, ValueError):
            _fail()
        if stamp.strftime('%Y-%m-%dT%H:%M:%SZ') != record[key]:
            _fail()
    if 'dispatch_audit' in record:
        audit = record['dispatch_audit']
        if type(audit) is not list or len(audit) > 64:
            _fail()
        seen_attempts = set()
        for entry in audit:
            # #1019 A11 row 41: only a ROLE_TIMEOUT_RETRY entry has, and must
            # have, retry_phase; every other entry keeps its earlier shapes.
            role_retry = (type(entry) is dict and type(entry.get('action')) is str and
                          entry['action'] == 'ROLE_TIMEOUT_RETRY')
            phase_field = _DISPATCH_AUDIT_PHASE_FIELDS if role_retry else frozenset()
            if (type(entry) is not dict or set(entry) not in (
                    _DISPATCH_AUDIT_FIELDS | phase_field,
                    _DISPATCH_AUDIT_FIELDS | _DISPATCH_AUDIT_BINDING_FIELDS | phase_field,
                    _DISPATCH_AUDIT_FIELDS | _DISPATCH_AUDIT_BINDING_FIELDS | phase_field |
                    frozenset(('authorization_id',))) or
                    type(entry['attempt_id']) is not str or
                    re.fullmatch(r'[0-9a-f]{32}', entry['attempt_id']) is None or
                    entry['attempt_id'] in seen_attempts or
                    type(entry['worker_key']) is not str or
                    re.fullmatch(r'[a-z][a-z0-9-]{0,63}', entry['worker_key']) is None or
                    entry['action'] not in (
                        'DISPATCH', 'RETRY', 'REASSIGN', 'RECOVERY', 'REPAIR',
                        'TIMEOUT_CONTINUATION', 'REVIEWER_HANDOFF', 'REVIEWER_RETRY',
                        'COMMITTED_RESULT_CARRY', 'ROLE_TIMEOUT_RETRY', 'START_RETRY') or
                    (role_retry and (
                        type(entry['retry_phase']) is not str or
                        entry['retry_phase'] not in ('TRANSITION', 'ADAPTER') or
                        ('authorization_id' in entry and
                         entry['retry_phase'] != 'ADAPTER'))) or
                    entry['decision'] not in ('ALLOWED', 'BLOCKED') or
                    type(entry['reason_code']) is not str or
                    re.fullmatch(r'[A-Z0-9_]{1,64}', entry['reason_code']) is None or
                    (entry['policy_sha256'] is not None and
                     (type(entry['policy_sha256']) is not str or
                      re.fullmatch(r'[0-9a-f]{64}', entry['policy_sha256']) is None))):
                _fail()
            if _DISPATCH_AUDIT_BINDING_FIELDS.issubset(entry):
                if (type(entry['assignment_id']) is not str or
                        re.fullmatch(r'[0-9a-f]{32}', entry['assignment_id']) is None or
                        type(entry['source_sha']) is not str or
                        re.fullmatch(r'[0-9a-f]{40}', entry['source_sha']) is None or
                        type(entry['contract_digest']) is not str or
                        re.fullmatch(r'[0-9a-f]{64}', entry['contract_digest']) is None):
                    _fail()
            if 'authorization_id' in entry and (
                    type(entry['authorization_id']) is not str or
                    re.fullmatch(r'[0-9a-f]{32}', entry['authorization_id']) is None):
                _fail()
            try:
                stamp = datetime.strptime(entry['at'], '%Y-%m-%dT%H:%M:%SZ')
            except (TypeError, ValueError):
                _fail()
            if stamp.strftime('%Y-%m-%dT%H:%M:%SZ') != entry['at']:
                _fail()
            seen_attempts.add(entry['attempt_id'])
    for key in ('pm_provider_profile', 'pm_provider_type', 'pm_model',
                'backend_session_semantics', 'error_code'):
        value = record[key]
        if value is not None and (type(value) is not str or len(value) > 256):
            _fail()
    if (type(record['pm_provider_profile']) is not str or
            re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', record['pm_provider_profile']) is None):
        _fail()
    if record['pm_provider_type'] is not None and re.fullmatch(
            r'[a-z][a-z0-9-]{0,63}', record['pm_provider_type']) is None:
        _fail()
    if record['pm_model'] is not None and re.fullmatch(
            r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}', record['pm_model']) is None:
        _fail()
    if 'pm_route_binding' in record:
        route = record['pm_route_binding']
        if route is not None:
            if (type(route) is not dict or set(route) != {'type', 'model', 'base_url'} or
                    route['type'] != record['pm_provider_type'] or
                    route['model'] != record['pm_model']):
                _fail()
            base_url = route['base_url']
            if base_url is not None:
                try:
                    if type(base_url) is not str or len(base_url) > 2048:
                        _fail()
                    parsed = urlsplit(base_url)
                    hostname = parsed.hostname
                    if (any(c.isspace() or ord(c) < 32 for c in base_url) or
                            parsed.scheme.lower() not in ('http', 'https') or not hostname or
                            parsed.username is not None or parsed.password is not None or
                            parsed.path or parsed.query or parsed.fragment):
                        _fail()
                    hostname = hostname.rstrip('.').encode('idna').decode('ascii').lower()
                    port = parsed.port
                    if port is not None and not 1 <= port <= 65535:
                        _fail()
                    authority_host = '[' + hostname + ']' if ':' in hostname else hostname
                    scheme = parsed.scheme.lower()
                    if port is not None and not (scheme == 'http' and port == 80 or
                                                 scheme == 'https' and port == 443):
                        authority_host += ':' + str(port)
                    if base_url != scheme + '://' + authority_host:
                        _fail()
                except (AttributeError, UnicodeError, ValueError):
                    _fail()
        elif record['state'] == 'PM_RESPONDED':
            _fail()
    if record['native_session_id'] is not None:
        _fail()
    if record['backend_session_semantics'] not in (
            'EPHEMERAL_SINGLE_CALL', 'NO_NATIVE_SESSION_ID_EXPOSED', 'NOT_STARTED',
            'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL'):
        _fail()
    contract_raw = record['task_contract']
    if type(contract_raw) is not dict:
        _fail()
    try:
        contract = parse_task_contract(json.dumps(contract_raw, ensure_ascii=True,
                                                   separators=(',', ':')))
        binding = TaskBinding(**record['task_binding'])
    except Exception:
        _fail()
    if (contract.task_id != record['task_id'] or
            binding != contract.binding(record['run_id'])):
        _fail()
    state = record['state']
    request = record['request']
    response = record['response']
    if request is not None:
        try:
            request_size = len(request.encode('utf-8'))
        except (AttributeError, UnicodeError):
            _fail()
        if type(request) is not str or request_size > 5 * 1024 * 1024:
            _fail()
    if response is not None:
        try:
            response_size = len(response.encode('utf-8'))
        except (AttributeError, UnicodeError):
            _fail()
        if type(response) is not str or response_size > 5 * 1024 * 1024:
            _fail()
    if any(_emitted_sensitive(text) for text in (request, response) if text is not None):
        _fail()
    if state == 'INPUT_REJECTED':
        if record['request_sha256'] is not None:
            _fail()
    elif (type(record['request_sha256']) is not str or
          re.fullmatch(r'[0-9a-f]{64}', record['request_sha256']) is None):
        _fail()
    if request is not None and hashlib.sha256(request.encode('utf-8')).hexdigest() != record['request_sha256']:
        _fail()
    if type(record['usage']) is dict:
        try:
            _validate_usage(record['usage'])
        except Exception:
            _fail()
    elif record['usage'] is not None:
        _fail()
    if record['error_code'] is not None and re.fullmatch(r'[A-Z0-9_]{1,64}', record['error_code']) is None:
        _fail()
    if record['schema_version'] == 2:
        assignment = record['pm_assignment']
        if assignment is not None:
            if (type(assignment) is not dict or set(assignment) != _PM_ASSIGNMENT_FIELDS or
                    type(assignment['schema_version']) is not int or assignment['schema_version'] != 1 or
                    assignment['route'] not in ('company-gw', 'gw-agent', 'codex', 'opencode', 'agy', 'claude', 'none') or
                    assignment['risk'] not in ('LOW', 'OTHER') or
                    type(assignment['goal']) is not str or not assignment['goal'] or
                    len(assignment['goal'].encode('utf-8')) > 5 * 1024 * 1024 or
                    _emitted_sensitive(assignment['goal']) or
                    type(assignment['acceptance']) is not list or
                    not 1 <= len(assignment['acceptance']) <= 16 or
                    any(type(item) is not str or not item or len(item.encode('utf-8')) > 5 * 1024 * 1024 or
                        _emitted_sensitive(item) for item in assignment['acceptance'])):
                _fail()
        if 'pm_provenance' in record:
            provenance = record['pm_provenance']
            def unique_response_pairs(pairs):
                response_object = {}
                for key, value in pairs:
                    if key in response_object:
                        raise ValueError('duplicate JSON key')
                    response_object[key] = value
                return response_object

            try:
                response_object = json.loads(
                    record['response'], object_pairs_hook=unique_response_pairs,
                    parse_constant=lambda _: _fail())
                response_assignment = response_object.get('developer_assignment')
            except Exception:
                _fail()
            if (type(provenance) is not dict or
                    set(provenance) not in (_PM_PROVENANCE_FIELDS,
                                            _PM_PROVENANCE_FIELDS | _PM_SESSION_FIELDS) or
                    provenance['source'] != 'ACTIVE_PM_RUNTIME' or
                    provenance['provider_invoked'] is not False or
                    not _valid_pm_session_binding(record, provenance) or
                    provenance['usage_status'] != 'UNKNOWN' or
                    provenance['session_restored'] is not False or
                    provenance['automatic_callback'] is not False or
                    record['pm_provider_profile'] != 'active-pm-runtime' or
                    record['pm_provider_type'] not in ('active-pm-runtime', 'codex-cli') or
                    record['pm_model'] is not None or
                    record['pm_route_binding'] != {
                        'type': record['pm_provider_type'], 'model': None, 'base_url': None} or
                    record['backend_session_semantics'] != 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL' or
                    record['native_session_id'] is not None or
                    record['state'] != 'PM_RESPONDED' or
                    record['request'] is None or not record['response'] or
                    record['request_sha256'] is None or record['usage'] is not None or
                    record['error_code'] is not None or
                    type(assignment) is not dict or
                    assignment.get('route') not in ('company-gw', 'gw-agent', 'opencode', 'codex', 'agy', 'claude') or
                    assignment.get('risk') != 'LOW' or
                    type(response_object) is not dict or
                    set(response_object) != {
                        'schema_version', 'summary', 'developer_assignment'} or
                    type(response_object['schema_version']) is not int or
                    response_object['schema_version'] != 1 or
                    type(response_object['summary']) is not str or
                    _emitted_sensitive(response_object['summary']) or
                    type(response_assignment) is not dict or
                    assignment != {'schema_version': 1, **_current_route(response_assignment)}):
                _fail()
        elif record['backend_session_semantics'] == 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL':
            _fail()
        developer = record['developer']
        if developer is not None:
            # #1815: the shapes carry the optional run timeout; legacy records omit it.
            # The validated --data-class a gw-agent delegate stored is an optional
            # key on every shape; legacy records omit it. So are the #1824
            # Claude no_changes_diagnosis and the #2275 Claude
            # claude_failure_evidence, each checked strictly below.
            if (type(developer) is not dict or
                    frozenset(developer) - _DEVELOPER_OPTIONAL_FIELDS
                    not in _DEVELOPER_RECORD_SHAPES):
                _fail()
            if ('card_delivery' in developer and
                    not _valid_card_delivery(developer)):
                _fail('CARD_DELIVERY_INVALID')
            if (_DIRECT_DISPATCH_BOUNDARY in developer and
                    (developer.get('provider_profile') not in _DISPATCH_BOUNDARY_PROFILES or
                     developer.get(_DIRECT_DISPATCH_BOUNDARY) not in ('PREPARED', 'STARTING', 'STOPPED') or
                     developer['state'] == 'DEVELOPER_PENDING' or
                     (developer[_DIRECT_DISPATCH_BOUNDARY] == 'PREPARED' and
                      developer['state'] == 'DEVELOPER_DISPATCHING' and
                      developer.get('execution') is not None))):
                _fail('DIRECT_DISPATCH_BOUNDARY_INVALID')
            if developer.get(_DIRECT_DISPATCH_BOUNDARY) == 'STOPPED':
                execution = developer.get('execution')
                if (developer.get('provider_profile') != 'opencode' or
                        developer.get('state') != 'DEVELOPER_OUTCOME_UNKNOWN' or
                        type(execution) is not dict or execution.get('cleanup_status') != 'CONFIRMED' or
                        execution.get('native_session_id') is not None or
                        execution.get('stdout_sha256') is not None or
                        type(execution.get('process_exit_code')) is not int or
                        execution['process_exit_code'] == 0):
                    _fail('DIRECT_DISPATCH_BOUNDARY_INVALID')
            if (_DIRECT_HANDOFF_HISTORY in developer and
                    (not _valid_direct_handoffs(developer[_DIRECT_HANDOFF_HISTORY]) or
                     developer[_DIRECT_HANDOFF_HISTORY][-1]['new_assignment'] !=
                     developer.get('assignment_id'))):
                _fail('DIRECT_REASSIGN_HISTORY_INVALID')
            if ('no_changes_diagnosis' in developer and
                    not _valid_no_changes_diagnosis(developer)):
                _fail()
            if ('claude_failure_evidence' in developer and
                    not valid_claude_failure_evidence_record(developer)):
                _fail()
            if AUTH_REFUSED_AT in developer and not _valid_auth_refusal_time(developer):
                _fail()
            if ('stderr_excerpt' in developer and
                    not _valid_reported_text(developer['stderr_excerpt'],
                                             DEVELOPER_STDERR_EXCERPT_MAX_BYTES)):
                _fail()
            if ('error_cause' in developer and
                    (type(developer['error_cause']) is not str or
                     _ERROR_CAUSE.fullmatch(developer['error_cause']) is None)):
                _fail()
            if ('error_cause_detail' in developer and
                    (type(developer['error_cause_detail']) is not str or
                     _ERROR_CAUSE.fullmatch(developer['error_cause_detail']) is None or
                     'error_cause' not in developer)):
                _fail()
            if 'model_provenance' in developer and not valid_model_provenance(developer):
                _fail()
            if ('quota_basis' in developer and
                    not valid_quota_basis(developer['quota_basis'],
                                          developer.get('provider_profile'))):
                _fail()
            if ('data_class' in developer and
                    (developer.get('provider_profile') != 'gw-agent' or
                     type(developer['data_class']) is not str or
                     developer['data_class'] not in _DEVELOPER_DATA_CLASSES)):
                _fail()
            if ('timeout_seconds' in developer and
                    (type(developer['timeout_seconds']) is not int or
                     not 1 <= developer['timeout_seconds'] <= _developer_timeout_max_seconds())):
                _fail()
            if ('account' in developer and
                    (type(developer['account']) is not str or
                     _NAME.fullmatch(developer['account']) is None)):
                _fail()
            if ('executor_task_id' in developer and
                    not _safe_identifier(developer['executor_task_id'], D6_TASK_ID)):
                _fail()
            if 'reported' in developer:
                reported = developer['reported']
                if (type(reported) is not dict or not reported or
                        not set(reported).issubset(_DEVELOPER_REPORTED_FIELDS)):
                    _fail()
                if 'summary' in reported and (
                        not _valid_reported_text(reported['summary'], 8 * 1024)):
                    _fail()
                if 'self_review' in reported and (
                        not _valid_reported_text(reported['self_review'], 8 * 1024)):
                    _fail()
                if 'tests' in reported:
                    tests = reported['tests']
                    if (type(tests) is not list or len(tests) > 32 or
                            any(not _valid_reported_text(item, 1024) for item in tests)):
                        _fail()
                try:
                    reported_size = len(json.dumps(
                        reported, ensure_ascii=True, sort_keys=True,
                        separators=(',', ':')).encode('ascii'))
                except (TypeError, UnicodeError):
                    _fail()
                if reported_size > 8 * 1024:
                    _fail()
            if ('outside_reads' in developer and
                    not valid_outside_reads(developer['outside_reads'])):
                _fail('TASK_OUTSIDE_READS_INVALID')
            _check_developer_run_place(developer)
            _check_developer_commands(developer)
            _check_developer_practice(developer)
            _check_developer_test_requests(developer)
            _check_developer_sandbox_evidence(developer)
            _check_developer_run_counts(developer)
            if developer_stopped_run.FIELD in developer and not developer_stopped_run.valid(developer):
                _fail('DEVELOPER_STOPPED_RUN_INVALID')
            if 'd6_partial_work' in developer:
                partial = developer['d6_partial_work']
                if (developer.get('provider_profile') not in ('claude', 'agy') or
                        developer.get('state') != 'BLOCKED' or
                        developer.get('error_code') != 'ROUTE_OUTPUT_TOO_LARGE' or
                        not (type(partial) is bool or partial == 'UNKNOWN')):
                    _fail()
            if (not _safe_identifier(developer['assignment_id'], TASK_ID) or
                    developer['selection_source'] not in ('PM', 'USER') or
                    developer['state'] not in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING',
                                               'DEVELOPER_RESPONDED',
                                               'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTCOME_UNKNOWN',
                                               'DEVELOPER_OUTPUT_REJECTED', 'BLOCKED') or
                    developer['provider_profile'] not in ('company-gw', 'codex', 'opencode', 'claude', 'agy', 'gw-agent') or
                    developer['provider_type'] not in (
                        None, 'openai-compatible', 'codex-cli', 'opencode-cli', 'agy-cli', 'gw-agent-cli', 'claude-cli') or
                    developer['backend_session_semantics'] not in (
                        'NO_NATIVE_SESSION_ID_EXPOSED', 'CLI_REPORTED_SESSION_ID') or
                    not _safe_identifier(developer['session_id'], DEV_SESSION_ID) or
                    type(developer['source_sha']) is not str or
                    re.fullmatch(r'[0-9a-f]{40}', developer['source_sha']) is None or
                    developer['source_sha_binding'] not in
                    ('UNVERIFIED_CALLER_INPUT', 'D6_REGISTRY_OBSERVED') or
                    type(developer['context_sha256']) is not str or
                    re.fullmatch(r'[0-9a-f]{64}', developer['context_sha256']) is None or
                    type(developer['egress_basis']) is not str or
                    not developer['egress_basis'] or len(developer['egress_basis'].encode('utf-8')) > 512 or
                    _emitted_sensitive(developer['egress_basis']) or
                    type(developer['input_bytes']) is not int or
                    not 1 <= developer['input_bytes'] <= 5 * 1024 * 1024 or
                    (developer['max_tokens'] is not None and
                     (type(developer['max_tokens']) is not int or
                      not 1 <= developer['max_tokens'] <= 1_000_000)) or
                    developer['artifact_format'] != 'unified_diff' or
                    type(developer['created_at']) is not str):
                _fail()
            if 'owner_assignment_ref' in developer:
                from .worker_dispatch import owner_comment_ref
                ref = developer['owner_assignment_ref']
                # #785 M18 / #1502 WP-C: AGY and Claude Developer dispatch is decided
                # by the live gate, so their records may carry None; any non-None
                # ref must still be valid.
                ref_optional = (developer['provider_profile'] in ('agy', 'claude') and
                                ref is None)
                try:
                    valid_owner_ref = ref_optional
                    if not valid_owner_ref:
                        pattern = (repository_pattern if repository_pattern is not None
                                   else owner_comment_ref())
                        valid_owner_ref = (type(ref) is str and
                                           pattern.fullmatch(ref) is not None)
                except LLMToolError:
                    _fail('TASK_STORE_REPOSITORY_CONFIG_INVALID')
                if developer['provider_profile'] not in ('claude', 'agy') or not valid_owner_ref:
                    _fail()
            if developer['provider_profile'] == 'agy' and 'owner_assignment_ref' not in developer:
                _fail()
            if 'audit_sha256' in developer and (
                    developer['provider_profile'] != 'gw-agent' or
                    type(developer.get('audit_sha256')) is not str or
                    re.fullmatch(r'[0-9a-f]{64}', developer['audit_sha256']) is None or
                    type(developer.get('audit_copy_path_sha256')) is not str or
                    re.fullmatch(r'[0-9a-f]{64}', developer['audit_copy_path_sha256']) is None):
                _fail()
            if 'changed_files' in developer and (
                    developer['provider_profile'] != 'gw-agent' or
                    type(developer['changed_files']) is not list or
                    len(developer['changed_files']) > 200 or
                    any(type(path) is not str or not path or len(path) > 512 or
                        path.startswith('/') or '\\' in path or
                        any(part in ('', '.', '..') for part in path.split('/'))
                        for path in developer['changed_files'])):
                _fail()
            if 'normalizations' in developer:
                tokens = developer['normalizations']
                if (developer['state'] != 'DEVELOPER_RESPONDED' or
                        type(tokens) is not list or len(tokens) > 5 or
                        any(token not in ('OUTER_FENCE_STRIPPED', 'DIFF_HEADER_ADDED',
                                          'BARE_BLANK_CONTEXT_SPACED',
                                          'HUNK_COUNTS_RECOUNTED',
                                          'HUNK_REANCHORED') for token in tokens) or
                        len(tokens) != len(set(tokens))):
                    _fail()
            if 'rejection_detail' in developer:
                detail = developer['rejection_detail']
                if (developer['state'] != 'DEVELOPER_OUTPUT_REJECTED' or
                        type(detail) is not dict or set(detail) != {'reason', 'hunk'} or
                        detail['reason'] not in (
                            'SOURCE_UNREADABLE', 'SECTION_HEADER_INVALID',
                            'HUNK_HEADER_INVALID', 'HUNK_LINE_UNPREFIXED',
                            'OLD_SIDE_NOT_FOUND', 'OLD_SIDE_AMBIGUOUS',
                            'HUNKS_OVERLAP', 'NO_CHANGE', 'STRICT_PARSE',
                            'APPLY_CHECK_FAILED') or
                        (detail['hunk'] is not None and
                         (type(detail['hunk']) is not int or detail['hunk'] < 0))):
                    _fail()
            if 'rejected_output_capture' in developer:
                capture = developer['rejected_output_capture']
                invalid_final_capture = (
                    developer.get('result_status') == 'UNVERIFIED' and
                    developer.get('final_answer') == 'INVALID')
                if ((developer['state'] != 'DEVELOPER_OUTPUT_REJECTED' and
                     not invalid_final_capture) or
                        type(capture) is not dict or set(capture) != {'ref', 'sha256'} or
                        type(capture['ref']) is not str or
                        re.fullmatch(r'rejected-developer-output/[0-9a-f]{32}-[0-9a-f]{16}\.txt',
                                     capture['ref']) is None or
                        type(capture['sha256']) is not str or
                        re.fullmatch(r'[0-9a-f]{64}', capture['sha256']) is None):
                    _fail()
            if 'result_status' in developer or 'final_answer' in developer:
                execution = developer.get('execution')
                if (developer['provider_profile'] != 'codex' or
                        developer['state'] != 'DEVELOPER_RESPONDED' or
                        developer.get('result_status') != 'UNVERIFIED' or
                        developer.get('final_answer') != 'INVALID' or
                        developer.get('error_code') is not None or
                        'rejected_output_capture' not in developer or
                        type(execution) is not dict or execution.get('status') != 'DONE' or
                        execution.get('process_exit_code') != 0 or
                        execution.get('cleanup_status') != 'CONFIRMED'):
                    _fail()
            if (developer['provider_profile'] == 'company-gw' and
                    (developer['provider_type'] not in (None, 'openai-compatible') or
                     developer['backend_session_semantics'] != 'NO_NATIVE_SESSION_ID_EXPOSED')):
                _fail()
            if (developer['provider_profile'] == 'opencode' and
                    (developer['provider_type'] not in (None, 'opencode-cli') or
                     developer['backend_session_semantics'] != 'CLI_REPORTED_SESSION_ID' or
                     not (developer['model'] is None or is_valid_model(developer['model'])))):
                _fail()
            if (developer['provider_profile'] == 'codex' and
                    (developer['provider_type'] not in (None, 'codex-cli') or
                     developer['backend_session_semantics'] not in
                        ('NO_NATIVE_SESSION_ID_EXPOSED', 'CLI_REPORTED_SESSION_ID') or
                     developer['max_tokens'] is not None)):
                _fail()
            if (developer['provider_profile'] == 'agy' and
                    (developer['provider_type'] not in (None, 'agy-cli') or
                     developer['backend_session_semantics'] != 'CLI_REPORTED_SESSION_ID' or
                     developer['max_tokens'] is not None)):
                _fail()
            if (developer['provider_profile'] == 'gw-agent' and
                    (developer['provider_type'] not in (None, 'gw-agent-cli') or
                     developer['backend_session_semantics'] != 'CLI_REPORTED_SESSION_ID' or
                     developer['max_tokens'] is not None)):
                _fail()
            if developer['provider_profile'] == 'claude':
                semantics = developer['backend_session_semantics']
                record_only = semantics == 'NO_NATIVE_SESSION_ID_EXPOSED'
                cli_route = semantics == 'CLI_REPORTED_SESSION_ID'
                if ('owner_assignment_ref' not in developer or
                        (record_only and (developer['provider_type'] is not None or
                         developer['state'] not in ('DEVELOPER_PENDING', 'DEVELOPER_RESPONDED') or
                         (developer['state'] == 'DEVELOPER_PENDING' and 'claude_result' in developer) or
                         (developer['state'] == 'DEVELOPER_RESPONDED' and
                          ('claude_result' not in developer or developer['artifact'] is not None or
                           developer['usage'] is not None or developer['error_code'] is not None or
                           developer['model'] is not None)))) or
                        (cli_route and (developer['provider_type'] not in (None, 'claude-cli') or
                         developer['max_tokens'] is not None or 'executor_task_id' not in developer or
                         'claude_result' in developer or
                         type(developer.get('direct_result_callback')) is not dict or
                         developer['direct_result_callback'].get('executor_task_id') !=
                         developer.get('executor_task_id')))):
                    _fail()
            if 'claude_result' in developer:
                result = developer['claude_result']
                if (developer['provider_profile'] != 'claude' or
                        developer.get('backend_session_semantics') != 'NO_NATIVE_SESSION_ID_EXPOSED' or
                        type(result) is not dict or
                        set(result) != {'executor_task_id', 'head_sha', 'recorded_at'} or
                        not _safe_identifier(result['executor_task_id'], D6_TASK_ID) or
                        type(result['head_sha']) is not str or
                        re.fullmatch(r'[0-9a-f]{40}', result['head_sha']) is None or
                        type(result['recorded_at']) is not str or
                        re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z',
                                     result['recorded_at']) is None):
                    _fail()
            if 'execution' in developer:
                execution = _execution_without_provider_evidence(
                    developer['execution'], developer['provider_profile'])
                if execution is not None:
                    if (developer['provider_profile'] not in (
                            'opencode', 'codex', 'agy', 'claude', 'gw-agent') or
                            type(execution) is not dict or
                            set(execution) not in (
                                _DIRECT_EXECUTION_FIELDS, _DIRECT_EXECUTION_BINDING_FIELDS,
                                _DIRECT_EXECUTION_LAUNCH_FIELDS,
                                *_DEVELOPER_EXECUTION_DIFF_SHAPES) or
                            (set(execution) == _DIRECT_EXECUTION_LAUNCH_FIELDS and
                             (developer['provider_profile'] not in (
                                 'codex', 'opencode', 'agy', 'claude') or
                              execution['status'] != 'RUNNING' or
                              type(execution['child_pid']) is not int or
                              execution['child_pid'] <= 0 or
                              type(execution['child_pgid']) is not int or
                              execution['child_pgid'] <= 0 or
                              type(execution['child_start_time']) is not str or
                              re.fullmatch(r'[A-Za-z0-9 :_-]{1,64}',
                                           execution['child_start_time']) is None)) or
                            ('native_session_binding' in execution and
                             (developer['provider_profile'] != 'codex' or
                              type(execution['native_session_binding']) is not str or
                              re.fullmatch(r'[A-Z0-9_]{1,64}',
                                           execution['native_session_binding']) is None)) or
                            # #1019 A11 row 41: OpenCode records its own timeout
                            # as TIMEOUT too, so an eligible OPENCODE_TIMEOUT can be
                            # stored with its diff evidence (checked below).
                            execution['status'] not in (
                                ('SUCCEEDED', 'FAILED', 'UNKNOWN', 'RUNNING', 'TIMEOUT', 'BLOCKED')
                                if developer['provider_profile'] == 'opencode' else
                                ('DONE', 'FAILED', 'UNKNOWN', 'BLOCKED', 'TIMEOUT',
                                 'RUNNING')) or
                            ((execution['status'] == 'RUNNING') !=
                             (set(execution) == _DIRECT_EXECUTION_LAUNCH_FIELDS)) or
                            (execution['status'] == 'RUNNING' and
                             developer['state'] != 'DEVELOPER_DISPATCHING') or
                            (execution['native_session_id'] is not None and
                             (type(execution['native_session_id']) is not str or
                              re.fullmatch(
                                  r'ses_[A-Za-z0-9]{1,100}' if developer['provider_profile'] == 'opencode'
                                  else r'[A-Za-z0-9_-]{8,128}' if developer['provider_profile'] == 'agy'
                                  else r'[0-9a-fA-F-]{16,64}',
                                  execution['native_session_id']) is None)) or
                            (execution['process_exit_code'] is not None and
                             (type(execution['process_exit_code']) is not int or
                              not -127 <= execution['process_exit_code'] <= 255)) or
                            (execution['stdout_sha256'] is not None and
                             (type(execution['stdout_sha256']) is not str or
                              re.fullmatch(r'[0-9a-f]{64}', execution['stdout_sha256']) is None)) or
                            (execution['elapsed_ms'] is not None and
                             (type(execution['elapsed_ms']) is not int or
                              not 0 <= execution['elapsed_ms'] <= 86_400_000)) or
                            (execution['source_bytes'] is not None and
                             # A finished run is recorded whatever the total
                             # size of the files it was given (no upper bound).
                             (type(execution['source_bytes']) is not int or
                              execution['source_bytes'] < 0)) or
                            (execution['source_file_count'] is not None and
                             (type(execution['source_file_count']) is not int or
                              not 1 <= execution['source_file_count'] <=
                              DEVELOPER_TASK_MAX_PATHS)) or
                            (execution['source_manifest_sha256'] is not None and
                             (type(execution['source_manifest_sha256']) is not str or
                              re.fullmatch(r'[0-9a-f]{64}',
                                           execution['source_manifest_sha256']) is None)) or
                            execution['cleanup_status'] not in ('CONFIRMED', 'UNKNOWN') or
                            execution['usage_source'] not in ('CLI_REPORTED', 'UNKNOWN')):
                        _fail()
                    # #1019 A11 row 41: a route's own exact timeout code may also
                    # record its diff evidence (design section 3.4), with the
                    # same status, shape and base checks as the Codex timeout.
                    from .role_timeout import ROUTE_TIMEOUT_CODES
                    profile = developer.get('provider_profile')
                    diff_route = ((profile == 'codex' and
                                   developer.get('error_code') == 'CODEX_TIMEOUT_WITH_CHANGES') or
                                  (type(profile) is str and profile in ROUTE_TIMEOUT_CODES and
                                   type(developer.get('error_code')) is str and
                                   developer['error_code'] == ROUTE_TIMEOUT_CODES[profile]))
                    if set(execution) in _DEVELOPER_EXECUTION_DIFF_SHAPES and (
                            not diff_route or
                            execution['status'] != 'TIMEOUT' or
                            type(execution.get('diff_sha256')) is not str or
                            re.fullmatch(r'[0-9a-f]{64}', execution['diff_sha256']) is None or
                            type(execution.get('diff_base_sha')) is not str or
                            re.fullmatch(r'[0-9a-f]{40}', execution['diff_base_sha']) is None or
                            execution['diff_base_sha'] != developer['source_sha']):
                        _fail()
                    if (execution['status'] in ('SUCCEEDED', 'DONE') or
                            developer.get('error_code') in DEVELOPER_MARKER_CODES.values()) and (
                            execution['native_session_id'] is None or
                            execution['process_exit_code'] != 0 or
                            execution['stdout_sha256'] is None or
                            (developer['provider_profile'] == 'opencode' and
                             (execution['source_bytes'] is None or
                              execution['source_file_count'] is None or
                              execution['source_manifest_sha256'] is None)) or
                            execution['cleanup_status'] != 'CONFIRMED'):
                        _fail()
                    source_observation = (execution['source_bytes'],
                                         execution['source_file_count'],
                                         execution['source_manifest_sha256'])
                    if any(value is None for value in source_observation) and not all(
                            value is None for value in source_observation):
                        _fail()
            elif developer['provider_profile'] == 'opencode':
                _fail()
            try:
                stamp = datetime.strptime(developer['created_at'], '%Y-%m-%dT%H:%M:%SZ')
            except (TypeError, ValueError):
                _fail()
            if stamp.strftime('%Y-%m-%dT%H:%M:%SZ') != developer['created_at']:
                _fail()
            model = developer['model']
            if model is not None and (type(model) is not str or len(model) > 256):
                _fail()
            for field in ('read_paths', 'write_paths'):
                values = developer[field]
                if (type(values) is not list or not values or
                        len(values) > DEVELOPER_TASK_MAX_PATHS or
                        any(type(item) is not str or not item or len(item) > 512 or
                            item.startswith('/') or '\\' in item or
                            any(part in ('', '.', '..') for part in item.split('/')) or
                            any(ord(char) < 0x20 or ord(char) >= 0x7f for char in item)
                            for item in values) or values != sorted(set(values))):
                    _fail()
            if not set(developer['write_paths']).issubset(developer['read_paths']):
                _fail()
            acceptance = developer['acceptance']
            if (type(acceptance) is not list or not 1 <= len(acceptance) <= 16 or
                    any(type(item) is not str or not item or len(item.encode('utf-8')) > 5 * 1024 * 1024
                        for item in acceptance)):
                _fail()
            artifact = developer['artifact']
            artifact_sha = developer['artifact_sha256']
            if artifact is not None:
                if (type(artifact) is not str or len(artifact.encode('utf-8')) > MAX_ARTIFACT_BYTES or
                        type(artifact_sha) is not str or
                        hashlib.sha256(artifact.encode('utf-8')).hexdigest() != artifact_sha):
                    _fail()
                if _ARTIFACT_ADMISSION in record:
                    # #3833 F2: admitted when written; a read checks only that
                    # the recorded admission still binds this artifact digest.
                    if not _artifact_admission_bound(record[_ARTIFACT_ADMISSION], developer):
                        _fail('TASK_STORE_ARTIFACT_SENSITIVE')
                elif _emitted_sensitive(_added_diff_content(artifact)):
                    # #2532 follow-up: name the refusal (a fixed code, never the
                    # content) so a Developer route can record why it was refused.
                    _fail('TASK_STORE_ARTIFACT_SENSITIVE')
            elif artifact_sha is not None:
                _fail()
            usage = developer['usage']
            if usage is not None:
                try:
                    _validate_usage(usage)
                except Exception:
                    _fail()
            if developer['error_code'] is not None and (
                    type(developer['error_code']) is not str or
                    re.fullmatch(r'[A-Z0-9_]{1,64}', developer['error_code']) is None):
                _fail()
            dev_state = developer['state']
            if developer['provider_profile'] == 'gw-agent':
                if (dev_state == 'DEVELOPER_RESPONDED' and
                        (type(model) is not str or _SERVED_MODEL.fullmatch(model) is None)):
                    _fail()
                if (type(usage) is dict and 'served_model' in usage and
                        usage['served_model'] != model):
                    _fail()
            if 'blocked_reason' in developer:
                reason = developer['blocked_reason']
                execution = developer.get('execution')
                agy_isolation_block = (
                    developer['provider_profile'] == 'agy' and
                    developer['state'] == 'BLOCKED' and
                    developer['error_code'] == 'BLOCKED_WRITE_ISOLATION' and
                    reason in ('BLOCKED_WRITE_ISOLATION', 'UNSUPPORTED_BOUNDARY',
                               'BOUNDARY_PREPARATION_FAILED', 'BOUNDARY_UNVERIFIED'))
                agy_dispatch_block = (
                    developer['provider_profile'] == 'agy' and
                    developer['state'] == 'BLOCKED' and
                    developer['error_code'] == 'AGY_DISPATCH_DENIED' and
                    reason == 'OWNER_DISPATCH_DENIED')
                claude_isolation_block = (
                    developer['provider_profile'] == 'claude' and
                    developer['state'] == 'BLOCKED' and
                    developer['error_code'] == 'BLOCKED_WRITE_ISOLATION' and
                    reason in ('BLOCKED_WRITE_ISOLATION', 'UNSUPPORTED_BOUNDARY',
                               'BOUNDARY_PREPARATION_FAILED', 'BOUNDARY_UNVERIFIED'))
                claude_dispatch_block = (
                    developer['provider_profile'] == 'claude' and
                    developer['state'] == 'BLOCKED' and
                    developer['error_code'] == 'CLAUDE_DISPATCH_DENIED' and
                    reason == 'OWNER_DISPATCH_DENIED')
                codex_block = (
                    developer['provider_profile'] == 'codex' and
                    developer['state'] == 'DEVELOPER_OUTCOME_UNKNOWN' and
                    developer['error_code'] == 'CODEX_BLOCKED' and
                    type(execution) is dict and execution.get('status') == 'BLOCKED')
                # #1606: AGY_EXIT_NONZERO keeps a bounded, screened exit diagnostic.
                agy_exit_block = (
                    developer['provider_profile'] == 'agy' and
                    developer['state'] == 'BLOCKED' and
                    developer['error_code'] == 'AGY_EXIT_NONZERO' and
                    type(reason) is str and reason.startswith('exit_code='))
                if (not (agy_isolation_block or agy_dispatch_block or claude_isolation_block or
                         claude_dispatch_block or codex_block or agy_exit_block) or
                        type(reason) is not str or
                        len(reason.encode('utf-8')) > 2048 or
                        any((ord(char) < 32 and char not in '\t\n\r') or
                            127 <= ord(char) <= 159 or
                            unicodedata.category(char) == 'Cf'
                            for char in reason) or _emitted_sensitive(reason)):
                    _fail()
            expected_provider = {
                'company-gw': 'openai-compatible',
                'codex': 'codex-cli',
                'opencode': 'opencode-cli',
                'agy': 'agy-cli',
                'gw-agent': 'gw-agent-cli',
                'claude': ('claude-cli' if developer.get('backend_session_semantics') ==
                           'CLI_REPORTED_SESSION_ID' else None),
            }.get(developer['provider_profile'])
            token_cap_required = not (
                developer['provider_profile'] in ('codex', 'agy', 'gw-agent', 'claude') and
                developer['provider_type'] in ('codex-cli', 'agy-cli', 'gw-agent-cli', 'claude-cli'))
            if dev_state == 'DEVELOPER_PENDING' and (
                    developer['provider_type'] is not None or developer['model'] is not None or
                    artifact is not None or usage is not None or developer['error_code'] is not None):
                _fail()
            if 'progress' in developer:
                progress = developer['progress']
                if (developer['provider_profile'] not in ('agy', 'claude') or
                        developer['state'] != 'BLOCKED' or type(progress) is not dict or
                        set(progress) != {'state', 'head_sha', 'changed_files',
                                          'unfinished_checks', 'session_id'} or
                        progress.get('state') != 'QUOTA_EXHAUSTED' or
                        (progress.get('head_sha') != 'UNKNOWN' and
                         (type(progress.get('head_sha')) is not str or
                          re.fullmatch(r'[0-9a-f]{40}', progress['head_sha']) is None)) or
                        type(progress.get('changed_files')) is not list or
                        len(progress['changed_files']) > 200 or
                        any(type(path) is not str or len(path) > 512
                            for path in progress['changed_files']) or
                        type(progress.get('unfinished_checks')) is not list or
                        any(type(item) is not str or len(item) > 128
                            for item in progress['unfinished_checks']) or
                        (progress.get('session_id') is not None and
                         (type(progress['session_id']) is not str or
                          re.fullmatch(r'[A-Za-z0-9_-]{8,128}', progress['session_id']) is None))):
                    _fail()
            if dev_state == 'DEVELOPER_DISPATCHING' and (
                    developer['provider_type'] != expected_provider or artifact is not None or
                    usage is not None or developer['error_code'] is not None or
                    (token_cap_required and developer['max_tokens'] is None)):
                _fail()
            if dev_state == 'DEVELOPER_UNAVAILABLE' and (
                    artifact is not None or
                    (usage is not None and
                     not _gw_agent_budget_usage_allowed(developer, usage)) or
                    developer['error_code'] is None):
                _fail()
            if dev_state == 'DEVELOPER_OUTCOME_UNKNOWN' and (
                    developer['provider_type'] != expected_provider or artifact is not None or
                    developer['error_code'] is None or
                    (usage is not None and
                     (developer['provider_profile'] != 'codex' or
                      type(developer.get('execution')) is not dict or
                      developer['execution'].get('usage_source') != 'CLI_REPORTED'))):
                _fail()
            claude_record_only = (developer['provider_profile'] == 'claude' and
                                  developer.get('backend_session_semantics') ==
                                  'NO_NATIVE_SESSION_ID_EXPOSED')
            if (dev_state == 'DEVELOPER_RESPONDED' and not claude_record_only and (
                    developer['provider_type'] is None or artifact is None or
                    developer['error_code'] is not None or
                    (token_cap_required and developer['max_tokens'] is None))):
                _fail()
            marker_stop = (developer['error_code'] is not None and
                           developer['error_code'] == DEVELOPER_MARKER_CODES.get(
                               developer['provider_profile']))
            if developer['error_code'] in DEVELOPER_MARKER_CODES.values() and (
                    not marker_stop or dev_state != 'BLOCKED' or
                    type(developer.get('execution')) is not dict or
                    developer['execution']['status'] != 'BLOCKED'):
                _fail()
            if dev_state == 'BLOCKED' and (
                    (developer['provider_profile'] not in ('agy', 'claude') and not marker_stop) or
                    developer['provider_type'] != expected_provider or
                    developer['error_code'] is None or artifact is not None):
                _fail()
            if developer['provider_profile'] == 'opencode':
                execution = developer.get('execution')
                if type(execution) is dict and execution['status'] == 'BLOCKED' and not marker_stop:
                    _fail()
                if dev_state == 'DEVELOPER_RESPONDED' and (
                        type(execution) is not dict or execution['status'] not in ('SUCCEEDED', 'DONE') or
                        execution['usage_source'] != ('CLI_REPORTED' if usage is not None else 'UNKNOWN')):
                    _fail()
                if (dev_state == 'DEVELOPER_DISPATCHING' and execution is not None and
                        not (type(execution) is dict and execution.get('status') == 'RUNNING' and
                             set(execution) == _DIRECT_EXECUTION_LAUNCH_FIELDS)):
                    _fail()
            if dev_state == 'DEVELOPER_OUTPUT_REJECTED' and (
                    developer['provider_type'] is None or artifact is not None or
                    developer['error_code'] not in _DEVELOPER_REJECTION_CODES):
                _fail()
            if 'direct_result_callback' in developer:
                callback = developer['direct_result_callback']
                callback_fields = frozenset((
                    'state', 'executor_task_id', 'evidence', 'missing_gates',
                    'pm_dispatch', 'pm_response', 'pm_recommendation',
                    'pm_usage', 'pm_error_code'))
                states = ('WAITING_EXECUTOR', 'VERIFYING_EXECUTOR', 'WAITING_PM',
                          'PM_EVIDENCE_READY',
                          'PM_DISPATCHING', 'PM_RETURNED', 'PM_RESPONSE_REJECTED',
                          'PM_UNAVAILABLE', 'PM_OUTCOME_UNKNOWN')
                dispatch_for_state = {
                    'WAITING_EXECUTOR': 'NOT_STARTED',
                    'VERIFYING_EXECUTOR': 'NOT_STARTED',
                    'WAITING_PM': 'NOT_STARTED', 'PM_EVIDENCE_READY': 'NOT_STARTED',
                    'PM_DISPATCHING': 'CLAIMED',
                    'PM_RETURNED': 'RETURNED', 'PM_RESPONSE_REJECTED': 'RETURNED',
                    'PM_UNAVAILABLE': 'UNAVAILABLE', 'PM_OUTCOME_UNKNOWN': 'UNKNOWN'}
                if (developer['provider_profile'] not in ('opencode', 'codex', 'agy', 'gw-agent', 'claude') or
                        type(callback) is not dict or
                        set(callback) not in (callback_fields, callback_fields | {'review_handoff'},
                            callback_fields | {'review_handoff', 'review_return'}) or
                        callback['state'] not in states or
                        callback['pm_dispatch'] != dispatch_for_state[callback['state']] or
                        not _safe_identifier(callback['executor_task_id'], D6_TASK_ID)):
                    _fail()
                missing = callback['missing_gates']
                if (type(missing) is not list or len(missing) > 32 or
                        any(type(item) is not str or
                            re.fullmatch(r'[A-Z0-9_]{1,64}', item) is None
                            for item in missing) or missing != sorted(set(missing))):
                    _fail()
                evidence = callback['evidence']
                if (type(evidence) is not dict or
                        len(_json_bytes(evidence)) > MAX_EVIDENCE_BYTES or
                        _emitted_sensitive(_json_bytes(evidence).decode('utf-8')) or
                        evidence.get('task_id') != record['task_id'] or
                        evidence.get('run_id') != record['run_id'] or
                        evidence.get('contract_digest') != record['task_binding']['contract_digest'] or
                        evidence.get('executor_task_id') != callback['executor_task_id'] or
                        evidence.get('source_sha') != developer['source_sha'] or
                        evidence.get('execution_mode') != 'DIRECT_D6' or
                        evidence.get('verification_state') not in
                            ('NOT_STARTED', 'CLAIMED', 'READY', 'FAILED', 'UNKNOWN')):
                    _fail()
                if callback['state'] == 'VERIFYING_EXECUTOR' and (
                        evidence.get('verification_state') != 'CLAIMED' or missing):
                    _fail()
                if callback['state'] in ('WAITING_EXECUTOR',) and (
                        callback['pm_dispatch'] != 'NOT_STARTED' or
                        callback['pm_response'] is not None or
                        callback['pm_recommendation'] is not None):
                    _fail()
                if callback['state'] in ('WAITING_PM', 'PM_EVIDENCE_READY') and (
                        callback['pm_dispatch'] != 'NOT_STARTED' or
                        callback['pm_response'] is not None or
                        callback['pm_recommendation'] is not None or missing):
                    _fail()
                # Evidence ready for a live-runtime PM: only a record-pm Task has
                # no provider profile, and nothing about a PM call is recorded.
                if callback['state'] == 'PM_EVIDENCE_READY' and (
                        'pm_provenance' not in record or
                        callback['pm_usage'] is not None or
                        callback['pm_error_code'] is not None or
                        'review_handoff' in callback):
                    _fail()
                if callback['state'] in ('WAITING_PM', 'PM_EVIDENCE_READY', 'PM_DISPATCHING',
                        'PM_RETURNED', 'PM_RESPONSE_REJECTED', 'PM_UNAVAILABLE',
                        'PM_OUTCOME_UNKNOWN'):
                    result = evidence.get('result')
                    tests = evidence.get('tests')
                    review_ci = evidence.get('review_pr_ci')
                    if (evidence.get('verification_state') != 'READY' or
                            type(result) is not dict or type(tests) is not list or not tests or
                            type(review_ci) is not dict or
                            review_ci != {'stage': 'EXECUTOR_RESULT',
                                'formal_review_state': 'NOT_STARTED',
                                'ci_state': 'NOT_STARTED'} or
                            result.get('result_mode') != 'UNCOMMITTED_WORKTREE' or
                            result.get('result_head') is not None or
                            result.get('task_id') != record['task_id'] or
                            result.get('run_id') != record['run_id'] or
                            result.get('source_sha') != developer['source_sha'] or
                            type(result.get('diff_sha256')) is not str or
                            re.fullmatch(r'[0-9a-f]{64}', result['diff_sha256']) is None or
                            result.get('executor_task_id') != callback['executor_task_id']):
                        _fail()
                    paths = result.get('changed_paths')
                    if (type(paths) is not list or not paths or paths != sorted(set(paths)) or
                            not set(paths).issubset(set(developer['write_paths'])) or
                            any(type(test) is not dict or
                                (test.get('status') == 'NOT_APPLICABLE_DOCS_ONLY' and
                                 (test.get('docs_only') is not True or
                                  test.get('changed_paths') != paths or
                                  test.get('source_sha') != developer['source_sha'] or
                                  test.get('result_head') is not None or
                                  test.get('diff_sha256') != result['diff_sha256'] or
                                  not all(path.endswith('.md') for path in paths))) or
                                (test.get('status') != 'NOT_APPLICABLE_DOCS_ONLY' and
                                (test.get('exit_code') != 0 or
                                type(test.get('exit_code')) is not int or
                                test.get('source_sha') != developer['source_sha'] or
                                test.get('result_head') is not None or
                                test.get('diff_sha256') != result['diff_sha256'] or
                                test.get('path') not in developer['read_paths'] +
                                    developer['write_paths'] or
                                type(test.get('output_sha256')) is not str or
                                re.fullmatch(r'[0-9a-f]{64}', test['output_sha256']) is None))
                                for test in tests)):
                        _fail()
                callback_response = callback['pm_response']
                if callback_response is not None and (
                        type(callback_response) is not str or
                        len(callback_response.encode('utf-8')) > 64 * 1024 or
                        _emitted_sensitive(callback_response)):
                    _fail()
                recommendation = callback['pm_recommendation']
                if recommendation is not None and (
                        type(recommendation) is not dict or set(recommendation) !=
                        {'decision', 'summary'} or recommendation['decision'] not in
                        ('SEND_TO_REVIEW', 'RETURN_TO_DEVELOPER', 'REASSIGN_DEVELOPER',
                         'WAIT_FOR_AUTHORIZATION', 'STOP') or
                        type(recommendation['summary']) is not str or
                        not recommendation['summary'] or
                        len(recommendation['summary'].encode('utf-8')) > 2048 or
                        _emitted_sensitive(recommendation['summary'])):
                    _fail()
                usage = callback['pm_usage']
                if usage is not None:
                    try:
                        _validate_usage(usage)
                    except Exception:
                        _fail()
                if 'review_return' in callback:
                    handoff = callback.get('review_handoff')
                    returned = callback['review_return']
                    try:
                        if type(handoff) is not dict:
                            _fail()
                        from .task_completion import validate_review_return_record
                        validate_review_return_record(returned, handoff)
                    except Exception:
                        _fail()
                    states = {
                        'PENDING': ('NOT_STARTED', None),
                        'DISPATCHING': ('CLAIMED', None),
                        'RETURNED': ('RETURNED', None),
                        'REJECTED': ('RETURNED', 'PM_RESPONSE_REJECTED'),
                        'UNAVAILABLE': ('UNAVAILABLE', returned.get('pm_error_code')),
                        'OUTCOME_UNKNOWN': ('UNKNOWN', returned.get('pm_error_code')),
                    }
                    state = returned['state']
                    if (state not in states or
                            (returned['pm_dispatch'], returned['pm_error_code']) != states[state]):
                        _fail()
                    response = returned['pm_response']
                    recommendation = returned['pm_recommendation']
                    if response is not None and (type(response) is not str or
                            len(response.encode('utf-8')) > 64 * 1024 or
                            _emitted_sensitive(response)):
                        _fail()
                    if recommendation is not None and (
                            type(recommendation) is not dict or set(recommendation) !=
                            {'decision', 'summary'} or recommendation['decision'] not in
                            ('CONTINUE_INTEGRATION_GATES', 'RETURN_TO_DEVELOPER',
                             'WAIT_FOR_REVIEWER', 'STOP') or
                            type(recommendation['summary']) is not str or
                            not recommendation['summary'] or
                            len(recommendation['summary'].encode('utf-8')) > 2048 or
                            _emitted_sensitive(recommendation['summary'])):
                        _fail()
                    usage = returned['pm_usage']
                    if usage is not None:
                        try:
                            _validate_usage(usage)
                        except Exception:
                            _fail()
                    if state == 'RETURNED' and (response is None or recommendation is None):
                        _fail()
                    if state != 'RETURNED' and (response is not None or recommendation is not None or
                                                usage is not None):
                        _fail()
                error = callback['pm_error_code']
                if error is not None and (type(error) is not str or
                        re.fullmatch(r'[A-Z0-9_]{1,64}', error) is None):
                    _fail()
                if 'review_handoff' in callback:
                    result = evidence.get('result') if type(evidence) is dict else None
                    try:
                        if (callback['pm_recommendation'] is None or
                                callback['pm_recommendation']['decision'] != 'SEND_TO_REVIEW' or
                                type(result) is not dict):
                            _fail()
                        from .task_completion import validate_review_handoff_record
                        validate_review_handoff_record(callback['review_handoff'],
                            task_id=record['task_id'], run_id=record['run_id'],
                            contract_digest=record['task_binding']['contract_digest'],
                            developer_task_id=callback['executor_task_id'],
                            developer_identity=evidence.get('executor_identity'),
                            developer_session_ref=evidence.get('executor_session_ref'),
                            source_sha=developer['source_sha'],
                            result_head=result.get('result_head'),
                            diff_sha256=result.get('diff_sha256'),
                            changed_paths=result.get('changed_paths'))
                    except Exception:
                        _fail()
        if 'completion' in record:
            completion = record['completion']
            fields = frozenset(('state', 'executor_task_id', 'reviewer_task_id',
                                'evidence', 'missing_gates', 'pm_dispatch',
                                'pm_response', 'pm_recommendation', 'pm_usage',
                                'pm_error_code'))
            if completion is not None:
                if type(completion) is not dict or set(completion) != fields:
                    _fail()
            if completion is not None and (completion['state'] not in ('WAITING_EXECUTOR',
                    'WAITING_REVIEW', 'WAITING_CI', 'WAITING_PM', 'PM_EVIDENCE_READY',
                    'PM_DISPATCHING', 'PM_RETURNED', 'PM_RESPONSE_REJECTED', 'PM_UNAVAILABLE',
                    'PM_OUTCOME_UNKNOWN') or
                    completion['pm_dispatch'] not in ('NOT_STARTED', 'CLAIMED',
                    'RETURNED', 'UNAVAILABLE', 'UNKNOWN')):
                _fail()
            if completion is not None:
                dispatch_for_state = {
                    'WAITING_EXECUTOR': 'NOT_STARTED',
                    'WAITING_REVIEW': 'NOT_STARTED',
                    'WAITING_CI': 'NOT_STARTED',
                    'WAITING_PM': 'NOT_STARTED',
                    'PM_EVIDENCE_READY': 'NOT_STARTED',
                    'PM_DISPATCHING': 'CLAIMED',
                    'PM_RETURNED': 'RETURNED',
                    'PM_RESPONSE_REJECTED': 'RETURNED',
                    'PM_UNAVAILABLE': 'UNAVAILABLE',
                    'PM_OUTCOME_UNKNOWN': 'UNKNOWN',
                }
                if completion['pm_dispatch'] != dispatch_for_state[completion['state']]:
                    _fail()
                if completion['state'] == 'WAITING_PM' and completion['missing_gates']:
                    _fail()
                # Evidence ready for a live-runtime PM (record-pm): no provider
                # profile exists, so no PM call, reply, usage or error is recorded.
                if completion['state'] == 'PM_EVIDENCE_READY' and (
                        'pm_provenance' not in record or completion['missing_gates'] or
                        completion['pm_response'] is not None or
                        completion['pm_recommendation'] is not None or
                        completion['pm_usage'] is not None or
                        completion['pm_error_code'] is not None):
                    _fail()
                if completion['state'] in ('WAITING_EXECUTOR', 'WAITING_REVIEW', 'WAITING_CI') and (
                        completion['pm_dispatch'] != 'NOT_STARTED' or
                        completion['pm_response'] is not None or
                        completion['pm_recommendation'] is not None):
                    _fail()
            for name in ('executor_task_id', 'reviewer_task_id') if completion is not None else ():
                item = completion[name]
                if item is not None and (type(item) is not str or
                        re.fullmatch(r'[a-z0-9][a-z0-9-]{0,95}', item) is None):
                    _fail()
            if completion is not None and (type(completion['missing_gates']) is not list or
                    len(completion['missing_gates']) > 32 or
                    any(type(item) is not str or
                        re.fullmatch(r'[A-Z0-9_]{1,64}', item) is None
                        for item in completion['missing_gates']) or
                    completion['missing_gates'] != sorted(set(completion['missing_gates']))):
                _fail()
            if completion is None:
                evidence = None
            else:
                evidence = completion['evidence']
            if evidence is not None:
                try:
                    encoded = _json_bytes(evidence)
                except Exception:
                    _fail()
                if (len(encoded) > MAX_EVIDENCE_BYTES or
                        _emitted_sensitive(encoded.decode('utf-8'))):
                    _fail()
                if ('execution_mode' in evidence and
                        evidence['execution_mode'] not in ('DIRECT_D6', 'HOST_WORKER')):
                    _fail()
            if completion is not None and completion['state'] in (
                    'WAITING_PM', 'PM_EVIDENCE_READY', 'PM_DISPATCHING', 'PM_RETURNED',
                    'PM_RESPONSE_REJECTED',
                    'PM_UNAVAILABLE', 'PM_OUTCOME_UNKNOWN'):
                if (type(evidence) is not dict or
                        not {'task_id', 'run_id', 'contract_digest', 'result', 'tests',
                             'review_pr_ci'}.issubset(evidence) or
                        evidence['task_id'] != record['task_id'] or
                        evidence['run_id'] != record['run_id'] or
                        evidence['contract_digest'] != record['task_binding']['contract_digest'] or
                        type(evidence['result']) is not dict or
                        type(evidence['tests']) is not list or not evidence['tests'] or
                        type(evidence['review_pr_ci']) is not dict):
                    _fail()
                result_head = evidence['result'].get('result_head')
                review_ci = evidence['review_pr_ci']
                # A docs-only test is checked against Developer-attributed
                # paths, so files from a clean main merge do not fail it. A
                # present developer_changed_paths is checked in every record.
                docs_paths = _completion_docs_paths(evidence['result'])

                def _docs_only_test_valid(test):
                    if (test.get('docs_only') is not True or
                            test.get('source_sha') != result_head):
                        return False
                    paths = test.get('changed_paths')
                    if (paths == docs_paths and
                            all(type(path) is str and path.endswith('.md') for path in docs_paths)):
                        return True
                    return (
                        not strict and
                        'developer_changed_paths' in evidence['result'] and
                        paths == evidence['result'].get('changed_paths') and
                        type(paths) is list and
                        all(type(path) is str and path.endswith('.md') for path in paths)
                    )

                if (type(result_head) is not str or
                        re.fullmatch(r'[0-9a-f]{40}', result_head) is None or
                        evidence['result'].get('task_id') != record['task_id'] or
                        evidence['result'].get('run_id') != record['run_id'] or
                        any(type(test) is not dict or
                            (test.get('status') == 'NOT_APPLICABLE_DOCS_ONLY' and
                             not _docs_only_test_valid(test)) or
                            (test.get('status') != 'NOT_APPLICABLE_DOCS_ONLY' and
                            (test.get('source_sha') != result_head or
                            type(test.get('exit_code')) is not int or test.get('exit_code') != 0
                            ))
                            for test in evidence['tests'])):
                    _fail()
                if review_ci.get('stage') == 'EXECUTOR_RESULT':
                    if (set(review_ci) != {'stage', 'formal_review_state', 'ci_state'} or
                            review_ci.get('formal_review_state') != 'NOT_STARTED' or
                            review_ci.get('ci_state') != 'NOT_STARTED' or
                            completion['reviewer_task_id'] is not None or
                            (completion['pm_recommendation'] is not None and
                             completion['pm_recommendation']['decision'] == 'ACCEPT')):
                        _fail()
                elif review_ci.get('formal_review_state') == 'NOT_REQUIRED':
                    # #4139 (Owner 2026-12-12): a completion made while the
                    # formal review PASS was not required. It names no Reviewer
                    # and no review, and still holds every exact-head CI fact.
                    checks = review_ci.get('successful_checks')
                    required = review_ci.get('required_checks')
                    if (review_ci.get('head_sha') != result_head or
                            review_ci.get('ci_head_sha') != result_head or
                            review_ci.get('review_task_id') != record['task_id'] or
                            review_ci.get('review_run_id') != record['run_id'] or
                            review_ci.get('review_contract_digest') != record['task_binding']['contract_digest'] or
                            completion['reviewer_task_id'] is not None or
                            any(review_ci.get(name) is not None for name in (
                                'reviewer_task_id', 'review_actor', 'review_commit_sha',
                                'review_source', 'reviewer_d6_identity')) or
                            review_ci.get('review_binding_verified') is not False or
                            type(checks) is not list or type(required) is not list or
                            not required or any(type(item) is not str for item in checks + required) or
                            not set(required).issubset(set(checks))):
                        _fail()
                else:
                    checks = review_ci.get('successful_checks')
                    required = review_ci.get('required_checks')
                    if (review_ci.get('formal_review_state') != 'ACCEPTED' or
                            review_ci.get('head_sha') != result_head or
                            review_ci.get('review_commit_sha') != result_head or
                            review_ci.get('ci_head_sha') != result_head or
                            review_ci.get('review_task_id') != record['task_id'] or
                            review_ci.get('review_run_id') != record['run_id'] or
                            review_ci.get('review_contract_digest') != record['task_binding']['contract_digest'] or
                            review_ci.get('review_binding_verified') is not True or
                            review_ci.get('reviewer_task_id') != completion['reviewer_task_id'] or
                            review_ci.get('review_actor') != review_ci.get('reviewer_github_login') or
                            type(review_ci.get('reviewer_d6_identity')) is not str or
                            not review_ci['reviewer_d6_identity'] or
                            review_ci.get('review_session_identity') != 'D6_NATIVE_SESSION_VERIFIED' or
                            type(checks) is not list or type(required) is not list or
                            not required or any(type(item) is not str for item in checks + required) or
                            not set(required).issubset(set(checks))):
                        _fail()
                if (evidence.get('execution_mode') == 'HOST_WORKER' and
                        not validate_host_worker_receipt(
                            evidence.get('host_worker_receipt'),
                            task_binding=record['task_binding'],
                            task_id=record['task_id'], run_id=record['run_id'],
                            contract_digest=record['task_binding']['contract_digest'],
                            source_sha=evidence['result'].get('source_sha'))):
                    _fail()
            completion_response = None if completion is None else completion['pm_response']
            if completion_response is not None and (type(completion_response) is not str or
                    len(completion_response.encode('utf-8')) > 64 * 1024 or
                    _emitted_sensitive(completion_response)):
                _fail()
            completion_recommendation = None if completion is None else completion['pm_recommendation']
            if completion_recommendation is not None and (
                    type(completion_recommendation) is not dict or set(completion_recommendation) !=
                    {'decision', 'summary'} or completion_recommendation['decision'] not in
                    ('ACCEPT', 'SEND_TO_REVIEW', 'RETURN_TO_DEVELOPER', 'REASSIGN_DEVELOPER',
                     'WAIT_FOR_AUTHORIZATION', 'STOP') or
                    type(completion_recommendation['summary']) is not str or
                    not completion_recommendation['summary'] or
                    len(completion_recommendation['summary'].encode('utf-8')) > 2048 or
                    _emitted_sensitive(completion_recommendation['summary'])):
                _fail()
            completion_usage = None if completion is None else completion['pm_usage']
            if completion_usage is not None:
                try:
                    _validate_usage(completion_usage)
                except Exception:
                    _fail()
            error = None if completion is None else completion['pm_error_code']
            if error is not None and (type(error) is not str or
                    re.fullmatch(r'[A-Z0-9_]{1,64}', error) is None):
                _fail()
    if state == 'PM_PENDING' and (request is None or response is not None or
                                  record['error_code'] is not None or record['usage'] is not None):
        _fail()
    if state == 'PM_UNAVAILABLE' and (request is None or response is not None or
                                      record['error_code'] is None or record['usage'] is not None):
        _fail()
    if state == 'INPUT_REJECTED' and (request is not None or response is not None or
                                      record['error_code'] != 'PM_INPUT_REJECTED' or
                                      record['backend_session_semantics'] != 'NOT_STARTED' or
                                      record['pm_provider_type'] is not None or record['usage'] is not None):
        _fail()
    if state == 'PM_RESPONSE_REJECTED' and (request is None or response is not None or
                                            record['error_code'] != 'PM_RESPONSE_REJECTED' or
                                            record['pm_provider_type'] is None or
                                            record['backend_session_semantics'] == 'NOT_STARTED' or
                                            record['usage'] is not None):
        _fail()
    if state == 'PM_RESPONDED' and (request is None or not response or
                                    record['error_code'] is not None or
                                    record['pm_provider_type'] is None or
                                    record['backend_session_semantics'] == 'NOT_STARTED'):
        _fail()
    if type(record['record_sha256']) is not str or record['record_sha256'] != _digest(record):
        _fail()
    return record


def _current_route(response_assignment):
    """The PM response's developer_assignment with its route read as current.

    The stored PM response text is kept as written, so a record from before
    #1502 WP-E may name the retired route id there while its pm_assignment,
    read through _read_current_worker_ids, names the current one."""
    from .worker_dispatch import stored_worker_id
    if 'route' not in response_assignment:
        return response_assignment
    return dict(response_assignment, route=stored_worker_id(response_assignment['route']))


def _read_current_worker_ids(record):
    """Return a stored Task record with its retired worker ids read as current.

    #1502 WP-E (E9), read path only. A record written before the rename may
    name the gw Agent route by its retired id in developer.provider_profile or
    pm_assignment.route; worker_dispatch.stored_worker_id (the one shared
    alias) maps it. The stored digest must first bind the bytes as written; a
    renamed copy gets a fresh digest so it validates, and a later update writes
    it with the current id. _validate itself never accepts the retired id, so a
    new create or update naming it stays refused.
    """
    if type(record) is not dict:
        return record
    from .worker_dispatch import stored_worker_id
    developer = record.get('developer')
    assignment = record.get('pm_assignment')
    profile = developer.get('provider_profile') if type(developer) is dict else None
    route = assignment.get('route') if type(assignment) is dict else None
    if stored_worker_id(profile) == profile and stored_worker_id(route) == route:
        return record
    if record.get('record_sha256') != _digest(record):
        _fail()
    record = dict(record)
    if stored_worker_id(profile) != profile:
        record['developer'] = dict(developer, provider_profile=stored_worker_id(profile))
    if stored_worker_id(route) != route:
        record['pm_assignment'] = dict(assignment, route=stored_worker_id(route))
    record['record_sha256'] = _digest(record)
    return record


_REPOSITORY_CONFIG_UNREADABLE = ('REPOSITORY_CONFIG_UNREADABLE',)


def _repository_read_input(record):
    """The repository-config input of validating one record.

    Returns (token, pattern). Both are None when no owner_assignment_ref is
    checked. An unreadable config is a distinct token and no pattern, so the
    validator still re-reads it and refuses with its existing code. The token is
    the pattern text, so the same config snapshot decides reuse and validation.
    """
    developer = record.get('developer') if type(record) is dict else None
    if not (type(developer) is dict and 'owner_assignment_ref' in developer):
        return None, None
    if (developer.get('provider_profile') in ('agy', 'claude') and
            developer.get('owner_assignment_ref') is None):
        # _validate never reads the repository config for this optional ref.
        return None, None
    from .worker_dispatch import owner_comment_ref
    try:
        pattern = owner_comment_ref()
    except LLMToolError:
        return _REPOSITORY_CONFIG_UNREADABLE, None
    text = getattr(pattern, 'pattern', None)
    return (text if type(text) is str else repr(pattern)), pattern


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid,
            info.st_gid, info.st_size, info.st_mtime_ns, info.st_nlink)


class _ValidatedReadCache:
    """#4380 piece 4b: one store instance's view of the validated-read cache."""

    __slots__ = ('digest', 'stored', 'added', 'history')

    def __init__(self, digest):
        self.digest = digest
        self.stored = None      # entry keys read from the document, once
        self.added = set()      # entry keys of reads validated by this instance
        self.history = {}       # path text -> (file identity, content digest)


def _place_history_identity(info):
    return _identity(info) + (info.st_ctime_ns,)


def _place_history_safe(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
            stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1 and
            info.st_size <= _PLACE_HISTORY_READ_MAX_BYTES)


def _place_history_digest(cache):
    """The place history input of this read's cache entry key.

    None when there is no such file (a value distinct from every digest), the
    SHA-256 of its bytes when it is read safely, else _PLACE_HISTORY_DOUBT. A
    digest is reused inside one instance only while the file's identity and
    metadata are unchanged. Raises nothing.
    """
    try:
        # Loaded on use only, as for the remote test host check itself.
        from . import test_place_selection
        path = os.fspath(test_place_selection.place_history_path())
        try:
            info = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:
            return None
        known = cache.history.get(path)
        if known is not None and known[0] == _place_history_identity(info):
            return known[1]
        if not _place_history_safe(info):
            return _PLACE_HISTORY_DOUBT
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
                     getattr(os, 'O_CLOEXEC', 0))
        try:
            before = os.fstat(fd)
            raw = b''
            while len(raw) <= _PLACE_HISTORY_READ_MAX_BYTES:
                chunk = os.read(fd, _PLACE_HISTORY_READ_MAX_BYTES + 1 - len(raw))
                if not chunk:
                    break
                raw += chunk
            after = os.fstat(fd)
        finally:
            os.close(fd)
        identity = _place_history_identity(info)
        if (not _place_history_safe(before) or len(raw) > _PLACE_HISTORY_READ_MAX_BYTES or
                _place_history_identity(before) != identity or
                _place_history_identity(after) != identity or
                len(raw) != info.st_size):
            return _PLACE_HISTORY_DOUBT
        value = hashlib.sha256(raw).hexdigest()
        if len(cache.history) >= _PLACE_HISTORY_MEMO_MAX:
            cache.history.clear()
        cache.history[path] = (identity, value)
        return value
    except Exception:
        return _PLACE_HISTORY_DOUBT


def _validated_read_entry_key(cache, raw_digest, token):
    """The cache entry key of one read, or None when it may not be looked up or added."""
    history = _place_history_digest(cache)
    if history is _PLACE_HISTORY_DOUBT:
        return None
    if token is not None and type(token) is not str:
        return None
    return validated_read_cache.entry_key(raw_digest, cache.digest, token, history)


class TaskStore:
    """Owner-only, per-task JSON files with stable reads and atomic updates."""

    def __init__(self, root=None):
        # Explicit storage roots also support low-level record maintenance
        # (#3560). Commands always scope their store, including injected stores.
        self._command = root is None or trust.PROJECT_ENV in os.environ
        self._project = self._selected_trust()
        self.root = Path(default_root() if root is None else root).absolute()
        # #2602 item (r): validation reuse is per instance, never persisted.
        self._validated_reads = set()
        # #4380 piece 4b: None until the first read that needs the setting.
        self._validated_read_cache_state = None
        # #5086: (selection, {task_id: (file key, listed)}) of the last
        # task_ids() in a command. Per instance, never persisted.
        self._listed_records = None

    @staticmethod
    def _selected_trust():
        if trust.PROJECT_ENV not in os.environ:
            return None
        try:
            return trust.load_trust()
        except trust.TrustError as exc:
            _fail(exc.code)

    def for_command(self):
        before = self._project_selection()
        self._project = self._selected_trust()
        self._command = True
        if self._project_selection() != before:
            self._listed_records = None
        return self

    def _project_selection(self):
        """The values _matches_project() decides on, apart from the record."""
        return self._command, getattr(self._project, 'project_id', None)

    def check_command_project(self, task_id):
        """Report mismatches before caller checks translate any read error.

        Leave missing or unreadable records to the command's normal gates.
        The authoritative check still runs on every actual read and update.
        """
        if not _safe_identifier(task_id, TASK_ID):
            return
        try:
            directory = self._dirfd(create=False)
            if directory is None:
                return
            try:
                record, _ = self._read_raw_at(directory, task_id)
            finally:
                os.close(directory)
        except LLMToolError:
            return
        if not self._matches_project(record):
            _fail(BindingCode.OTHER_PROJECT.code)

    def _matches_project(self, record):
        if self._project is None:
            return not self._command or 'project_id' not in record
        return (resolve_task_project_binding(record, self._project.project_id)
                is BindingCode.BOUND)

    def _open_root(self, create):
        """#1837: open the root one O_NOFOLLOW fd per component, relative to the
        validated parent. create=False creates nothing and returns None only
        for a confirmed absence; anything else fails TASK_STORE_UNAVAILABLE."""
        if os.name != 'posix' or not hasattr(os, 'O_NOFOLLOW'):
            _fail('TASK_STORE_UNAVAILABLE')
        cloexec = getattr(os, 'O_CLOEXEC', 0)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | cloexec
        uid = os.getuid()
        try:
            fd = os.open(self.root.anchor, os.O_RDONLY | os.O_DIRECTORY | cloexec)
        except OSError:
            _fail('TASK_STORE_UNAVAILABLE')
        try:
            try:
                info = os.fstat(fd)
            except OSError:
                _fail('TASK_STORE_UNAVAILABLE')
            chain = [(Path(self.root.anchor), info)]
            for part in self.root.parts[1:]:
                child = self._open_component(fd, part, flags, create, chain)
                if child is None:
                    return None
                try:
                    info = os.fstat(child)
                except OSError:
                    os.close(child)
                    _fail('TASK_STORE_UNAVAILABLE')
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (uid, 0) or
                        (info.st_mode & 0o022 and
                         not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
                    os.close(child)
                    _fail('TASK_STORE_UNAVAILABLE')
                os.close(fd)
                fd = child
                chain.append((chain[-1][0] / part, info))
            if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
                _fail('TASK_STORE_UNAVAILABLE')
            opened, fd = fd, None
            return opened
        finally:
            if fd is not None:
                os.close(fd)

    @staticmethod
    def _open_component(fd, part, flags, create, chain):
        """Open part under the validated parent fd; None only for a confirmed absence."""
        try:
            return os.open(part, flags, dir_fd=fd)
        except FileNotFoundError:
            pass
        except OSError:
            _fail('TASK_STORE_UNAVAILABLE')
        if not create:
            if not TaskStore._absent_under(fd, part, chain):
                _fail('TASK_STORE_UNAVAILABLE')
            return None
        try:
            os.mkdir(part, 0o700, dir_fd=fd)
        except FileExistsError:
            pass
        except OSError:
            _fail('TASK_STORE_UNAVAILABLE')
        try:
            return os.open(part, flags, dir_fd=fd)
        except OSError:
            _fail('TASK_STORE_UNAVAILABLE')

    @staticmethod
    def _absent_under(fd, part, chain):
        """True only when part is missing under a still-linked parent on its own path."""
        try:
            os.stat(part, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        else:
            return False
        try:
            if os.fstat(fd).st_nlink <= 0:
                return False
            for path, info in chain:
                now = os.lstat(path)
                if (not stat.S_ISDIR(now.st_mode) or
                        (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino)):
                    return False
        except OSError:
            return False
        return True

    def _ensure_root(self):
        os.close(self._open_root(True))  # shim for task_submission_cli

    def _dirfd(self, create=True):
        return self._open_root(create)

    @staticmethod
    def _name(task_id):
        if not _safe_identifier(task_id, TASK_ID):
            _fail()
        return task_id + '.json'

    def _read_raw_at(self, directory, task_id):
        """Read one record with every file check and a strict JSON parse.

        Returns ``(value, raw_bytes)`` without running ``_validate``.
        """
        name = self._name(task_id)
        for _ in range(TASK_READ_ATTEMPTS):
            fd = None
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
                before = os.fstat(fd)
                if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or
                        stat.S_IMODE(before.st_mode) != 0o600 or
                        before.st_nlink not in (0, 1) or
                        before.st_size > MAX_RECORD_BYTES):
                    os.close(fd)
                    fd = None
                    _fail()
                if before.st_nlink == 0:
                    # A concurrent replace unlinked the inode between open and
                    # fstat; it is no longer the record. Reopen (finally closes fd).
                    continue
                with os.fdopen(fd, 'rb') as stream:
                    fd = None
                    raw = stream.read(MAX_RECORD_BYTES + 1)
                    stream.seek(0)
                    repeated = stream.read(MAX_RECORD_BYTES + 1)
                    after = os.fstat(stream.fileno())
                    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if (len(raw) > MAX_RECORD_BYTES or raw != repeated or
                        _identity(before)[:-1] != _identity(after)[:-1] or
                        after.st_nlink not in (0, 1)):
                    _fail()
                if (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino):
                    continue
                if (current.st_nlink == 0 and
                        _identity(before)[:-1] == _identity(current)[:-1]):
                    # stat() resolved the name to the opened inode, then a
                    # concurrent replace dropped its last link before stat()
                    # read its attributes. The entry now names another inode;
                    # reopen rather than return or reject this unlinked one.
                    continue
                # Opened fd and current directory entry are the same inode; it
                # must still be a single-link live entry with identical metadata.
                if (_identity(before) != _identity(after) or
                        _identity(before) != _identity(current) or
                        current.st_nlink != 1):
                    _fail()
                value = json.loads(raw.decode('utf-8'), object_pairs_hook=self._unique_pairs,
                                   parse_constant=lambda _: _fail())
                if value.get('task_id') != task_id:
                    _fail()
                return value, raw
            except LLMToolError:
                raise
            except FileNotFoundError:
                raise _TaskNotFound('task not found') from None
            except OSError as exc:
                if _is_contention_error(exc):
                    time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
                    continue
                _fail()
            except Exception:
                _fail()
            finally:
                if fd is not None:
                    os.close(fd)
        _fail('TASK_STORE_BUSY')

    def _read_at(self, directory, task_id, *, validate=True):
        """Read one record with every file check and a strict JSON parse.

        validate=False skips only the final _validate; it is for read-only
        scans whose matches the caller then reads again through get().
        """
        value, raw = self._read_raw_at(directory, task_id)
        if not self._matches_project(value):
            _fail(BindingCode.OTHER_PROJECT.code)
        if not validate:
            return value
        return self._validated_read(value, raw)

    def _validated_read(self, value, raw):
        """The final _validate step of _read_at for one parsed record and its bytes."""
        record = _read_current_worker_ids(value)
        token, pattern = _repository_read_input(record)
        raw_digest = hashlib.sha256(raw).hexdigest()
        memo_key = (raw_digest, token)
        if memo_key in self._validated_reads:
            return record
        cache = entry = None
        if token is not _REPOSITORY_CONFIG_UNREADABLE:
            # #4380 piece 4b: after a memo miss, the persistent cache.
            cache = self._validated_read_cache()
            if cache is not None:
                entry = _validated_read_entry_key(cache, raw_digest, token)
                if entry is not None and entry in self._validated_read_entries(cache):
                    if len(self._validated_reads) >= TASK_READ_MEMO_MAX:
                        self._validated_reads.clear()
                    self._validated_reads.add(memo_key)
                    return record
        validated = (_validate(record, strict=False)
                     if pattern is None else
                     _validate(record, strict=False,
                               repository_pattern=pattern))
        if token is not _REPOSITORY_CONFIG_UNREADABLE:
            if len(self._validated_reads) >= TASK_READ_MEMO_MAX:
                self._validated_reads.clear()
            self._validated_reads.add(memo_key)
        if entry is not None:
            self._validated_read_cache_add(cache, raw_digest, token, entry)
        return validated

    def _validated_read_cache(self):
        """#4380 piece 4b: this instance's cache view, or None when the cache is off.

        The setting is asked at most once per instance, at the first read that
        needs it; with it off (or no validator digest) nothing is read or made.
        """
        state = self.__dict__.get('_validated_read_cache_state')
        if state is None:
            state = False
            try:
                if validated_read_cache.enabled():
                    digest = validated_read_digest.validator_digest(rule_values={
                        _VALIDATED_READ_RULE_NAME: str(REPAIR_CLAIMS_PER_FAMILY_MAX)})
                    if digest is not validated_read_digest.NO_DIGEST and type(digest) is str:
                        state = _ValidatedReadCache(digest)
            except Exception:
                state = False
            self.__dict__['_validated_read_cache_state'] = state
        return state or None

    def _validated_read_entries(self, cache):
        """The stored entry keys, read at most once per instance; empty on any doubt."""
        if cache.stored is None:
            cache.stored = frozenset()
            directory = None
            try:
                directory = self._dirfd(create=False)
                if directory is not None:
                    cache.stored = self._read_validated_read_document(directory, cache.digest)
            except Exception:
                pass
            finally:
                if directory is not None:
                    os.close(directory)
        return cache.stored

    def _read_validated_read_document(self, directory, digest):
        """The entry keys of the stored document for ``digest``; empty on any doubt."""
        try:
            value = self._read_sidecar_at(directory, VALIDATED_READ_CACHE_NAME,
                                          max_bytes=validated_read_cache.MAX_DOCUMENT_BYTES,
                                          code=_VALIDATED_READ_CACHE_CODE)
            if value is None:
                return frozenset()
            raw = json.dumps(value, separators=(',', ':'), ensure_ascii=True,
                             allow_nan=False).encode('ascii')
            return validated_read_cache.decode_document(raw, digest)
        except Exception:
            return frozenset()

    @staticmethod
    def _validated_read_cache_add(cache, raw_digest, token, entry):
        """Keep a passed read's key only when its inputs still give the same key."""
        try:
            if _validated_read_entry_key(cache, raw_digest, token) != entry:
                return
            if len(cache.added) >= validated_read_cache.MAX_ENTRIES:
                cache.added.clear()
            cache.added.add(entry)
        except Exception:
            pass

    def _write_validated_read_cache(self, directory):
        """Join this instance's new entries with the stored document; best effort.

        Runs at the end of scan_records under the cache's own lock, taken only
        if it is free at once. Any failure skips the step silently. Uses the
        already opened store folder, so it never creates that folder.
        """
        cache = self.__dict__.get('_validated_read_cache_state')
        if not cache or not cache.added:
            return
        lock_fd = None
        try:
            lock_fd = self._lock_sidecar(directory, VALIDATED_READ_CACHE_LOCK_NAME,
                                         exclusive=True, code=_VALIDATED_READ_CACHE_CODE,
                                         timeout=0)
            stored = self._read_validated_read_document(directory, cache.digest)
            merged = validated_read_cache.merge_entries(stored, cache.added)
            raw = validated_read_cache.encode_document(cache.digest, merged)
            if raw is None:
                return
            self._write_sidecar_at(directory, VALIDATED_READ_CACHE_NAME, raw,
                                   code=_VALIDATED_READ_CACHE_CODE)
            cache.stored = merged
            cache.added.clear()
        except Exception:
            pass
        finally:
            if lock_fd is not None:
                try:
                    self._unlock_sidecar(lock_fd)
                except Exception:
                    pass

    @staticmethod
    def _unique_pairs(pairs):
        # #4380: one C-level dict build, then a size check. dict() keeps the
        # first-seen key order, so with no repeated key the result is the same
        # dict, in the same order, as the old per-key loop; any repeated key
        # (equal value or not) makes the dict smaller and is refused as before.
        if type(pairs) is not list:
            pairs = list(pairs)
        result = dict(pairs)
        if len(result) != len(pairs):
            _fail()
        return result

    @staticmethod
    def _encoded(record):
        value = dict(record)
        value['record_sha256'] = _digest(value)
        _validate(value, strict=True)
        raw = _json_bytes(value)
        if len(raw) > MAX_RECORD_BYTES:
            _fail()
        return value, raw

    def _write(self, record, *, create):
        # #3833 F2: the artifact admission is decided here, once per written
        # artifact, before the strict validation of the encoded record.
        record = _admit_developer_artifact(dict(record), create=create)
        record, raw = self._encoded(record)
        name = self._name(record['task_id'])
        directory = self._dirfd()
        temporary = '.' + record['task_id'] + '.' + uuid.uuid4().hex + '.tmp'
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(temporary, flags, 0o600, dir_fd=directory)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if create:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                        follow_symlinks=False)
                os.unlink(temporary, dir_fd=directory)
            else:
                self._replace_at(directory, temporary, name)
            os.fsync(directory)
        except FileExistsError:
            _fail('TASK_STORE_CONFLICT')
        except LLMToolError:
            raise
        except OSError:
            _fail('TASK_STORE_UNAVAILABLE')
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except OSError:
                pass
            os.close(directory)
        return record

    @staticmethod
    def _replace_at(directory, temporary, name):
        """Rename the fsynced temporary over ``name``, waiting out transient contention.

        Only contention errnos are retried, within the TaskStore update-lock
        wait; the temporary is untouched by a failed rename, so each attempt
        installs the same bytes. Persistent contention fails closed BUSY; any
        other error propagates to the caller's UNAVAILABLE/CONFLICT mapping.
        """
        deadline = time.monotonic() + TASK_UPDATE_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
                return
            except OSError as exc:
                if not _is_contention_error(exc):
                    raise
                if time.monotonic() >= deadline:
                    _fail('TASK_STORE_BUSY')
                time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)

    def create(self, record):
        if type(record) is dict and not _valid_project_binding(record):
            # #3560: refused before any gate, lock or write, so nothing is written.
            _fail(TASK_PROJECT_BINDING_INVALID)
        if type(record) is dict and self._command:
            if self._project is not None:
                fields = dict(project_id=self._project.project_id,
                              trust_binding_sha256=self._project.binding_sha256,
                              trust_sha256=self._project.sha256)
                if 'project_id' in record and any(record[k] != v for k, v in fields.items()):
                    _fail(BindingCode.OTHER_PROJECT.code)
                record = dict(record, **fields)
            elif 'project_id' in record:
                _fail(BindingCode.OTHER_PROJECT.code)
        if type(record) is dict and 'lineage' in record:
            # #1502 WP-D D10: a new Task is created first, then labelled by record_lineage.
            _fail('TASK_LINEAGE_TRANSITION_INVALID')
        if type(record) is dict and 'review_disputes' in record:
            # #1502 WP-D D13: disputes are appended to an existing Task only.
            _fail('REVIEW_DISPUTE_TRANSITION_INVALID')
        if type(record) is dict and 'abandonment' in record:
            _fail('TASK_ABANDONMENT_MUTATION_FORBIDDEN')
        if type(record) is dict and 'file_ops_evidence' in record:
            _fail('TASK_FILE_OPS_EVIDENCE_FORBIDDEN')
        if type(record) is dict and 'file_ops_reservation' in record:
            _fail('TASK_FILE_OPS_RESERVATION_FORBIDDEN')
        if type(record) is dict and 'review_dispatch_claim' in record:
            claims = record['review_dispatch_claim']
            claims_list = [claims] if type(claims) is dict else claims if type(claims) is list else []
            if any(type(c) is dict and review_classify.names_security(c) for c in claims_list):
                _fail('REVIEW_DISPATCH_CLAIM_INVALID')
        if type(record) is dict:
            repairs = record.get('review_repair_claims')
            if type(repairs) is list and any(type(claim) is dict and
                    'high_debug_source_task' in claim for claim in repairs):
                _fail('REVIEW_REPAIR_CLAIM_INVALID')
        if type(record) is dict and 'start_failures' in record:
            # #2188: appended to an existing Task by its START_RETRY write only.
            _fail('START_RETRY_INVALID')
        if type(record) is dict and 'project_check_repair' in record:
            # #5112: written to an existing Task only, before its Developer starts.
            _fail(PROJECT_CHECK_REPAIR_TRANSITION_INVALID)
        if type(record) is dict and 'repair_packet' in record:
            # #2188: written once, in the update that sets developer from None.
            _fail('REPAIR_PACKET_IMMUTABLE')
        if (type(record) is not dict or 'dispatch_audit' in record or
                'completion_events' in record or 'completion_event_tombstones' in record or
                'pm_session_adoptions' in record):
            _fail()
        developer = record.get('developer')
        if type(developer) is dict and (
                _DIRECT_DISPATCH_BOUNDARY in developer or _DIRECT_HANDOFF_HISTORY in developer):
            _fail('DIRECT_DISPATCH_BOUNDARY_FORBIDDEN')
        if (type(developer) is dict and
                not _new_assignment_card_delivery_allowed(developer)):
            _fail('CARD_DELIVERY_TRANSITION_INVALID')
        if type(developer) is dict:
            # #3840: a created auth refusal gets the store's own event time. Only
            # then is the record copied; any other create keeps the caller's
            # record object exactly as before.
            stamped = _with_auth_refusal_time(
                None, developer, datetime.now(timezone.utc).strftime(_UTC_SECONDS))
            if stamped is not developer:
                record = dict(record, developer=stamped)
        # The owner gate runs first: a denied developer is cleared, so the
        # record gains no D6 and its audited denial never waits on, or is
        # refused by, the binding lock.
        denial = self._gate_created_developer(record)
        claims = self._d6_live_ids(record)
        if claims:
            saved = self._d6_commit(record['task_id'], claims, self._d6_bind_holds,
                                    lambda _authorized: self._write(record, create=True))
        else:
            saved = self._write(record, create=True)
        if denial is not None:
            raise denial
        return saved

    @staticmethod
    def _gate_created_developer(record):
        """Apply the dispatch gate to a created developer; return its denial."""
        developer = record.get('developer')
        if type(developer) is not dict:
            return None
        from . import worker_dispatch
        gate_record = {'task_id': record['task_id'], 'developer': None,
                       'dispatch_audit': []}
        if not worker_dispatch.task_store_attempts(gate_record, {'developer': developer}):
            return None
        denial = worker_dispatch.authorize_task_store_change(
            gate_record, {'developer': developer})
        record['dispatch_audit'] = gate_record['dispatch_audit']
        if denial is not None:
            record['developer'] = None
            if 'completion' in record:
                record['completion'] = None
        return denial

    def task_ids(self):
        """Scope command scans without hiding unreadable files from their callers.

        #5086: whether a record is listed is kept in this object for the
        current project selection, so an unchanged record file is not read
        again. An answer is kept only when the file key taken before the read
        equals the one taken after it; an unreadable record is never kept.
        """
        ids = self._all_task_ids()
        if not self._command or not ids:
            return ids
        directory = self._dirfd(create=False)
        if directory is None:
            return []
        try:
            selection = self._project_selection()
            kept = self.__dict__.get('_listed_records')
            known = kept[1] if kept is not None and kept[0] == selection else {}
            # A new map per listing: a removed Task leaves nothing behind.
            visible, fresh = [], {}
            for task_id in ids:
                key = self._listing_key_at(directory, task_id)
                entry = known.get(task_id)
                if (key is None or entry is None or entry[0] != key or
                        self._project_selection() != selection):
                    try:
                        record, _ = self._read_raw_at(directory, task_id)
                    except LLMToolError:
                        visible.append(task_id)
                        continue
                    entry = (key, self._matches_project(record))
                    if (key is not None and
                            self._listing_key_at(directory, task_id) == key and
                            self._project_selection() == selection):
                        fresh[task_id] = entry
                else:
                    fresh[task_id] = entry
                if entry[1]:
                    visible.append(task_id)
            self._listed_records = (selection, fresh)
            return visible
        finally:
            os.close(directory)

    def _listing_key_at(self, directory, task_id):
        """The file key of one record as task_index.record_key takes it, or None.

        Taken in the opened store directory, the one the record is read from.
        """
        try:
            info = os.stat(self._name(task_id), dir_fd=directory, follow_symlinks=False)
        except OSError:
            return None
        return self._continues_file_identity(info) if stat.S_ISREG(info.st_mode) else None

    def _all_task_ids(self):
        """List stored Task IDs (names only; each record is validated on read)."""
        directory = self._dirfd(create=False)
        if directory is None:
            return []
        try:
            names = os.listdir(directory)
        except OSError:
            _fail('TASK_STORE_UNAVAILABLE')
        finally:
            os.close(directory)
        return sorted(name[:-5] for name in names
                      if name.endswith('.json') and _safe_identifier(name[:-5], TASK_ID))

    def task_listed(self, task_id):
        """True when task_ids() would list ``task_id`` at this moment (#4414).

        Checks the Task ID format and the store directory listing without
        reading any other record, then applies continues_visible to ``task_id``.
        Raises the same store error as task_ids() when the directory cannot
        be listed.
        """
        if not _safe_identifier(task_id, TASK_ID):
            return False
        if task_id not in self._all_task_ids():
            return False
        return self.continues_visible(task_id)

    def repair_root_id(self, task_id):
        """Find the first visible ROOT in task_ids order (#4380).

        Check integrity even on misses so a damaged or dropped claim cannot
        hide a repair. Only the matching record supplies output, and it goes
        through the same full validation as get() on the same bytes.
        """
        ids = self._all_task_ids()
        if not ids:
            return None
        directory = self._dirfd(create=False)
        if directory is None:
            _fail('TASK_STORE_UNAVAILABLE')
        try:
            for other_id in ids:
                if other_id == task_id:
                    continue
                record, raw = self._read_raw_at(directory, other_id)
                if not self._matches_project(record):
                    if self._command:
                        continue
                    _fail(BindingCode.OTHER_PROJECT.code)
                if record.get('record_sha256') != _digest(record):
                    _fail()
                _validate_review_repair_claims(record)
                if any(item.get('repair_task_id') == task_id
                       for item in record.get('review_repair_claims', ())):
                    return self._validated_read(record, raw)['task_id']
                entry = project_check_repair(record)
                if entry is not None and entry['repair_task_id'] == task_id:
                    return self._validated_read(record, raw)['task_id']
            return None
        finally:
            os.close(directory)

    def scan_records(self, *, limit=None):
        """#3353: task_ids() then get() of each listed ID, reading each file once.

        Returns ``[(task_id, record, error), ...]`` in task_ids() order, one
        entry per ID task_ids() would list: ``record`` is what get() returns
        and ``error`` is None, or ``record`` is None and ``error`` is the
        LLMToolError get() would raise. A record of another project is left
        out exactly as task_ids() leaves it out; an unreadable record stays in
        with its error, as task_ids() keeps it. Returns None, possibly before
        every file is read, once more than ``limit`` IDs would be listed.
        Errors task_ids() itself raises still raise.
        """
        ids = self._all_task_ids()
        if not self._command:
            # task_ids() lists every name here; each get() then reads.
            if limit is not None and len(ids) > limit:
                return None
            try:
                directory = self._dirfd(create=False) if ids else None
            except LLMToolError as exc:
                return [(task_id, None, exc) for task_id in ids]
            if directory is None:
                return [(task_id, None, _TaskNotFound('task not found')) for task_id in ids]
        else:
            if not ids:
                return []
            directory = self._dirfd(create=False)
            if directory is None:
                return []
        try:
            entries = []
            for task_id in ids:
                try:
                    value, raw = self._read_raw_at(directory, task_id)
                except LLMToolError as exc:
                    entries.append((task_id, None, exc))
                else:
                    if not self._matches_project(value):
                        continue
                    try:
                        entries.append((task_id, dict(self._validated_read(value, raw)), None))
                    except LLMToolError as exc:
                        entries.append((task_id, None, exc))
                if limit is not None and len(entries) > limit:
                    return None
            return entries
        finally:
            try:
                # #4380 piece 4b: best effort; never changes the result.
                self._write_validated_read_cache(directory)
            finally:
                os.close(directory)

    def completion_d6_task_ids(self, executor_task_id):
        """Return sorted IDs of Tasks whose stored completion names this D6.

        Read-only. Each record gets the file checks and strict JSON parse of
        _read_at but not _validate, so a scan does not grow with full
        validation of unrelated records. A returned record is not validated:
        the caller must read it through get() before using it. Nothing is
        skipped: a record that cannot be opened, read or parsed, or whose
        task_id does not match its file name, raises. An invalid D6 raises.
        """
        if not _safe_identifier(executor_task_id, D6_TASK_ID):
            _fail()
        if not self._command:
            task_ids = self.task_ids()
            directory = self._dirfd(create=False)
            if directory is None:
                return []
        else:
            task_ids = self._all_task_ids()
            if not task_ids:
                return []
            directory = self._dirfd(create=False)
            if directory is None:
                return []
        try:
            matching = []
            for task_id in task_ids:
                if self._command:
                    record, _ = self._read_raw_at(directory, task_id)
                    if not self._matches_project(record):
                        continue
                else:
                    record = self._read_at(directory, task_id, validate=False)
                completion = record.get('completion')
                if (type(completion) is dict and
                        completion.get('executor_task_id') == executor_task_id):
                    matching.append(task_id)
        finally:
            os.close(directory)
        return sorted(matching)

    def get(self, task_id):
        directory = self._dirfd(create=False)
        if directory is None:
            raise _TaskNotFound('task not found')
        try:
            return dict(self._read_at(directory, task_id))
        finally:
            os.close(directory)

    def _note_developer_write(self, task_id, record):
        writes = self.__dict__.setdefault('_developer_writes', {})
        count, _record = writes.get(task_id, (0, None))
        writes[task_id] = (count + 1, copy.deepcopy(record))

    def developer_write(self, task_id):
        """#1816: (count, record) for this instance's Developer changes to task_id.

        In memory only: it reads no Task file, so the quota layer observes the
        outcome a run wrote without adding a Task read. count is how many
        committed writes by this instance changed the Developer record; record
        is a copy of the last such committed record, or None.
        """
        count, record = self.__dict__.get('_developer_writes', {}).get(task_id, (0, None))
        return count, copy.deepcopy(record)

    def update(self, task_id, **changes):
        return self._update(task_id, expected=None, changes=changes)

    def compare_and_update(self, task_id, *, expected, **changes):
        """Update only if selected persisted fields still match under the task lock."""
        if type(expected) is not dict or not expected:
            _fail()
        return self._update(task_id, expected=expected, changes=changes)

    def recover_review_repair_claim(self, task_id, repair_task_id, *, executor_task, pr_number,
                                    expected_sha256):
        """#1928: one CAS setting one UNKNOWN review repair claim DISPATCHED.

        review_repair_recovery.verify_recovery (E1-E5) runs inside the locked update on
        the record read there; a failed check refuses and nothing is written.
        """
        return self._update(task_id, expected={'record_sha256': expected_sha256}, changes={},
                            claim_recovery=(repair_task_id, executor_task, pr_number))

    def recover_ec2_repair_claim(self, task_id, repair_task_id, *, executor_task, pr_number,
                                 expected_sha256, registered_d6=None, process_status=None):
        """#2475: one CAS setting one UNKNOWN EC2/CI repair claim CLAIMED.

        review_repair_recovery.verify_ec2_recovery runs inside the locked update
        on the record read there; a failed check refuses and nothing is written.
        """
        return self._update(
            task_id, expected={'record_sha256': expected_sha256}, changes={},
            ec2_claim_recovery=(repair_task_id, executor_task, pr_number,
                                registered_d6, process_status))

    @staticmethod
    def _claim_recovered(old, new, recovery):
        """#1928: under a claim recovery the one change is UNKNOWN -> DISPATCHED."""
        if recovery and (old.get('state') != 'UNKNOWN' or new.get('state') != 'DISPATCHED' or
                         set(old) != set(new)):
            _fail('REVIEW_REPAIR_CLAIM_TRANSITION_INVALID')
        return recovery

    @staticmethod
    def _ec2_claim_recovered(old, new, recovery):
        """#2475: under an EC2 claim recovery the one change is UNKNOWN -> CLAIMED."""
        if recovery and (old.get('state') != 'UNKNOWN' or new.get('state') != 'CLAIMED' or
                         set(old) != set(new)):
            _fail('REVIEW_REPAIR_CLAIM_TRANSITION_INVALID')
        return recovery

    @staticmethod
    def _claude_d6_holds(record, executor_task_id):
        if record.get('abandonment') is not None:
            return False
        dev = record.get('developer')
        completion = record.get('completion')
        return ((type(dev) is dict and
                 dev.get('executor_task_id') == executor_task_id) or
                (type(completion) is dict and
                 completion.get('executor_task_id') == executor_task_id))

    @staticmethod
    def _d6_bind_holds(record, executor_task_id):
        if record.get('abandonment') is not None:
            return False
        dev = record.get('developer')
        if type(dev) is not dict:
            return False
        completion = record.get('completion')
        callback = dev.get('direct_result_callback')
        bound_ids = (
            dev.get('executor_task_id'),
            completion.get('executor_task_id') if type(completion) is dict else None,
            callback.get('executor_task_id') if type(callback) is dict else None,
        )
        state = dev.get('state')
        execution = dev.get('execution')
        live = (state in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING') or
                (state == 'DEVELOPER_OUTCOME_UNKNOWN' and
                 (type(execution) is not dict or
                  execution.get('cleanup_status') != 'CONFIRMED')))
        return executor_task_id in bound_ids and live

    @staticmethod
    def _claude_bind_holds(record, executor_task_id):
        return (TaskStore._claude_d6_holds(record, executor_task_id) or
                TaskStore._d6_bind_holds(record, executor_task_id))

    @staticmethod
    def _d6_live_ids(record):
        """Return every D6 this record holds as a live holder."""
        developer = record.get('developer')
        callback = (developer.get('direct_result_callback')
                    if type(developer) is dict else None)
        bound = (item.get('executor_task_id')
                 for item in (developer, record.get('completion'), callback)
                 if type(item) is dict)
        return frozenset(value for value in bound if type(value) is str and
                         TaskStore._d6_bind_holds(record, value))

    def d6_journal_holder(self, executor_task_id):
        """#1943 WP-5 F1: the newest binding-journal Task for this D6, else None; unreadable raises."""
        digest = _d6_digest(executor_task_id)
        directory = self._dirfd()
        try:
            lock_fd = self._lock_sidecar(directory, D6_BINDING_LOCK_NAME, exclusive=False, code='TASK_D6_BINDING')
            try:
                journal = self._read_d6_journal_at(directory)
            finally:
                self._unlock_sidecar(lock_fd)
        finally:
            os.close(directory)
        names = [entry['task_id'] for entry in journal['entries'] if entry['d6_sha256'] == digest]
        return names[-1] if names else None

    def _read_d6_journal_at(self, directory):
        """Read the claim journal; anything unreadable refuses the bind."""
        try:
            record = self._read_sidecar_at(
                directory, D6_BINDING_JOURNAL_NAME,
                max_bytes=D6_BINDING_JOURNAL_MAX_BYTES, code='TASK_D6_BINDING')
        except LLMToolError:
            _fail('TASK_D6_BINDING_SCAN_FAILED')
        if record is None:
            return {'epoch': 0, 'entries': []}
        valid = (type(record) is dict and set(record) == _D6_BINDING_JOURNAL_FIELDS and
                 record['schema_version'] == D6_BINDING_JOURNAL_SCHEMA_VERSION and
                 type(record['epoch']) is int and type(record['entries']) is list and
                 len(record['entries']) <= D6_BINDING_JOURNAL_MAX_ENTRIES and
                 record['epoch'] >= len(record['entries']) and
                 record['record_sha256'] == _digest(record))
        if valid:
            first = record['epoch'] - len(record['entries']) + 1
            valid = all(
                type(entry) is dict and set(entry) == _D6_BINDING_ENTRY_FIELDS and
                entry['epoch'] == first + index and
                type(entry['d6_sha256']) is str and
                re.fullmatch(r'[0-9a-f]{64}', entry['d6_sha256']) is not None and
                _safe_identifier(entry['task_id'], TASK_ID)
                for index, entry in enumerate(record['entries']))
        if not valid:
            _fail('TASK_D6_BINDING_SCAN_FAILED')
        return record

    def _append_d6_journal_at(self, directory, journal, task_id, claims):
        epoch = journal['epoch']
        entries = list(journal['entries'])
        for claim in sorted(claims):
            epoch += 1
            entries.append({'epoch': epoch, 'd6_sha256': _d6_digest(claim),
                            'task_id': task_id})
        value = {'schema_version': D6_BINDING_JOURNAL_SCHEMA_VERSION, 'epoch': epoch,
                 'entries': entries[-D6_BINDING_JOURNAL_MAX_ENTRIES:]}
        value['record_sha256'] = _digest(value)
        self._write_sidecar_at(directory, D6_BINDING_JOURNAL_NAME, _json_bytes(value),
                               code='TASK_D6_BINDING')

    def _d6_journal_epoch(self, directory):
        # Read under the lock so no claim at or below this epoch is still
        # waiting to commit: the scan that follows is certain to see it.
        lock_fd = self._lock_sidecar(directory, D6_BINDING_LOCK_NAME,
                                     exclusive=False, code='TASK_D6_BINDING')
        try:
            return self._read_d6_journal_at(directory)['epoch']
        finally:
            self._unlock_sidecar(lock_fd)

    @staticmethod
    def _d6_named_ids(record):
        """Return every D6 identifier named in a record's D6-holding fields."""
        developer = record.get('developer')
        callback = (developer.get('direct_result_callback')
                    if type(developer) is dict else None)
        ids = set()
        for item in (developer, record.get('completion'), callback):
            if type(item) is dict:
                value = item.get('executor_task_id')
                if type(value) is str:
                    ids.add(value)
        return ids

    def _d6_candidate(self, task_id):
        """Read one possible D6 holder, validated as get() does, in any project.

        Only the two holder checks of a D6 bind may call this: a D6 name is
        unique among the live Tasks of all projects. get() and every other
        read keep refusing a record of another project.
        """
        try:
            return self.get(task_id)
        except LLMToolError as exc:
            if (getattr(exc, 'task_store_error_code', None) !=
                    BindingCode.OTHER_PROJECT.code):
                raise
        directory = self._dirfd(create=False)
        if directory is None:
            raise _TaskNotFound('task not found')
        try:
            return dict(self._validated_read(*self._read_raw_at(directory, task_id)))
        finally:
            os.close(directory)

    def _d6_scan_holders(self, task_id, claims, holds):
        """Return the other Tasks holding a claimed D6. Runs without the lock.

        Each other record first gets the file checks and strict JSON parse of
        _read_at(validate=False) without full validation. A record that cannot
        be opened, read or parsed, or whose task_id does not match its file
        name, still fails closed with TASK_D6_BINDING_SCAN_FAILED. A parsed
        record that would fail full validation no longer blocks a D6 claim
        unless it is a candidate holder (names one of ``claims``); only
        candidates are read through full validation (_d6_candidate()) and
        evaluated with ``holds``.
        """
        holders = set()
        try:
            # D6 exclusivity remains global across the shared store.
            task_ids = self._all_task_ids() if self._command else self.task_ids()
            if not task_ids:
                return holders
            directory = self._dirfd(create=False)
            if directory is None:
                _fail('TASK_D6_BINDING_SCAN_FAILED')
            try:
                for other_id in task_ids:
                    if other_id == task_id:
                        continue
                    light, _ = self._read_raw_at(directory, other_id)
                    if not (claims & self._d6_named_ids(light)):
                        continue
                    other = self._d6_candidate(other_id)
                    if any(holds(other, claim) for claim in claims):
                        holders.add(other_id)
            finally:
                os.close(directory)
        except Exception:
            _fail('TASK_D6_BINDING_SCAN_FAILED')
        return holders

    def _d6_refuse_locked_holders(self, task_id, claims, holds, holders, journal,
                                  seen_epoch):
        """Re-read only scan holders and same-D6 claims newer than the scan.

        A journal claim whose Task has no record holds nothing, so it is
        skipped (see ``_d6_commit``). A scan holder was read moments ago, so
        its record going missing still refuses, as does any other read failure.
        """
        digests = {_d6_digest(claim) for claim in claims}
        recheck = set(holders)
        recheck.update(entry['task_id'] for entry in journal['entries']
                       if entry['epoch'] > seen_epoch and entry['d6_sha256'] in digests)
        recheck.discard(task_id)
        for other_id in sorted(recheck):
            try:
                other = self._d6_candidate(other_id)
            except _TaskNotFound:
                if other_id in holders:
                    _fail('TASK_D6_BINDING_SCAN_FAILED')
                continue
            except Exception:
                _fail('TASK_D6_BINDING_SCAN_FAILED')
            if any(holds(other, claim) for claim in claims):
                _fail('TASK_D6_ALREADY_BOUND', holder_task_id=other_id)

    def _d6_commit(self, task_id, claims, holds, commit):
        """Run ``commit`` as the one writer gaining ``claims``, or refuse.

        The full scan runs without the lock; the lock covers only a bounded
        journal read, the re-read of what the scan found or the journal added,
        one journal append and ``commit``. No Task is assumed to stay a
        non-holder. ``_update_record`` refuses, under the Task lock, any commit
        that gains a live D6 ``commit`` was not given here, so every gain has
        a journal entry written before it and commits inside the binding lock.

        So if P gained a D6 and is still live when Q tries to, one of two cases
        holds. Q's epoch came after P's entry: P had committed, and Q's scan
        finds it. Q's epoch came first: P's entry is newer than the scan, and Q
        re-reads P under the lock. Either way Q refuses. A journal that has
        dropped entries newer than the scan forces a new scan.

        The entry must stay first: a commit with no entry yet is invisible to a
        binder whose scan already passed that Task. So a writer that stops
        between the two leaves an entry that gained nothing. Only the lock
        holder can be between them, and the lock dies with its process, so
        under the lock every entry's writer has finished. Its Task then either
        has a record, re-read as usual, or never got one and holds nothing. A
        retry of that Task is a new commit through this same path.
        """
        self._name(task_id)
        directory = self._dirfd()
        try:
            for _ in range(D6_BINDING_ATTEMPTS):
                seen_epoch = self._d6_journal_epoch(directory)
                holders = self._d6_scan_holders(task_id, claims, holds)
                lock_fd = self._lock_sidecar(directory, D6_BINDING_LOCK_NAME,
                                             exclusive=True, code='TASK_D6_BINDING')
                try:
                    journal = self._read_d6_journal_at(directory)
                    if journal['epoch'] < seen_epoch:
                        _fail('TASK_D6_BINDING_SCAN_FAILED')
                    if seen_epoch < journal['epoch'] - len(journal['entries']):
                        continue
                    self._d6_refuse_locked_holders(task_id, claims, holds, holders,
                                                   journal, seen_epoch)
                    self._append_d6_journal_at(directory, journal, task_id, claims)
                    return commit(claims)
                except _D6ClaimRequired as required:
                    claims = claims | required.claims
                finally:
                    self._unlock_sidecar(lock_fd)
            _fail('TASK_D6_BINDING_BUSY')
        finally:
            os.close(directory)

    def _d6_bind(self, task_id, *, executor_task_id, expected, holds,
                 abandoned_target_code, d6_unchanged=None, **changes):
        if (type(executor_task_id) is not str or not executor_task_id or
                type(expected) is not dict or not expected):
            _fail('TASK_D6_BINDING_SCAN_FAILED')
        # A target that is abandoned or no longer matches ``expected`` can
        # never bind: refuse it before the scan, the binding lock and a
        # journal claim. ``commit`` re-checks both under the lock.
        try:
            target = self.get(task_id)
        except LLMToolError:
            raise
        except Exception:
            _fail('TASK_D6_BINDING_SCAN_FAILED')
        if target.get('abandonment') is not None:
            _fail(abandoned_target_code)
        if any(target.get(key) != value for key, value in expected.items()
               if key != 'd6_unchanged'):
            raise TaskStoreConflict() from None

        def commit(claims):
            try:
                target = self.get(task_id)
                if target.get('abandonment') is not None:
                    _fail(abandoned_target_code)
                update_expected = dict(expected)
                update_expected['record_sha256'] = target['record_sha256']
                try:
                    return self._update(task_id, expected=update_expected,
                                        changes=dict(changes), d6_claims=claims,
                                        d6_unchanged=d6_unchanged)
                except TaskStoreConflict:
                    if self.get(task_id).get('abandonment') is not None:
                        _fail(abandoned_target_code)
                    raise
            except LLMToolError:
                raise
            except Exception:
                _fail('TASK_D6_BINDING_SCAN_FAILED')

        return self._d6_commit(task_id, frozenset((executor_task_id,)), holds, commit)

    def claude_bind_compare_and_update(self, task_id, *, executor_task_id,
                                       expected, d6_unchanged=None, **changes):
        """Atomically ensure a D6 is not already held by another live Task."""
        return self._d6_bind(
            task_id, executor_task_id=executor_task_id, expected=expected,
            holds=self._claude_bind_holds,
            abandoned_target_code='CLAUDE_TASK_ABANDONED',
            d6_unchanged=d6_unchanged, **changes)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id,
                                   expected, d6_unchanged=None, **changes):
        """Atomically bind a direct-route Task to an available D6 executor."""
        return self._d6_bind(
            task_id, executor_task_id=executor_task_id, expected=expected,
            holds=self._d6_bind_holds,
            abandoned_target_code='TASK_D6_ALREADY_BOUND',
            d6_unchanged=d6_unchanged, **changes)

    def record_published_pr(self, task_id, pr, head_sha):
        """Record or replace the PR linked to this Task's published HEAD."""
        if (type(pr) is not int or not 1 <= pr <= 9999999 or
                type(head_sha) is not str or
                re.fullmatch(r'[0-9a-f]{40}', head_sha) is None):
            _fail('TASK_PUBLISHED_PR_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            existing = current.get('published_pr')
            if (type(existing) is dict and existing.get('pr') == pr and
                    existing.get('head_sha') == head_sha):
                return existing
            published = {
                'pr': pr, 'head_sha': head_sha,
                'recorded_at': datetime.now(timezone.utc).replace(
                    microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ'),
            }
            try:
                self._update(task_id, expected={'record_sha256': current['record_sha256']},
                             changes={'published_pr': published})
                return published
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def record_publish_operation(self, task_id, operation):
        """Append one publish operation record; the oldest drops beyond the cap."""
        if not _valid_publish_operation(operation):
            _fail('TASK_PUBLISH_OPERATION_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            operations = list(current.get('publish_operations', []))
            operations = (operations + [dict(operation)])[-MAX_PUBLISH_OPERATIONS:]
            try:
                self._update(task_id, expected={'record_sha256': current['record_sha256']},
                             changes={'publish_operations': operations})
                return operation
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def record_codex_launch(self, task_id, *, assignment_id, pid, start_time, pgid):
        """Persist the direct Codex child identity through the trusted launch path."""
        return self._record_direct_launch(
            task_id, assignment_id=assignment_id, pid=pid, start_time=start_time,
            pgid=pgid, provider_profile='codex', trusted_flag='trusted_codex_launch')

    def record_opencode_launch(self, task_id, *, assignment_id, pid, start_time, pgid):
        """Persist the direct OpenCode child identity through the trusted launch path."""
        return self._record_direct_launch(
            task_id, assignment_id=assignment_id, pid=pid, start_time=start_time,
            pgid=pgid, provider_profile='opencode',
            trusted_flag='trusted_opencode_launch')

    def record_agy_launch(self, task_id, *, assignment_id, pid, start_time, pgid):
        """Record AGY's actual provider launch, excluding boundary probes."""
        return self._record_direct_launch(
            task_id, assignment_id=assignment_id, pid=pid, start_time=start_time,
            pgid=pgid, provider_profile='agy', trusted_flag='trusted_agy_launch')

    def record_claude_launch(self, task_id, *, assignment_id, pid, start_time, pgid):
        """Record Claude's actual provider launch, only after the STARTING boundary.

        #4597 item 2, piece A (option 1 of
        docs/design/claude-launched-interruption-4597.md): a local Claude launch
        record. No caller uses it yet.
        """
        return self._record_direct_launch(
            task_id, assignment_id=assignment_id, pid=pid, start_time=start_time,
            pgid=pgid, provider_profile='claude', trusted_flag='trusted_claude_launch')

    def commit_card_delivery(self, task_id, prepared_id=None, *, expected_developer=None):
        """Move one PREPARED card delivery binding to DELIVERED by compare-and-set.

        #1502 WP-F design sections 2.2 and 2.7. This is the only write that may
        change ``developer.card_delivery`` under one assignment. It changes no
        other logical field. A second call for the same reservation, or any
        call after the stored binding left PREPARED, conflicts and writes
        nothing. An uncertain write (the replace persisted but a later fsync
        failed) raises TASK_STORE_UNAVAILABLE and is reconciled by a fresh read,
        never by replaying this call.
        """
        if not _hex32(prepared_id):
            _fail('CARD_DELIVERY_INVALID')
        current = self.get(task_id)
        developer = current.get('developer')
        if expected_developer is not None and developer != expected_developer:
            raise TaskStoreConflict() from None
        if type(developer) is not dict:
            _fail('CARD_DELIVERY_TRANSITION_INVALID')
        binding = developer.get('card_delivery')
        if (type(binding) is not dict or
                binding.get('prepared_id') != prepared_id or
                binding.get('state') != 'PREPARED'):
            raise TaskStoreConflict() from None
        delivered = dict(binding, state='DELIVERED')
        replacement = dict(developer, card_delivery=delivered)
        return self._update(task_id, expected={'developer': developer},
                            changes={'developer': replacement},
                            trusted_card_delivery=True)

    def reconcile_direct_repair_claim(self, root, claim, repair, packet):
        """Finalize a verified replacement on the existing repair claim."""
        return self._update(
            root['task_id'], expected={'record_sha256': root['record_sha256']},
            changes={}, direct_claim_recovery=(claim, repair['task_id'], repair['record_sha256'], packet))

    def record_direct_stop(self, task_id, *, expected_developer, developer):
        """Persist an observed reap before the provider received its prompt."""
        return self._update(task_id, expected={'developer': expected_developer},
            changes={'developer': dict(developer, dispatch_boundary='STOPPED')},
            direct_dispatch_boundary='STOPPED')

    def reassign_direct_developer(self, task_id, *, current, developer, completion,
                                  verify_binding, pm_reason=None):
        """Replace the assignment once with the same scope and a pending writer handoff.

        The controller must install the new D6 identity before dispatch. A pending
        handoff remains resumable if the controller dies between the two writes.
        """
        old = current['developer']
        old_evidence = (current.get('completion') or {}).get('evidence') or {}
        entry = {
            'old_assignment': old['assignment_id'], 'new_assignment': developer['assignment_id'],
            'old_profile': old['provider_profile'], 'new_profile': developer['provider_profile'],
            'old_session_ref': old_evidence.get('executor_session_ref'),
            'executor_task': completion['executor_task_id'], 'source_sha': developer['source_sha'],
            'old_record_sha256': current['record_sha256'],
            'reason': ('PENDING' if old['state'] == 'DEVELOPER_PENDING'
                       else 'STOPPED_CONFIRMED' if old.get('dispatch_boundary') == 'STOPPED'
                       else 'FAILED_CONFIRMED' if old['state'] in _DIRECT_REASSIGN_FAILED_STATES
                       else 'NOT_STARTED_CONFIRMED'),
            'recorded_at': datetime.now(timezone.utc).strftime(_UTC_SECONDS),
        }
        if pm_reason is not None:
            entry['pm_reason'] = pm_reason
        replacement = dict(developer, direct_handoffs=[*old.get('direct_handoffs', []), entry])
        return self._update(task_id,
            expected={'record_sha256': current['record_sha256'], 'developer': old},
            changes={'developer': replacement, 'completion': completion},
            direct_reassign_verify=verify_binding)

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        """Record the assignment before a provider can acquire launch authority."""
        return self._update(task_id, expected={'developer': expected_developer},
            changes={'developer': dict(developer, dispatch_boundary='PREPARED')},
            direct_dispatch_boundary='PREPARED')

    def authorize_direct_spawn(self, task_id, *, expected_developer):
        """Cross the durable boundary immediately before attempting provider spawn."""
        return self._update(task_id, expected={'developer': expected_developer},
            changes={'developer': dict(expected_developer, dispatch_boundary='STARTING')},
            direct_dispatch_boundary='STARTING')

    def _record_direct_launch(self, task_id, *, assignment_id, pid, start_time, pgid,
                              provider_profile, trusted_flag):
        if (not _safe_identifier(assignment_id, TASK_ID) or type(pid) is not int or
                pid <= 0 or type(pgid) is not int or pgid <= 0 or
                type(start_time) is not str or not 1 <= len(start_time) <= 64 or
                re.fullmatch(r'[A-Za-z0-9 :_-]+', start_time) is None):
            _fail('CODEX_LAUNCH_IDENTITY_INVALID')
        current = self.get(task_id)
        developer = current.get('developer')
        if (type(developer) is not dict or developer.get('assignment_id') != assignment_id or
                developer.get('provider_profile') != provider_profile or
                developer.get('state') != 'DEVELOPER_DISPATCHING' or
                developer.get('execution') is not None):
            _fail('CODEX_LAUNCH_IDENTITY_INVALID')
        execution = {
            'status': 'RUNNING', 'native_session_id': None,
            'process_exit_code': None, 'stdout_sha256': None, 'elapsed_ms': None,
            'cleanup_status': 'UNKNOWN', 'usage_source': 'UNKNOWN',
            'source_bytes': None, 'source_file_count': None,
            'source_manifest_sha256': None, 'child_pid': pid,
            'child_start_time': start_time, 'child_pgid': pgid,
        }
        developer = dict(developer, execution=execution)
        return self._update(task_id, expected={'record_sha256': current['record_sha256']},
                            changes={'developer': developer}, **{trusted_flag: True})

    def adopt_pm_session(self, task_id, *, old_session_key, new_session_key, at,
                         expected_record_sha256, old_runtime, new_runtime, new_account,
                         liveness):
        """Library-internal: atomically move one PM binding, inbox and audit entry."""
        current = self.get(task_id)
        if current.get('pm_session_id') != old_session_key:
            raise TaskStoreConflict() from None
        if len(current.get('pm_session_adoptions', [])) >= PM_SESSION_ADOPTIONS_MAX:
            _fail('PM_SESSION_ADOPTION_LIMIT')
        audit = list(current.get('pm_session_adoptions', []))
        audit.append({'old_session_key': old_session_key,
                      'new_session_key': new_session_key, 'at': at,
                      'old_runtime': old_runtime, 'new_runtime': new_runtime,
                      'new_account': new_account, 'liveness': list(liveness)})
        events = current.get('completion_events')
        changes = {'pm_session_id': new_session_key, 'pm_session_adoptions': audit}
        provenance = current.get('pm_provenance')
        if type(provenance) is dict and 'pm_native_session_id' in provenance:
            changes['pm_provenance'] = dict(
                provenance, pm_runtime=new_runtime,
                pm_native_session_id=new_session_key[3:])
        if events is not None:
            changes['completion_events'] = [
                dict(event, pm_session_id=new_session_key) for event in events]
        return self._update(task_id,
            expected={'record_sha256': expected_record_sha256,
                      'pm_session_id': old_session_key}, changes=changes,
            trusted_completion_events=events is not None,
            trusted_pm_session_adoption=True)

    @staticmethod
    def _abandon_acked_events(record):
        """Return this Task's completion events with every unACKED one ACKED.

        #2764: the abandonment write applies the same consume and ack fields and
        digest as ``task ack`` (active_pm_inbox.ack), so an abandoned Task leaves
        no PENDING inbox event behind. An already ACKED event is returned exactly
        as stored. None means there is nothing to change (no events or only
        ACKED events), so the abandon write stays exactly as before.
        """
        events = record.get('completion_events')
        if type(events) is not list:
            return None
        from .active_pm_inbox import ack_decision_sha256
        now = TaskStore._completion_now()
        changed, acked = False, []
        for event in events:
            event = dict(event)
            if event['state'] != 'ACKED':
                digest = ack_decision_sha256(event['event_id'])
                if event['state'] == 'PENDING':
                    event.update(state='PM_CONSUMED', consumed_at=now,
                                 pm_decision_sha256=digest)
                elif event['pm_decision_sha256'] != digest:
                    _fail('COMPLETION_EVENT_BINDING_MISMATCH')
                intent = event['dispatch_intent']
                if intent is not None and intent['state'] != 'CONFIRMED':
                    _fail('COMPLETION_EVENT_STATE_INVALID')
                event.update(state='ACKED', acked_at=now)
                changed = True
            acked.append(event)
        return acked if changed else None

    def abandon(self, task_id, *, pm_session_id, reason, expected_record_sha256=None):
        """Record a PM-only terminal abandonment, idempotent for the same reason.

        #3364 B: with expected_record_sha256 the write happens only while the stored
        record is still exactly that version, on every retry too; any other
        version is refused (TASK_RECORD_CHANGED). Without it nothing changes.
        """
        if (not _safe_identifier(pm_session_id, SESSION_ID) or type(reason) is not str or
                not 1 <= len(reason) <= 500 or not reason.strip() or
                not all(char.isprintable() for char in reason) or _emitted_sensitive(reason) or
                (expected_record_sha256 is not None and
                 (type(expected_record_sha256) is not str or
                  re.fullmatch(r'[0-9a-f]{64}', expected_record_sha256) is None))):
            _fail('TASK_ABANDONMENT_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            if current.get('pm_session_id') != pm_session_id:
                _fail('TASK_PM_SESSION_DENIED')
            if (expected_record_sha256 is not None and
                    current.get('record_sha256') != expected_record_sha256):
                _fail('TASK_RECORD_CHANGED')
            saved = current.get('abandonment')
            if saved is not None:
                if saved['reason'] == reason:
                    return current
                _fail('TASK_ABANDONMENT_CONFLICT')
            stamped = dict(reason=reason, abandoned_at=self._completion_now(),
                           pm_session_id=pm_session_id)
            changes = {'abandonment': stamped}
            acked_events = self._abandon_acked_events(current)
            if acked_events is not None:
                changes['completion_events'] = acked_events
            try:
                return self._update(
                    task_id, expected={'record_sha256': current['record_sha256']},
                    changes=changes, trusted_abandonment=True,
                    abandonment_pm_session_id=pm_session_id,
                    trusted_completion_events=acked_events is not None)
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def mark_merged_into(self, task_id, *, merged_task_id, pr):
        """#3308: record that this Task's work went into merged_task_id's merged PR.

        Idempotent: the same marker again, or an abandoned Task, writes nothing
        and returns the stored record. A different stored marker is refused
        (TASK_MERGED_INTO_CONFLICT). The marker never carries merge evidence.
        """
        value = {'task_id': merged_task_id, 'pr': pr}
        if not valid_merged_into(value, task_id=task_id):
            _fail('TASK_MERGED_INTO_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            if current.get('abandonment') is not None:
                return current
            stored = current.get('merged_into')
            if stored is not None:
                if stored == value:
                    return current
                _fail('TASK_MERGED_INTO_CONFLICT')
            try:
                return self.compare_and_update(
                    task_id, expected={'record_sha256': current['record_sha256']},
                    merged_into=value)
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def append_high_debug(self, task_id, entry):
        for _ in range(5):
            current = self.get(task_id)
            entries = current.get('high_debug', [])
            if len(entries) >= 8:
                _fail('HIGH_DEBUG_LIMIT')
            try:
                return self.compare_and_update(task_id, expected={'high_debug': current.get('high_debug')},
                                               high_debug=entries + [entry])
            except TaskStoreConflict:
                continue
        _fail('HIGH_DEBUG_BUSY')

    def finalize_high_debug(self, task_id, index, entry):
        """O7: replace the RESERVED entry at index with its final entry, once."""
        for _ in range(5):
            current = self.get(task_id)
            entries = current.get('high_debug', [])
            if type(entries) is not list or type(index) is not int or not 0 <= index < len(entries):
                _fail('HIGH_DEBUG_IMMUTABLE')
            changed = list(entries)
            changed[index] = entry
            try:
                return self._update(task_id, expected={'high_debug': current.get('high_debug')},
                                    changes={'high_debug': changed}, high_debug_finalize=index)
            except TaskStoreConflict:
                continue
        _fail('HIGH_DEBUG_BUSY')

    @staticmethod
    def _completion_now():
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
            '+00:00', 'Z')

    @staticmethod
    def _completion_hex(value, length):
        return type(value) is str and re.fullmatch(
            r'[0-9a-f]{' + str(length) + r'}', value) is not None

    @staticmethod
    def _completion_result(event, created):
        # A persisted UNKNOWN intent is never returned as permission to replay.
        return {'event': json.loads(json.dumps(event)), 'created': created}

    def _bind_review_text(self, task_id, event_id, digest):
        """#2970: write one text digest, once, on a stored Reviewer event or tombstone.

        An event recorded without a digest gains it on replay. A stored digest
        is never replaced.
        """
        for _ in range(5):
            current = self.get(task_id)
            found = [(field, item)
                     for field in ('completion_events', 'completion_event_tombstones')
                     for item in current.get(field, []) if item['event_id'] == event_id]
            if len(found) != 1 or found[0][1]['source'] != 'REVIEWER':
                _fail('COMPLETION_EVENT_CONFLICT')
            field, item = found[0]
            if item.get('review_text_sha256') == digest:
                return item
            if 'review_text_sha256' in item:
                _fail('COMPLETION_EVENT_CONFLICT')
            bound = dict(item, review_text_sha256=digest)
            changes = {field: [bound if other == item else other
                               for other in current[field]]}
            try:
                self._update(task_id,
                    expected={'record_sha256': current['record_sha256']},
                    changes=changes,
                    trusted_completion_events=True)
                return bound
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def record_completion_event(self, task_id, *, event_id, run_id, session_id,
                                source, source_sha, sequence, payload_sha256,
                                github_metadata=None, review_kind=None,
                                review_text_sha256=None):
        """Persist a terminal event before any wake; identical replay is inert.

        The caller verifies the terminal source separately. This storage API
        grants no Worker dispatch or PM wake authority. A REVIEWER event may
        carry ``review_text_sha256`` (#2970); a replay adds it once to an event
        stored without it and refuses a different one.
        """
        if (not self._completion_hex(event_id, 32) or
                not self._completion_hex(run_id, 32) or
                type(session_id) is not str or
                re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:_-]{0,127}', session_id) is None or
                type(source) is not str or source not in _COMPLETION_SOURCES or
                not self._completion_hex(source_sha, 40) or
                type(sequence) is not int or not 0 <= sequence <= 10**9 or
                not self._completion_hex(payload_sha256, 64)):
            _fail('COMPLETION_EVENT_INVALID')
        binding = dict(event_id=event_id, task_id=task_id, run_id=run_id,
                       session_id=session_id, source=source, source_sha=source_sha,
                       sequence=sequence, payload_sha256=payload_sha256)
        if github_metadata is not None:
            if (source != 'GITHUB' or type(github_metadata) is not dict or
                    set(github_metadata) != _GITHUB_EVENT_FIELDS or
                    type(github_metadata.get('issue_number')) is not int or
                    not 1 <= github_metadata['issue_number'] <= 9999999):
                _fail('COMPLETION_EVENT_INVALID')
            binding.update(github_metadata)
        if review_kind is not None:
            if (source != 'REVIEWER' or type(review_kind) is not str or
                    review_classify.classify_kind_word(review_kind) == review_classify.UNKNOWN):
                _fail('COMPLETION_EVENT_INVALID')
            binding['review_kind'] = review_kind
        if review_text_sha256 is not None and (
                source != 'REVIEWER' or not self._completion_hex(review_text_sha256, 64)):
            _fail('COMPLETION_EVENT_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            if current['schema_version'] != 2 or current['run_id'] != run_id:
                _fail('COMPLETION_EVENT_BINDING_MISMATCH')
            events = current.get('completion_events', [])
            tombstones = current.get('completion_event_tombstones', [])
            for tombstone in tombstones:
                if tombstone['event_id'] == event_id:
                    # Already delivered, acknowledged and compacted: never recreate.
                    if (completion_source(tombstone['source']) != completion_source(source) or
                            tombstone['session_id'] != session_id):
                        _fail('COMPLETION_EVENT_CONFLICT')
                    if review_text_sha256 is not None:
                        tombstone = self._bind_review_text(
                            task_id, event_id, review_text_sha256)
                    return self._completion_result(
                        dict(tombstone, task_id=task_id, state='ACKED', compacted=True),
                        False)
            for existing in events:
                if existing['event_id'] == event_id:
                    if existing.get('source') == 'REVIEWER' or source == 'REVIEWER':
                        if review_classify.recorded_kind(existing) != review_classify.recorded_kind(binding):
                            _fail('COMPLETION_EVENT_CONFLICT')
                    if any((completion_source(existing.get(key)) != completion_source(value)
                            if key == 'source' else existing.get(key) != value)
                           for key, value in binding.items() if key != 'review_kind'):
                        _fail('COMPLETION_EVENT_CONFLICT')
                    if review_text_sha256 is not None:
                        existing = self._bind_review_text(
                            task_id, event_id, review_text_sha256)
                    return self._completion_result(existing, False)
            for existing in events + tombstones:
                same_stream = completion_source(existing['source']) == completion_source(source)
                if (same_stream and
                        existing['session_id'] == session_id and
                        existing['sequence'] == sequence):
                    _fail('COMPLETION_EVENT_CONFLICT')
                if (same_stream and
                        existing['session_id'] == session_id and
                        existing['sequence'] > sequence):
                    _fail('COMPLETION_EVENT_SEQUENCE_INVALID')
            events = list(events)
            tombstones = list(tombstones)
            if len(events) >= MAX_COMPLETION_EVENTS:
                oldest = next((index for index, existing in enumerate(events)
                               if existing['state'] == 'ACKED'), None)
                if oldest is None:
                    # Every stored event is still unacknowledged; nothing may be
                    # dropped. The PM must ack delivered events first.
                    _fail('COMPLETION_EVENT_LIMIT')
                if len(tombstones) >= MAX_COMPLETION_TOMBSTONES:
                    # Dropping dedupe memory could re-deliver an acked event.
                    _fail('COMPLETION_EVENT_HISTORY_LIMIT')
                evicted = events.pop(oldest)
                tombstones.append({key: evicted[key] for key in evicted
                                   if key in _COMPLETION_TOMBSTONE_FIELDS or
                                   key == 'review_text_sha256'})
            event = dict(binding, pm_session_id=current['pm_session_id'],
                         state='PENDING', received_at=self._completion_now(),
                         consumed_at=None, pm_decision_sha256=None,
                         acked_at=None, dispatch_intent=None)
            if review_text_sha256 is not None:
                event['review_text_sha256'] = review_text_sha256
            changes = {'completion_events': events + [event]}
            if tombstones:
                changes['completion_event_tombstones'] = tombstones
            try:
                self._update(task_id,
                    expected={'record_sha256': current['record_sha256']},
                    changes=changes,
                    trusted_completion_events=True)
                return self._completion_result(event, True)
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def append_remote_test_receipt(self, task_id, receipt):
        """Append one validated remote test receipt idempotently to its Task."""
        if (type(receipt) is not dict or set(receipt) not in _REMOTE_TEST_RECEIPT_SHAPES or
                not _valid_remote_test_host_fields(receipt) or
                ('module_results' in receipt and
                 not _valid_remote_test_module_results(receipt['module_results']))):
            _fail('REMOTE_TEST_RECEIPT_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            if (receipt.get('task_id') != task_id or
                    receipt.get('run_id') != current.get('run_id')):
                _fail('REMOTE_TEST_RECEIPT_INVALID')
            receipts = list(current.get('remote_test_receipts', []))
            existing = next((item for item in receipts
                             if item['receipt_digest'] == receipt['receipt_digest']), None)
            if existing is not None:
                if existing != receipt:
                    _fail('REMOTE_TEST_RECEIPT_CONFLICT')
                return existing
            if _remote_test_receipt_is_stale(receipt, receipts):
                _fail(REMOTE_TEST_RECEIPT_STALE)
            # Only the current PM session records new receipts; earlier
            # sessions of an adoption chain are accepted on read only.
            if receipt.get('pm_session') != current.get('pm_session_id'):
                _fail('REMOTE_TEST_RECEIPT_INVALID')
            if len(receipts) >= 32:
                _fail('REMOTE_TEST_RECEIPT_LIMIT')
            try:
                self._update(task_id, expected={'record_sha256': current['record_sha256']},
                             changes={'remote_test_receipts': receipts + [receipt]})
                return receipt
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def record_claude_result(self, task_id, *, pm_session_id, executor_task_id, head_sha):
        """Record the one PM-bound result transition for a Claude Developer Task."""
        if (not _safe_identifier(pm_session_id, SESSION_ID) or
                not _safe_identifier(executor_task_id, D6_TASK_ID) or
                type(head_sha) is not str or re.fullmatch(r'[0-9a-f]{40}', head_sha) is None):
            _fail('CLAUDE_RESULT_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            if current.get('abandonment') is not None:
                _fail('CLAUDE_TASK_ABANDONED')
            developer = current.get('developer')
            if current.get('pm_session_id') != pm_session_id:
                _fail('CLAUDE_RESULT_BINDING_MISMATCH')
            if (type(developer) is not dict or
                    developer.get('provider_profile') != 'claude' or
                    developer.get('backend_session_semantics') != 'NO_NATIVE_SESSION_ID_EXPOSED' or
                    developer.get('state') != 'DEVELOPER_PENDING' or
                    developer.get('executor_task_id') != executor_task_id):
                _fail('CLAUDE_RESULT_STATE_INVALID')
            responded = dict(developer)
            responded.update(state='DEVELOPER_RESPONDED', claude_result={
                'executor_task_id': executor_task_id, 'head_sha': head_sha,
                'recorded_at': self._completion_now(),
            })
            try:
                return self._update(task_id,
                    expected={'record_sha256': current['record_sha256']},
                    changes={'developer': responded})
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def append_remote_test_outcome(self, task_id, outcome):
        """Persist one bounded no-receipt result; exact replays are idempotent."""
        if not _valid_remote_test_outcome_shape(outcome):
            _fail('REMOTE_TEST_OUTCOME_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            if outcome['result'] not in ('ADMISSION_DENIED', 'TIMEOUT', 'UNAVAILABLE', 'UNKNOWN'):
                _fail('REMOTE_TEST_OUTCOME_INVALID')
            outcomes = list(current.get('remote_test_outcomes', []))
            existing = next((item for item in outcomes if item == outcome), None)
            if existing is not None:
                return {'outcome': existing, 'counter': outcomes.index(existing), 'created': False}
            if len(outcomes) >= MAX_REMOTE_TEST_OUTCOMES:
                _fail('REMOTE_TEST_OUTCOME_LIMIT')
            counter = len(outcomes)
            try:
                self._update(task_id, expected={'record_sha256': current['record_sha256']},
                             changes={'remote_test_outcomes': outcomes + [outcome]})
                return {'outcome': outcome, 'counter': counter, 'created': True}
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def append_remote_test_dispatch(self, task_id, entry):
        """Append one validated remote test dispatch; replays are idempotent."""
        if not _valid_remote_test_dispatch_entry(entry):
            _fail('REMOTE_TEST_DISPATCH_INVALID')
        if entry['state'] != 'DISPATCHED' or entry['run_id'] is not None:
            _fail('REMOTE_TEST_DISPATCH_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            dispatches = list(current.get('remote_test_dispatches', []))
            existing = next((item for item in dispatches
                             if item['nonce'] == entry['nonce']), None)
            if existing is not None:
                if existing == entry:
                    return existing
                _fail('REMOTE_TEST_DISPATCH_CONFLICT')
            if len(dispatches) >= MAX_REMOTE_TEST_DISPATCHES:
                _fail('REMOTE_TEST_DISPATCH_LIMIT')
            new_entry = dict(entry)
            try:
                self._update(task_id, expected={'record_sha256': current['record_sha256']},
                             changes={'remote_test_dispatches': dispatches + [new_entry]})
                return new_entry
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def update_remote_test_dispatch(self, task_id, nonce, *, state, run_id=None):
        """Update one remote test dispatch state along allowed transitions."""
        if state not in _REMOTE_TEST_DISPATCH_STATES:
            _fail('REMOTE_TEST_DISPATCH_INVALID')
        if run_id is not None:
            if (type(run_id) is not int or isinstance(run_id, bool) or
                    not 1 <= run_id <= _REMOTE_TEST_DISPATCH_RUN_ID_MAX):
                _fail('REMOTE_TEST_DISPATCH_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            dispatches = list(current.get('remote_test_dispatches', []))
            position = next((index for index, item in enumerate(dispatches)
                             if item['nonce'] == nonce), None)
            if position is None:
                _fail('REMOTE_TEST_DISPATCH_NOT_FOUND')
            stored = dispatches[position]
            old_state = stored['state']
            old_run_id = stored['run_id']
            if old_run_id is not None and run_id is not None and run_id != old_run_id:
                _fail('REMOTE_TEST_DISPATCH_INVALID')
            if state == old_state:
                if run_id is not None and run_id != old_run_id:
                    _fail('REMOTE_TEST_DISPATCH_INVALID')
                return stored
            if old_state == 'DISPATCHED' and state == 'RUN_FOUND':
                if run_id is None:
                    _fail('REMOTE_TEST_DISPATCH_INVALID')
                new_run_id = run_id
            elif old_state == 'RUN_FOUND' and state == 'RECORDED':
                new_run_id = old_run_id
            elif old_state == 'DISPATCHED' and state == 'ABANDONED':
                if run_id is not None:
                    _fail('REMOTE_TEST_DISPATCH_INVALID')
                new_run_id = None
            elif old_state == 'RUN_FOUND' and state == 'ABANDONED':
                new_run_id = old_run_id
            else:
                _fail('REMOTE_TEST_DISPATCH_INVALID')
            new_entry = dict(stored, state=state, run_id=new_run_id)
            new_dispatches = list(dispatches)
            new_dispatches[position] = new_entry
            try:
                self._update(task_id,
                             expected={'record_sha256': current['record_sha256']},
                             changes={'remote_test_dispatches': new_dispatches})
                return new_entry
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def _change_completion_event(self, task_id, event_id, pm_session_id, change):
        if (not self._completion_hex(event_id, 32) or
                not _safe_identifier(pm_session_id, SESSION_ID)):
            _fail('COMPLETION_EVENT_INVALID')
        for _ in range(5):
            current = self.get(task_id)
            if current['pm_session_id'] != pm_session_id:
                _fail('COMPLETION_EVENT_BINDING_MISMATCH')
            events = current.get('completion_events', [])
            position = next((index for index, event in enumerate(events)
                             if event['event_id'] == event_id), None)
            if position is None:
                _fail('COMPLETION_EVENT_NOT_FOUND')
            event = dict(events[position])
            changed = change(event)
            if not changed:
                return self._completion_result(event, False)
            updated = list(events)
            updated[position] = event
            try:
                self._update(task_id,
                    expected={'record_sha256': current['record_sha256']},
                    changes={'completion_events': updated},
                    trusted_completion_events=True)
                return self._completion_result(event, True)
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def consume_completion_event(self, task_id, event_id, *, pm_session_id,
                                 pm_decision_sha256):
        """Persist original-PM consumption before an event may be ACKed."""
        if not self._completion_hex(pm_decision_sha256, 64):
            _fail('COMPLETION_EVENT_INVALID')
        def change(event):
            if event['state'] != 'PENDING':
                if event['pm_decision_sha256'] == pm_decision_sha256:
                    return False
                _fail('COMPLETION_EVENT_CONFLICT')
            event.update(state='PM_CONSUMED', consumed_at=self._completion_now(),
                         pm_decision_sha256=pm_decision_sha256)
            return True
        return self._change_completion_event(task_id, event_id, pm_session_id, change)

    def prepare_completion_dispatch_intent(self, task_id, event_id, *, intent_id,
                                           intent_sha256, pm_session_id):
        """Persist one nonreplayable intent before an external dispatch call."""
        if (not self._completion_hex(intent_id, 32) or
                not self._completion_hex(intent_sha256, 64)):
            _fail('COMPLETION_EVENT_INVALID')
        def change(event):
            if event['state'] != 'PM_CONSUMED':
                _fail('COMPLETION_EVENT_STATE_INVALID')
            prior = event['dispatch_intent']
            if prior is not None:
                if (prior['intent_id'] == intent_id and
                        prior['intent_sha256'] == intent_sha256):
                    return False
                _fail('COMPLETION_EVENT_CONFLICT')
            event['dispatch_intent'] = dict(
                intent_id=intent_id, intent_sha256=intent_sha256,
                state='UNKNOWN', persisted_at=self._completion_now(),
                receipt_sha256=None, confirmed_at=None)
            return True
        return self._change_completion_event(task_id, event_id, pm_session_id, change)

    def confirm_completion_dispatch(self, task_id, event_id, *, intent_id,
                                    receipt_sha256, pm_session_id):
        """Attach a verified receipt; UNKNOWN never authorizes a retry."""
        if (not self._completion_hex(intent_id, 32) or
                not self._completion_hex(receipt_sha256, 64)):
            _fail('COMPLETION_EVENT_INVALID')
        def change(event):
            intent = event['dispatch_intent']
            if intent is None or intent['intent_id'] != intent_id:
                _fail('COMPLETION_EVENT_BINDING_MISMATCH')
            if intent['state'] == 'CONFIRMED':
                if intent['receipt_sha256'] == receipt_sha256:
                    return False
                _fail('COMPLETION_EVENT_CONFLICT')
            event['dispatch_intent'] = dict(intent, state='CONFIRMED',
                                            receipt_sha256=receipt_sha256,
                                            confirmed_at=self._completion_now())
            return True
        return self._change_completion_event(task_id, event_id, pm_session_id, change)

    def ack_completion_event(self, task_id, event_id, *, pm_session_id,
                             pm_decision_sha256):
        """ACK only a durably consumed event with no unresolved dispatch."""
        if not self._completion_hex(pm_decision_sha256, 64):
            _fail('COMPLETION_EVENT_INVALID')
        def change(event):
            if event['pm_decision_sha256'] != pm_decision_sha256:
                _fail('COMPLETION_EVENT_BINDING_MISMATCH')
            if event['state'] == 'ACKED':
                return False
            intent = event['dispatch_intent']
            if (event['state'] != 'PM_CONSUMED' or
                    (intent is not None and intent['state'] != 'CONFIRMED')):
                _fail('COMPLETION_EVENT_STATE_INVALID')
            event.update(state='ACKED', acked_at=self._completion_now())
            return True
        return self._change_completion_event(task_id, event_id, pm_session_id, change)

    def unacked_completion_events(self, task_id):
        """Read pending and uncertain events after process restart."""
        record = self.get(task_id)
        return [json.loads(json.dumps(event))
                for event in record.get('completion_events', [])
                if event['state'] != 'ACKED']

    @staticmethod
    def _worker_timestamp(value, *, now=None, allow_future=False):
        if type(value) is not str:
            _fail('WORKER_AVAILABILITY_INVALID')
        try:
            parsed = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(
                tzinfo=timezone.utc)
        except (TypeError, ValueError):
            _fail('WORKER_AVAILABILITY_INVALID')
        if parsed.strftime('%Y-%m-%dT%H:%M:%SZ') != value:
            _fail('WORKER_AVAILABILITY_INVALID')
        if not allow_future and parsed > (now or datetime.now(timezone.utc)):
            _fail('WORKER_AVAILABILITY_INVALID')
        return parsed

    @classmethod
    def _validate_worker_availability(cls, record, *, now=None):
        if (type(record) is not dict or set(record) != _WORKER_AVAILABILITY_FIELDS or
                type(record.get('schema_version')) is not int or
                record['schema_version'] != WORKER_AVAILABILITY_SCHEMA_VERSION or
                type(record.get('observations')) is not list or
                len(record['observations']) > len(WORKER_KEYS) * len(WORKER_LAYERS)):
            _fail('WORKER_AVAILABILITY_INVALID')
        seen = set()
        for observation in record['observations']:
            observation_fields = set(observation) if type(observation) is dict else set()
            route_fields = observation_fields - _WORKER_OBSERVATION_FIELDS
            if (type(observation) is not dict or
                    observation_fields not in (_WORKER_OBSERVATION_FIELDS,
                                               _WORKER_OBSERVATION_ROUTE_FIELDS) or
                    type(observation.get('worker_key')) is not str or
                    observation['worker_key'] not in WORKER_KEYS or
                    type(observation.get('layer')) is not str or
                    observation['layer'] not in WORKER_LAYERS or
                    type(observation.get('status')) is not str or
                    observation['status'] not in WORKER_OBSERVATION_STATUSES or
                    type(observation.get('source')) is not str or
                    observation['source'] not in WORKER_OBSERVATION_SOURCES or
                    type(observation.get('evidence_sha256')) is not str or
                    re.fullmatch(r'[0-9a-f]{64}', observation['evidence_sha256']) is None or
                    (route_fields and (
                        observation['worker_key'] not in _WORKER_ROUTE_WORKERS or
                        observation['layer'] != 'runtime' or
                        type(observation.get('route_failure_count')) is not int or
                        not 0 <= observation['route_failure_count'] <= ROUTE_FAILURE_COUNT_MAX or
                        type(observation.get('route_paused')) is not bool or
                        (observation['route_paused'] and
                         observation['route_failure_count'] < 1)))):
                _fail('WORKER_AVAILABILITY_INVALID')
            key = (observation['worker_key'], observation['layer'])
            if key in seen:
                _fail('WORKER_AVAILABILITY_INVALID')
            seen.add(key)
            observed_at = cls._worker_timestamp(observation['observed_at'], now=now)
            fresh_until = cls._worker_timestamp(observation['fresh_until'], now=now,
                                                allow_future=True)
            if (fresh_until <= observed_at or
                    fresh_until - observed_at > timedelta(
                        days=WORKER_AVAILABILITY_MAX_AGE_DAYS)):
                _fail('WORKER_AVAILABILITY_INVALID')
        expected_digest = _digest(record)
        if (type(record.get('record_sha256')) is not str or
                record['record_sha256'] != expected_digest):
            _fail('WORKER_AVAILABILITY_INVALID')
        return record

    def _read_sidecar_at(self, directory, name, *, max_bytes, code):
        """Read one owner-only JSON sidecar in the store root; None when absent.

        ``code`` prefixes the fail-closed error codes (``<code>_INVALID`` etc.).
        """
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError:
            _fail(code + '_UNAVAILABLE')
        try:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or
                    stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1 or
                    before.st_size > max_bytes):
                os.close(fd)
                fd = None
                _fail(code + '_INVALID')
            with os.fdopen(fd, 'rb') as stream:
                fd = None
                raw = stream.read(max_bytes + 1)
                after = os.fstat(stream.fileno())
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if (len(raw) > max_bytes or
                    _identity(before) != _identity(after) or
                    _identity(before) != _identity(current)):
                _fail(code + '_CHANGED')
            return json.loads(raw.decode('utf-8'),
                              object_pairs_hook=self._unique_pairs,
                              parse_constant=lambda _: _fail(code + '_INVALID'))
        except LLMToolError:
            raise
        except Exception:
            _fail(code + '_INVALID')
        finally:
            if fd is not None:
                os.close(fd)

    def _read_worker_availability_at(self, directory):
        record = self._read_sidecar_at(directory, WORKER_AVAILABILITY_NAME,
                                       max_bytes=WORKER_AVAILABILITY_MAX_BYTES,
                                       code='WORKER_AVAILABILITY')
        if record is None:
            return {'schema_version': WORKER_AVAILABILITY_SCHEMA_VERSION,
                    'observations': [], 'record_sha256': None}
        try:
            return self._validate_worker_availability(record)
        except LLMToolError:
            raise
        except Exception:
            _fail('WORKER_AVAILABILITY_INVALID')

    @staticmethod
    def _lock_sidecar(directory, lock_name, *, exclusive, code, timeout=None):
        """Take a shared or exclusive flock on a sidecar lock file in the store root.

        Both the open and the flock are bounded by the TaskStore update-lock
        deadline (or ``timeout`` seconds); a holder past it fails closed with
        ``<code>_BUSY``.
        """
        deadline = time.monotonic() + (TASK_UPDATE_LOCK_TIMEOUT_SECONDS
                                       if timeout is None else timeout)
        lock_fd = None
        try:
            while True:
                try:
                    lock_fd = os.open(
                        lock_name,
                        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                        0o600, dir_fd=directory)
                    break
                except FileNotFoundError:
                    # macOS can report ENOENT when concurrent openat(O_CREAT)
                    # calls create this lock. Retry only within the same
                    # bounded wait used for TaskStore update locks.
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
            info = os.fstat(lock_fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                os.close(lock_fd)
                lock_fd = None
                _fail(code + '_INVALID')
            mode = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
            while True:
                try:
                    fcntl.flock(lock_fd, mode)
                    return lock_fd
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        os.close(lock_fd)
                        lock_fd = None
                        _fail(code + '_BUSY')
                    time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
        except LLMToolError:
            raise
        except OSError:
            if lock_fd is not None:
                os.close(lock_fd)
            _fail(code + '_UNAVAILABLE')

    @staticmethod
    def _unlock_sidecar(lock_fd):
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)

    # #1781 (security v91): split vs advance. `task advance` and `task drive` hold
    # a Task's advance lease shared for their whole run; a split reservation of
    # that Task takes it exclusively without waiting (reserve_split_child). The
    # lease is a sidecar, distinct from the Task's update lock, and is always
    # taken before that lock, never while holding it.

    def _advance_lease_name(self, task_id):
        return '.' + self._name(task_id) + ADVANCE_LEASE_SUFFIX

    @contextlib.contextmanager
    def advance_lease(self, task_id):
        """Hold this Task's advance lease shared; a holder past the wait is BUSY.

        #1837 P3: an absent store root is not created; the Task is not found.
        The lease lock itself is still created: it coordinates with a split.
        """
        directory = self._dirfd(create=False)
        if directory is None:
            raise _TaskNotFound('task not found')
        try:
            lock_fd = self._lock_sidecar(directory, self._advance_lease_name(task_id),
                                         exclusive=False, code='TASK_ADVANCE_LEASE')
        finally:
            os.close(directory)
        try:
            yield
        finally:
            self._unlock_sidecar(lock_fd)

    @contextlib.contextmanager
    def driver_lock(self, task_id):
        """Hold this Task's driver lock exclusively, without waiting.

        #1019: one driver per Task. The `task advance` (not --plan) and `task
        drive` CLI commands hold it for their whole run, so a second driver of
        the same Task refuses TASK_DRIVER_BUSY at once instead of racing the
        first; PM helpers no longer infer a running driver from process lists.
        It is a sidecar distinct from the advance lease (which stays shared for
        split coordination) and is always taken before that lease, never while
        holding it. An absent store root is not created: the Task is not found.
        """
        directory = self._dirfd(create=False)
        if directory is None:
            raise _TaskNotFound('task not found')
        try:
            lock_fd = self._lock_sidecar(directory, '.' + self._name(task_id) + DRIVER_LOCK_SUFFIX,
                                         exclusive=True, code='TASK_DRIVER', timeout=0)
        finally:
            os.close(directory)
        try:
            yield
        finally:
            self._unlock_sidecar(lock_fd)

    @contextlib.contextmanager
    def _exclusive_sidecar(self, name, code):
        directory = self._dirfd()
        try:
            lock_fd = self._lock_sidecar(directory, name, exclusive=True, code=code,
                                         timeout=LINEAGE_LOCK_TIMEOUT_SECONDS)
        finally:
            os.close(directory)
        try:
            yield
        finally:
            self._unlock_sidecar(lock_fd)

    def direct_dispatch_lease(self, task_id):
        """Serialize direct launch controllers including the workspace preflight."""
        return self._exclusive_sidecar('.' + self._name(task_id) + '.direct-dispatch.lock',
                                       'DIRECT_DISPATCH_LEASE')

    @staticmethod
    def _continues_lock_metadata_at(directory):
        """(holder, started_at) recorded in the continues lock file, or pending.

        Anything missing, unreadable or malformed is metadata doubt: the word
        pending and no start time. This never changes the lock itself, so a
        stale record from a crashed holder can never block a later lock.
        """
        return TaskStore._continues_lock_record_at(directory)[:2]

    @staticmethod
    def _continues_lock_record_at(directory):
        """(holder, started_at, part, parts) from the continues lock file.

        A record with only holder and started_at reads exactly as before this
        change, with part and parts None. A timed record also carries the part
        in progress and {finished part: seconds}; any doubt in either shape is
        pending with no start time and no parts.
        """
        doubt = (CONTINUES_LOCK_HOLDER_PENDING, None, None, None)
        try:
            fd = os.open(CONTINUES_LOCK_NAME,
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory)
        except OSError:
            return doubt
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
                    info.st_size > _CONTINUES_LOCK_TIMED_MAX_BYTES):
                return doubt
            raw = os.read(fd, _CONTINUES_LOCK_TIMED_MAX_BYTES + 1)
        except OSError:
            return doubt
        finally:
            os.close(fd)
        if len(raw) > _CONTINUES_LOCK_TIMED_MAX_BYTES:
            return doubt
        try:
            value = json.loads(raw.decode('utf-8'))
        except Exception:
            return doubt
        if type(value) is not dict:
            return doubt
        if set(value) == {'holder', 'started_at'}:
            # The two-field record: the size limit and checks it always had.
            if len(raw) > _CONTINUES_LOCK_METADATA_MAX_BYTES:
                return doubt
            part, parts = None, None
        elif set(value) == {'holder', 'started_at', 'part', 'parts'}:
            part, parts = value['part'], _continues_lock_parts(value['parts'])
            if part not in CONTINUES_LOCK_PARTS or parts is None or part in parts:
                return doubt
        else:
            return doubt
        if (value['holder'] != CONTINUES_LOCK_HOLDER_PENDING and
                not _safe_identifier(value['holder'], TASK_ID)):
            return doubt
        started_at = value['started_at']
        if (type(started_at) not in (int, float) or isinstance(started_at, bool) or
                not math.isfinite(started_at)):
            return doubt
        return value['holder'], started_at, part, parts

    @staticmethod
    def _write_continues_lock_metadata(lock_fd, holder, started_at, part=None, parts=None):
        record = {'holder': holder, 'started_at': started_at}
        if part is not None:
            record.update(part=part, parts=dict(parts or {}))
        raw = _json_bytes(record)
        if len(raw) > _CONTINUES_LOCK_TIMED_MAX_BYTES:
            raw = _json_bytes({'holder': holder, 'started_at': started_at})
        os.lseek(lock_fd, 0, os.SEEK_SET)
        os.ftruncate(lock_fd, 0)
        offset = 0
        while offset < len(raw):
            written = os.write(lock_fd, raw[offset:])
            if written <= 0:
                raise OSError('continues lock metadata write failed')
            offset += written

    @staticmethod
    def _clear_continues_lock_metadata(lock_fd):
        try:
            os.lseek(lock_fd, 0, os.SEEK_SET)
            os.ftruncate(lock_fd, 0)
        except OSError:
            pass

    def set_continues_lock_holder(self, holder):
        """Name this thread's held continues lock after its Task ID is known.

        record-pm takes the lock before check_continues runs; check_continues
        then names the new Task. A thread that holds no continues lock, or an
        invalid holder, is left unchanged. The start time stays the acquisition
        time.
        """
        state = _CONTINUES_LOCK_STATE
        if (getattr(state, 'store', None) is not self or
                getattr(state, 'fd', None) is None or
                not _safe_identifier(holder, TASK_ID)):
            return
        started_at = getattr(state, 'started_at', None)
        if started_at is None:
            return
        self._write_continues_lock_metadata(state.fd, holder, started_at,
                                            getattr(state, 'part', None),
                                            getattr(state, 'parts', None))
        state.holder = holder

    def continues_lock_part(self, part):
        """#3353 timing: record that this thread's continues lock enters part.

        The part in progress ends now; its seconds, by _continues_part_clock,
        join the finished parts. Only a known part name and seconds are
        recorded. A thread that holds no continues lock, an unknown part or a
        part already finished is left unchanged. Measuring only: this never
        changes the lock, a check or what is read.
        """
        state = _CONTINUES_LOCK_STATE
        if (getattr(state, 'store', None) is not self or
                getattr(state, 'fd', None) is None or
                getattr(state, 'started_at', None) is None or
                part not in CONTINUES_LOCK_PARTS):
            return
        parts = dict(getattr(state, 'parts', None) or {})
        if part in parts or part == getattr(state, 'part', None):
            return
        now = _continues_part_clock()
        current, since = getattr(state, 'part', None), getattr(state, 'part_since', None)
        if current is not None and since is not None:
            parts[current] = round(max(0.0, float(now - since)), 3)
        self._write_continues_lock_metadata(state.fd, state.holder, state.started_at,
                                            part, parts)
        state.part, state.part_since, state.parts = part, now, parts

    @contextlib.contextmanager
    def continues_lock(self, holder=None):
        """#1502 WP-D L1: hold the store-wide continues lock exclusively.

        record-pm --continues holds it across check_continues and the create,
        so a predecessor gets at most one successor. A holder past the bounded
        wait is TASK_CONTINUES_LOCK_BUSY. While held, the lock file keeps the
        holder's Task ID (or pending) and its start time; that metadata is
        cleared before the lock is released on every path, including errors.
        #3353: the refusal carries that metadata and the held seconds and, when
        the holder's record is timed, the part in progress and the seconds of
        each finished part.
        """
        if holder != CONTINUES_LOCK_HOLDER_PENDING:
            holder = (holder if _safe_identifier(holder, TASK_ID)
                      else CONTINUES_LOCK_HOLDER_PENDING)
        directory = self._dirfd()
        lock_fd = None
        try:
            try:
                lock_fd = self._lock_sidecar(
                    directory, CONTINUES_LOCK_NAME, exclusive=True,
                    code='TASK_CONTINUES_LOCK',
                    timeout=LINEAGE_LOCK_TIMEOUT_SECONDS)
            except LLMToolError as error:
                held_holder, started_at, part, parts = self._continues_lock_record_at(
                    directory)
                error.continues_holder = held_holder
                error.continues_held_seconds = (
                    0 if started_at is None
                    else max(0, int(time.time() - started_at)))
                if part is not None:
                    error.continues_part = part
                    error.continues_parts = parts
                raise
            state = _CONTINUES_LOCK_STATE
            previous = tuple(getattr(state, name, None) for name in _CONTINUES_STATE_FIELDS)
            started_at = time.time()
            try:
                self._write_continues_lock_metadata(lock_fd, holder, started_at)
                state.store, state.fd = self, lock_fd
                state.started_at, state.holder = started_at, holder
                state.part, state.part_since, state.parts = None, None, {}
                yield
            finally:
                for name, value in zip(_CONTINUES_STATE_FIELDS, previous):
                    setattr(state, name, value)
                try:
                    self._clear_continues_lock_metadata(lock_fd)
                finally:
                    self._unlock_sidecar(lock_fd)
        finally:
            os.close(directory)

    @contextlib.contextmanager
    def continues_read_lock(self, timeout=None):
        """#4116 follow-up: hold the store-wide continues lock shared.

        The continuation check of `task advance` (#4116) holds it while it
        reads the continues links, so checks of many advances run side by side
        while record-pm's exclusive continues_lock excludes them all. It writes
        no holder metadata. A writer past the bounded wait (timeout seconds,
        LINEAGE_LOCK_TIMEOUT_SECONDS by default) is TASK_CONTINUES_LOCK_BUSY.
        While it is held, this thread may replace the links summary.
        """
        directory = self._dirfd()
        try:
            lock_fd = self._lock_sidecar(
                directory, CONTINUES_LOCK_NAME, exclusive=False,
                code='TASK_CONTINUES_LOCK',
                timeout=LINEAGE_LOCK_TIMEOUT_SECONDS if timeout is None else timeout)
        finally:
            os.close(directory)
        held = getattr(_CONTINUES_READ_STATE, 'stores', None)
        if held is None:
            held = _CONTINUES_READ_STATE.stores = []
        held.append(self)
        try:
            yield
        finally:
            try:
                held.remove(self)
            finally:
                self._unlock_sidecar(lock_fd)

    def _holds_continues_lock(self):
        """True when this thread holds this store's continues lock, shared or exclusive."""
        state = _CONTINUES_LOCK_STATE
        if (getattr(state, 'store', None) is self and
                getattr(state, 'fd', None) is not None):
            return True
        return any(store is self
                   for store in getattr(_CONTINUES_READ_STATE, 'stores', None) or ())

    def continues_links(self):
        """#4116 follow-up: {task_id: (continues or None, abandoned)} for every stored Task.

        Read-only and cheap: each record gets the file checks and strict JSON
        parse of _read_at but not the full _validate, and only its continues
        link and abandonment mark are kept. Those two facts are trusted only as
        get() would trust them: the stored record_sha256 must match the record,
        and a present continues link or abandonment mark must have the shape
        _validate accepts. Nothing is skipped: a record that cannot be opened,
        read or parsed, whose task_id does not match its file name, whose
        digest is stale, or whose link or mark is malformed, raises.
        """
        task_ids = self.task_ids()
        directory = self._dirfd(create=False)
        if directory is None:
            return {}
        try:
            links = {}
            for task_id in task_ids:
                record = self._read_at(directory, task_id, validate=False)
                if type(record) is not dict or record.get('task_id') != task_id:
                    _fail()
                # Security review v91 F1: trust the two facts only as far as
                # get() would. The stored digest must bind the record, and a
                # present continues link or abandonment mark must have the
                # shape _validate accepts; otherwise the record is unreadable
                # and the check is not made.
                if (type(record.get('record_sha256')) is not str or
                        record['record_sha256'] != _digest(record)):
                    _fail()
                if 'continues' in record and (
                        not _hex32(record['continues']) or
                        record['continues'] == task_id):
                    _fail('TASK_CONTINUES_INVALID')
                if 'abandonment' in record:
                    _validate_abandonment(record['abandonment'],
                                          record.get('pm_session_id'))
                links[task_id] = (record.get('continues'),
                                  'abandonment' in record)
        finally:
            os.close(directory)
        return links

    # Continuation check cost: the checks below read the records of one Task's
    # own chain, plus only the records the links summary does not cover.

    @staticmethod
    def _continues_file_identity(info):
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

    @staticmethod
    def _continues_summary_digest(tasks):
        return hashlib.sha256(_json_bytes({
            'schema_version': CONTINUES_SUMMARY_SCHEMA_VERSION, 'tasks': tasks})).hexdigest()

    def _read_continues_summary_at(self, directory):
        """{task_id: [continues or None, *file identity]}, or None to rebuild.

        Anything missing, unreadable, malformed or whose summary_sha256 does
        not bind its entries is None: the caller reads every record instead,
        never guessing from it. A summary replaced during the read is read
        again, at most TASK_READ_ATTEMPTS times.
        """
        for _ in range(TASK_READ_ATTEMPTS):
            try:
                value = self._read_sidecar_at(directory, CONTINUES_SUMMARY_NAME,
                                              max_bytes=CONTINUES_SUMMARY_MAX_BYTES,
                                              code='TASK_CONTINUES_SUMMARY')
                break
            except LLMToolError as error:
                if getattr(error, 'task_store_error_code', None) != \
                        'TASK_CONTINUES_SUMMARY_CHANGED':
                    return None
        else:
            return None
        if (type(value) is not dict or
                set(value) != {'schema_version', 'tasks', 'summary_sha256'} or
                type(value['schema_version']) is not int or
                value['schema_version'] != CONTINUES_SUMMARY_SCHEMA_VERSION or
                type(value['tasks']) is not dict or
                len(value['tasks']) > CONTINUES_SUMMARY_MAX_TASKS or
                value['summary_sha256'] != self._continues_summary_digest(value['tasks'])):
            return None
        for task_id, entry in value['tasks'].items():
            if (not _safe_identifier(task_id, TASK_ID) or type(entry) is not list or
                    len(entry) != 6 or
                    (entry[0] is not None and
                     (not _hex32(entry[0]) or entry[0] == task_id)) or
                    any(type(number) is not int or number < 0 for number in entry[1:])):
                return None
        return value['tasks']

    def _write_continues_summary_at(self, directory, entries):
        """Replace the summary under its own lock; best effort, never waits.

        A busy lock, an over-large summary or a failed write leaves the old
        summary (or none); the next check then reads what it does not cover.
        A thread that does not hold this store's continues lock writes
        nothing and creates no file (security review v93 F1).
        """
        if not self._holds_continues_lock() or len(entries) > CONTINUES_SUMMARY_MAX_TASKS:
            return
        value = {'schema_version': CONTINUES_SUMMARY_SCHEMA_VERSION, 'tasks': entries,
                 'summary_sha256': self._continues_summary_digest(entries)}
        raw = _json_bytes(value)
        if len(raw) > CONTINUES_SUMMARY_MAX_BYTES:
            return
        try:
            lock_fd = self._lock_sidecar(directory, CONTINUES_SUMMARY_LOCK_NAME,
                                         exclusive=True, code='TASK_CONTINUES_SUMMARY',
                                         timeout=0)
        except LLMToolError:
            return
        try:
            self._write_sidecar_at(directory, CONTINUES_SUMMARY_NAME, raw,
                                   code='TASK_CONTINUES_SUMMARY')
        except LLMToolError:
            pass
        finally:
            self._unlock_sidecar(lock_fd)

    def _continues_link_at(self, directory, task_id):
        """('LINK', continues or None), ('HIDDEN', None) or ('DOUBT', None) for one record.

        LINK: the record reads and its record_sha256 binds a well-formed link
        (or none). HIDDEN: it reads but cannot be trusted and belongs to
        another project, so task_ids() would not list it here. DOUBT: anything
        else; the link is unknown.
        """
        try:
            record, _ = self._read_raw_at(directory, task_id)
        except LLMToolError:
            return 'DOUBT', None
        link = record.get('continues')
        if (type(record.get('record_sha256')) is str and
                record['record_sha256'] == _digest(record) and
                ('continues' not in record or (_hex32(link) and link != task_id))):
            return 'LINK', link
        try:
            visible = self._matches_project(record)
        except Exception:
            visible = True
        return ('DOUBT' if visible else 'HIDDEN'), None

    def continues_index(self):
        """({task_id: continues or None}, {task_ids in doubt}) for every stored Task.

        Read-only for records. Every stored name is listed and stat()ed; a
        record is read only when the summary has no entry for its current
        file identity, so an unchanged store reads no record here. When
        anything changed, the summary is replaced with the trusted entries,
        but only by a thread holding this store's continues lock (shared or
        exclusive; security review v93 F1). Any other call, such as the
        check of a `task advance --plan`, writes nothing and creates no file
        in the store: it answers from the summary entries that still match
        and reads the records they do not cover. A record that cannot be read
        or trusted is in doubt (its
        link is unknown), except a record of another project, which
        task_ids() would not list either. Links of every project are given;
        a caller checks the project of each Task it uses.
        """
        task_ids = self._all_task_ids()
        directory = self._dirfd(create=False)
        if directory is None:
            return {}, set()
        try:
            known = self._read_continues_summary_at(directory)
            links, doubt, entries = {}, set(), {}
            for task_id in task_ids:
                try:
                    info = os.stat(self._name(task_id), dir_fd=directory,
                                   follow_symlinks=False)
                except OSError:
                    doubt.add(task_id)
                    continue
                identity = self._continues_file_identity(info)
                entry = None if known is None else known.get(task_id)
                if entry is not None and entry[1:] == identity:
                    links[task_id] = entry[0]
                    entries[task_id] = entry
                    continue
                kind, link = self._continues_link_at(directory, task_id)
                if kind == 'LINK':
                    links[task_id] = link
                    entries[task_id] = [link, *identity]
                elif kind == 'DOUBT':
                    doubt.add(task_id)
            if entries != known and self._holds_continues_lock():
                self._write_continues_summary_at(directory, entries)
        finally:
            os.close(directory)
        return links, doubt

    def continues_visible(self, task_id):
        """task_ids()'s project rule for one stored Task: True when it lists it.

        Outside a command every stored Task is listed. In a command a record
        that cannot be read is listed (its reader then fails), and a readable
        one only when it belongs to the selected project.
        """
        if not self._command:
            return True
        directory = self._dirfd(create=False)
        if directory is None:
            return False
        try:
            try:
                record, _ = self._read_raw_at(directory, task_id)
            except LLMToolError:
                return True
            return self._matches_project(record)
        finally:
            os.close(directory)

    def _continues_fact_at(self, directory, task_id):
        """(continues or None, abandoned) as continues_links trusts them, or None.

        None for a readable record of another project. Any other record that
        cannot be read, whose digest is stale or whose link or abandonment
        mark is malformed raises.
        """
        record, _ = self._read_raw_at(directory, task_id)
        if not self._matches_project(record):
            return None
        if (type(record.get('record_sha256')) is not str or
                record['record_sha256'] != _digest(record)):
            _fail()
        if 'continues' in record and (
                not _hex32(record['continues']) or record['continues'] == task_id):
            _fail('TASK_CONTINUES_INVALID')
        if 'abandonment' in record:
            _validate_abandonment(record['abandonment'], record.get('pm_session_id'))
        return record.get('continues'), 'abandonment' in record

    def continues_tree_links(self, task_id):
        """{task_id: (continues or None, abandoned)} for one Task and its continuations.

        The continuation check of `task advance` needs only the Task and every
        Task that continues it, directly or through others. Who continues whom
        comes from continues_index; each of those Tasks is then read afresh, so
        its link and abandonment mark are trusted only as continues_links
        trusts them. Raises (the check is not made) when the index has a Task
        in doubt, the Task is not stored or is another project's, a chain
        record cannot be read or trusted, or a record's link differs from the
        summary's. A continuation of another project is left out, as
        task_ids() leaves it out of continues_links.
        """
        if not _safe_identifier(task_id, TASK_ID):
            _fail()
        links, doubt = self.continues_index()
        if doubt or task_id not in links:
            _fail()
        children = {}
        for other_id, link in links.items():
            if link is not None:
                children.setdefault(link, []).append(other_id)
        directory = self._dirfd(create=False)
        if directory is None:
            _fail()
        try:
            tree, hidden, pending = {}, set(), [task_id]
            while pending:
                current = pending.pop()
                if current in tree or current in hidden:
                    continue
                fact = self._continues_fact_at(directory, current)
                if fact is None:
                    if current == task_id:
                        _fail(BindingCode.OTHER_PROJECT.code)
                    hidden.add(current)
                    continue
                if fact[0] != links.get(current):
                    _fail('TASK_CONTINUES_SUMMARY_STALE')
                tree[current] = fact
                pending.extend(sorted(children.get(current, ()), reverse=True))
        finally:
            os.close(directory)
        return tree

    def chain_lock(self, chain_key):
        """#1502 WP-D L1: hold one continuation chain's lock exclusively.

        chain_key is the chain's oldest Task ID. review_repair holds it across
        the chain counts and its claim write. A holder past the bounded wait is
        TASK_CHAIN_LOCK_BUSY; a malformed key refuses before any file is opened.
        """
        name = '.' + self._name(chain_key) + CHAIN_LOCK_SUFFIX
        return self._exclusive_sidecar(name, 'TASK_CHAIN_LOCK')

    def repair_dispatch_lock(self, repair_task_id):
        """#2475: hold one repair Task's dispatch lock exclusively.

        review_repair holds it from before a repair claim is visible (initial
        dispatch) or from before a CLAIMED claim is replayed, across the
        delegate call and the claim's final state write. So two callers can
        never delegate the same continuation, and a loser cannot move a claim
        the winner is finishing. It is a sidecar distinct from the chain lock
        and from the direct dispatch lease the delegate takes; it is always
        taken before those, never while holding them. A holder past the
        bounded wait is TASK_REPAIR_DISPATCH_LOCK_BUSY.
        """
        name = '.' + self._name(repair_task_id) + '.repair-dispatch.lock'
        return self._exclusive_sidecar(name, 'TASK_REPAIR_DISPATCH_LOCK')

    def _take_advance_lease_exclusive(self, task_id, *, busy_code='SPLIT_CHILD_ADVANCING'):
        """Take the advance lease exclusively without waiting; return its fd.

        A held lease means an advance or drive of this Task is running: refuse
        busy_code (SPLIT_CHILD_ADVANCING for a split reservation,
        LINEAGE_TASK_ADVANCING for a lineage end, SPLIT_ROOT_ADVANCING for a
        ROOT PARKED commit). The caller releases it with _unlock_sidecar.
        """
        if busy_code not in ('SPLIT_CHILD_ADVANCING', 'LINEAGE_TASK_ADVANCING',
                             'SPLIT_ROOT_ADVANCING'):
            _fail('TASK_ADVANCE_LEASE_INVALID')
        name = self._advance_lease_name(task_id)
        directory = self._dirfd()
        lock_fd = None
        try:
            try:
                lock_fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                                  0o600, dir_fd=directory)
                info = os.fstat(lock_fd)
            except OSError:
                _fail('TASK_ADVANCE_LEASE_UNAVAILABLE')
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                _fail('TASK_ADVANCE_LEASE_INVALID')
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                _fail(busy_code)
            except OSError as exc:
                _fail(busy_code if _is_contention_error(exc)
                      else 'TASK_ADVANCE_LEASE_UNAVAILABLE')
            held, lock_fd = lock_fd, None
            return held
        finally:
            os.close(directory)
            if lock_fd is not None:
                os.close(lock_fd)

    def check_external_action(self, task_id):
        """Re-read a Task under its update lock right before an external action.

        I4 is an allowlist (PR #1794 v91 F1, CWE-362; external_action_refusal):
        only a Task with no lineage or with its own lineage OPEN passes. PENDING
        (TASK_LINEAGE_PENDING, #1781), PARKED (TASK_LINEAGE_PARKED), an end state
        (TASK_LINEAGE_ENDED, PR #1789) and any other state (TASK_LINEAGE_UNKNOWN)
        are refused. Read-only; returns the record read under the lock.
        #1837 P3: an absent root or record creates nothing (no root, no lock).
        """
        directory = self._dirfd(create=False)
        if directory is None:
            raise _TaskNotFound('task not found')
        try:
            try:
                os.stat(self._name(task_id), dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                raise _TaskNotFound('task not found') from None
            except OSError:
                pass  # _read_at below applies every file check under the lock
            lock_fd = self._lock_sidecar(directory, '.' + self._name(task_id) + '.lock',
                                         exclusive=True, code='TASK_STORE')
            try:
                record = self._read_at(directory, task_id)
            finally:
                self._unlock_sidecar(lock_fd)
        finally:
            os.close(directory)
        code = external_action_refusal(record)
        if code is not None:
            _fail(code)
        return record

    @staticmethod
    def _lock_worker_availability(directory, *, exclusive):
        return TaskStore._lock_sidecar(directory, WORKER_AVAILABILITY_LOCK_NAME,
                                       exclusive=exclusive, code='WORKER_AVAILABILITY')

    @staticmethod
    def _write_sidecar_at(directory, name, raw, *, code):
        """Atomically replace one sidecar (temp file, fsync, rename, dir fsync)."""
        temporary = name + '.' + uuid.uuid4().hex + '.tmp'
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         os.O_NOFOLLOW, 0o600, dir_fd=directory)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        except LLMToolError:
            raise
        except OSError:
            _fail(code + '_UNAVAILABLE')
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except OSError:
                pass

    def _write_worker_availability_at(self, directory, record):
        value = dict(record)
        value.pop('record_sha256', None)
        value['record_sha256'] = _digest(value)
        self._validate_worker_availability(value)
        raw = _json_bytes(value)
        if len(raw) > WORKER_AVAILABILITY_MAX_BYTES:
            _fail('WORKER_AVAILABILITY_LIMIT')
        self._write_sidecar_at(directory, WORKER_AVAILABILITY_NAME, raw,
                               code='WORKER_AVAILABILITY')
        return value

    @staticmethod
    def _worker_availability_view(record, *, now=None):
        now = now or datetime.now(timezone.utc)
        persisted = {(item['worker_key'], item['layer']): dict(item)
                     for item in record['observations']}
        result = {}
        for worker_key in sorted(WORKER_KEYS):
            result[worker_key] = {}
            for layer in sorted(WORKER_LAYERS):
                item = persisted.get((worker_key, layer))
                if item is None:
                    result[worker_key][layer] = {
                        'status': 'UNKNOWN', 'observed_at': None,
                        'fresh_until': None, 'source': None,
                        'evidence_sha256': None,
                    }
                    if layer == 'runtime' and worker_key in _WORKER_ROUTE_WORKERS:
                        result[worker_key][layer].update(
                            route_failure_count=0, route_paused=False)
                    continue
                expiry = TaskStore._worker_timestamp(
                    item['fresh_until'], allow_future=True)
                if expiry <= now:
                    item['status'] = 'UNKNOWN'
                if layer == 'runtime' and worker_key in _WORKER_ROUTE_WORKERS:
                    item.setdefault('route_failure_count', 0)
                    item.setdefault('route_paused', False)
                del item['worker_key']
                del item['layer']
                result[worker_key][layer] = item
        return result

    def record_worker_observation(self, *, worker_key, layer, status,
                                  observed_at, fresh_until, source,
                                  evidence_sha256, expected=None,
                                  route_failure_count=None, route_paused=None,
                                  create_only=False):
        """Persist one bounded technical observation without granting authority.

        #3840: ``create_only=True`` stores the observation only when no entry
        exists for this worker and layer, checked under the same exclusive lock
        as the write; a present entry is refused with WORKER_AVAILABILITY_CHANGED
        and left unchanged. Create-only cannot be combined with ``expected``.
        """
        if type(create_only) is not bool:
            _fail('WORKER_AVAILABILITY_INVALID')
        if create_only and expected is not None:
            _fail('WORKER_AVAILABILITY_INVALID')
        if expected is not None and not isinstance(expected, dict):
            _fail('WORKER_AVAILABILITY_INVALID')
        if (route_failure_count is None) != (route_paused is None):
            _fail('WORKER_AVAILABILITY_INVALID')
        candidate = {
            'worker_key': worker_key, 'layer': layer, 'status': status,
            'observed_at': observed_at, 'fresh_until': fresh_until,
            'source': source, 'evidence_sha256': evidence_sha256,
        }
        if route_failure_count is not None:
            candidate['route_failure_count'] = route_failure_count
            candidate['route_paused'] = route_paused
        # Validate the public input before acquiring the shared metadata lock.
        now = datetime.now(timezone.utc)
        self._validate_worker_availability({
            'schema_version': WORKER_AVAILABILITY_SCHEMA_VERSION,
            'observations': [candidate],
            'record_sha256': _digest({
                'schema_version': WORKER_AVAILABILITY_SCHEMA_VERSION,
                'observations': [candidate],
            }),
        }, now=now)
        directory = self._dirfd()
        lock_fd = None
        try:
            lock_fd = self._lock_worker_availability(directory, exclusive=True)
            record = self._read_worker_availability_at(directory)
            current_item = next((item for item in record['observations']
                                if (item['worker_key'], item['layer']) ==
                                (worker_key, layer)), None)
            if create_only and current_item is not None:
                raise LLMToolError('WORKER_AVAILABILITY_CHANGED')
            if expected is not None:
                if current_item is None:
                    raise LLMToolError('WORKER_AVAILABILITY_CHANGED')
                fields = ('status', 'observed_at', 'fresh_until', 'source', 'evidence_sha256')
                route_expected = tuple(name for name in _WORKER_ROUTE_FIELDS
                                       if name in expected)
                current_compare = dict(current_item)
                for name in route_expected:
                    current_compare.setdefault(
                        name, 0 if name == 'route_failure_count' else False)
                if any(k not in expected or current_compare.get(k) != expected[k]
                       for k in fields + route_expected):
                    raise LLMToolError('WORKER_AVAILABILITY_CHANGED')
                for extra in ('worker_key', 'layer'):
                    if extra in expected and expected[extra] != current_item.get(extra):
                        raise LLMToolError('WORKER_AVAILABILITY_CHANGED')
            observations = [item for item in record['observations']
                            if (item['worker_key'], item['layer']) !=
                            (worker_key, layer)]
            observations.append(candidate)
            observations.sort(key=lambda item: (item['worker_key'], item['layer']))
            saved = self._write_worker_availability_at(directory, {
                'schema_version': WORKER_AVAILABILITY_SCHEMA_VERSION,
                'observations': observations,
            })
            result = self._worker_availability_view(saved)
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)
            os.close(directory)
        return result

    @staticmethod
    def _read_lock_sidecar(directory, lock_name, *, code):
        """#1837 P2: a shared read lock opened without O_CREAT; None when absent.

        Writers create the lock before any data, so an absent lock means empty.
        A lock removed after the open has no link left and is refused.
        """
        deadline = time.monotonic() + TASK_UPDATE_LOCK_TIMEOUT_SECONDS
        try:
            lock_fd = os.open(lock_name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                              dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError:
            _fail(code + '_UNAVAILABLE')
        try:
            while True:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        _fail(code + '_BUSY')
                    time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
            info = os.fstat(lock_fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                _fail(code + '_INVALID')
            return lock_fd
        except LLMToolError:
            os.close(lock_fd)
            raise
        except OSError:
            os.close(lock_fd)
            _fail(code + '_UNAVAILABLE')

    def get_worker_observations(self):
        """Read a complete worker/layer view; absent or expired results are UNKNOWN.

        #1837 P2: the read creates nothing; an absent root or lock reads as empty.
        """
        record = {'schema_version': WORKER_AVAILABILITY_SCHEMA_VERSION,
                  'observations': [], 'record_sha256': None}
        directory = self._dirfd(create=False)
        if directory is None:
            return self._worker_availability_view(record)
        lock_fd = None
        try:
            lock_fd = self._read_lock_sidecar(directory, WORKER_AVAILABILITY_LOCK_NAME,
                                              code='WORKER_AVAILABILITY')
            if lock_fd is not None:
                record = self._read_worker_availability_at(directory)
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)
            os.close(directory)
        return self._worker_availability_view(record)

    def _read_assignments_at(self, directory):
        record = self._read_sidecar_at(directory, ASSIGNMENTS_NAME,
                                       max_bytes=ASSIGNMENTS_MAX_BYTES, code='ASSIGNMENTS')
        if record is None:
            return []
        return _validate_assignments(record)['assignments']

    def _write_assignments_at(self, directory, assignments):
        value = {'schema_version': ASSIGNMENTS_SCHEMA_VERSION, 'assignments': assignments}
        value['record_sha256'] = _digest(value)
        _validate_assignments(value)
        raw = _json_bytes(value)
        if len(raw) > ASSIGNMENTS_MAX_BYTES:
            _fail('ASSIGNMENT_LIMIT')
        self._write_sidecar_at(directory, ASSIGNMENTS_NAME, raw, code='ASSIGNMENTS')

    def _with_assignments(self, *, exclusive, change=None):
        # #1837 P2: a read (no change) creates nothing; an absent root or lock is empty.
        directory = self._dirfd(create=change is not None)
        if directory is None:
            return []
        lock_fd = None
        try:
            if change is None:
                lock_fd = self._read_lock_sidecar(directory, ASSIGNMENTS_LOCK_NAME,
                                                  code='ASSIGNMENTS')
                if lock_fd is None:
                    return []
            else:
                lock_fd = self._lock_sidecar(directory, ASSIGNMENTS_LOCK_NAME,
                                             exclusive=exclusive, code='ASSIGNMENTS')
            assignments = self._read_assignments_at(directory)
            if change is None:
                return json.loads(json.dumps(assignments))
            # ``change`` returns (updated or None, result, error or None): a
            # None update writes nothing; an error is raised after the write so
            # a refusal can still persist its audit or an EXPIRED transition.
            updated, result, error = change(json.loads(json.dumps(assignments)))
            if updated is not None:
                self._write_assignments_at(directory, updated)
            if error is not None:
                raise error
            return result
        finally:
            self._unlock_sidecar(lock_fd)
            os.close(directory)

    def get_developer_assignments(self):
        """Read every stored Developer assignment (ASSIGNED, CLAIMED and EXPIRED)."""
        return self._with_assignments(exclusive=False)

    @staticmethod
    def _assignment_live(item, now, source_sha=None):
        """One writer per D6: an unexpired ASSIGNED, or a CLAIMED at the same HEAD."""
        return ((item['state'] == 'ASSIGNED' and now < _utc_seconds(item['expires_at'])) or
                (item['state'] == 'CLAIMED' and item['source_sha'] == source_sha))

    def record_developer_assignment(self, *, worker, d6_task_id, common_dir, pm_session_id,
                                    assigned_at, expires_at, gate, task_id=None,
                                    owner_assignment_ref=None):
        """Write one ASSIGNED event bound to a D6 task, only after ``gate`` allows it.

        ``gate()`` runs under the exclusive assignment lock. It raises on a
        dispatch-gate or D6 refusal (nothing is written) and otherwise returns
        ``{'dispatch': {...}, 'd6_root': str, 'source_sha': str}``. A live
        assignment for the same D6 task (any worker) is refused, so one D6
        has one writer.
        """
        placeholder = {'decision': 'ALLOWED', 'reason_code': 'OWNER_POLICY_ALLOWED',
                       'policy_sha256': '0' * 64}
        candidate = {
            'assignment_id': new_id(), 'event': 'ASSIGNED', 'worker': worker,
            'd6_task_id': d6_task_id, 'common_dir': common_dir, 'd6_root': '/placeholder',
            'source_sha': '0' * 40, 'pm_session_id': pm_session_id, 'task_id': task_id,
            'owner_assignment_ref': owner_assignment_ref, 'assigned_at': assigned_at,
            'expires_at': expires_at, 'dispatch': placeholder, 'state': 'ASSIGNED',
            'claim': None,
            'audit': [dict(placeholder, action='ASSIGN', at=assigned_at)],
        }
        # Validate the caller's input shape before taking the lock or the gate.
        _validate_assignment(candidate)
        now = _utc_seconds(assigned_at)

        def change(assignments):
            bound = gate()
            if type(bound) is not dict or set(bound) != {'dispatch', 'd6_root', 'source_sha'}:
                _fail('ASSIGNMENTS_INVALID')
            if any(item['d6_task_id'] == d6_task_id and item['common_dir'] == common_dir and
                   self._assignment_live(item, now, bound['source_sha'])
                   for item in assignments):
                _fail('ASSIGNMENT_DUPLICATE')
            candidate.update(bound)
            candidate['audit'] = [dict(bound['dispatch'], action='ASSIGN', at=assigned_at)]
            _validate_assignment(candidate)
            if len(assignments) >= MAX_ASSIGNMENTS:
                # Compact the oldest finished record; never drop a live assignment.
                oldest = next((item for item in assignments
                               if not self._assignment_live(item, now)), None)
                if oldest is None:
                    _fail('ASSIGNMENT_LIMIT')
                assignments.remove(oldest)
            return assignments + [candidate], json.loads(json.dumps(candidate)), None

        return self._with_assignments(exclusive=True, change=change)

    def claim_developer_assignment(self, assignment_id, *, worker, d6_task_id, session_id,
                                   account_dir_label, clock, gate):
        """One-shot ASSIGNED -> CLAIMED with a receipt; ASSIGNED -> EXPIRED when late.

        ``clock()`` returns the current UTC-seconds stamp; it is read once
        under the exclusive lock, so time spent waiting for the lock counts
        toward expiry, and the same stamp is the receipt's ``claimed_at``.
        ``gate(item)`` runs under the exclusive lock and returns
        ``(audit_entry, error)``: the dispatch-gate result is appended to the
        assignment's bounded audit either way, and ``error`` (dispatch, D6 or
        transcript refusal) is raised after that write. A repeated claim by the
        same session and account returns the stored receipt unchanged.
        """
        if not _safe_identifier(assignment_id, TASK_ID):
            _fail('ASSIGNMENT_ID_INVALID')
        if (not _safe_identifier(session_id, PM_NATIVE_SESSION_ID) or
                type(account_dir_label) is not str or
                re.fullmatch(r'[0-9a-f]{16}', account_dir_label) is None or
                not callable(clock)):
            _fail('ASSIGNMENT_CLAIM_INVALID')

        def refused(code):
            try:
                _fail(code)
            except LLMToolError as error:
                return error

        def change(assignments):
            claimed_at = clock()
            if not _valid_utc_seconds(claimed_at):
                return None, None, refused('ASSIGNMENT_CLAIM_INVALID')
            now = _utc_seconds(claimed_at)
            item = next((item for item in assignments
                         if item['assignment_id'] == assignment_id), None)
            if item is None:
                return None, None, refused('ASSIGNMENT_NOT_FOUND')
            if item['worker'] != worker:
                return None, None, refused('ASSIGNMENT_WORKER_MISMATCH')
            if item['d6_task_id'] != d6_task_id:
                return None, None, refused('ASSIGNMENT_D6_MISMATCH')
            if item['state'] == 'CLAIMED':
                claim = item['claim']
                if (claim['session_id'] == session_id and
                        claim['account_dir_label'] == account_dir_label):
                    return None, item, None
                return None, None, refused('ASSIGNMENT_ALREADY_CLAIMED')
            if item['state'] == 'EXPIRED':
                return None, None, refused('ASSIGNMENT_EXPIRED')
            if now >= _utc_seconds(item['expires_at']):
                item['state'] = 'EXPIRED'
                _validate_assignment(item)
                return assignments, None, refused('ASSIGNMENT_EXPIRED')
            entry, error = gate(json.loads(json.dumps(item)))
            item['audit'] = (item['audit'] + [_validate_assignment_audit(dict(
                entry, action='CLAIM', at=claimed_at))])[-MAX_ASSIGNMENT_AUDIT:]
            if error is None and entry['decision'] != 'ALLOWED':
                error = refused('ASSIGNMENT_DISPATCH_BLOCKED')
            if error is None:
                item['state'] = 'CLAIMED'
                item['claim'] = {'session_id': session_id, 'claimed_at': claimed_at,
                                 'account_dir_label': account_dir_label}
            _validate_assignment(item)
            return assignments, (None if error else json.loads(json.dumps(item))), error

        return self._with_assignments(exclusive=True, change=change)

    def append_read_scope_advice(self, task_id, entry):
        """#2503: append one advisory scope entry under the task lock (CAS on the list)."""
        for _ in range(4):
            current = self.get(task_id)
            old = current.get('read_scope_advice')
            new = ([] if old is None else list(old)) + [entry]
            _validate_read_scope_advice(new)
            try:
                return self.compare_and_update(task_id, expected={'read_scope_advice': old},
                                               read_scope_advice=new)
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def append_dispatch_audit(self, task_id, entry, *, expected=None):
        """Append one bounded gate result using the existing TaskStore CAS lock."""
        if expected is not None and type(expected) is not dict:
            _fail()
        expected_fields = {} if expected is None else {
            key: value for key, value in expected.items() if key != 'dispatch_audit'}
        for _ in range(4):
            current = self.get(task_id)
            audit = list(current.get('dispatch_audit', []))
            if len(audit) >= 64:
                _fail('WORKER_DISPATCH_AUDIT_LIMIT')
            next_audit = audit + [entry]
            # Audit appends compare against the freshest list every time; other
            # caller preconditions (such as the assignment) stay bound.
            preconditions = dict(expected_fields)
            preconditions['dispatch_audit'] = current.get('dispatch_audit')
            try:
                return self._update(task_id, expected=preconditions,
                    changes={'dispatch_audit': next_audit},
                    trusted_dispatch_audit=True)
            except TaskStoreConflict:
                continue
        _fail('TASK_STORE_BUSY')

    def _split_root_lineage(self, directory, root_id):
        """The stored ROOT lineage; an unreadable ROOT fails closed (unknown commit)."""
        try:
            return self._read_at(directory, root_id).get('lineage')
        except LLMToolError:
            _fail('SPLIT_COMMIT_UNKNOWN')

    def _check_split_write(self, directory, task_id, current, new_line, action, child_max):
        """Owner B: the RESERVE, COMMIT and FINALIZE checks, under this Task's lock."""
        old_line = current.get('lineage')
        if action == 'RESERVE':
            if (old_line is not None or current.get('merge_attempt') is not None or
                    current.get('abandonment') is not None or
                    # #3597: a continuation successor already belongs to another lineage.
                    current.get('continues') is not None):
                _fail('LINEAGE_MEMBER_INVALID')
            if split_child_started(current):
                # #1781: checked under the child lock, in the reservation write.
                _fail('SPLIT_CHILD_STARTED')
            return
        if action == 'FINALIZE':
            if (type(old_line) is not dict or new_line != dict(old_line, state='OPEN') or
                    not split_op_committed(self._split_root_lineage(
                        directory, old_line['lineage_id']), task_id, old_line['split_op'])):
                _fail('SPLIT_NOT_COMMITTED')
            return
        # COMMIT, under the ROOT lock: the new op and its full child list.
        splits = new_line.get('splits')
        if (new_line.get('kind') != 'root' or new_line.get('state') != 'PARKED' or
                new_line.get('lineage_id') != task_id or type(splits) is not list or
                not splits):
            _fail('TASK_LINEAGE_INVALID')
        entry = splits[-1]
        if (type(entry) is not dict or not _hex32(entry.get('op_id')) or
                split_op_children(old_line, entry['op_id']) is not None or
                type(entry.get('children')) is not list or not entry['children']):
            _fail('SPLIT_OP_INVALID')
        children = entry['children']
        committed = {child for item in (old_line or {}).get('splits', [])
                     for child in item['children']}
        reserved = set()
        for other_id in self.task_ids():
            if other_id == task_id:
                continue
            try:
                record = self._read_at(directory, other_id)
            except _TaskNotFound:
                continue
            except LLMToolError:
                _fail('SPLIT_COMMIT_UNKNOWN')  # cannot count the ROOT's children
            line = record.get('lineage')
            if type(line) is not dict or line.get('lineage_id') != task_id:
                continue
            if (line.get('state') == 'PENDING' and line.get('kind') == 'child' and
                    line.get('split_op') == entry['op_id']):
                if record.get('continues') is not None:
                    # #3597: never commit a continuation successor as a split child.
                    _fail('LINEAGE_MEMBER_INVALID')
                reserved.add(other_id)
            elif line.get('kind') == 'child' and line.get('state') != 'PENDING':
                committed.add(other_id)  # also counts a child written before Owner B
        # Every listed child is still this op's reservation; a RELEASE takes this
        # ROOT lock first, so no reservation can vanish while the commit runs.
        if set(children) != reserved:
            _fail('SPLIT_RESERVATION_INVALID')
        if len(committed) + len(children) > child_max:
            _fail('SPLIT_CHILD_LIMIT')

    def _check_split_release(self, directory, current):
        """RELEASE only an uncommitted reservation; the caller holds the ROOT lock."""
        line = current.get('lineage')
        if type(line) is not dict or line.get('state') != 'PENDING':
            _fail('SPLIT_RESERVATION_INVALID')
        if split_op_committed(self._split_root_lineage(directory, line['lineage_id']),
                              current['task_id'], line['split_op']):
            _fail('SPLIT_COMMITTED')

    def _update(self, task_id, *, expected, changes, d6_claims=None,
                d6_unchanged=None, **trusted):
        """Commit one change; a commit gaining a live D6 goes through ``_d6_commit``."""
        if d6_claims is not None:
            return self._update_record(task_id, expected=expected, changes=changes,
                                       d6_claims=d6_claims, d6_unchanged=d6_unchanged,
                                       **trusted)
        try:
            return self._update_record(task_id, expected=expected, changes=changes,
                                       d6_claims=frozenset(), d6_unchanged=d6_unchanged,
                                       **trusted)
        except _D6ClaimRequired as required:
            claims = required.claims
        return self._d6_commit(
            task_id, claims, self._d6_bind_holds,
            lambda authorized: self._update_record(
                task_id, expected=expected, changes=changes,
                d6_claims=authorized, d6_unchanged=d6_unchanged, **trusted))

    def _update_record(self, task_id, *, expected, changes, d6_claims, claim_recovery=None,
                       trusted_dispatch_audit=False,
                       trusted_completion_events=False, trusted_abandonment=False,
                       abandonment_pm_session_id=None, trusted_pm_session_adoption=False,
                       trusted_codex_launch=False, trusted_opencode_launch=False,
                       trusted_agy_launch=False, trusted_claude_launch=False,
                       trusted_card_delivery=False,
                       trusted_split=None, split_child_max=None, high_debug_finalize=None,
                       trusted_file_ops_evidence=False, trusted_file_ops_reservation=False,
                       d6_unchanged=None, direct_dispatch_boundary=None,
                       direct_reassign_verify=None, direct_claim_recovery=None,
                       ec2_claim_recovery=None, trusted_arbiter_recovery=False):
        # Refused here, not by the writable-field check: the dispatch gate
        # before that check can write its audit to the record.
        if _D6_CLAIM_ARGUMENTS & set(changes):
            _fail()
        if high_debug_finalize is not None and set(changes) != {'high_debug'}:
            _fail('HIGH_DEBUG_IMMUTABLE')
        if trusted_card_delivery and set(changes) != {'developer'}:
            _fail('CARD_DELIVERY_TRANSITION_INVALID')
        if 'continues' in changes:
            # #1502 WP-D L1: continues is written once, when record-pm creates the Task.
            _fail('TASK_CONTINUES_IMMUTABLE')
        if 'issue' in changes:
            # #1817 W2a F1: issue is written once, when submit/record-pm creates the Task.
            _fail('TASK_ISSUE_IMMUTABLE')
        if PROJECT_BINDING_FIELDS & set(changes):
            # #3560: the project binding is given only when the Task is created;
            # no update adds, changes or removes it. Refused before the lock.
            _fail(TASK_PROJECT_BINDING_IMMUTABLE)
        if 'file_ops' in changes:
            _fail('TASK_FILE_OPS_IMMUTABLE')
        if 'file_ops_evidence' in changes and (
                not trusted_file_ops_evidence or set(changes) != {'file_ops_evidence'}):
            _fail('TASK_FILE_OPS_EVIDENCE_FORBIDDEN')
        if 'file_ops_reservation' in changes and (
                not trusted_file_ops_reservation or set(changes) != {'file_ops_reservation'}):
            _fail('TASK_FILE_OPS_RESERVATION_FORBIDDEN')
        if (claim_recovery is not None or ec2_claim_recovery is not None) and changes:
            # #1928/#2475: a claim recovery builds its one change under the lock.
            _fail('REVIEW_REPAIR_CLAIM_TRANSITION_INVALID')
        if (trusted_split is not None or split_child_max is not None) and (
                trusted_split not in SPLIT_ACTIONS or set(changes) != {'lineage'} or
                (split_child_max is not None) != (trusted_split == 'COMMIT') or
                ((changes['lineage'] is None) != (trusted_split == 'RELEASE'))):
            _fail('TASK_LINEAGE_TRANSITION_INVALID')
        trusted_launch_profile = ('codex' if trusted_codex_launch else
                                  'opencode' if trusted_opencode_launch else
                                  'agy' if trusted_agy_launch else
                                  'claude' if trusted_claude_launch else None)
        if ('developer' in changes and type(changes['developer']) is dict and
                'execution' in changes['developer'] and
                type(changes['developer'].get('execution')) is dict and
                'child_pid' in changes['developer']['execution'] and
                trusted_launch_profile is None):
            _fail('CODEX_LAUNCH_IDENTITY_FORBIDDEN')
        if trusted_launch_profile is not None and set(changes) != {'developer'}:
            _fail('CODEX_LAUNCH_IDENTITY_INVALID')
        if 'dispatch_audit' in changes and not trusted_dispatch_audit:
            _fail()
        if 'merge_attempt' in changes:
            proposed = changes['merge_attempt']
            if type(proposed) is not dict:
                _fail('TASK_MERGE_ATTEMPT_INVALID')
        if (('completion_events' in changes or 'completion_event_tombstones' in changes)
                and not trusted_completion_events):
            _fail('COMPLETION_EVENT_MUTATION_FORBIDDEN')
        if 'abandonment' in changes and not trusted_abandonment:
            _fail('TASK_ABANDONMENT_MUTATION_FORBIDDEN')
        if ({'pm_provenance', 'pm_session_adoptions'} & set(changes) and
                not trusted_pm_session_adoption):
            _fail('PM_SESSION_ADOPTION_INVALID')
        if trusted_abandonment and (
                set(changes) not in ({'abandonment'},
                                     {'abandonment', 'completion_events'}) or
                not _safe_identifier(abandonment_pm_session_id, SESSION_ID)):
            _fail('TASK_ABANDONMENT_MUTATION_FORBIDDEN')
        if trusted_pm_session_adoption and (
                not {'pm_session_id', 'pm_session_adoptions'}.issubset(changes) or
                set(changes) - {'pm_session_id', 'pm_session_adoptions', 'completion_events',
                                'pm_provenance'}):
            _fail('PM_SESSION_ADOPTION_INVALID')
        directory = self._dirfd()
        lock = '.' + self._name(task_id) + '.lock'
        lock_fd = None
        locked = False
        deadline = time.monotonic() + TASK_UPDATE_LOCK_TIMEOUT_SECONDS
        try:
            try:
                while True:
                    try:
                        lock_fd = os.open(
                            lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                            0o600, dir_fd=directory)
                        break
                    except FileNotFoundError:
                        # macOS can fail an openat(O_CREAT) with ENOENT while
                        # another process creates the same name; the next
                        # attempt opens that file. Bounded by the lock wait.
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
                    except OSError as exc:
                        if not _is_contention_error(exc):
                            raise
                        if time.monotonic() >= deadline:
                            _fail('TASK_STORE_BUSY')
                        time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
                info = os.fstat(lock_fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                        stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                    _fail('TASK_STORE_INVALID')
            except LLMToolError:
                raise
            except OSError as exc:
                # A symlink, directory or other non-file at the lock path is
                # planted state, not an unavailable store.
                code = ('TASK_STORE_INVALID'
                        if exc.errno in (errno.ELOOP, errno.EISDIR, errno.ENXIO, errno.EOPNOTSUPP)
                        else 'TASK_STORE_UNAVAILABLE')
                _fail(code)

            while True:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        _fail('TASK_STORE_BUSY')
                    time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
                except OSError as exc:
                    if not _is_contention_error(exc):
                        _fail('TASK_STORE_UNAVAILABLE')
                    if time.monotonic() >= deadline:
                        _fail('TASK_STORE_BUSY')
                    time.sleep(TASK_UPDATE_LOCK_POLL_SECONDS)
            current = self._read_at(directory, task_id)
            # Design section 3.5 part 2: every write below keeps this audit as its prefix.
            stored_audit = copy.deepcopy(current.get('dispatch_audit', []))
            current_line = current.get('lineage')
            if (type(current_line) is dict and current_line.get('state') == 'PENDING' and
                    trusted_split not in ('FINALIZE', 'RELEASE')):
                # Owner B central visibility gate: a PENDING split reservation takes
                # no write but its own FINALIZE or RELEASE, so no dispatch, repair,
                # review, merge claim, abandonment or lineage end can use it.
                _fail('TASK_LINEAGE_PENDING')
            _check_lineage_merge_claim(current, changes)
            if 'merged_into' in changes:
                # #3308: written alone, once, to a valid value, never to an abandoned
                # Task; a second write of the same value is inert.
                if (set(changes) != {'merged_into'} or
                        not valid_merged_into(changes['merged_into'],
                                              task_id=current.get('task_id')) or
                        current.get('merged_into', changes['merged_into']) !=
                        changes['merged_into'] or
                        current.get('abandonment') is not None):
                    _fail('TASK_MERGED_INTO_INVALID')
            if expected is not None and any(current.get(key) != value
                                            for key, value in expected.items()
                                            if key != 'd6_unchanged'):
                raise TaskStoreConflict() from None
            if 'review_comment_result' in changes:
                # #2970: the claim list is built from the record read under this lock.
                changes = _review_comment_result_changes(current, changes)
            if claim_recovery is not None:
                # #1928: E1-E5 on the record read under this lock; the change is built here.
                from . import review_repair_recovery
                repair_id, executor, pr_number = claim_recovery
                review_repair_recovery.verify_recovery(
                    self, current, repair_id, executor_task=executor, pr_number=pr_number)
                changes = {'review_repair_claims': [
                    dict(item, state='DISPATCHED') if item.get('repair_task_id') == repair_id
                    else item for item in current['review_repair_claims']]}
            if ec2_claim_recovery is not None:
                # #2475/#2492: no-launch evidence on the record read under this lock.
                from . import review_repair_recovery
                repair_id, executor, pr_number, registered_d6, process_status = ec2_claim_recovery
                review_repair_recovery.verify_no_launch_recovery(
                    self, current, repair_id, executor_task=executor, pr_number=pr_number,
                    registered_d6=registered_d6, process_status=process_status)
                changes = {'review_repair_claims': [
                    dict(item, state='CLAIMED') if item.get('repair_task_id') == repair_id
                    else item for item in current['review_repair_claims']]}
            if direct_claim_recovery is not None:
                from . import direct_reassignment, start_failure
                claim, repair_id, repair_digest, packet = direct_claim_recovery
                repair = self.get(repair_id)
                claims = current.get('review_repair_claims') or []
                if (changes or repair.get('record_sha256') != repair_digest or
                        claim not in claims or claim.get('repair_task_id') != repair_id or
                        not start_failure.repair_packet_matches(packet, claim, current, self) or
                        claim.get('state') not in ('CLAIMED', 'UNKNOWN')):
                    _fail('DIRECT_REASSIGN_REPAIR_CLAIM_UNVERIFIED')
                direct_reassignment.verified_repair_result(current, claim, repair)
                changes = {'review_repair_claims': [
                    dict(item, state='DISPATCHED') if item == claim else item for item in claims]}
            if 'developer' in changes:
                old = current.get('developer')
                new = changes.get('developer')
                old = old if type(old) is dict else {}
                new = new if type(new) is dict else {}
                before = old.get(_DIRECT_DISPATCH_BOUNDARY)
                after = new.get(_DIRECT_DISPATCH_BOUNDARY)
                old_history = old.get(_DIRECT_HANDOFF_HISTORY, [])
                new_history = new.get(_DIRECT_HANDOFF_HISTORY, [])
                old_card = old.get('card_delivery')
                new_card = new.get('card_delivery')
                new_assignment = old.get('assignment_id') != new.get('assignment_id')
                if trusted_card_delivery:
                    # #1502 WP-F section 2.7: the one dedicated move changes
                    # only card_delivery, PREPARED -> DELIVERED, for one
                    # reservation and one assignment.
                    if (set(changes) != {'developer'} or
                            old.get('assignment_id') != new.get('assignment_id') or
                            set(old) != set(new) or
                            any(old.get(key) != new.get(key)
                                for key in old if key != 'card_delivery') or
                            type(old_card) is not dict or
                            old_card.get('state') != 'PREPARED' or
                            type(new_card) is not dict or
                            set(new_card) != set(old_card) or
                            any(old_card.get(key) != new_card.get(key)
                                for key in old_card if key != 'state') or
                            new_card.get('state') != 'DELIVERED'):
                        _fail('CARD_DELIVERY_TRANSITION_INVALID')
                elif new_assignment:
                    if (type(new) is dict and 'card_delivery' in new and
                            not _new_assignment_card_delivery_allowed(new)):
                        _fail('CARD_DELIVERY_TRANSITION_INVALID')
                elif new_card != old_card:
                    # Ordinary writes keep the stored binding (or its absence)
                    # byte-for-byte; a stale PREPARED write after the move is
                    # one such refused downgrade.
                    _fail('CARD_DELIVERY_TRANSITION_INVALID')
                if direct_reassign_verify is not None:
                    from . import direct_reassignment
                    old_completion = current.get('completion') or {}
                    new_completion = changes.get('completion') or {}
                    if (not callable(direct_reassign_verify) or
                            set(changes) != {'developer', 'completion'} or
                            not _valid_direct_handoffs(new_history) or
                            new_history[:-1] != old_history or
                            old.get('provider_profile') not in _DIRECT_DISPATCH_SOURCE_PROFILES or
                            new.get('provider_profile') not in _DIRECT_DISPATCH_PROFILES or
                            # #3830 T5: the same route only while single-AI
                            # mode allows it, read again here from the policy.
                            (old.get('provider_profile') == new.get('provider_profile') and
                             not direct_reassignment.same_route_allowed(
                                 new.get('provider_profile'), current.get('task_id'))) or
                            new.get('state') != 'DEVELOPER_PENDING' or
                            (old.get('execution') is not None and before != 'STOPPED' and
                             (old.get('state') not in _DIRECT_REASSIGN_FAILED_STATES or
                              type(old.get('execution')) is not dict or
                              old['execution'].get('status') == 'RUNNING')) or
                            any(old.get(field) is not None for field in (
                                'artifact', 'artifact_sha256', 'usage')) or
                            new_completion.get('executor_task_id') !=
                            old_completion.get('executor_task_id') or
                            any(old.get(field) != new.get(field) for field in (
                                'source_sha', 'read_paths', 'write_paths', 'acceptance',
                                'egress_basis', 'selection_source', 'data_class')) or
                            old.get('state') not in _DIRECT_REASSIGN_SOURCE_STATES or
                            (old.get('state') == 'DEVELOPER_OUTCOME_UNKNOWN' and before != 'STOPPED') or
                            (old.get('state') == 'DEVELOPER_DISPATCHING' and before != 'PREPARED') or
                            direct_reassign_verify() is not True):
                        _fail('DIRECT_REASSIGN_EVIDENCE_INVALID')
                elif old_history != new_history:
                    _fail('DIRECT_REASSIGN_HISTORY_FORBIDDEN')
                if direct_dispatch_boundary == 'PREPARED':
                    valid = (before is None and after == 'PREPARED' and
                             old.get('state') == 'DEVELOPER_PENDING' and
                             new.get('state') == 'DEVELOPER_DISPATCHING' and
                             old.get('provider_profile') in _DISPATCH_BOUNDARY_PROFILES and
                             new.get('provider_profile') == old.get('provider_profile') and
                             new.get('assignment_id') == old.get('assignment_id') and
                             old.get('execution') is None and new.get('execution') is None)
                elif direct_dispatch_boundary == 'STARTING':
                    valid = (before == 'PREPARED' and
                             old.get('state') == 'DEVELOPER_DISPATCHING' and
                             new == dict(old, dispatch_boundary='STARTING'))
                elif direct_dispatch_boundary == 'STOPPED':
                    execution = new.get('execution') or {}
                    valid = (before == 'STARTING' and after == 'STOPPED' and
                             old.get('state') == 'DEVELOPER_DISPATCHING' and
                             old.get('provider_profile') == 'opencode' and
                             (old.get('execution') or {}).get('status') == 'RUNNING' and
                             new.get('assignment_id') == old.get('assignment_id') and
                             new.get('state') == 'DEVELOPER_OUTCOME_UNKNOWN' and
                             execution.get('cleanup_status') == 'CONFIRMED' and
                             execution.get('native_session_id') is None and
                             execution.get('stdout_sha256') is None and
                             type(execution.get('process_exit_code')) is int and
                             execution['process_exit_code'] != 0)
                else:
                    valid = (before == after or
                             (direct_reassign_verify is not None and after is None) or
                             (direct_dispatch_boundary is None and
                              (_agy_start_retry_boundary_admitted(
                                  current, changes, old, new, before, after) or
                               _agy_quota_start_retry_boundary_admitted(
                                   current, changes, old, new, before, after) or
                               _claude_start_retry_boundary_admitted(
                                   current, changes, old, new, before, after))))
                if not valid:
                    _fail('DIRECT_DISPATCH_BOUNDARY_FORBIDDEN')
                if (before == 'PREPARED' and trusted_launch_profile is not None or
                        (trusted_agy_launch or trusted_claude_launch) and
                        before != 'STARTING'):
                    _fail('DIRECT_DISPATCH_SPAWN_NOT_AUTHORIZED')
            if trusted_launch_profile is not None:
                proposed = changes.get('developer')
                old = current.get('developer')
                execution = (proposed.get('execution')
                             if type(proposed) is dict else None)
                if (type(old) is not dict or old.get('provider_profile') != trusted_launch_profile or
                        old.get('state') != 'DEVELOPER_DISPATCHING' or
                        type(proposed) is not dict or
                        proposed.get('assignment_id') != old.get('assignment_id') or
                        proposed.get('state') != 'DEVELOPER_DISPATCHING' or
                        type(execution) is not dict or
                        set(execution) != _DIRECT_EXECUTION_LAUNCH_FIELDS or
                        execution.get('status') != 'RUNNING' or
                        old.get('execution') is not None):
                    _fail('CODEX_LAUNCH_IDENTITY_INVALID')
            if 'merge_attempt' in changes:
                old_attempt = current.get('merge_attempt')
                new_attempt = changes['merge_attempt']
                valid = (old_attempt is None and new_attempt.get('state') == 'CLAIMED')
                if type(old_attempt) is dict:
                    same_identity = all(old_attempt.get(key) == new_attempt.get(key)
                                        for key in ('pr', 'head_sha'))
                    valid = (
                        old_attempt.get('state') == 'CLAIMED' and
                        new_attempt.get('state') in ('UNKNOWN', 'MERGED') and
                        same_identity and
                        old_attempt.get('claimed_at') == new_attempt.get('claimed_at')) or (
                        old_attempt.get('state') == 'UNKNOWN' and
                        new_attempt.get('state') == 'CLAIMED' and
                        same_identity and
                        old_attempt.get('claimed_at') != new_attempt.get('claimed_at'))
                if not valid:
                    _fail('TASK_MERGE_ATTEMPT_TRANSITION_INVALID')
            if trusted_split == 'RELEASE':
                self._check_split_release(directory, current)
            elif 'lineage' in changes:
                # #1502 WP-D D9b: every lineage write is forward-only, under the task lock.
                _check_lineage_transition(current.get('lineage'), changes['lineage'],
                                          split_action=trusted_split)
                new_line = changes['lineage']
                if (type(new_line) is dict and new_line.get('state') == 'PARKED' and
                        (current.get('merge_attempt') is not None or
                         changes.get('merge_attempt') is not None)):
                    # #1502 D10c2 (security v91): a Task whose merge started is never
                    # PARKED, whether the merge_attempt is persisted or arrives in this
                    # same update (PR #1758 v91, CWE-841).
                    _fail('SPLIT_ROOT_MERGE_STARTED')
                if trusted_split is not None:
                    self._check_split_write(directory, task_id, current, new_line,
                                            trusted_split, split_child_max)
            if 'review_disputes' in changes:
                # #1502 WP-D D13: append and forward transitions only, under the task lock.
                old_claim = current.get('review_dispatch_claim')
                new_claim = changes.get('review_dispatch_claim', old_claim)
                _check_review_disputes_transition(
                    current.get('review_disputes'), changes['review_disputes'],
                    trusted_arbiter_recovery=trusted_arbiter_recovery,
                    old_claims=([] if old_claim is None else
                                [old_claim] if type(old_claim) is dict else old_claim),
                    new_claims=([] if new_claim is None else
                                [new_claim] if type(new_claim) is dict else new_claim))
            if 'read_scope_advice' in changes:
                # #2503: advisory entries are append-only.
                _check_read_scope_advice_transition(current.get('read_scope_advice'),
                                                    changes['read_scope_advice'])
            if 'waiting' in changes:
                # #1502 WP-D D12: the WAITING clock restarts only through a clear.
                _check_waiting_transition(current.get('waiting'), changes['waiting'])
            if trusted_abandonment:
                item = changes['abandonment']
                if (current.get('pm_session_id') != abandonment_pm_session_id or
                        current.get('abandonment') is not None or
                        type(item) is not dict or
                        item.get('pm_session_id') != abandonment_pm_session_id):
                    _fail('TASK_PM_SESSION_DENIED')
            if trusted_pm_session_adoption and current.get('abandonment') is not None:
                _fail('PM_SESSION_ADOPTION_ABANDONED')
            if 'review_dispatch_claim' in changes:
                old_claim = current.get('review_dispatch_claim')
                new_claim = changes['review_dispatch_claim']
                old_claims = ([] if old_claim is None else
                              [old_claim] if type(old_claim) is dict else old_claim)
                new_claims = ([new_claim] if type(new_claim) is dict else new_claim)
                allowed_claim_transition = False
                if type(old_claims) is list and type(new_claims) is list:
                    if len(new_claims) == len(old_claims) + 1 and new_claims[:-1] == old_claims:
                        added_claim = new_claims[-1]
                        allowed_claim_transition = (
                            type(added_claim) is dict and
                            added_claim.get('state') == 'CLAIMED' and
                            (not review_classify.names_security(added_claim) or
                             not review_classify.has_purpose(added_claim)))
                        if allowed_claim_transition and review_classify.has_purpose(added_claim):
                            dispute = added_claim.get('dispute')
                            if (type(dispute) is dict and any(
                                    type(entry) is dict and
                                    entry.get('pr') == dispute.get('pr') and
                                    entry.get('finding_id') == dispute.get('finding_id') and
                                    entry.get('head_sha') == dispute.get('head_sha') and
                                    entry.get('review_version') == dispute.get('review_version') and
                                    entry.get('state') == 'RULED'
                                    for entry in current.get('review_disputes') or ())):
                                allowed_claim_transition = False
                    elif len(new_claims) == len(old_claims):
                        changed = [index for index, (before, after) in
                                   enumerate(zip(old_claims, new_claims)) if before != after]
                        if len(changed) == 1:
                            index = changed[0]
                            before, after = old_claims[index], new_claims[index]
                            dispute = before.get('dispute')
                            ruled_entry = (review_classify.has_purpose(before) and type(dispute) is dict and any(
                                type(entry) is dict and
                                entry.get('pr') == dispute.get('pr') and
                                entry.get('finding_id') == dispute.get('finding_id') and
                                entry.get('head_sha') == dispute.get('head_sha') and
                                entry.get('review_version') == dispute.get('review_version') and
                                entry.get('state') == 'RULED'
                                for entry in current.get('review_disputes') or ()))
                            allowed_claim_transition = (
                                not ruled_entry and
                                before.get('state') == 'CLAIMED' and
                                after.get('state') in ('UNKNOWN', 'DISPATCHED', 'COMPLETED') and
                                (not review_classify.names_security(before) or
                                 after.get('state') in ('UNKNOWN', 'COMPLETED')) and
                                all(before.get(key) == after.get(key) for key in (
                                    'executor_task', 'pr', 'head_sha', 'version',
                                    'account_mode', 'account', 'claimed_at',
                                    'reviewer_task', 'rules_sha256', 'review_kind',
                                    'purpose', 'dispute', 'reviewer',
                                    'reviewer_route')) and
                                (after.get('state') == 'COMPLETED' or
                                 'review_result' not in after) and
                                'comment_result' not in after and
                                # #3899: the Claude transcript result shape is never
                                # written by this step.
                                (type(after.get('review_result')) is not dict or
                                 set(after['review_result']) != _REVIEW_CLAUDE_RESULT_FIELDS) and
                                (not review_classify.has_purpose(before) or after.get('state') != 'COMPLETED' or
                                 (type(after.get('review_result')) is dict and
                                  type(after['review_result'].get('source')) is dict and
                                  (before.get('reviewer'), after['review_result']['source'].get('kind'))
                                  in (('codex-reviewer', 'CODEX_JSONL'),
                                      ('claude-reviewer', 'CLAUDE_JSON')))) and
                                (before.get('reviewer_route') != REVIEW_CLAIM_ROUTE_CLAUDE or
                                 after.get('state') != 'COMPLETED' or
                                 (type(after.get('review_result')) is dict and
                                  set(after['review_result']) == _CLAUDE_JSON_FIELDS)) and
                                (('usage' not in after and 'usage_unknown' not in after) or
                                 ('usage' not in before and
                                  'usage_unknown' not in before and
                                  ((after.get('state') == 'COMPLETED' and
                                    ('usage' in after) != ('usage_unknown' in after)) or
                                   (after.get('state') == 'UNKNOWN' and
                                    'usage' in after and
                                    'usage_unknown' not in after)))) and
                                all(old == new for i, (old, new) in
                                    enumerate(zip(old_claims, new_claims)) if i != index))
                            if (not allowed_claim_transition and not ruled_entry and
                                    before.get('state') == 'DISPATCHED' and
                                    after.get('state') == 'COMPLETED' and
                                    review_classify.names_ruling(before) and
                                    before.get('reviewer') == 'claude-reviewer' and
                                    type(before.get('native_session_id')) is str and
                                    (('usage' not in after and 'usage_unknown' not in after and
                                      set(after) == set(before) | {'review_result'}) or
                                     ('usage' not in before and 'usage_unknown' not in before and
                                      ('usage' in after) != ('usage_unknown' in after) and
                                      set(after) == set(before) | {
                                          'review_result',
                                          'usage' if 'usage' in after else 'usage_unknown',
                                      })) and
                                    all(before.get(key) == after.get(key) for key in before
                                        if key not in ('state', 'updated_at')) and
                                    type(after.get('review_result')) is dict and
                                    type(after['review_result'].get('source')) is dict and
                                    after['review_result']['source'].get('kind') == 'CLAUDE_TRANSCRIPT' and
                                    all(old == new for i, (old, new) in
                                        enumerate(zip(old_claims, new_claims)) if i != index)):
                                allowed_claim_transition = True
                            if not allowed_claim_transition and not ruled_entry:
                                # #3899: an ordinary formal Claude Reviewer claim ends
                                # COMPLETED once, bounded like the dispute-ruling step
                                # above (security v91 F1: only a claim dispatched to
                                # claude-reviewer). Security v93 F1/F3: the event is
                                # the one the stored text gives, read via review_classify.
                                allowed_claim_transition = (
                                    _claude_reviewer_completion_transition(
                                        current, before, after) and
                                    all(old == new for i, (old, new) in
                                        enumerate(zip(old_claims, new_claims)) if i != index))
                            if (not allowed_claim_transition and not ruled_entry and
                                    not review_classify.has_purpose(before) and
                                    before.get('state') == 'UNKNOWN' and
                                    after.get('state') == 'DISPATCHED'):
                                # #1636: an UNKNOWN review claim settles only with its
                                # started session and a recorded Reviewer event for its
                                # head; review_result checks the one bound PASS first.
                                allowed_claim_transition = (
                                    'failure_reason' not in before and
                                    'binding_mismatch_keys' not in before and
                                    'bind_failure_reason' not in before and
                                    type(before.get('native_session_id')) is str and
                                    not review_classify.names_security(before) and
                                    not review_classify.names_security(after) and
                                    set(after) == set(before) - {'unknown_reason',
                                                                 'exit_facts'} and
                                    all(before.get(key) == after.get(key) for key in after
                                        if key not in ('state', 'updated_at')) and
                                    any(type(event) is dict and
                                        event.get('source') == 'REVIEWER' and
                                        event.get('source_sha') == before.get('head_sha')
                                        for event in current.get('completion_events') or ()) and
                                    all(old == new for i, (old, new) in
                                        enumerate(zip(old_claims, new_claims)) if i != index))
                            if (not allowed_claim_transition and not ruled_entry and
                                    not review_classify.has_purpose(before) and
                                    before.get('state') == 'DISPATCHED' and
                                    after.get('state') == 'DISPATCHED' and
                                    'usage' not in before and
                                    'usage_unknown' not in before and
                                    ('usage' in after) != ('usage_unknown' in after)):
                                added_key = 'usage' if 'usage' in after else 'usage_unknown'
                                allowed_claim_transition = (
                                    not review_classify.names_security(before) and
                                    not review_classify.names_security(after) and
                                    set(after) == set(before) | {added_key} and
                                    all(before.get(key) == after.get(key) for key in before) and
                                    all(old == new for i, (old, new) in
                                        enumerate(zip(old_claims, new_claims)) if i != index))
                            if not allowed_claim_transition and not ruled_entry:
                                # #2970: only this claim's stored FAIL comment changes.
                                allowed_claim_transition = _review_comment_result_transition(
                                    current, before, after)
                if not allowed_claim_transition:
                    _fail('REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID')
            if 'review_repair_claims' in changes:
                old_claims = current.get('review_repair_claims', [])
                new_claims = changes['review_repair_claims']
                if (type(old_claims) is not list or type(new_claims) is not list or
                        len(new_claims) not in (len(old_claims), len(old_claims) + 1) or
                        len(new_claims) > 64):
                    _fail('REVIEW_REPAIR_CLAIM_TRANSITION_INVALID')
                if len(new_claims) == len(old_claims) + 1:
                    prefix = new_claims[:-1]
                    changed = [i for i, (old, new) in enumerate(zip(old_claims, prefix))
                               if old != new]
                    retry_transition_valid = False
                    if len(changed) == 1:
                        index = changed[0]
                        before, after = old_claims[index], prefix[index]
                        retry_transition_valid = (
                            before.get('state') == 'DISPATCHED' and
                            after.get('state') == 'FAILED' and
                            all(before.get(key) == after.get(key)
                                for key in before.keys() - {'state'}) and
                            all(old == new for i, (old, new) in
                                enumerate(zip(old_claims, prefix)) if i != index))
                    if prefix != old_claims and not retry_transition_valid:
                        _fail('REVIEW_REPAIR_CLAIM_TRANSITION_INVALID')
                    added = new_claims[-1]
                    if (type(added) is not dict or added.get('state') != 'CLAIMED' or
                            type(added.get('family')) is not str or
                            re.fullmatch(r'[a-z0-9._-]{1,64}', added.get('family', '')) is None or
                            type(added.get('repair_task_id')) is not str or
                            re.fullmatch(r'[0-9a-f]{32}', added['repair_task_id']) is None or
                            sum(1 for item in old_claims
                                if item.get('family', f"pr-{item.get('pr')}") ==
                                added.get('family')) >= REPAIR_CLAIMS_PER_FAMILY_MAX or
                            added.get('attempt') != 1 + sum(
                                1 for item in old_claims
                                if item.get('family', f"pr-{item.get('pr')}") ==
                                added.get('family'))):
                        _fail('REVIEW_REPAIR_CLAIM_LIMIT_REACHED')
                    if 'high_debug_source_task' in added:
                        from .start_failure import inherited_rca
                        target = {'failed_head': added['head_sha'], 'pr': added['pr'],
                                  'executor_task': added['executor_task'],
                                  'version': review_classify.recorded_version(added)}
                        if inherited_rca(
                                self, current, target, source_task_id=added['high_debug_source_task'],
                                report_sha256=added.get('high_debug_report_sha256')) is None:
                            _fail('REVIEW_REPAIR_CLAIM_INVALID')
                else:
                    changed = [i for i, (old, new) in enumerate(zip(old_claims, new_claims))
                               if old != new]
                    if len(changed) != 1:
                        _fail('REVIEW_REPAIR_CLAIM_TRANSITION_INVALID')
                    i = changed[0]
                    old, new = old_claims[i], new_claims[i]
                    recovered = self._claim_recovered(
                        old, new, claim_recovery is not None or
                        (direct_claim_recovery is not None and old.get('state') == 'UNKNOWN'))
                    ec2_recovered = self._ec2_claim_recovered(
                        old, new, ec2_claim_recovery is not None)
                    if (not (recovered or ec2_recovered or
                             (old.get('state') == 'CLAIMED' and
                              new.get('state') in ('DISPATCHED', 'UNKNOWN')) or
                             (old.get('state') == 'DISPATCHED' and
                              new.get('state') == 'FAILED')) or
                            any(old.get(key) != new.get(key) for key in
                                old.keys() - {'state'})):
                        _fail('REVIEW_REPAIR_CLAIM_TRANSITION_INVALID')
            if 'high_debug' in changes:
                old_entries = current.get('high_debug', [])
                new_entries = changes['high_debug']
                if high_debug_finalize is not None:
                    _check_high_debug_finalize(old_entries, new_entries, high_debug_finalize)
                elif (type(new_entries) is not list or len(new_entries) != len(old_entries) + 1 or
                        new_entries[:-1] != old_entries):
                    _fail('HIGH_DEBUG_IMMUTABLE')
            _check_project_check_repair_write(current, changes)
            # #2188 design section 4: never changed or removed once written.
            _check_repair_packet_write(current, changes)
            from . import worker_dispatch
            if trusted_dispatch_audit:
                if 'dispatch_audit' in changes:
                    _check_audit_append_only(stored_audit, changes['dispatch_audit'])
                prior_audit = list(current.get('dispatch_audit', []))
                requested_audit = changes.get('dispatch_audit')
                if (type(requested_audit) is list and
                        len(requested_audit) == len(prior_audit) + 1 and
                        requested_audit[:-1] == prior_audit):
                    attempted = requested_audit[-1]
                    refusal = worker_dispatch._adapter_authorization_block_reason(
                        current, attempted)
                    if refusal is not None:
                        blocked = {**attempted, 'decision': 'BLOCKED',
                                   'reason_code': refusal}
                        current['dispatch_audit'] = prior_audit + [blocked]
                        _check_audit_append_only(stored_audit, current['dispatch_audit'])
                        current['updated_at'] = datetime.now(timezone.utc).replace(
                            microsecond=0).isoformat().replace('+00:00', 'Z')
                        current['record_sha256'] = _digest(current)
                        try:
                            self._write(current, create=False)
                        except Exception:
                            raise worker_dispatch.WorkerDispatchDenied(
                                'WORKER_DISPATCH_AUDIT_UNAVAILABLE') from None
                        raise worker_dispatch.WorkerDispatchDenied(refusal)
            if (type(current.get('developer')) is dict and
                    'developer' in changes and changes['developer'] is None):
                old_developer = current['developer']
                worker_key = worker_dispatch.worker_key_for(
                    old_developer.get('provider_profile'))
                policy = worker_dispatch.evaluate(worker_key or 'unknown')
                denied = worker_dispatch.PolicyDecision(
                    worker_key or 'unknown', False,
                    'WORKER_ASSIGNMENT_CLEAR_FORBIDDEN', policy.policy_sha256)
                audit = list(current.get('dispatch_audit', []))
                if len(audit) >= worker_dispatch.MAX_AUDIT_ENTRIES:
                    raise worker_dispatch.WorkerDispatchDenied(
                        'WORKER_DISPATCH_AUDIT_LIMIT')
                current['dispatch_audit'] = audit + [
                    worker_dispatch.audit_entry(
                        denied, 'REASSIGN',
                        binding=worker_dispatch._assignment_audit_binding(
                            current, old_developer))]
                _check_audit_append_only(stored_audit, current['dispatch_audit'])
                current['updated_at'] = datetime.now(timezone.utc).replace(
                    microsecond=0).isoformat().replace('+00:00', 'Z')
                current['record_sha256'] = _digest(current)
                try:
                    self._write(current, create=False)
                except Exception:
                    raise worker_dispatch.WorkerDispatchDenied(
                        'WORKER_DISPATCH_AUDIT_UNAVAILABLE') from None
                raise worker_dispatch.WorkerDispatchDenied(
                    'WORKER_ASSIGNMENT_CLEAR_FORBIDDEN')
            dispatch_options = {'d6_unchanged': d6_unchanged}
            if direct_reassign_verify is not None:
                dispatch_options['recovered_reassign'] = True
            dispatch_denial = worker_dispatch.authorize_task_store_change(
                current, changes, expected, **dispatch_options)
            if dispatch_denial is not None:
                _check_audit_append_only(stored_audit, current.get('dispatch_audit', []))
                current['updated_at'] = datetime.now(timezone.utc).replace(
                    microsecond=0).isoformat().replace('+00:00', 'Z')
                current['record_sha256'] = _digest(current)
                self._write(current, create=False)
                raise dispatch_denial
            # #2188 design section 3: after the gate, so a refused START_RETRY
            # keeps its audited denial; this is the store's own backstop.
            _check_start_failures_write(current, changes)
            immutable = {'schema_version', 'task_id', 'run_id', 'pm_session_id',
                         'created_at', 'task_contract', 'task_binding', 'record_sha256',
                         'continues', 'file_ops', 'issue'} | PROJECT_BINDING_FIELDS
            writable = FIELDS - immutable
            if trusted_pm_session_adoption:
                writable = writable | {'pm_session_id'}
            if set(changes) - writable:
                _fail()
            # Checked after every refusal above, so a change that can never
            # commit (an invalid transition, a dispatch denial) is refused or
            # audited here and never takes the binding lock. The gate re-runs
            # on the locked retry against the record as it is then.
            if 'developer' in changes or 'completion' in changes:
                gained = (self._d6_live_ids({**current, **changes}) -
                          self._d6_live_ids(current))
                if not gained <= d6_claims:
                    raise _D6ClaimRequired(gained)
            written_at = datetime.now(timezone.utc).replace(
                microsecond=0).isoformat().replace('+00:00', 'Z')
            if 'developer' in changes:
                # #3840: the auth refusal event time is the store's, set once.
                stamped = _with_auth_refusal_time(current.get('developer'),
                                                  changes['developer'], written_at)
                if stamped is not changes['developer']:
                    changes = dict(changes, developer=stamped)
            developer_changed = ('developer' in changes and
                                 changes['developer'] != current.get('developer'))
            current.update(changes)
            if trusted_split == 'RELEASE':
                # An uncommitted reservation leaves no lineage at all behind.
                del current['lineage']
            _check_audit_append_only(stored_audit, current.get('dispatch_audit', []))
            current['updated_at'] = written_at
            current['record_sha256'] = _digest(current)
            saved = self._write(current, create=False)
            if developer_changed:
                self._note_developer_write(task_id, saved)
            return saved
        finally:
            try:
                if locked:
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
            finally:
                try:
                    if lock_fd is not None:
                        os.close(lock_fd)
                finally:
                    os.close(directory)


_REAL_TASK_STORE = TaskStore
_TASK_IDS = TaskStore.task_ids
_GET = TaskStore.get
_SCAN_RECORDS = TaskStore.scan_records


def scans_in_one_pass(store):
    """#3353: True when ``store.scan_records()`` answers as task_ids() then get().

    Only a real TaskStore whose task_ids, get and scan_records are the store's
    own, unreplaced on the instance or its class, qualifies, and only while
    this module's TaskStore name is still the real class. Any other store, a
    store whose reads a caller replaced, or a TaskStore name a caller replaced
    (for example with a stand-in) answers False without raising, so the caller
    keeps the listing and per-ID reads.
    """
    if globals().get('TaskStore') is not _REAL_TASK_STORE:
        return False
    kind = type(store)
    if kind is not _REAL_TASK_STORE and not issubclass(kind, _REAL_TASK_STORE):
        return False
    own = getattr(store, '__dict__', None)
    if type(own) is not dict:
        return False
    if 'task_ids' in own or 'get' in own or 'scan_records' in own:
        return False
    return (getattr(kind, 'task_ids', None) is _TASK_IDS and
            getattr(kind, 'get', None) is _GET and
            getattr(kind, 'scan_records', None) is _SCAN_RECORDS)
