"""Decide whether one Task and PR may join a merge train (#1182 T3a).

``member_check`` reads the Task record, the PR and the train store fresh and
reuses the existing ``task advance`` merge gates. It returns the member fields a
merge-train record stores, or one refusal code; the first failed check decides.
It never writes to GitHub, Git, the TaskStore or the train store.

When GitHub has not yet computed a PR's ``mergeable`` (not a bool), the check
waits once and reads the PR once more; every later gate judges that second read.
The EC2 remote-test rule follows the PR route: docs-only and scripts-only PRs
need no receipt, every other PR needs an exact-head PASS receipt.
"""

import re
import time

from . import mac_full_due, merge_train_store, repair_policy, sensitive_paths, task_advance, task_completion
from . import formal_review_setting
from .errors import LLMToolError

TRAIN_MEMBER_RECORD_UNAVAILABLE = 'TRAIN_MEMBER_RECORD_UNAVAILABLE'
TRAIN_MEMBER_NOT_READY = 'TRAIN_MEMBER_NOT_READY'
TRAIN_MEMBER_PR_UNAVAILABLE = 'TRAIN_MEMBER_PR_UNAVAILABLE'
TRAIN_MEMBER_PR_NOT_OPEN = 'TRAIN_MEMBER_PR_NOT_OPEN'
TRAIN_MEMBER_MERGE_CLAIMED = 'TRAIN_MEMBER_MERGE_CLAIMED'
TRAIN_MEMBER_REVIEW_NOT_PASS = 'TRAIN_MEMBER_REVIEW_NOT_PASS'
TRAIN_MEMBER_RULE_FILE = 'TRAIN_MEMBER_RULE_FILE'
TRAIN_MEMBER_REMOTE_TEST_MISSING = 'TRAIN_MEMBER_REMOTE_TEST_MISSING'
TRAIN_MEMBER_IN_LIVE_TRAIN = 'TRAIN_MEMBER_IN_LIVE_TRAIN'
TRAIN_MEMBER_MERGEABLE_UNKNOWN = 'TRAIN_MEMBER_MERGEABLE_UNKNOWN'
TRAIN_STORE_UNAVAILABLE = 'TRAIN_STORE_UNAVAILABLE'
TRAIN_MEMBER_CI_PROFILE_INVALID = 'TRAIN_MEMBER_CI_PROFILE_INVALID'
_UNSET = mac_full_due._UNSET
# An exact-head success run whose id is not a positive int: the check data is
# malformed, reported with the existing merge-gate code.
_CHECKS_UNAVAILABLE = 'MERGE_CHECKS_UNAVAILABLE'

LIVE_TRAIN_STATES = frozenset(('BUILT', 'MERGE_CLAIMED', 'UNKNOWN'))
READY_STATE = 'PM_EVIDENCE_READY'
# #2281 limit 15b: the default when policy.json has no
# merge_train_files_per_pr_max. A PR is refused when its file count reaches
# the maximum (>=), so with 100 a 100-file PR is refused and 99 is accepted.
MAX_PR_FILES = 100
# The PR file list is read as one GitHub page of at most 100 entries, so a
# full page cannot prove the PR has no more files. A configured maximum above
# this page size could never be enforced as written, so it is refused at load
# time as POLICY_INVALID instead of being silently capped (same rule as the
# 15a member maximum in merge_train_build).
FILES_PAGE_MAX = 100
FILES_MAX_KEY = 'merge_train_files_per_pr_max'
POLICY_INVALID = 'POLICY_INVALID'
# One bounded wait before the single PR re-read when mergeable is not yet known.
MERGEABLE_WAIT_SECONDS = 5.0

_TASK_ID = re.compile(r'[0-9a-f]{32}')
_SHA40 = re.compile(r'[0-9a-f]{40}')
_SHA256 = re.compile(r'[0-9a-f]{64}')


def _refused(code):
    return {'eligible': False, 'code': code, 'member': None}


class _Snapshot:
    """Read each GitHub path at most once, so every gate judges one snapshot.

    A failed read is not cached and propagates to the caller's gate.
    """

    def __init__(self, github_get):
        self._get = github_get
        self._values = {}

    def __call__(self, path):
        if type(path) is not str:
            return self._get(path)
        if path not in self._values:
            self._values[path] = self._get(path)
        return self._values[path]

    def refresh(self, path):
        """Read ``path`` again past the cache; later reads see the new value.

        The old value is dropped first, so a failed re-read leaves nothing cached.
        """
        self._values.pop(path, None)
        return self(path)


def _pr_snapshot(pr, github_get):
    """Return (pr dict, head sha) for a well-formed PR read, else None.

    Well-formed means: ``number`` is the int ``pr``, ``state`` is a string,
    ``merged`` is a bool and ``head.sha`` is a 40-hex SHA. A missing or
    malformed field is unavailable, decided before the open check.
    """
    try:
        value = github_get(f'pulls/{pr}')
    except Exception:
        return None
    if type(value) is not dict:
        return None
    number = value.get('number')
    if type(number) is not int or number != pr:
        return None
    if type(value.get('state')) is not str or type(value.get('merged')) is not bool:
        return None
    head = value.get('head')
    sha = head.get('sha') if type(head) is dict else None
    if type(sha) is not str or _SHA40.fullmatch(sha) is None:
        return None
    return value, sha


def _codex_verdict_code(record, pr, head, review_version, github_get):
    """Refuse a Codex PASS that has no verified posted verdict (#2769).

    The merge-train member gate applies the same requirement as the single-PR
    merge: a COMPLETED Codex PASS counts only when its exact text is posted
    under the verified posting login. Claude Reviewer claims carry no Codex
    verdict text, so they are unaffected.
    """
    if type(review_version) is int:
        claim = task_advance._completed_codex_pass_claim(record, pr, head, review_version)
    elif review_version == 'MERGE_REVIEW_NOT_PASS':
        claim = task_advance._completed_codex_pass_claim(record, pr, head)
    else:
        return None
    if claim is None:
        return None
    try:
        posted = task_advance._verified_posted_verdict_id(record, claim, github_get)
    except Exception:
        return task_advance.MERGE_REVIEW_VERDICT_NOT_POSTED
    return None if posted is not None else task_advance.MERGE_REVIEW_VERDICT_NOT_POSTED


def _review_version(record, pr, head, github_get):
    """Return the PASS review version (int) or a refusal code (str)."""
    events = list(record.get('completion_events') or [])
    try:
        events += task_advance._review_outcomes(record, task_advance._claims(record),
                                                github_get)
    except Exception:
        # As in `task advance`: persisted REVIEWER events still decide. A
        # missing outcome never raises a PASS, since any newer claim vetoes it.
        pass
    try:
        version = task_advance._merge_pass_claim(record, pr, head, events)
    except Exception:
        return TRAIN_MEMBER_REVIEW_NOT_PASS
    if type(version) is int and version >= 1:
        return version
    if type(version) is str and version:
        return version
    return TRAIN_MEMBER_REVIEW_NOT_PASS


def _newest_success_id(check_runs, name, head):
    """Return the newest exact-head success run id, None, or False when malformed."""
    ids = [item.get('id') for item in check_runs
           if type(item) is dict and item.get('name') == name and
           item.get('head_sha') == head and item.get('conclusion') == 'success']
    if any(type(run_id) is not int or run_id < 1 for run_id in ids):
        return False
    return max(ids, default=None)


def _ci_gate(record, pr, head, pull, github_get, *, profile=_UNSET):
    """Return (code, None) or (None, (linux_run_id, macos_run_id))."""
    resolved = task_advance._resolve_ci_profile(profile)
    try:
        code = task_advance._merge_checks(record, pr, head, pull, github_get,
                                          profile=resolved)
    except Exception:
        return _CHECKS_UNAVAILABLE, None
    if code is not None:
        return (code if type(code) is str and code else _CHECKS_UNAVAILABLE), None
    try:
        checks = github_get(f'commits/{head}/check-runs?per_page=100')
    except Exception:
        return _CHECKS_UNAVAILABLE, None
    check_runs = checks.get('check_runs') if type(checks) is dict else None
    if type(check_runs) is not list:
        return _CHECKS_UNAVAILABLE, None
    linux = _newest_success_id(check_runs, resolved.linux_code_check, head)
    macos = _newest_success_id(check_runs, resolved.macos_check, head)
    if linux is False or macos is False:
        return _CHECKS_UNAVAILABLE, None
    return None, (linux, macos)


def _max_pr_files():
    """The configured per-PR file maximum, else MAX_PR_FILES; None when invalid.

    #2281 limit 15b: read through the repair_policy loader. A policy the loader
    refuses, or a value above FILES_PAGE_MAX, gives None and the caller refuses
    POLICY_INVALID; it never falls back to a guessed default.
    """
    try:
        maximum = repair_policy.load_policy().get(FILES_MAX_KEY, MAX_PR_FILES)
    except LLMToolError:
        return None
    if type(maximum) is not int or maximum > FILES_PAGE_MAX:
        return None
    return maximum


def _rule_file_code(files, max_files=MAX_PR_FILES):
    """Refuse a PR whose file list touches a rule file; an unreadable list is unavailable."""
    if type(files) is not list or len(files) >= max_files:
        return TRAIN_MEMBER_PR_UNAVAILABLE
    for item in files:
        filename = item.get('filename') if type(item) is dict else None
        if type(filename) is not str or not filename:
            return TRAIN_MEMBER_PR_UNAVAILABLE
    # An unreadable sensitive-paths list comes back as the SENSITIVE_LIST_UNREADABLE
    # match and refuses TRAIN_MEMBER_RULE_FILE on purpose: pm-continuation.md
    # "Rule-file PRs" says to treat the PR as a rule-file PR when the list cannot
    # be read. Only an unreadable PR file list is TRAIN_MEMBER_PR_UNAVAILABLE.
    if sensitive_paths.sensitive_matches(files):
        return TRAIN_MEMBER_RULE_FILE
    return None


def _receipt_digest(record, head):
    """Return the full digest of the newest receipt for ``head``, or None."""
    receipts = record.get('remote_test_receipts')
    if type(receipts) is not list:
        return None
    for receipt in reversed(receipts):
        if type(receipt) is dict and receipt.get('source_sha') == head:
            digest = receipt.get('receipt_digest')
            if type(digest) is str and _SHA256.fullmatch(digest) is not None:
                return digest
            return None
    return None


def _scripts_only(paths):
    """True when every path is under scripts/ and the PR is not docs-only.

    A local copy of the CI route rule, so this module does not depend on the
    scripts-only helpers in task_advance or task_completion.
    """
    return (type(paths) is list and bool(paths) and
            all(type(path) is str and path.startswith('scripts/') for path in paths) and
            not task_completion._docs_only_ci(paths))


def _receipt_optional(paths):
    """True when the PR route needs no EC2 receipt: docs-only or scripts-only."""
    return task_completion._docs_only_ci(paths) or _scripts_only(paths)


def _has_head_receipt(record, head):
    """True when the record holds any receipt for ``head``.

    A receipt list that is present but not a list is a doubt and counts as a
    receipt, so the full receipt check then judges (and refuses) it.
    """
    receipts = record.get('remote_test_receipts')
    if receipts is None:
        return False
    if type(receipts) is not list:
        return True
    return any(type(receipt) is dict and receipt.get('source_sha') == head
               for receipt in receipts)


def _live_train_code(task_id, pr, train_root):
    try:
        records = merge_train_store.list_records(train_root)
    except Exception:
        return TRAIN_STORE_UNAVAILABLE
    for train in records:
        if train['state'] not in LIVE_TRAIN_STATES:
            continue
        for member in train['members']:
            if member['task_id'] == task_id or member['pr'] == pr:
                return TRAIN_MEMBER_IN_LIVE_TRAIN
    return None


def member_check(store, task_id, pr, github_get, train_root=None, sleep=None, *, profile=_UNSET):
    """Return whether Task ``task_id`` with PR ``pr`` may join a merge train.

    Returns ``{'eligible': True, 'code': None, 'member': {...}}`` with exactly
    the merge_train_store member fields, or ``{'eligible': False, 'code': CODE,
    'member': None}``. ``train_root`` is the TaskStore root whose sibling
    ``merge-trains`` directory holds the train records. ``sleep`` is called
    at most once, with MERGEABLE_WAIT_SECONDS, before the one PR re-read;
    it defaults to ``time.sleep``.
    """
    get = _Snapshot(task_completion._github_get if github_get is None else github_get)

    try:
        resolved_profile = task_advance._resolve_ci_profile(profile)
    except mac_full_due.ProfileError:
        return _refused(TRAIN_MEMBER_CI_PROFILE_INVALID)

    # 0. #2281 limit 15b: the per-PR file maximum from policy.json, read
    # before any record or GitHub read; an invalid policy refuses at once.
    max_files = _max_pr_files()
    if max_files is None:
        return _refused(POLICY_INVALID)

    # 1. Task record.
    if type(task_id) is not str or _TASK_ID.fullmatch(task_id) is None:
        return _refused(TRAIN_MEMBER_RECORD_UNAVAILABLE)
    try:
        record = store.get(task_id)
    except Exception:
        return _refused(TRAIN_MEMBER_RECORD_UNAVAILABLE)
    if type(record) is not dict or record.get('task_id') != task_id:
        return _refused(TRAIN_MEMBER_RECORD_UNAVAILABLE)

    # 2. Completion state and executor.
    completion = record.get('completion')
    executor = completion.get('executor_task_id') if type(completion) is dict else None
    if (type(completion) is not dict or completion.get('state') != READY_STATE or
            type(executor) is not str or
            merge_train_store._EXECUTOR_TASK.fullmatch(executor) is None):
        return _refused(TRAIN_MEMBER_NOT_READY)

    # 3. Fresh PR read.
    if type(pr) is not int or not 1 <= pr <= merge_train_store.MAX_PR:
        return _refused(TRAIN_MEMBER_PR_UNAVAILABLE)
    snapshot = _pr_snapshot(pr, get)
    if snapshot is None:
        return _refused(TRAIN_MEMBER_PR_UNAVAILABLE)
    pull, head = snapshot

    # 4. PR open and not merged.
    if pull.get('state') != 'open' or pull.get('merged') is True:
        return _refused(TRAIN_MEMBER_PR_NOT_OPEN)

    # 4b. GitHub may not have computed mergeable yet. Wait once, then read the
    # PR once more past the snapshot cache; every later gate judges this read.
    # A bool on the first read never waits; false is refused by the CI gate.
    if type(pull.get('mergeable')) is not bool:
        (time.sleep if sleep is None else sleep)(MERGEABLE_WAIT_SECONDS)
        snapshot = _pr_snapshot(pr, get.refresh)
        if snapshot is None or snapshot[1] != head:
            return _refused(TRAIN_MEMBER_PR_UNAVAILABLE)
        pull = snapshot[0]
        if pull.get('state') != 'open' or pull.get('merged') is True:
            return _refused(TRAIN_MEMBER_PR_NOT_OPEN)
        if type(pull.get('mergeable')) is not bool:
            return _refused(TRAIN_MEMBER_MERGEABLE_UNKNOWN)

    # 5. No merge already claimed for this Task.
    if record.get('merge_attempt') is not None:
        return _refused(TRAIN_MEMBER_MERGE_CLAIMED)

    # 6. Formal review PASS bound to this PR and head. A Codex PASS also needs
    # its exact verdict posted under the verified login, as the single-PR merge
    # requires (#2769).
    if formal_review_setting.required():
        review_version = _review_version(record, pr, head, get)
        verdict_code = _codex_verdict_code(record, pr, head, review_version, get)
        if verdict_code is not None:
            return _refused(verdict_code)
        if type(review_version) is not int:
            return _refused(review_version)
    else:
        # #4139 (Owner 2026-12-12): no formal review is asked for or read; the
        # member is stored with no review version, never a made-up one. Its
        # completion (step 2) must be ready at this exact head, and a PR that
        # needs a security review needs its security PASS (#3628 codes).
        review_version = None
        if not task_advance._completion_ready_at(record, head):
            return _refused(TRAIN_MEMBER_NOT_READY)
        security_code = formal_review_setting.security_gate_code(
            record, pr, head, github_get=get)
        if security_code is not None:
            return _refused(security_code)

    # 7. Exact-head CI under every routed rule (allow_missing_macos=False).
    code, run_ids = _ci_gate(record, pr, head, pull, get, profile=resolved_profile)
    if code is not None:
        return _refused(code)
    linux_run_id, macos_run_id = run_ids

    # 8. Rule files never ride a train.
    try:
        files = get(f'pulls/{pr}/files?per_page={FILES_PAGE_MAX}')
    except Exception:
        return _refused(TRAIN_MEMBER_PR_UNAVAILABLE)
    code = _rule_file_code(files, max_files)
    if code is not None:
        return _refused(code)

    # 9. EC2 remote-test PASS for this head, by PR route. A docs-only or
    # scripts-only PR needs no receipt; if it has one for this head, the
    # newest must still PASS. Every other PR needs the PASS receipt.
    paths = [item['filename'] for item in files]
    if _receipt_optional(paths) and not _has_head_receipt(record, head):
        digest = None
    else:
        status, _, receipt = task_advance._remote_test_status(record, {'result_head': head})
        digest = _receipt_digest(record, head)
        if status != 'PASS' or digest is None or receipt['receipt_digest'] != digest:
            return _refused(TRAIN_MEMBER_REMOTE_TEST_MISSING)

    # 10. Not already in a live train.
    code = _live_train_code(task_id, pr, train_root)
    if code is not None:
        return _refused(code)

    return {'eligible': True, 'code': None, 'member': {
        'task_id': task_id,
        'pr': pr,
        'head': head,
        'executor_task': executor,
        'review_version': review_version,
        'linux_check_run_id': linux_run_id,
        'macos_check_run_id': macos_run_id,
        'remote_test_receipt_digest': digest,
    }}
