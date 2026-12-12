"""#4139: the one setting that says whether a formal review PASS is required.

Source: Owner decision of 2026-12-12 (#4139, relay c7648178479, decision 3,
a relayed record): "no formal review on every PR; a QA review before an
integrated delivery stage". It changes the earlier decision 023:A for every PR.

The setting is a user-level settings file of the machine that runs llmtool,
beside that user's other llmtool settings files (``claude-route.json``,
``opencode-route.json``): ``~/.config/llmtool/formal-review.json``. It is not a
value in the repository; the shipped policy.json does not hold it.

The file has exactly one of two allowed values:

* ``{"formal_review": "required"}``: the formal PASS is required (as on main);
* ``{"formal_review": "not_required"}``: the formal PASS is not required.

``required()`` reads the file at every call and never caches the answer, so a
changed file changes it with no restart. It is False only for the exact
``not_required`` file. A file that is absent, unreadable, not a regular file
owned by this user, too large, not JSON, of another shape or with another value
keeps the formal PASS required, every gate as before #4139. Turning it back on
is the ``required`` value or removing the file.

With the requirement off, the security review gate stays as it was: a PR that
needs a security review (a path of the sensitive list, a rule file, or an
earlier security claim; ``review_result.security_required``) still needs its
security PASS at the exact head. ``security_gate_code`` answers that question
with the codes the formal dispatch gate uses (#3628): ``SECURITY_REVIEW_REQUIRED``
and ``SECURITY_REVIEW_REQUIRED_UNKNOWN``.

``no_review_evidence`` gathers the exact-head PR and CI completion evidence with
no review read. ``completion_ready_without_formal_review`` reads a stored
completion record made without a formal review (``formal_review_state``
``NOT_REQUIRED``).
"""

import json
import os
from pathlib import Path
import re
import stat

# The completion evidence value of a completion made without a formal review.
NOT_REQUIRED = 'NOT_REQUIRED'

SECURITY_REVIEW_REQUIRED = 'SECURITY_REVIEW_REQUIRED'
SECURITY_REVIEW_REQUIRED_UNKNOWN = 'SECURITY_REVIEW_REQUIRED_UNKNOWN'

# Beside the other llmtool user settings files (developer_routes.claude
# CLAUDE_ROUTE_SETTING_RELATIVE, task_submission_cli OPENCODE_ROUTE_SETTING_RELATIVE).
SETTING_RELATIVE = '.config/llmtool/formal-review.json'
SETTING_KEY = 'formal_review'
VALUE_REQUIRED = 'required'
VALUE_NOT_REQUIRED = 'not_required'
MAX_SETTING_BYTES = 4096


def setting_path(home=None):
    """The user settings file that says whether a formal review PASS is required."""
    return (Path(home) if home is not None else Path.home()) / SETTING_RELATIVE


def _read_bytes(path):
    """The file bytes, or None for anything that is not a small regular file of this user."""
    try:
        before = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) |
             getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOCTTY', 0))
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or
                (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino) or
                info.st_uid != os.getuid() or info.st_size > MAX_SETTING_BYTES):
            return None
        raw = os.read(fd, MAX_SETTING_BYTES + 1)
        return raw if len(raw) <= MAX_SETTING_BYTES else None
    except OSError:
        return None
    finally:
        os.close(fd)


def required(path=None):
    """True unless the settings file, read now, is exactly the ``not_required`` value.

    ``path`` is the settings file to read (tests pass one in a temporary
    place); None reads ``setting_path()``. Absent, unreadable, another shape or
    another value keeps the formal PASS required. Read at each call; never cached.
    """
    try:
        raw = _read_bytes(str(setting_path() if path is None else path))
        if raw is None:
            return True
        data = json.loads(raw.decode('utf-8'))
    except Exception:
        return True
    if (type(data) is dict and set(data) == {SETTING_KEY} and
            type(data[SETTING_KEY]) is str and data[SETTING_KEY] == VALUE_NOT_REQUIRED):
        return False
    return True


def security_gate_code(record, number, head, github_get=None):
    """The security refusal code for (number, head), or None when it may go on.

    The same two checks the formal dispatch gate makes (#3628): the head needs a
    security review (``review_result.security_required``) and has no security
    PASS (``review_dispatch._head_has_security_pass``). An unknown requirement
    refuses ``SECURITY_REVIEW_REQUIRED_UNKNOWN``; any doubt refuses too.
    """
    from . import review_dispatch, review_result
    try:
        needed = review_result.security_required(
            record, number, head, github_get=github_get)
        if needed is None:
            return SECURITY_REVIEW_REQUIRED_UNKNOWN
        if needed is not True:
            return None
        raw = record.get('review_dispatch_claim')
        claims = [raw] if type(raw) is dict else raw if type(raw) is list else []
        if review_dispatch._head_has_security_pass(record, claims, number, head):
            return None
        return SECURITY_REVIEW_REQUIRED
    except Exception:
        return SECURITY_REVIEW_REQUIRED_UNKNOWN


def no_review_evidence(*, pr_number, result_sha, task_id, run_id, contract_digest,
                       changed_paths=None):
    """Completion evidence with no formal review and every exact-head CI gate.

    ``task complete --pr`` uses it in place of
    ``task_completion.collect_github_evidence`` only while ``required()`` is
    False. It reads and checks the public PR at the exact head with the same
    conditions and codes (``PR_NUMBER_INVALID``, ``PR_HEAD_MISMATCH``), reads no
    review, and gathers the exact-head required check facts and refusal codes
    as for a formal one. It lives here so task_completion keeps its #2281 size.
    """
    from . import task_completion as tc
    profile = tc._resolve_ci_profile()
    if (type(pr_number) is not int or not 1 <= pr_number <= 9999999 or
            type(result_sha) is not str or tc._HEX40.fullmatch(result_sha) is None or
            type(task_id) is not str or re.fullmatch(r'[0-9a-f]{32}', task_id) is None or
            type(run_id) is not str or re.fullmatch(r'[0-9a-f]{32}', run_id) is None or
            type(contract_digest) is not str or
            tc._HEX64.fullmatch(contract_digest) is None):
        tc._stop('PR_NUMBER_INVALID')
    pr = tc._github_get(f'pulls/{pr_number}')
    is_open_pr = (type(pr) is dict and pr.get('state') == 'open' and
                  pr.get('merged') is False)
    is_merged_pr = (
        type(pr) is dict and pr.get('state') == 'closed' and pr.get('merged') is True and
        type(pr.get('merge_commit_sha')) is str and
        tc._HEX40.fullmatch(pr['merge_commit_sha']) is not None and
        type(pr.get('base')) is dict and pr['base'].get('ref') == 'main')
    if (type(pr) is not dict or not (is_open_pr or is_merged_pr) or
            type(pr.get('head')) is not dict or pr['head'].get('sha') != result_sha or
            type(pr.get('base')) is not dict or
            type(pr['base'].get('repo')) is not dict or
            pr['base']['repo'].get('full_name') != tc._trusted_slug() or
            type((pr.get('user') or {}).get('login')) is not str):
        tc._stop('PR_HEAD_MISMATCH')
    missing = []
    ci = tc._collect_ci_evidence(pr_number=pr_number, result_sha=result_sha,
                                 changed_paths=changed_paths, pr_merged=is_merged_pr,
                                 pr_head_ref=pr['head'].get('ref'), profile=profile)
    successful = set(ci['successful_checks'])
    required_checks = set(ci['required_checks'])
    if not required_checks.issubset(successful):
        missing.append('REQUIRED_CI_MISSING')
        if 'FAILED' in ci.get('check_outcomes', {}).values():
            missing.append('REQUIRED_CI_FAILED')
        elif 'PENDING' in ci.get('check_outcomes', {}).values():
            missing.append('REQUIRED_CI_PENDING')
    evidence = {'pr_number': pr_number, 'head_sha': result_sha,
                'pr_state': 'MERGED' if is_merged_pr else 'OPEN',
                'merge_commit_sha': pr.get('merge_commit_sha') if is_merged_pr else None,
                'formal_review_state': NOT_REQUIRED,
                'review_actor': None, 'reviewer_github_login': None,
                'review_commit_sha': None, 'review_source': None,
                'reviewer_d6_identity': None, 'reviewer_task_id': None,
                'reviewer_session_ref': None, 'review_session_identity': None,
                'review_task_id': task_id, 'review_run_id': run_id,
                'review_contract_digest': contract_digest,
                'review_binding_verified': False,
                'required_checks': sorted(required_checks),
                'successful_checks': sorted(successful), 'ci_head_sha': result_sha,
                'not_run_checks': [{'name': name, 'status': 'NOT_RUN'}
                                   for name in tc._not_run_checks(ci['docs_only'])],
                'ci_workflow_path': ci['workflow_path'],
                'ci_workflow_name': ci['workflow_name'],
                'ci_workflow_id': ci['workflow_id'], 'ci_run_id': ci['run_id'],
                'ci_run_attempt': ci['run_attempt'], 'ci_run_number': ci['run_number'],
                'ci_check_ids': ci['check_ids']}
    return {'evidence': evidence, 'missing_gates': sorted(set(missing))}


def completion_ready_without_formal_review(record, head):
    """True when the stored completion is ready at ``head`` and had no formal review."""
    completion = record.get('completion') if type(record) is dict else None
    evidence = completion.get('evidence') if type(completion) is dict else None
    review_ci = evidence.get('review_pr_ci') if type(evidence) is dict else None
    result = evidence.get('result') if type(evidence) is dict else None
    return (type(completion) is dict and completion.get('state') == 'PM_EVIDENCE_READY' and
            type(review_ci) is dict and type(result) is dict and
            review_ci.get('formal_review_state') == NOT_REQUIRED and
            type(head) is str and result.get('result_head') == head and
            review_ci.get('head_sha') == head)
