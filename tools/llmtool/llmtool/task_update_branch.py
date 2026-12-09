"""``llmtool task update-branch``: the PM-only way to update a PR branch (#3215).

A hand-run ``gh pr update-branch`` moves the PR head. When a review repair for
that PR is in flight, the repair then cannot publish onto the moved head
(``PUBLISH_NON_FAST_FORWARD``). This command checks first and refuses.

Steps:

1. The caller's PM session is resolved through ``pm_caller`` (an explicit
   ``--pm-session`` or the runtime's own session) and a fenced session is
   refused.
2. Every Task in the store is read (``TaskStore.task_ids`` and ``get``). A Task
   record that cannot be read, whose claims are not well formed, or whose live
   claim has no repair Task ID, refuses with ``UPDATE_BRANCH_TASK_UNREADABLE``;
   it is never skipped.
3. A review repair claim whose ``pr`` equals the requested PR and whose state is
   one of the live claim states of ``review_repair`` (CLAIMED, DISPATCHED,
   UNKNOWN) refuses with ``UPDATE_BRANCH_REPAIR_IN_FLIGHT``; the result lists
   each Task ID and repair Task ID. #3916: a DISPATCHED claim (the state a
   review repair claim keeps after its run ends) does not refuse once it is
   settled: the holding Task's published head for the PR is not the claim's
   head, or its repair Task ended without a change. Any read doubt refuses.
   This comes before the ownership check, so a live claim is reported whoever
   owns the Task. It grants no ``gh`` access.
4. The caller must own the PR: every Task tied to the PR (its ``published_pr`` is
   the PR, or it holds a review repair claim for the PR in any state) must have
   a ``pm_session_id`` equal to the caller key, else the command refuses with
   ``PM_CALLER_NOT_TASK_OWNER`` in the ``pm_caller.refusal`` shape. A PR that
   no stored Task is tied to refuses with ``UPDATE_BRANCH_PR_OWNER_UNKNOWN``.
   This is checked against the stored Task, never against the caller's claim,
   and before any ``gh`` call.
5. With an owned PR and no live claim, ``gh pr update-branch N`` runs under the verified AI
   identity environment of ``ai_github_exec`` (the same way ``task_advance``
   runs ``gh`` for publish). The head is read with ``gh pr view`` before and
   after the update. All three ``gh`` calls name the trusted repository with
   ``--repo`` (the slug from the trust config, as ``task_advance`` uses for
   Actions logs), so the checkout the command is run from never selects the
   repository. An unknown slug refuses with ``UPDATE_BRANCH_REPO_UNKNOWN``
   before any ``gh`` call.

One JSON line is printed. Codes:

- ``UPDATE_BRANCH_OK``: ``gh`` succeeded and the head moved.
- ``UPDATE_BRANCH_HEAD_UNCHANGED``: ``gh`` succeeded and the head read back is
  the old head even after the head is re-read first (a small bounded number of
  times, with a short pause; GitHub applies the update asynchronously, #3290).
  The branch was already current, or GitHub is still slow; read the head again
  before reviewing. A re-read that fails or is unreadable ends the re-reading
  and keeps the last readable head. No second ``gh pr update-branch`` is made.
- ``UPDATE_BRANCH_REPAIR_IN_FLIGHT``, ``UPDATE_BRANCH_TASK_UNREADABLE``,
  ``UPDATE_BRANCH_PR_OWNER_UNKNOWN``: refused before any ``gh`` call.
- ``UPDATE_BRANCH_REPO_UNKNOWN``: the trusted repository slug is not usable;
  refused before any ``gh`` call.
- ``UPDATE_BRANCH_PR_INVALID``, ``UPDATE_BRANCH_HEAD_UNREADABLE``: refused
  before the update, because the PR number or its current head is not usable.
- ``UPDATE_BRANCH_GH_FAILED``: ``gh pr update-branch`` failed; no new head is
  reported.
- ``UPDATE_BRANCH_HEAD_UNKNOWN_AFTER``: ``gh`` succeeded but the head cannot be
  read back; the new head is UNKNOWN.
- the ``pm_caller`` refusal codes, in the ``pm_caller.refusal`` shape.

The command writes nothing to the Task store.

Residual risk: a review repair claim created between the store scan and the
``gh`` call is not caught. The command takes no lock, so the check narrows the
window and does not close it.
"""

import json
import re
import subprocess
import sys
import time

from . import pm_caller
from .ai_github_exec import AiIdentityError, verified_ai_env

REPAIR_IN_FLIGHT = 'UPDATE_BRANCH_REPAIR_IN_FLIGHT'
TASK_UNREADABLE = 'UPDATE_BRANCH_TASK_UNREADABLE'
PR_INVALID = 'UPDATE_BRANCH_PR_INVALID'
HEAD_UNREADABLE = 'UPDATE_BRANCH_HEAD_UNREADABLE'
GH_FAILED = 'UPDATE_BRANCH_GH_FAILED'
HEAD_UNKNOWN_AFTER = 'UPDATE_BRANCH_HEAD_UNKNOWN_AFTER'
OK = 'UPDATE_BRANCH_OK'
HEAD_UNCHANGED = 'UPDATE_BRANCH_HEAD_UNCHANGED'

REPO_UNKNOWN = 'UPDATE_BRANCH_REPO_UNKNOWN'
PR_OWNER_UNKNOWN = 'UPDATE_BRANCH_PR_OWNER_UNKNOWN'

_HEAD = re.compile(r'[0-9a-f]{40}')
_SLUG = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
_GH_TIMEOUT_SECONDS = 60
# #3290: GitHub applies ``update-branch`` asynchronously. After the first read
# after the update shows the old head, re-read at most this many more times,
# pausing between reads. Added wait is at most COUNT * PAUSE = 4.5 seconds.
_REREAD_COUNT = 3
_REREAD_PAUSE_SECONDS = 1.5


class _TaskUnreadable(Exception):
    """A Task record could not be read or is not well formed."""


def _default_gh_runner(args):
    """Run ``gh`` under the verified AI identity, as task_advance does for publish."""
    cmd = ['gh', *args]
    try:
        env = verified_ai_env()
    except AiIdentityError as exc:
        print(f'llmtool: GITHUB_AI_IDENTITY_REFUSED {exc.code}', file=sys.stderr)
        return subprocess.CompletedProcess(cmd, 2, stdout=b'', stderr=b'')
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=False,
                          timeout=_GH_TIMEOUT_SECONDS, env=env)


def _print(result, stdout):
    stream = sys.stdout if stdout is None else stdout
    stream.write(json.dumps(result, ensure_ascii=True, sort_keys=True,
                            separators=(',', ':')) + '\n')


def scan_pr_tasks(store, pr):
    """Scan every Task once; return ``(live, related)`` for ``pr``. Reads only.

    ``live`` is the sorted list of live review repair claims of ``pr``; each item
    has ``task_id``, ``repair_task_id`` and ``state``. ``related`` maps the ID of
    every Task tied to ``pr`` (its ``published_pr`` is ``pr``, or it holds any
    review repair claim for ``pr``, in any state) to its ``pm_session_id``
    (None when absent). Raises ``_TaskUnreadable`` for any record or claim that
    cannot be read, and for a live claim without a repair Task ID.
    """
    from . import review_repair
    live_states = review_repair._LIVE_CLAIM_STATES
    try:
        task_ids = list(store.task_ids())
    except Exception:
        raise _TaskUnreadable() from None
    found = []
    related = {}
    for task_id in task_ids:
        try:
            record = store.get(task_id)
        except Exception:
            raise _TaskUnreadable() from None
        if type(record) is not dict:
            raise _TaskUnreadable()
        published = record.get('published_pr')
        if type(published) is dict and published.get('pr') == pr:
            related[task_id] = record.get('pm_session_id')
        claims = record.get('review_repair_claims')
        if claims is None:
            continue
        if type(claims) is not list:
            raise _TaskUnreadable()
        for claim in claims:
            if type(claim) is not dict:
                raise _TaskUnreadable()
            claim_pr = claim.get('pr')
            state = claim.get('state')
            if type(claim_pr) is not int or type(state) is not str:
                raise _TaskUnreadable()
            if claim_pr != pr:
                continue
            related[task_id] = record.get('pm_session_id')
            if state not in live_states:
                continue
            repair_task_id = claim.get('repair_task_id')
            if type(repair_task_id) is not str or not repair_task_id:
                raise _TaskUnreadable()
            found.append({'task_id': task_id, 'repair_task_id': repair_task_id,
                          'state': state})
    live = sorted(found, key=lambda item: (item['task_id'], item['repair_task_id'],
                                           item['state']))
    return live, related


def _dispatched_claim_settled(store, item, pr):
    """#3916: True when a DISPATCHED claim can no longer publish onto the PR head.

    A review repair claim stays DISPATCHED after its run ends: no step moves it
    on, so counting every DISPATCHED claim as in flight refused every PR that
    ever had a review repair. A DISPATCHED claim is settled when either

    - the Task that holds it records a published head for this PR that is not
      the claim's head (a later publish moved the PR on, so this repair can no
      longer publish onto it), or
    - its repair Task ended without a change (review_repair's manual retry
      reading: BLOCKED, UNAVAILABLE or OUTPUT_REJECTED).

    Any read doubt is False, so the claim stays in flight. Nothing here writes.
    """
    from . import review_repair
    try:
        record = store.get(item['task_id'])
        if type(record) is not dict:
            return False
        claim = next((c for c in record.get('review_repair_claims') or []
                      if type(c) is dict and c.get('pr') == pr and
                      c.get('repair_task_id') == item['repair_task_id'] and
                      c.get('state') == 'DISPATCHED'), None)
        if claim is None:
            return False
        claim_head = claim.get('head_sha')
        published = record.get('published_pr')
        if (type(claim_head) is str and _HEAD.fullmatch(claim_head) and
                type(published) is dict and published.get('pr') == pr):
            published_head = published.get('head_sha')
            if (type(published_head) is str and _HEAD.fullmatch(published_head) and
                    published_head != claim_head):
                return True
        return review_repair._repair_retry_admitted(store, claim) is True
    except Exception:
        return False


def in_flight_claims(store, pr, live):
    """The live claims of ``pr`` that still refuse: every CLAIMED and UNKNOWN
    claim, and each DISPATCHED claim that ``_dispatched_claim_settled`` does
    not settle. Reads only."""
    return [item for item in live
            if item['state'] != 'DISPATCHED' or
            not _dispatched_claim_settled(store, item, pr)]


def live_claims(store, pr):
    """Return the live review repair claims of ``pr`` as sorted dicts."""
    return scan_pr_tasks(store, pr)[0]


def owner_refusal_code(related, caller_key):
    """Return None when the caller owns every Task tied to the PR, else a code.

    A PR that no stored Task is tied to has no known owner and is refused; so is
    any tied Task owned by another session or with no owner recorded.
    """
    if not related:
        return PR_OWNER_UNKNOWN
    for owner in related.values():
        if type(owner) is not str or not owner or owner != caller_key:
            return pm_caller.NOT_TASK_OWNER
    return None


def _trusted_repo_slug():
    """Return the trusted repository slug from the trust config, or None."""
    try:
        from . import task_completion
        slug = task_completion._trusted_slug()
    except Exception:
        return None
    if type(slug) is str and _SLUG.fullmatch(slug):
        return slug
    return None


def _read_head(gh_runner, repo, pr):
    """Return the PR head SHA from ``gh pr view``, or None on any doubt."""
    try:
        result = gh_runner(['pr', 'view', str(pr), '--repo', repo, '--json',
                            'headRefOid', '--jq', '.headRefOid'])
    except Exception:
        return None
    if getattr(result, 'returncode', 1) != 0:
        return None
    output = getattr(result, 'stdout', None)
    if type(output) is bytes:
        try:
            output = output.decode('utf-8')
        except UnicodeDecodeError:
            return None
    if type(output) is not str:
        return None
    head = output.strip()
    return head if _HEAD.fullmatch(head) else None


def _pause(seconds):
    """Sleep between head re-reads; the one place tests replace."""
    time.sleep(seconds)


def _reread_head(gh_runner, repo, pr, old_head, new_head):
    """Re-read the head while it still equals ``old_head``; return the last readable head.

    Only ``gh pr view`` repeats, at most ``_REREAD_COUNT`` times, with
    ``_pause`` before each re-read. It stops at once when the head moves, and
    when a re-read fails or is unreadable (the last readable head is kept).
    """
    head = new_head
    for _ in range(_REREAD_COUNT):
        if head != old_head:
            break
        _pause(_REREAD_PAUSE_SECONDS)
        again = _read_head(gh_runner, repo, pr)
        if again is None:
            break
        head = again
    return head


def _update_branch(gh_runner, repo, pr):
    """Run ``gh pr update-branch`` once; True only on a zero exit."""
    try:
        result = gh_runner(['pr', 'update-branch', str(pr), '--repo', repo])
    except Exception:
        return False
    return getattr(result, 'returncode', 1) == 0


def run_task_update_branch(args, *, store=None, gh_runner=None, stdout=None,
                           environ=None, state_root=None, repo_slug=None):
    """CLI entry for ``task update-branch``; returns the exit status."""
    pr = getattr(args, 'pr', None)
    try:
        caller_key = pm_caller.resolve_caller_session(
            getattr(args, 'pm_session', None), environ)
        code = pm_caller.fence_refusal_code(caller_key, state_root=state_root)
        if code is not None:
            raise pm_caller.PMCallerRefused(code)
    except pm_caller.PMCallerRefused as exc:
        _print(pm_caller.refusal(None, exc.code), stdout)
        return 1
    if type(pr) is not int or pr < 1:
        _print({'pr': None, 'code': PR_INVALID}, stdout)
        return 1
    if store is None:
        from .task_store import TaskStore
        store = TaskStore()
    try:
        live, related = scan_pr_tasks(store, pr)
    except _TaskUnreadable:
        _print({'pr': pr, 'code': TASK_UNREADABLE}, stdout)
        return 1
    in_flight = in_flight_claims(store, pr, live)
    if in_flight:
        _print({'pr': pr, 'code': REPAIR_IN_FLIGHT, 'in_flight': in_flight}, stdout)
        return 1
    owner_code = owner_refusal_code(related, caller_key)
    if owner_code == pm_caller.NOT_TASK_OWNER:
        _print(pm_caller.refusal(None, owner_code), stdout)
        return 1
    if owner_code is not None:
        _print({'pr': pr, 'code': owner_code}, stdout)
        return 1
    repo = _trusted_repo_slug() if repo_slug is None else repo_slug
    if type(repo) is not str or _SLUG.fullmatch(repo) is None:
        _print({'pr': pr, 'code': REPO_UNKNOWN}, stdout)
        return 1
    if gh_runner is None:
        gh_runner = _default_gh_runner
    old_head = _read_head(gh_runner, repo, pr)
    if old_head is None:
        _print({'pr': pr, 'code': HEAD_UNREADABLE}, stdout)
        return 1
    if not _update_branch(gh_runner, repo, pr):
        _print({'pr': pr, 'old_head': old_head, 'new_head': None, 'code': GH_FAILED}, stdout)
        return 1
    new_head = _read_head(gh_runner, repo, pr)
    if new_head is None:
        _print({'pr': pr, 'old_head': old_head, 'new_head': None,
                'code': HEAD_UNKNOWN_AFTER}, stdout)
        return 1
    new_head = _reread_head(gh_runner, repo, pr, old_head, new_head)
    code = OK if new_head != old_head else HEAD_UNCHANGED
    _print({'pr': pr, 'old_head': old_head, 'new_head': new_head, 'code': code}, stdout)
    return 0
