"""``llmtool task update-branch``: the PM-only way to update a PR branch (#3215).

A hand-run ``gh pr update-branch`` moves the PR head. When a review repair for
that PR is in flight, the repair then cannot publish onto the moved head
(``PUBLISH_NON_FAST_FORWARD``). This command checks first and refuses.

Steps:

1. The caller's PM session is resolved through ``pm_caller`` (an explicit
   ``--pm-session`` or the runtime's own session) and a fenced session is
   refused. There is no Task ID here, so the Task-owner part of
   ``pm_caller.check_caller`` does not apply; the command is not tied to one
   Task.
2. Every Task in the store is read (``TaskStore.task_ids`` and ``get``). A
   review repair claim whose ``pr`` equals the requested PR and whose state is
   one of the live claim states of ``review_repair`` (CLAIMED, DISPATCHED,
   UNKNOWN) refuses with ``UPDATE_BRANCH_REPAIR_IN_FLIGHT``; the result lists
   each Task ID and repair Task ID. A Task record that cannot be read, or whose
   claims are not well formed, refuses with ``UPDATE_BRANCH_TASK_UNREADABLE``;
   it is never skipped.
3. With no live claim, ``gh pr update-branch N`` runs under the verified AI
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
  the old head (the branch was already current, or GitHub has not applied the
  update yet); read the head again before reviewing.
- ``UPDATE_BRANCH_REPAIR_IN_FLIGHT``, ``UPDATE_BRANCH_TASK_UNREADABLE``: refused
  before any ``gh`` call.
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

_HEAD = re.compile(r'[0-9a-f]{40}')
_SLUG = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
_GH_TIMEOUT_SECONDS = 60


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


def live_claims(store, pr):
    """Return the live review repair claims of ``pr`` as sorted dicts.

    Each item has ``task_id``, ``repair_task_id`` and ``state``. Reads only.
    Raises ``_TaskUnreadable`` for any record or claim that cannot be read.
    """
    from . import review_repair
    live_states = review_repair._LIVE_CLAIM_STATES
    try:
        task_ids = list(store.task_ids())
    except Exception:
        raise _TaskUnreadable() from None
    found = []
    for task_id in task_ids:
        try:
            record = store.get(task_id)
        except Exception:
            raise _TaskUnreadable() from None
        if type(record) is not dict:
            raise _TaskUnreadable()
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
            if claim_pr != pr or state not in live_states:
                continue
            repair_task_id = claim.get('repair_task_id')
            found.append({
                'task_id': task_id,
                'repair_task_id': repair_task_id if type(repair_task_id) is str else None,
                'state': state,
            })
    return sorted(found, key=lambda item: (item['task_id'], item['repair_task_id'] or '',
                                           item['state']))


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
        in_flight = live_claims(store, pr)
    except _TaskUnreadable:
        _print({'pr': pr, 'code': TASK_UNREADABLE}, stdout)
        return 1
    if in_flight:
        _print({'pr': pr, 'code': REPAIR_IN_FLIGHT, 'in_flight': in_flight}, stdout)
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
    code = OK if new_head != old_head else HEAD_UNCHANGED
    _print({'pr': pr, 'old_head': old_head, 'new_head': new_head, 'code': code}, stdout)
    return 0
