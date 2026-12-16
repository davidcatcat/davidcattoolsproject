"""Recover a proved pre-launch refusal, or set aside a started run proved ended (#4146),
without discarding its arbitration claim."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

from . import review_classify
from .review_repair import dispute_refuse
from .task_store import _canonical_claim_sha256, review_dispute_ref_parts


# Reviewed vulnerable implementations. These exact bytes reject the bridge's
# reviewer ID under OWNER_ASSIGNMENT_ONLY before any Claude CLI invocation.
_LEGACY_FILES = {
    'tools/llmtool/llmtool/review_dispatch.py':
        '24b96abcac1e5d90f105bd819df67a4e8e47e244d8697dcf21178467e7817046',
    'tools/llmtool/scripts/claude_bg_dispatch.py':
        '3767d55407014255a383af588ca6ed461db78a33863d5c91b53688c2aaa5b89e',
}


# Receipt-less migration approved by the independent investigation in #2087
# c7143486423 and the PM handoff. Match the entire immutable failed claim,
# not just its missing session ID. Other UNKNOWN claims need a saved receipt.
_LEGACY_REFUSALS = {
    'dbe066b40dc3a1718d156a935a7eff244d631dc19c253f8c5679aac72816a912':
        '2a55a82f99e04033421fc56e0d60b7083b63fee7',
}


def no_start_proof(claim, *, source_sha, repo_root):
    receipt = claim.get('launch_refusal')
    if receipt is not None:
        return hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()
    if (_LEGACY_REFUSALS.get(_canonical_claim_sha256(claim)) != source_sha or
            claim.get('reviewer') != 'claude-reviewer' or
            claim.get('failure_reason') is not None or
            claim.get('bind_failure_reason') is not None or
            type(source_sha) is not str or re.fullmatch(r'[0-9a-f]{40}', source_sha) is None):
        dispute_refuse('ARBITER_RECOVERY_EVIDENCE_REQUIRED')

    def read(path):
        try:
            return subprocess.run(
                ['git', '-C', repo_root, 'show', f'{source_sha}:{path}'],
                stdin=subprocess.DEVNULL, capture_output=True, check=True,
                timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            dispute_refuse('ARBITER_RECOVERY_SOURCE_INVALID')

    for path, expected in _LEGACY_FILES.items():
        if hashlib.sha256(read(path)).hexdigest() != expected:
            dispute_refuse('ARBITER_RECOVERY_SOURCE_INVALID')
    try:
        policy = json.loads(read('tools/llmtool/worker-dispatch.json'))
        worker = policy['workers']['claude-reviewer']
        if policy['schema_version'] != 1 or worker['dispatch'] != 'OWNER_ASSIGNMENT_ONLY':
            dispute_refuse('ARBITER_RECOVERY_SOURCE_INVALID')
    except (ValueError, KeyError, TypeError):
        dispute_refuse('ARBITER_RECOVERY_SOURCE_INVALID')
    # The verified old bridge supplied no Owner ref, so even a matching ID
    # could not pass. The source SHA is retained in the evidence digest.
    return hashlib.sha256(source_sha.encode() + read('tools/llmtool/worker-dispatch.json')).hexdigest()


def recover(store, task, disputes, index, *, reviewer_task, evidence_ref,
            source_sha, repository, now):
    entry = disputes[index]
    claims = task.get('review_dispatch_claim', [])
    claims = [claims] if type(claims) is dict else claims
    pointer = entry.get('arbiter_claim')
    found = []
    if type(pointer) is dict and type(claims) is list:
        for c in claims:
            if review_classify.classify_item_kind(c) != review_classify.KIND_RULING:
                continue
            claim_version = review_classify.classify_item_version(c)
            if (claim_version != review_classify.UNKNOWN and
                    c.get('reviewer_task') == reviewer_task and
                    pointer == {'reviewer_task': reviewer_task,
                                'version': claim_version}):
                found.append(c)
    if (len(found) == 1 and found[0].get('native_session_id') is not None and
            (found[0].get('state') == 'UNKNOWN' or
             (found[0].get('state') == 'DISPATCHED' and
              found[0].get('reviewer') == 'claude-reviewer'))):
        # #4146: the run started; it is set aside only once it is proved ended.
        # A dispatched Claude run is taken too, but only when its ended session
        # holds no ruling that can be read (set_aside checks it): a run whose
        # ruling can be read is collected by arbitrate, never set aside.
        return set_aside(store, task, disputes, index, found[0],
                         reviewer_task=reviewer_task, evidence_ref=evidence_ref,
                         source_sha=source_sha, repository=repository, now=now)
    if (len(found) != 1 or found[0].get('state') != 'UNKNOWN' or
            found[0].get('native_session_id') is not None):
        dispute_refuse('ARBITER_RECOVERY_CLAIM_INVALID')
    matched_version = review_classify.classify_item_version(found[0])
    parts = review_dispute_ref_parts(evidence_ref, repository)
    if parts is None:
        dispute_refuse('ARBITER_RECOVERY_EVIDENCE_REQUIRED')
    from .task_submission_cli import _dispute_arbiter_d6_binding
    reg = _dispute_arbiter_d6_binding(
        task, reviewer=found[0]['reviewer'], reviewer_task=reviewer_task,
        head=entry['head_sha'], require_clean=True)
    if reg.native_session_id is not None or reg.session_ref != 'pending-' + reviewer_task:
        dispute_refuse('ARBITER_RECOVERY_SESSION_EXISTS')
    proof = no_start_proof(found[0], source_sha=source_sha,
                           repo_root=str(Path(reg.common_dir).parent))
    updated = dict(entry)
    del updated['arbiter_claim']
    updated['history'] = list(entry.get('history', [])) + [{
        'event': 'ARBITER_RECOVERED', 'at': now,
        'actor': 'pm:' + task['pm_session_id'], 'head_sha': entry['head_sha'],
        'refs': {'reviewer_task': reviewer_task, 'version': matched_version,
                 'comment_id': parts[1], 'output_sha256': proof,
                 'claim_sha256': _canonical_claim_sha256(found[0])},
    }]
    if found[0].get('launch_refusal') is None:
        updated['history'][-1]['refs']['source_sha'] = source_sha
    updated_disputes = list(disputes)
    updated_disputes[index] = updated
    store._update(task['task_id'], trusted_arbiter_recovery=True,
                  expected={'record_sha256': task['record_sha256']},
                  changes={"review_disputes": updated_disputes})
    return {'task_id': task['task_id'], 'code': 'ARBITER_RECOVERED',
            'reviewer_task': reviewer_task, 'pr': entry['pr'],
            'finding_id': entry['finding_id'], 'head_sha': entry['head_sha']}


# #4146: the one fixed refusal of a set-aside whose run is not proved ended:
# a live process or session, or no proof either way.
RUN_NOT_PROVEN_ENDED = 'ARBITER_RUN_NOT_PROVEN_ENDED'
_CLAUDE_ENDED = 'CLAUDE_SESSION_ENDED'
_CODEX_RETURNED = 'CODEX_RUN_RETURNED'


def _codex_output_reasons():
    """Fixed names of the checks that refused a returned Codex run's output.

    The arbiter step stores one only after its Codex process returned and its
    whole output was read, so the process had ended. A Reviewer D6 create,
    prompt or Claude bridge name is not one: it says nothing of a returned run.
    """
    from .review_dispatch import REVIEW_FAILURE_REASONS, _D6_CREATE_FAILURE_REASONS
    return REVIEW_FAILURE_REASONS - _D6_CREATE_FAILURE_REASONS - {
        'REVIEW_PROMPT_REFUSED', 'SESSION_NOT_STARTED', 'PROMPT_NOT_DELIVERED'}


def run_ended_proof(claim):
    """Return the fixed name of the proof that claim's started run has ended, or refuse."""
    session_id = claim.get('native_session_id')
    reviewer = claim.get('reviewer')
    if type(session_id) is not str or not session_id:
        dispute_refuse(RUN_NOT_PROVEN_ENDED)
    if reviewer == 'codex-reviewer':
        if claim.get('failure_reason') in _codex_output_reasons():
            return _CODEX_RETURNED
        dispute_refuse(RUN_NOT_PROVEN_ENDED)
    if reviewer != 'claude-reviewer':
        dispute_refuse(RUN_NOT_PROVEN_ENDED)
    from . import review_transcript, role_config
    from .errors import LLMToolError
    try:
        role = role_config.resolve_role('reviewer')
    except LLMToolError:
        role = None
    config_dir = role.get('config_dir') if type(role) is dict else None
    if (type(role) is not dict or role.get('provider') not in (None, 'claude') or
            role.get('source') == 'builtin' or
            type(config_dir) is not str or not config_dir or
            claim.get('account') != role.get('account')):
        dispute_refuse(RUN_NOT_PROVEN_ENDED)
    # Only the account's own session list saying done or stopped proves the end;
    # a running or waiting session, or no answer, is not proof.
    if review_transcript.session_state(session_id, config_dir) != 'ENDED':
        dispute_refuse(RUN_NOT_PROVEN_ENDED)
    return _CLAUDE_ENDED


_CLAUDE_UNREADABLE = 'CLAUDE_RULING_UNREADABLE'


def _unreadable_ruling_proof(task, entry, claim):
    """Fixed proof name for a dispatched Claude run, ended, with no readable ruling.

    Without that fact the claim is refused as before: arbitrate collects a
    ruling that can be read, and a transcript that cannot be read proves nothing.
    """
    from . import dispute_arbiter, role_config
    from .errors import LLMToolError
    try:
        role = role_config.resolve_role('reviewer')
    except LLMToolError:
        role = None
    config_dir = role.get('config_dir') if type(role) is dict else None
    code = dispute_arbiter.unreadable_ruling_code(task, entry, claim, config_dir)
    if code is None:
        dispute_refuse('ARBITER_RECOVERY_CLAIM_INVALID')
    return _CLAUDE_UNREADABLE + ':' + code


def set_aside(store, task, disputes, index, claim, *, reviewer_task, evidence_ref,
              source_sha, repository, now):
    """#4146: set aside an arbiter claim whose started run is proved ended.

    The claim is UNKNOWN, or a dispatched Claude claim whose ended session
    holds no ruling that can be read. The claim stays in the record as it is; only the dispute's pointer to it
    goes, so the dispute stays OPEN and the next arbitrate starts a new run.
    The old run is never replayed and nothing it wrote becomes a ruling.
    """
    entry = disputes[index]
    if source_sha is not None:
        dispute_refuse('DISPUTE_ARGUMENT_INVALID')
    # #4150: a run whose answer was the provider's limit message is a quota
    # stop, not an unknown outcome; this step does not take it.
    if claim.get('unknown_reason') == 'QUOTA_OR_USAGE_LIMIT':
        dispute_refuse('ARBITER_RECOVERY_CLAIM_INVALID')
    parts = review_dispute_ref_parts(evidence_ref, repository)
    if parts is None:
        dispute_refuse('ARBITER_RECOVERY_EVIDENCE_REQUIRED')
    proof = run_ended_proof(claim)
    if claim.get('state') == 'DISPATCHED':
        proof = _unreadable_ruling_proof(task, entry, claim)
    proof_sha256 = hashlib.sha256(json.dumps(
        {'proof': proof, 'reviewer': claim.get('reviewer'),
         'session': claim['native_session_id']},
        sort_keys=True).encode()).hexdigest()
    updated = dict(entry)
    del updated['arbiter_claim']
    updated['history'] = list(entry.get('history', [])) + [{
        'event': 'ARBITER_SET_ASIDE', 'at': now,
        'actor': 'pm:' + task['pm_session_id'], 'head_sha': entry['head_sha'],
        'refs': {'reviewer_task': reviewer_task,
                 'version': review_classify.classify_item_version(claim),
                 'comment_id': parts[1], 'output_sha256': proof_sha256,
                 'claim_sha256': _canonical_claim_sha256(claim)},
    }]
    updated_disputes = list(disputes)
    updated_disputes[index] = updated
    store._update(task['task_id'], trusted_arbiter_recovery=True,
                  expected={'record_sha256': task['record_sha256']},
                  changes={"review_disputes": updated_disputes})
    return {'task_id': task['task_id'], 'code': 'ARBITER_SET_ASIDE',
            'reviewer_task': reviewer_task, 'pr': entry['pr'],
            'finding_id': entry['finding_id'], 'head_sha': entry['head_sha'],
            'proof': proof}
