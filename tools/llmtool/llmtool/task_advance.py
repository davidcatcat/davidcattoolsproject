"""Advance one durable Task by one step: publish, EC2 remote test, review, repair, completion, merge or closure."""

import base64
import contextvars
import fcntl
import hashlib
import contextlib
from datetime import datetime, timedelta, timezone
import io
import importlib.util
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from argparse import Namespace

from . import active_pm_inbox, ci_failure_overlap, ci_profile, github_events, review_dispatch, review_repair
from . import github_identity, review_result, sensitive_paths, task_completion
from . import lineage_counts, mac_full_due, mac_full_suite, repair_policy, review_transcript
from . import remote_test, selfdev_test_backend, start_failure, task_submission_cli
from . import pinned_tests, read_scope_advice
from . import review_classify
from . import guidance_refresh
from . import main_incident_graph
from . import merge_import_gate
from . import test_profile, test_place_selection
from .test_profile import TestProfile
from .test_layout import default_layout as _default_test_layout
from . import dispute_arbiter
from . import formal_review_setting
from .ai_github_exec import AiIdentityError, verified_ai_env
from .errors import LLMToolError
from .project_github_user import (PROJECT_GITHUB_IDENTITY_MISMATCH,
                                  PROJECT_IDENTITY_UNVERIFIED)
from .resource_locator import ResourceLocatorError, locate_resource, script_candidate_dirs
from .task_store import (TASK_ID, TaskStore, _json_bytes, external_action_refusal, valid_merged_into,
                         SSH_REMOTE_TEST, completion_source)

# PR #1794 v91 F1 (I4 allowlist): the merge refusal for each lineage refusal.
_MERGE_LINEAGE_CODES = {'TASK_LINEAGE_PENDING': 'TASK_LINEAGE_PENDING',
                        'TASK_LINEAGE_PARKED': 'MERGE_ROOT_PARKED',
                        'TASK_LINEAGE_ENDED': 'MERGE_LINEAGE_ENDED',
                        'TASK_LINEAGE_UNKNOWN': 'MERGE_LINEAGE_UNKNOWN'}

class _PublishRefusal(Exception):
    def __init__(self, code, operation=None, *, message=None, details=None):
        super().__init__(code)
        self.code = code
        # Set only for a refusal after this publish's own gh pr create (#1139).
        self.operation = operation
        # #2602: a bounded explanation and structured fields for the PM.
        self.message = message
        self.details = details


_ACTIVITY_MARKER = '<!-- activity: type=task actor=PM target=PR status=TRACKING -->'
_PR_URL = re.compile(
    r'https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100})'
    r'/pull/([1-9][0-9]{0,6})')
_HEX40 = re.compile(r'[0-9a-f]{40}')


_REMOTE_GIT_COMMANDS = frozenset(('push', 'fetch', 'pull', 'ls-remote', 'clone'))
_PUSH_IDENTITY_MARKER = b'llmtool: GITHUB_AI_IDENTITY_REFUSED'


def _publish_run_git(root, args):
    cmd = ['git', '-c', 'core.hooksPath=/dev/null',
           '-c', 'core.fsmonitor=false', *args]
    if args and args[0] in _REMOTE_GIT_COMMANDS:
        try:
            env = verified_ai_env()
        except AiIdentityError as exc:
            print(f'llmtool: GITHUB_AI_IDENTITY_REFUSED {exc.code}', file=sys.stderr)
            # #3318: a push refused for identity carries a fixed marker (never the
            # exception text) so _publish_push_cause reports AUTHENTICATION.
            marker = _PUSH_IDENTITY_MARKER if args[0] == 'push' else b''
            return subprocess.CompletedProcess(cmd, 2, stdout=b'', stderr=marker)
        # #3318: only a push keeps its stderr, and only so _publish_push_cause can
        # match fixed patterns. The text stays in this result object: it is never
        # stored, printed or reported.
        return subprocess.run(cmd, cwd=root, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE if args[0] == 'push' else subprocess.DEVNULL,
                              check=False, timeout=30, env=env)
    return subprocess.run(cmd, cwd=root, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=False, timeout=30)


def _publish_run_gh(root, args):
    cmd = ['gh', *args]
    try:
        env = verified_ai_env()
    except AiIdentityError as exc:
        print(f'llmtool: GITHUB_AI_IDENTITY_REFUSED {exc.code}', file=sys.stderr)
        return subprocess.CompletedProcess(cmd, 2, stdout=b'', stderr=b'')
    return subprocess.run(cmd, cwd=root, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=False, timeout=30, env=env)


def _publish_pause(seconds):
    time.sleep(seconds)


def _publish_output(result):
    if type(getattr(result, 'stdout', None)) is bytes:
        try:
            return result.stdout.decode('utf-8')
        except UnicodeDecodeError:
            raise _PublishRefusal('PUBLISH_COMMAND_FAILED') from None
    if type(getattr(result, 'stdout', None)) is str:
        return result.stdout
    raise _PublishRefusal('PUBLISH_COMMAND_FAILED')


# #3318: the closed list of push-failure cause categories. Each word maps to one
# fixed next-step hint; only the word leaves _publish_push_cause.
_PUSH_CAUSE_HINTS = {
    'NON_FAST_FORWARD': (
        'the remote branch holds commits this D6 does not. If the remote head is a '
        'clean trusted-main merge, run llmtool task advance again and the #3284 adopt '
        'path fast-forwards the D6; otherwise run llmtool task update-branch.'),
    'REMOTE_REJECTED': (
        'the remote or a server hook rejected the push (for example a protected '
        'branch or a hook). Check the branch rules and hooks, then run llmtool task '
        'advance again.'),
    'AUTHENTICATION': (
        'the push was refused for credentials or permission. Check the AI GitHub '
        'identity and its write access to the repository, then run llmtool task '
        'advance again.'),
    'NETWORK_OR_TIMEOUT': (
        'the remote was unreachable or the push timed out. Check the network, then '
        'run llmtool task advance again.'),
    'RUNNER_EXCEPTION': (
        'the git runner raised before git gave an exit status. Check that git runs '
        'in the D6, then run llmtool task advance again.'),
    'OTHER': (
        'the push failed for a reason not in the fixed list. Run llmtool task '
        'advance again; if it fails the same way, report the Task to the PM for '
        'diagnosis.'),
}

# Checked in this order; the first group with a match wins. Lower-case substrings
# of git's own stderr.
_PUSH_STDERR_PATTERNS = (
    ('NON_FAST_FORWARD', ('non-fast-forward', 'fetch first',
                          'tip of your current branch is behind')),
    ('AUTHENTICATION', ('authentication failed', 'could not read username',
                        'could not read password', 'terminal prompts disabled',
                        'permission denied', 'invalid credentials', 'bad credentials',
                        'write access to repository not granted',
                        'returned error: 401', 'returned error: 403',
                        'github_ai_identity_refused')),
    ('REMOTE_REJECTED', ('[remote rejected]', 'hook declined', 'pre-receive',
                         'update hook', 'protected branch', 'gh006', 'gh013')),
    ('NETWORK_OR_TIMEOUT', ('could not resolve host', 'timed out', 'connection refused',
                            'connection reset', 'network is unreachable',
                            'could not connect', 'unable to access', 'early eof',
                            'hung up unexpectedly', 'ssl connect', 'ssl_', 'ssl certificate')),
)
_PUSH_STDERR_MAX = 65536

# #3318 follow-up: for REMOTE_REJECTED only, one more word from this closed list
# names which kind of reason the remote stated. Checked in this order; the first
# group with a match wins (push protection before rules, because GitHub reports a
# push-protection block as a repository rule violation; rules before hooks,
# because a protected branch is reported as "protected branch hook declined";
# a stated internal error before hooks, because the remote can add the generic
# "pre-receive hook declined" suffix to an internal error). A stated reason
# that fits none is OTHER_REASON. Only the word leaves _publish_push_reason.
_PUSH_REASONS = ('LOCK_OR_UPDATE', 'RULE_OR_PROTECTED_BRANCH', 'PUSH_PROTECTION',
                 'HOOK_DECLINED', 'REMOTE_INTERNAL_ERROR', 'OTHER_REASON')
_PUSH_REASON_PATTERNS = (
    ('PUSH_PROTECTION', ('push protection', 'push cannot contain secrets',
                         'secret scanning')),
    ('RULE_OR_PROTECTED_BRANCH', ('protected branch', 'repository rule',
                                  'rule violation', 'branch protection',
                                  'gh006', 'gh013')),
    ('LOCK_OR_UPDATE', ('cannot lock ref', 'unable to lock', 'failed to lock',
                        'failed to update ref', 'unable to update ref',
                        'failed to update', 'incorrect old value',
                        'reference already exists')),
    ('REMOTE_INTERNAL_ERROR', ('internal server error', 'internal error',
                               'unpacker error', 'unpack failed',
                               'fatal error in commit_refs')),
    ('HOOK_DECLINED', ('hook declined', 'pre-receive', 'update hook')),
)
# A passing condition on the remote: the same push can succeed when run again.
# Every other reason keeps the REMOTE_REJECTED hint in _PUSH_CAUSE_HINTS.
_PUSH_REASON_HINTS = {
    'LOCK_OR_UPDATE': (
        'the remote refused for a passing condition: it could not lock or update '
        'the branch reference, for example while another push held it. Run llmtool '
        'task advance again.'),
    'REMOTE_INTERNAL_ERROR': (
        'the remote refused for a passing condition: it reported an internal '
        'error. Run llmtool task advance again.'),
}


def _publish_push_text(result):
    """Return the bounded lower-case push stderr, or None; never stored."""
    raw = getattr(result, 'stderr', None)
    if type(raw) is bytes:
        text = raw[:_PUSH_STDERR_MAX].decode('utf-8', errors='replace')
    elif type(raw) is str:
        text = raw[:_PUSH_STDERR_MAX]
    else:
        return None
    return text.lower()


def _publish_push_reason(result):
    """Return one fixed reason word for a REMOTE_REJECTED push; never any text."""
    text = _publish_push_text(result)
    if text is None:
        return 'OTHER_REASON'
    for reason, needles in _PUSH_REASON_PATTERNS:
        if any(needle in text for needle in needles):
            return reason
    return 'OTHER_REASON'


def _publish_push_cause(result=None, exc=None):
    """Return one fixed cause word for a failed push; never any stderr text.

    exc is a runner exception: a timeout is NETWORK_OR_TIMEOUT, any other
    exception RUNNER_EXCEPTION. For a non-zero exit, fixed patterns are matched
    on the bounded git stderr; no match is OTHER. The text is read and dropped.
    """
    if exc is not None:
        if isinstance(exc, (subprocess.TimeoutExpired, TimeoutError)):
            return 'NETWORK_OR_TIMEOUT'
        return 'RUNNER_EXCEPTION'
    text = _publish_push_text(result)
    if text is None:
        return 'OTHER'
    for cause, needles in _PUSH_STDERR_PATTERNS:
        if any(needle in text for needle in needles):
            return cause
    return 'OTHER'


def _publish_push_refusal(code, cause, reason=None):
    """Build the push refusal; only REMOTE_REJECTED carries a reason word.

    A reason given for another cause is dropped; a reason not in the closed list
    becomes OTHER_REASON, so only listed words ever reach the refusal.
    """
    if cause != 'REMOTE_REJECTED' or reason is None:
        return _PublishRefusal(
            code,
            message=f'{code}: cause {cause}. Next step: {_PUSH_CAUSE_HINTS[cause]}',
            details={'push_cause': cause})
    if reason not in _PUSH_REASONS:
        reason = 'OTHER_REASON'
    hint = _PUSH_REASON_HINTS.get(reason, _PUSH_CAUSE_HINTS[cause])
    return _PublishRefusal(
        code,
        message=f'{code}: cause {cause}, reason {reason}. Next step: {hint}',
        details={'push_cause': cause, 'push_reason': reason})


def _publish_command(runner, root, args, *, code='PUBLISH_COMMAND_FAILED', cause=False,
                     tested_head=None):
    """Run one publish command; a refusal carries its code only.

    cause=True (#3318) also adds the fixed cause word and its next-step hint;
    for REMOTE_REJECTED it adds one fixed reason word as well.
    """
    try:
        result = (runner(root, args) if tested_head is None else
                  runner(root, args, tested_head=tested_head))
    except Exception as exc:
        from .project_git_runner import ProjectGitError
        project_git_code = None
        if (isinstance(exc, ProjectGitError) and type(exc.code) is str and
                re.fullmatch(r'[A-Z][A-Z0-9_]*', exc.code)):
            project_git_code = exc.code
        if tested_head is not None and project_git_code is not None:
            if project_git_code == 'PUBLISH_HEAD_MOVED':
                raise _PublishRefusal(project_git_code,
                                      details={'head': tested_head}) from None
            if project_git_code == 'PROJECT_GIT_PUSH_FAILED':
                word = getattr(exc, 'cause', None)
                if isinstance(word, str) and word in _PUSH_CAUSE_HINTS:
                    raise _publish_push_refusal(
                        code, word, getattr(exc, 'reason', None)) from None
        if cause:
            refusal = _publish_push_refusal(code, _publish_push_cause(exc=exc))
            if project_git_code is not None:
                refusal.details = dict(refusal.details or {},
                                       project_git_code=project_git_code)
            raise refusal from None
        if project_git_code is not None:
            raise _PublishRefusal(code, details={
                'project_git_code': project_git_code}) from None
        raise _PublishRefusal(code) from None
    if getattr(result, 'returncode', 1) != 0:
        if cause:
            word = _publish_push_cause(result=result)
            reason = _publish_push_reason(result) if word == 'REMOTE_REJECTED' else None
            raise _publish_push_refusal(code, word, reason)
        raise _PublishRefusal(code)
    return _publish_output(result)


def _publication_text(record, executor_task, branch):
    """Build publication title/body from the screened PM intake when readable."""
    task_id = record.get('task_id') if type(record) is dict else None
    old_title = f'llmtool Task {task_id}'
    old_body = f'Automated publication for llmtool Task {task_id}.'
    response = record.get('response') if type(record) is dict else None
    assignment = record.get('pm_assignment') if type(record) is dict else None
    summary = None
    try:
        response = json.loads(response)
        if type(response) is dict and type(response.get('summary')) is str:
            summary = response['summary'].strip()
    except (TypeError, ValueError):
        pass
    collapsed = re.sub(r'\s+', ' ', summary).strip() if summary else ''
    title = collapsed[:120].strip() if collapsed else old_title
    if not title:
        title = old_title
    if not summary:
        return title, old_body

    try:
        if type(assignment) is not dict:
            return title, old_body
        goal = assignment.get('goal')
        acceptance = assignment.get('acceptance')
        if (type(goal) is not str or not goal.strip() or type(acceptance) is not list or
                any(type(item) is not str or not item.strip() for item in acceptance) or
                type(task_id) is not str or type(executor_task) is not str or
                type(branch) is not str):
            return title, old_body
        body = '\n'.join([
            summary, '', goal.strip(), '', 'Acceptance:',
            *[f'- {item.strip()}' for item in acceptance], '',
            f'Task ID: {task_id}', f'D6 executor: {executor_task}',
            f'Branch: {branch}',
        ])
        return title, body
    except (TypeError, ValueError, IndexError):
        return title, old_body


def _find_published_pr(gh_runner, root, branch, expected_head):
    """Find one PR for an exact published D6 head, without changing GitHub."""
    try:
        output = _publish_command(gh_runner, root,
            ['pr', 'list', '--head', branch, '--state', 'all',
             '--json', 'number,headRefOid'], code='PUBLISH_GITHUB_FAILED')
        pulls = json.loads(output)
    except Exception:
        return None
    if type(pulls) is not list:
        return None
    matches = [pull for pull in pulls if type(pull) is dict and
               pull.get('headRefOid') == expected_head]
    if len(matches) != 1:
        return None
    number = matches[0].get('number')
    return number if type(number) is int and number > 0 else None


def _require_published_head(git_runner, root, branch, head):
    """Refuse a PR unless the candidate head is still the local and pushed tip."""
    local = _publish_command(git_runner, root, ['rev-parse', '--verify', 'HEAD']).strip()
    remote = _publish_command(git_runner, root,
        ['ls-remote', '--heads', 'origin', f'refs/heads/{branch}']).split()
    if local != head or not remote or remote[0] != head:
        raise _PublishRefusal('PUBLISH_HEAD_MOVED')


def _read_open_prs(gh_runner, root, branch):
    output = _publish_command(gh_runner, root,
        ['pr', 'list', '--head', branch, '--state', 'open',
         '--json', 'number,headRefOid'], code='PUBLISH_GITHUB_FAILED')
    try:
        return json.loads(output)
    except (ValueError, TypeError):
        raise _PublishRefusal('PUBLISH_GITHUB_FAILED') from None


def _gh_succeeded(gh_runner, root, args):
    try:
        return getattr(gh_runner(root, args), 'returncode', 1) == 0
    except Exception:
        return False


def _creation_evidence(output):
    """Return (url, repository, number) from gh pr create's last non-empty line."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    match = _PR_URL.fullmatch(lines[-1]) if lines else None
    if match is None:
        return None
    return match.group(0), match.group(1), int(match.group(2))


def _listed_pr(pulls, created):
    """Return (number, head) for the PR this call follows in one listing.

    With creation evidence only the created number is followed; it may be
    absent (number None). Without it, the listing's first PR is read as today.
    """
    if type(pulls) is not list or not pulls:
        raise _PublishRefusal('PUBLISH_GITHUB_FAILED')
    if created is None:
        pull = pulls[0]
    else:
        pull = next((item for item in pulls if type(item) is dict and
                     type(item.get('number')) is int and
                     item['number'] == created[2]), None)
        if pull is None:
            return None, None
    number = pull.get('number') if type(pull) is dict else None
    head = pull.get('headRefOid') if type(pull) is dict else None
    if type(number) is not int or number < 1 or type(head) is not str:
        raise _PublishRefusal('PUBLISH_GITHUB_FAILED')
    return number, head


def _gh_json_value(gh_runner, root, args, key):
    try:
        value = json.loads(_publish_command(gh_runner, root, args,
                                            code='PUBLISH_GITHUB_FAILED'))
    except Exception:
        return None
    value = value.get(key) if type(value) is dict else None
    return value if type(value) is str and value else None


def _recheck_created_pr(gh_runner, root, branch, created, title, body):
    """Read the created PR once; return (recheck, observed head or None)."""
    _, repository, number = created
    try:
        view = json.loads(_publish_command(gh_runner, root,
            ['pr', 'view', str(number), '--repo', repository, '--json',
             'number,url,headRefName,headRefOid,isCrossRepository,state,author,title,body'],
            code='PUBLISH_GITHUB_FAILED'))
    except Exception:
        return 'FAIL:view', None
    if type(view) is not dict:
        return 'FAIL:view', None
    observed = view.get('headRefOid')
    observed = observed if type(observed) is str and _HEX40.fullmatch(observed) else None
    url = view.get('url')
    match = _PR_URL.fullmatch(url) if type(url) is str else None
    author = view.get('author')
    login = author.get('login') if type(author) is dict else None
    if type(view.get('number')) is not int or view['number'] != number:
        return 'FAIL:number', observed
    if match is None or match.group(1) != repository or int(match.group(2)) != number:
        return 'FAIL:url', observed
    if _gh_json_value(gh_runner, root, ['repo', 'view', '--json', 'nameWithOwner'],
                      'nameWithOwner') != repository:
        return 'FAIL:nameWithOwner', observed
    if view.get('headRefName') != branch:
        return 'FAIL:headRefName', observed
    if view.get('isCrossRepository') is not False:
        return 'FAIL:isCrossRepository', observed
    if view.get('state') != 'OPEN':
        return 'FAIL:state', observed
    if (type(login) is not str or not login or
            _gh_json_value(gh_runner, root, ['api', 'user'], 'login') != login):
        return 'FAIL:author', observed
    if view.get('title') != title:
        return 'FAIL:title', observed
    if view.get('body') != body:
        return 'FAIL:body', observed
    if observed is None:
        return 'FAIL:headRefOid', observed
    return 'PASS', observed


def _publish_created_pr(gh_runner, root, branch, task_id, expected_head, title, body):
    """Open one PR; only a verified PR this call created may be closed (#1139)."""
    try:
        result = gh_runner(root, ['pr', 'create', '--head', branch,
                                  '--base', 'main', '--title', title, '--body', body])
    except Exception:
        raise _PublishRefusal('PUBLISH_GITHUB_FAILED') from None
    if getattr(result, 'returncode', 1) != 0:
        raise _PublishRefusal('PUBLISH_GITHUB_FAILED')
    try:
        created = _creation_evidence(_publish_output(result))
    except _PublishRefusal:
        created = None
    operation = {
        'task_id': task_id if type(task_id) is str else None,
        'repository': created[1] if created else None,
        'branch': branch, 'pr': created[2] if created else None,
        'creation_url': created[0] if created else None,
        'expected_head': expected_head, 'observed_head': None,
        'recheck': 'FAIL:creation_url' if created is None else 'FAIL:list',
        'close_attempted': False, 'record_comment': 'NOT_POSTED',
        'outcome': 'NOT_VERIFIED_NOT_CLOSED',
        'next_action': 'inspect the branch PRs; this publish closed nothing',
    }
    for attempt in range(4):
        if attempt:
            _publish_pause(2)
        try:
            number, head = _listed_pr(_read_open_prs(gh_runner, root, branch), created)
        except _PublishRefusal as exc:
            operation['recheck'] = 'FAIL:list'
            raise _PublishRefusal(exc.code, operation) from None
        if head is not None:
            operation['observed_head'] = head if _HEX40.fullmatch(head) else None
        if head == expected_head:
            return number
    if created is None:
        # No creation evidence: nothing may be closed, so refuse as today.
        operation['recheck'] = 'FAIL:creation_url'
        raise _PublishRefusal('PUBLISH_GITHUB_FAILED', operation)
    _, repository, number = created
    recheck, observed = _recheck_created_pr(gh_runner, root, branch, created, title, body)
    operation['recheck'] = recheck
    if observed is not None:
        operation['observed_head'] = observed
    if recheck == 'PASS' and observed == expected_head:
        return number
    if recheck != 'PASS':
        operation.update(outcome='LEFT_OPEN', next_action=(
            f'inspect PR #{number}; it is still open and a later publish treats it as existing'))
        raise _PublishRefusal('PUBLISH_MOVED_PR_OPEN', operation)
    operation['close_attempted'] = True
    try:
        # PR #1789 codex-reviewer v1 F1 (I4): the recovery close is an external
        # mutation; under advance the runner re-checks the Task right before it.
        closed = _gh_succeeded(gh_runner, root,
                               ['pr', 'close', str(number), '--repo', repository])
    except _ExternalActionRefused as refused:
        # The Task's lineage is no longer absent or OPEN (PENDING, PARKED, ended or
        # unknown; PR #1794 I4 allowlist): leave the PR open, post
        # nothing more, and return the refusal with this call's operation record.
        operation.update(close_attempted=False, outcome='CLOSE_REFUSED_LEFT_OPEN',
                         next_action=(f'inspect PR #{number}; it is still open because the '
                                      f'Task took no further external action ({refused.code})'))
        raise _PublishRefusal(refused.code, operation) from None
    if closed:
        code = 'PUBLISH_HEAD_MOVED'
        operation.update(outcome='CLOSED', next_action=(
            'publish again; the branch stays pushed and a later publish may open a new PR'))
    else:
        code = 'PUBLISH_MOVED_PR_OPEN'
        operation.update(outcome='CLOSE_FAILED_LEFT_OPEN', next_action=(
            f'inspect PR #{number}; it is still open and a later publish treats it as existing'))
    posted = dict(operation, record_comment='POSTED')
    record = _ACTIVITY_MARKER + '\n' + json.dumps(posted, sort_keys=True,
                                                  separators=(',', ':'))
    operation['record_comment'] = ('POSTED' if _gh_succeeded(gh_runner, root,
        ['pr', 'comment', str(number), '--repo', repository, '--body', record])
        else 'FAILED')
    raise _PublishRefusal(code, operation)


def _publish_pr(gh_runner, root, branch, task_id, expected_head, title, body, *, bound_pr=None):
    pulls = _read_open_prs(gh_runner, root, branch)
    if type(pulls) is not list:
        raise _PublishRefusal('PUBLISH_GITHUB_FAILED')
    if not pulls:
        if bound_pr is not None:
            raise _PublishRefusal('PUBLISH_BOUND_PR_UNAVAILABLE')
        return _publish_created_pr(gh_runner, root, branch, task_id, expected_head,
                                   title, body)
    # A PR open before this call is never closed; a head mismatch refuses.
    for attempt in range(4):
        if type(pulls) is not list or len(pulls) != 1:
            raise _PublishRefusal('PUBLISH_GITHUB_FAILED')
        pull = pulls[0]
        number = pull.get('number') if type(pull) is dict else None
        head = pull.get('headRefOid') if type(pull) is dict else None
        if type(number) is not int or number < 1 or type(head) is not str:
            raise _PublishRefusal('PUBLISH_GITHUB_FAILED')
        if bound_pr is not None and number != bound_pr:
            raise _PublishRefusal('PUBLISH_BOUND_PR_MISMATCH')
        if head == expected_head:
            return number
        if attempt == 3:
            raise _PublishRefusal('PUBLISH_GITHUB_FAILED')
        _publish_pause(2)
        output = _publish_command(gh_runner, root,
            ['pr', 'list', '--head', branch, '--state', 'open',
             '--json', 'number,headRefOid'], code='PUBLISH_GITHUB_FAILED')
        try:
            pulls = json.loads(output)
        except (ValueError, TypeError):
            raise _PublishRefusal('PUBLISH_GITHUB_FAILED') from None


def _merge_refusal(code):
    return {'step': 'MERGE_REFUSED', 'codes': [code], 'result': None}


def _has_pr_label(pr, label):
    labels = pr.get('labels', []) if type(pr) is dict else None
    if type(labels) is not list:
        return None
    for item in labels:
        name = item.get('name') if type(item) is dict else item
        if type(name) is not str:
            return None
        if name == label:
            return True
    return False


def _owner_acceptance_required(files):
    if type(files) is not list:
        return True
    has_tui_test = False
    has_non_tui_test = False
    for item in files:
        if type(item) is not dict:
            return True
        path = item.get('filename')
        if type(path) is not str:
            return True
        if 'previous_filename' in item:
            prev = item['previous_filename']
            if type(prev) is not str:
                return True
        else:
            prev = None
        # Owner O3 (#1943): TUI test files alone need no Owner acceptance; product TUI code does.
        if (re.fullmatch(r'tools/llmtool/llmtool/chat_tui[^/]*\.py', path) or
                re.fullmatch(r'tools/llmtool/llmtool/tui_[^/]*\.py', path) or
                path == 'tools/llmtool/tests/tui_pty_driver.py'):
            return True
        if prev is not None and (
                re.fullmatch(r'tools/llmtool/llmtool/chat_tui[^/]*\.py', prev) or
                re.fullmatch(r'tools/llmtool/llmtool/tui_[^/]*\.py', prev) or
                prev == 'tools/llmtool/tests/tui_pty_driver.py'):
            return True
        is_path_tui_test = bool(
            re.fullmatch(r'tools/llmtool/tests/test_chat_tui[^/]*', path) or
            re.fullmatch(r'tools/llmtool/tests/test_tui_[^/]*', path))
        if prev is not None:
            is_prev_tui_test = bool(
                re.fullmatch(r'tools/llmtool/tests/test_chat_tui[^/]*', prev) or
                re.fullmatch(r'tools/llmtool/tests/test_tui_[^/]*', prev))
            if is_path_tui_test or is_prev_tui_test:
                has_tui_test = True
            if not (is_path_tui_test and is_prev_tui_test):
                has_non_tui_test = True
        else:
            if is_path_tui_test:
                has_tui_test = True
            else:
                has_non_tui_test = True
    if has_tui_test and has_non_tui_test:
        return True
    return False


# Mac workflow pull_request paths (#1518); a test pins them to the yml file.
MAC_CI_PR_PATHS = (
    'tools/llmtool/**', '!tools/llmtool/*.md', 'scripts/llmtool_monitor.py',
    'scripts/test_llmtool_monitor.py', 'scripts/test_llmtool_monitor_github_reads.py',
    '.github/workflows/llmtool-mac-ci.yml', 'tools/mac-runner/**', 'tools/safe-git/**')


def _mac_ci_runs(paths):
    def hit(path):
        last = False
        for pat in MAC_CI_PR_PATHS:
            rx = re.escape(pat.lstrip('!')).replace(re.escape('**'), '.*')
            rx = rx.replace(re.escape('*'), '[^/]*')
            last = (not pat.startswith('!')) if re.fullmatch(rx, path) else last
        return last
    return any(hit(path) for path in paths)


# #1502 WP-G gate 1: GitHub lists a PR's files 100 per page and at most 3000
# in total. Every page is read; a short page ends the list. A full last page
# (3000 files) cannot prove the list is complete, so the gate fails closed with
# PR_FILES_TOO_MANY instead of treating a partial list as the whole PR.
_PR_FILES_PER_PAGE = 100
_PR_FILES_MAX_PAGES = 30
PR_FILES_TOO_MANY = 'PR_FILES_TOO_MANY'
_PR_FILES_UNAVAILABLE = 'PR_FILES_UNAVAILABLE'


def _pr_files(number, github_get):
    """Return (files, None) for every changed file, or (None, code).

    Page 1 keeps the historical read path; page N > 1 adds ``&page=N``. At
    most 30 reads, so it never loops. A read error or a malformed page gives
    PR_FILES_UNAVAILABLE; a full page 30 gives PR_FILES_TOO_MANY.
    """
    files = []
    for page in range(1, _PR_FILES_MAX_PAGES + 1):
        path = f'pulls/{number}/files?per_page={_PR_FILES_PER_PAGE}'
        if page > 1:
            path += f'&page={page}'
        try:
            batch = github_get(path)
        except Exception:
            return None, _PR_FILES_UNAVAILABLE
        if type(batch) is not list or len(batch) > _PR_FILES_PER_PAGE:
            return None, _PR_FILES_UNAVAILABLE
        files.extend(batch)
        if len(batch) < _PR_FILES_PER_PAGE:
            return files, None
    return None, PR_FILES_TOO_MANY


_ISSUE_COMMENTS_PER_PAGE = 100
_ISSUE_COMMENTS_UNAVAILABLE = 'ISSUE_COMMENTS_UNAVAILABLE'
_ISSUE_COMMENTS_TOO_MANY = 'ISSUE_COMMENTS_TOO_MANY'


def _issue_comments(number, github_get):
    """Return (comments, None) for every PR issue comment, or (None, code).

    #2199 F1 (PR #2623 advisory): same paging as _pr_files. Page 1 keeps the
    historical path; page N > 1 adds ``&page=N``; a short page ends the read.
    At most review_dispatch._VERDICT_COMMENT_PAGES reads (the bound the verdict
    poster already uses). A read error or malformed page gives
    ISSUE_COMMENTS_UNAVAILABLE; a full last page gives ISSUE_COMMENTS_TOO_MANY.
    """
    comments = []
    for page in range(1, review_dispatch._VERDICT_COMMENT_PAGES + 1):
        path = f'issues/{number}/comments?per_page={_ISSUE_COMMENTS_PER_PAGE}'
        if page > 1:
            path += f'&page={page}'
        try:
            batch = github_get(path)
        except Exception:
            return None, _ISSUE_COMMENTS_UNAVAILABLE
        if type(batch) is not list or len(batch) > _ISSUE_COMMENTS_PER_PAGE:
            return None, _ISSUE_COMMENTS_UNAVAILABLE
        comments.extend(batch)
        if len(batch) < _ISSUE_COMMENTS_PER_PAGE:
            return comments, None
    return None, _ISSUE_COMMENTS_TOO_MANY


# #1502 WP-G gate 2 (sec v93): llmtool-linux-ci.yml's 'changes' job sets four
# independent flags (code, docs, gateway, ai_loop) with linux_flags() from
# tools/llmtool/scripts/ci_path_classes.py, and each enabled flag runs its own
# check. The gates load that same classifier (never a local copy) and require
# the union of the checks: a code PR that also changes docs, the gateway or
# ai-loop still needs those checks. Never a check that cannot appear.
_CI_PATH_CLASSES = []
_UNSET = mac_full_due._UNSET
MERGE_CI_PROFILE_INVALID = 'MERGE_CI_PROFILE_INVALID'


def _resolve_ci_profile(profile=_UNSET):
    """Return a validated CiProfile with distinct check names, or raise ProfileError."""
    resolved = mac_full_due.resolve_profile() if profile is _UNSET else mac_full_due.resolve_profile(profile)
    checks = (
        resolved.linux_code_check,
        resolved.docs_check,
        resolved.gateway_check,
        resolved.ai_loop_check,
        resolved.macos_check,
    )
    if len(set(checks)) != len(checks):
        raise mac_full_due.ProfileError('ci_profile')
    return resolved


try:
    _DEFAULT_PROFILE = _resolve_ci_profile()
except Exception:
    _DEFAULT_PROFILE = None


def _default_ci_profile():
    """Return the cold-loaded default CiProfile, or resolve it on demand."""
    if _DEFAULT_PROFILE is not None:
        return _DEFAULT_PROFILE
    return _resolve_ci_profile()


if _DEFAULT_PROFILE is not None:
    _AI_LOOP_CHECK = _DEFAULT_PROFILE.ai_loop_check
    _GATEWAY_CHECK = _DEFAULT_PROFILE.gateway_check
    # In linux_flags() order: code, docs, gateway, ai_loop.
    _LINUX_FLAG_CHECKS = (
        _DEFAULT_PROFILE.linux_code_check,
        _DEFAULT_PROFILE.docs_check,
        _GATEWAY_CHECK,
        _AI_LOOP_CHECK,
    )
    _MAC_CHECK = _DEFAULT_PROFILE.macos_check


def __getattr__(name):
    if name in ('_AI_LOOP_CHECK', '_GATEWAY_CHECK', '_LINUX_FLAG_CHECKS', '_MAC_CHECK'):
        resolved = _resolve_ci_profile()
        values = {
            '_AI_LOOP_CHECK': resolved.ai_loop_check,
            '_GATEWAY_CHECK': resolved.gateway_check,
            '_LINUX_FLAG_CHECKS': (
                resolved.linux_code_check,
                resolved.docs_check,
                resolved.gateway_check,
                resolved.ai_loop_check,
            ),
            '_MAC_CHECK': resolved.macos_check,
        }
        return values[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _ci_path_classes():
    """The canonical CI path classifier module, loaded once from scripts/."""
    if not _CI_PATH_CLASSES:
        path = Path(__file__).resolve().parents[1] / 'scripts' / 'ci_path_classes.py'
        spec = importlib.util.spec_from_file_location('_llmtool_ci_path_classes', path)
        if spec is None or spec.loader is None:
            raise ImportError('ci_path_classes.py unavailable')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _CI_PATH_CLASSES.append(module)
    return _CI_PATH_CLASSES[0]


def _required_linux_checks(paths, old_paths=(), *, profile=_UNSET):
    """The exact-head Linux workflow check names a PR with these paths needs.

    CI diffs with --no-renames, so a rename's old path is classified exactly
    like a changed path: both sides of a rename add their checks. Returns
    None (fail closed) when the paths cannot be classified the way CI does.
    When ``profile`` is omitted, keep the legacy ``_LINUX_FLAG_CHECKS`` tuple
    for callers outside the merge gate (such as ``_review_ci_gate``).
    """
    if profile is _UNSET:
        if '_LINUX_FLAG_CHECKS' in globals():
            flag_checks = _LINUX_FLAG_CHECKS
        else:
            resolved = _default_ci_profile()
            flag_checks = (
                resolved.linux_code_check,
                resolved.docs_check,
                resolved.gateway_check,
                resolved.ai_loop_check,
            )
    else:
        resolved = _resolve_ci_profile(profile)
        flag_checks = (
            resolved.linux_code_check,
            resolved.docs_check,
            resolved.gateway_check,
            resolved.ai_loop_check,
        )
    if not paths:
        return [flag_checks[0]]
    names = list(paths) + list(old_paths)
    if any(type(name) is not str or '\0' in name for name in names):
        return None
    try:
        data = b''.join(name.encode('utf-8', 'surrogateescape') + b'\0' for name in names)
        flags = _ci_path_classes().linux_flags(data)
    except Exception:
        return None
    if type(flags) is not tuple or len(flags) != len(flag_checks):
        return None
    required = [name for flag, name in zip(flags, flag_checks) if flag is True]
    return required or None


def _merge_required_checks(files, resolved):
    """Return (required check names, whether macOS is required), or None in doubt."""
    paths = [item.get('filename') for item in files if type(item) is dict]
    if len(paths) != len(files) or any(type(path) is not str for path in paths):
        return None
    old_paths = [item.get('previous_filename') for item in files
                 if item.get('previous_filename') is not None]
    if any(type(path) is not str for path in old_paths):
        return None
    required_checks = _required_linux_checks(paths, old_paths, profile=resolved)
    if required_checks is None:
        return None
    docs_only = required_checks == [resolved.docs_check]
    requires_macos = not docs_only and _mac_ci_runs(paths + old_paths)
    if requires_macos:
        required_checks.append(resolved.macos_check)
    return required_checks, requires_macos


def _check_run_suite(item):
    """The check suite id of one check run, or None when it is not given."""
    suite = item.get('check_suite')
    suite_id = suite.get('id') if type(suite) is dict else None
    return suite_id if type(suite_id) is int and suite_id > 0 else None


def _unfilled_name_parts(name):
    """The fixed texts around each ``${{ }}`` of a check name, or None.

    None means no unfilled expression, or a name that cannot be compared: a
    broken expression, or no letter or digit outside the expressions.
    """
    parts = re.split(r'\$\{\{.*?\}\}', name)
    if (len(parts) < 2 or any('${{' in part or '}}' in part for part in parts) or
            not any(char.isalnum() for part in parts for char in part)):
        return None
    return parts


def _fits_unfilled_name(parts, name):
    """True when name is parts with at least one character in each gap.

    A plain scan, not a regex: a PR chooses its own job names, and many
    expressions in one name would make a regex backtrack without bound.
    """
    if not name.startswith(parts[0]):
        return False
    end = len(parts[0])
    for part in parts[1:-1]:
        start = name.find(part, end + 1)
        if start < 0:
            return False
        end = start + len(part)
    return name.endswith(parts[-1]) and len(name) - len(parts[-1]) > end


def _cancelled_matrix_ran_green(item, check_runs, head, required_checks):
    """True when a newer suite proves the matrix of this cancelled check green.

    A run cancelled before its matrix is made leaves one cancelled check whose
    name keeps the ``${{ }}`` text, so no later run repeats that name. One single
    newer suite must hold a filled name that fits, only completed successes
    among the names that fit, and a success of a check this PR requires. Any
    doubt gives False.
    """
    if any(type(run) is not dict or type(run.get('name')) is not str or
           run.get('head_sha') != head for run in check_runs):
        return False
    if (type(item.get('id')) is not int or item.get('status') != 'completed' or
            item.get('conclusion') != 'cancelled'):
        return False
    parts = _unfilled_name_parts(item['name'])
    cancelled_suite = _check_run_suite(item)
    if parts is None or cancelled_suite is None:
        return False
    fitting, required_green = {}, set()
    for run in check_runs:
        suite = _check_run_suite(run)
        green = run.get('status') == 'completed' and run.get('conclusion') == 'success'
        if _fits_unfilled_name(parts, run['name']):
            if suite is None:
                return False  # It could belong to any suite.
            fitting.setdefault(suite, []).append(green and '${{' not in run['name'])
        if green and suite is not None and run['name'] in required_checks:
            required_green.add(suite)
    return any(suite > cancelled_suite and suite in required_green and all(greens)
               for suite, greens in fitting.items())


def _merge_checks(record, number, head, pr, github_get, *, allow_missing_macos=False,
                  owner_acceptance=None, acceptance_out=None, skip_owner_acceptance=False,
                  profile=_UNSET):
    """Check every exact-head merge gate; return None or one refusal code.

    acceptance_out, when given, is a dict that gets the carried-acceptance
    evidence on a carry pass (#1237). Without it carry mode never runs.
    """
    try:
        resolved = _resolve_ci_profile(profile)
    except mac_full_due.ProfileError:
        return MERGE_CI_PROFILE_INVALID
    try:
        checks = github_get(f'commits/{head}/check-runs?per_page=100')
    except Exception:
        return 'MERGE_CHECKS_UNAVAILABLE'
    files, files_code = _pr_files(number, github_get)
    if files_code == PR_FILES_TOO_MANY:
        return 'MERGE_PR_FILES_TOO_MANY'
    if (files_code is not None or type(checks) is not dict or
            type(checks.get('check_runs')) is not list or
            type(checks.get('total_count')) is not int or
            checks['total_count'] != len(checks['check_runs']) or
            len(checks['check_runs']) > 100):
        return 'MERGE_CHECKS_UNAVAILABLE'
    check_runs = checks['check_runs']
    if not check_runs:
        return 'MERGE_CHECKS_MISSING'
    superseded = {}
    cancelled_superseded = {}
    for item in check_runs:
        if (type(item) is dict and type(item.get('id')) is int and type(item.get('name')) is str and
                item.get('head_sha') == head and item.get('status') == 'completed'):
            if item.get('conclusion') == 'success':
                superseded[item['name']] = max(item['id'], superseded.get(item['name'], 0))
            if item.get('conclusion') in ('success', 'skipped'):
                cancelled_superseded[item['name']] = max(
                    item['id'], cancelled_superseded.get(item['name'], 0))
    # #2734: a cancelled run is also excused by a newer SUCCESS or SKIPPED run of the
    # same exact-head check name. Every other run is excused only by a newer SUCCESS
    # of the same check name (#1433).
    not_green = [
        item for item in check_runs
        if (type(item) is not dict or type(item.get('name')) is not str or
            item.get('head_sha') != head or
            (not (type(item.get('id')) is int and
                  (item['id'] < superseded.get(item.get('name'), 0) or
                   (item.get('conclusion') == 'cancelled' and
                    item['id'] < cancelled_superseded.get(item.get('name'), 0)))) and
             (item.get('status') != 'completed' or
              item.get('conclusion') not in ('success', 'skipped'))))]
    required = _merge_required_checks(files, resolved)
    # A cancelled check with an unfilled matrix name is also excused by a newer
    # suite that ran the same matrix green.
    if not_green and (required is None or not all(
            _cancelled_matrix_ran_green(item, check_runs, head, required[0])
            for item in not_green)):
        return 'MERGE_CHECKS_NOT_GREEN'
    if pr.get('state') not in (None, 'open') or pr.get('merged') is True:
        return 'MERGE_PR_NOT_OPEN'
    if type(pr.get('mergeable')) is not bool or pr.get('mergeable') is not True:
        return 'MERGE_PR_NOT_MERGEABLE'
    if required is None:
        return 'MERGE_CHECKS_UNAVAILABLE'
    required_checks, requires_macos = required
    names = {item['name'] for item in check_runs}
    missing_macos = requires_macos and resolved.macos_check not in names
    other_missing = any(name not in names for name in required_checks
                        if name != resolved.macos_check)
    if other_missing or (missing_macos and not allow_missing_macos):
        return 'MERGE_REQUIRED_CHECK_MISSING'
    # #1182: a skipped required check never counts as SUCCESS. Every run is
    # completed here, so a required name without a success run was skipped.
    # The macOS check keeps its own skipped and mac-ci rules below.
    if any(not any(item['name'] == name and item.get('conclusion') == 'success'
                   for item in check_runs)
           for name in required_checks if name != resolved.macos_check):
        return 'MERGE_REQUIRED_CHECK_SKIPPED'
    if owner_acceptance is not None:
        carry = {} if type(acceptance_out) is dict else None
        acceptance_code = _owner_acceptance_code(owner_acceptance, number, head, github_get,
                                                 carry_out=carry)
        if acceptance_code:
            return acceptance_code
        if carry:
            # The carry passed; record it with every exact-head H1 check run.
            acceptance_out['original'] = owner_acceptance
            acceptance_out.update(carry)
            acceptance_out['h1_checks'] = sorted(
                f"{item['name']}={item.get('conclusion')}" for item in check_runs)
    elif not skip_owner_acceptance and _owner_acceptance_required(files):
        return 'MERGE_OWNER_ACCEPTANCE_MANUAL'
    if requires_macos:
        mac_runs = [item for item in check_runs if item.get('name') == resolved.macos_check]
        # GitHub can retain the earlier skipped run after mac-ci starts a new
        # run on the same head. Any successful exact-head macOS run is enough;
        # failures and in-progress runs have already been refused above.
        macos_not_green = not any(item.get('conclusion') == 'success' for item in mac_runs)
        if macos_not_green and mac_runs:
            if allow_missing_macos:
                return 'MERGE_MACOS_CHECK_SKIPPED'
            return 'MERGE_MACOS_CHECK_REQUIRED'
    if missing_macos:
        return ('MERGE_MACOS_CHECK_MISSING' if allow_missing_macos else
                'MERGE_REQUIRED_CHECK_MISSING')
    return None


def _merge_main_gate(head, github_get, pr, main_out=None):
    """Owner decision #1317 (loose merge rule): a head behind main may merge
    when GitHub reports it mergeable; exact-head review and CI evidence stay
    required; any doubt fails closed.

    main_out, when a dict, gets main_sha (the main commit judged) only on the
    behind or diverged admit path (#3210)."""
    try:
        branch = github_get('branches/main')
        commit = branch.get('commit') if type(branch) is dict else None
        main_sha = commit.get('sha') if type(commit) is dict else None
        if type(main_sha) is not str or re.fullmatch(r'[0-9a-f]{40}', main_sha) is None:
            return 'MERGE_CHECKS_UNAVAILABLE', None
        # The GitHub read path admits compare only between two exact SHAs.
        compare = github_get(f'compare/{main_sha}...{head}')
    except Exception:
        return 'MERGE_CHECKS_UNAVAILABLE', None
    status = compare.get('status') if type(compare) is dict else None
    if status in ('ahead', 'identical'):
        return None, 0
    if status in ('behind', 'diverged'):
        # Owner decision #1317 (loose merge rule): a head behind main may merge
        # when GitHub reports it mergeable; exact-head review and CI evidence stay
        # required; any doubt fails closed.
        behind_by = compare.get('behind_by') if type(compare) is dict else None
        if type(behind_by) is not int or isinstance(behind_by, bool) or behind_by < 1:
            return 'MERGE_CHECKS_UNAVAILABLE', None
        mergeable_state = pr.get('mergeable_state') if type(pr) is dict else None
        if mergeable_state == 'dirty':
            return 'MERGE_PR_CONFLICT', None
        if type(mergeable_state) is not str or mergeable_state == 'unknown':
            return 'MERGE_MERGEABLE_UNKNOWN', None
        if mergeable_state in ('clean', 'behind', 'unstable', 'has_hooks'):
            if type(main_out) is dict:
                main_out['main_sha'] = main_sha
            return None, behind_by
        return 'MERGE_PR_NOT_MERGEABLE', None
    return 'MERGE_CHECKS_UNAVAILABLE', None


def _check_workflow_runs(paths):
    """PR path filters precede job selection, which treats unknown paths as code."""
    return _mac_ci_runs(paths) or any(
        path.endswith('.md') or path.startswith((
            'tools/llmtool/', 'tools/api-agent-gateway/', 'tools/ai-loop/',
            'scripts/', '.github/workflows/', '.claude/skills/', 'docs/', 'reports/'))
        for path in paths)


def _review_ci_gate(number, head, github_get, latest_out=None, read_out=None, *,
                    profile=_UNSET):
    """Require every required exact-head Linux workflow check to pass before review.

    latest_out, when a dict, gets the newest completed non-success run so a
    CI_FAILED result can be routed (#1502 WP-D D11). read_out, when a dict, gets
    whether the exact-head check-run read was usable, so the #2491 changed-test
    decision only follows a readable CI read. A PR whose file list cannot be
    read completely (more than GitHub's 3000-file limit) returns STOPPED with
    PR_FILES_TOO_MANY instead of waiting forever (#1502 WP-G).
    Without ``profile`` the legacy check names are kept; an explicit profile
    that does not validate refuses before any read (#2793 A13.0 slice 6).
    """
    if profile is not _UNSET:
        try:
            profile = _resolve_ci_profile(profile)
        except mac_full_due.ProfileError:
            return 'REFUSED', MERGE_CI_PROFILE_INVALID
    try:
        checks = github_get(f'commits/{head}/check-runs?per_page=100')
    except Exception:
        return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
    files, files_code = _pr_files(number, github_get)
    if files_code == PR_FILES_TOO_MANY:
        return 'STOPPED', PR_FILES_TOO_MANY
    checks_readable = (type(checks) is dict and
            type(checks.get('check_runs')) is list and
            type(checks.get('total_count')) is int and
            checks['total_count'] >= len(checks['check_runs']) and
            checks['total_count'] >= 0 and len(checks['check_runs']) <= 100)
    if read_out is not None:
        read_out['checks_readable'] = checks_readable
    if (files_code is not None or not checks_readable):
        return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
    paths, old_paths = [], []
    for item in files:
        path = item.get('filename') if type(item) is dict else None
        if type(path) is not str:
            return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
        paths.append(path)
        old = item.get('previous_filename')
        if old is not None:
            if type(old) is not str:
                return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
            old_paths.append(old)
    runs = checks['check_runs']
    if any(type(item) is not dict for item in runs):
        return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
    try:
        required_checks = _required_linux_checks(paths, old_paths, profile=profile)
    except mac_full_due.ProfileError:
        return 'REFUSED', MERGE_CI_PROFILE_INVALID
    if required_checks is None:
        return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
    # Any required Linux-workflow check failure routes to CI_FAILED; the Mac
    # check requires the post-PASS mac-ci label and stays merge-gated only.
    failed = None
    pending = False
    for required_name in required_checks:
        candidates = [item for item in runs if item.get('head_sha') == head and
                      item.get('name') == required_name]
        for item in candidates:
            if (type(item.get('id')) is not int or item['id'] < 1 or
                    type(item.get('status')) is not str):
                return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
        if not candidates:
            pending = True
            continue
        latest = max(candidates, key=lambda item: item['id'])
        if latest['status'] != 'completed':
            pending = True
            continue
        if type(latest.get('conclusion')) is not str:
            return 'WAITING_CI', 'LINUX_CI_UNAVAILABLE'
        # #2337: CI repair path handles any failed required check
        if latest['conclusion'] != 'success':
            failed = latest
            break
    if failed is not None:
        if type(latest_out) is dict:
            latest_out.update(failed)
        return 'CI_FAILED', 'LINUX_CI_FAILED'
    if pending:
        # An exact-head job from either workflow is stronger evidence than
        # the path filters, even when the required job has not appeared yet.
        if (paths and all(paths + old_paths) and _DEFAULT_PROFILE is not None and
                (profile is _UNSET or profile == _DEFAULT_PROFILE) and
                checks['total_count'] == len(runs) and
                not any(item.get('head_sha') == head and
                        item.get('name') in (*_LINUX_FLAG_CHECKS, _MAC_CHECK)
                        for item in runs) and
                not _check_workflow_runs(paths + old_paths)):
            return 'STOPPED', 'NO_REQUIRED_CHECK_CAN_RUN'
        return 'WAITING_CI', 'LINUX_CI_PENDING'
    return None, None


# These conclusions say the CI environment stopped the check: wait uncounted and
# never re-run CI. A Linux code check 'failure' may re-run failed jobs once per
# head before repair when ci_rerun_before_repair_max allows (#4045).
_CI_ENV_CONCLUSIONS = ('cancelled', 'startup_failure')
CI_RERUN_REQUESTED = 'CI_RERUN_REQUESTED'
CI_RERUN_ACCEPTED = 'CI_RERUN_ACCEPTED'
CI_RERUN_REFUSED = 'CI_RERUN_REFUSED'
CI_RERUN_PASSED = 'CI_RERUN_PASSED'
CI_RERUN_FAILED = 'CI_RERUN_FAILED'


def _ci_excerpt(run):
    """Bounded untrusted excerpt from the check run output."""
    from . import task_submission_cli
    output = run.get('output')
    parts = []
    if type(output) is dict:
        for key in ('title', 'summary', 'text'):
            value = output.get(key)
            if type(value) is str and value:
                parts.append(value)
    max_lines = min(repair_policy.ci_excerpt_max_lines(),
                    review_repair.CI_EXCERPT_MAX_LINES)
    lines = '\n'.join(parts).splitlines()[:max_lines]
    raw = '\n'.join(lines).encode('utf-8', errors='replace')
    excerpt = raw[:review_repair.CI_EXCERPT_MAX_BYTES].decode('utf-8', errors='ignore')
    if not excerpt.strip():
        return ''
    return task_submission_cli._screen_text(excerpt, review_repair.CI_EXCERPT_MAX_BYTES + 1024)


# #2761: GitHub Actions leaves a failed hosted check run's output empty, but the
# job log is available at repos/OWNER/REPO/actions/jobs/JOB_ID/logs. The log is
# read with the same GitHub credential environment as the other gh calls and
# only a bounded tail is kept; an unreadable or oversize log keeps today's
# unavailable packet.
_CI_JOB_LOG_TAIL_BYTES = 512 * 1024
_CI_JOB_LOG_HARD_CAP_BYTES = 4 * 1024 * 1024
# #2761: GitHub Actions logs carry ANSI terminal escape sequences, which the
# gh api read itself only prints with --allow-escape-sequences. Strip them
# before the tail bound, screening, excerpt and FAIL/ERROR parsing so no ESC
# byte reaches the excerpt or the packet.
_ANSI_ESCAPE_RE = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])')
# #2761: every Actions log line starts with an ISO timestamp and one space, for
# example '2026-11-25T21:05:43.6237590Z FAIL: test_alpha (test_alpha.Tests)'.
# Remove that one prefix after the ANSI strip, so the shared FAIL/ERROR regex
# still matches at a line start. Lines without the prefix are unchanged.
_ACTIONS_TIMESTAMP_RE = re.compile(
    r'(?m)^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z ')


def _ci_job_log_text(value):
    """Return the bounded last 512 KiB of one job log, or None."""
    if type(value) is bytes:
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            return None
    if type(value) is not str or not value.strip():
        return None
    value = _ANSI_ESCAPE_RE.sub('', value).replace('\x1b', '')
    value = _ACTIONS_TIMESTAMP_RE.sub('', value)
    try:
        raw = value.encode('utf-8')
    except UnicodeEncodeError:
        return None
    if len(raw) > _CI_JOB_LOG_HARD_CAP_BYTES:
        return None
    return raw[-_CI_JOB_LOG_TAIL_BYTES:].decode('utf-8', 'ignore')


def _fetch_ci_job_log(job_id):
    """Read one Actions job log through the existing GitHub credential path."""
    if type(job_id) is not int or isinstance(job_id, bool) or job_id < 1:
        return None
    try:
        slug = task_completion._trusted_slug()
    except Exception:
        return None
    if type(slug) is not str or re.fullmatch(
            r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', slug) is None:
        return None
    try:
        result = _publish_run_gh(os.getcwd(), [
            'api', '--allow-escape-sequences', '--method', 'GET',
            f'repos/{slug}/actions/jobs/{job_id}/logs'])
    except Exception:
        return None
    if getattr(result, 'returncode', 1) != 0:
        return None
    return _ci_job_log_text(getattr(result, 'stdout', None))


def _read_ci_job_log(job_id):
    """Indirection so a caller or test can inject the log fetch."""
    return _fetch_ci_job_log(job_id)


def _ci_log_excerpt(text):
    """Bounded untrusted excerpt from the tail of a job log."""
    from . import task_submission_cli
    max_lines = min(repair_policy.ci_excerpt_max_lines(),
                    review_repair.CI_EXCERPT_MAX_LINES)
    lines = text.splitlines()[-max_lines:]
    raw = '\n'.join(lines).encode('utf-8', errors='replace')
    excerpt = raw[-review_repair.CI_EXCERPT_MAX_BYTES:].decode('utf-8', errors='ignore')
    if not excerpt.strip():
        return ''
    return task_submission_cli._screen_text(excerpt, review_repair.CI_EXCERPT_MAX_BYTES + 1024)


def _ci_log_failing_modules(text):
    """Module candidates from the dotted module part of log FAIL/ERROR lines."""
    found = []
    seen = set()
    for match in _UNITTEST_FAIL_RE.finditer(text):
        method, dotted = match.group(1), match.group(2)
        segments = dotted.split('.')
        if len(segments) > 1 and segments[-1] == method:
            segments = segments[:-1]
        for segment in segments:
            if (_TEST_MODULE_TOKEN_RE.fullmatch(segment) and
                    segment != method and segment not in seen):
                seen.add(segment)
                found.append(segment)
    return found


def _read_check_run(head, name, run_id, github_get):
    """Read one check run by id; None unless it is this completed exact-head check."""
    if type(run_id) is not int or run_id < 1:
        return None
    try:
        run = github_get(f'check-runs/{run_id}')
    except Exception:
        return None
    if (type(run) is not dict or type(run.get('id')) is not int or run['id'] != run_id or
            run.get('head_sha') != head or run.get('name') != name or
            run.get('status') != 'completed' or type(run.get('conclusion')) is not str):
        return None
    return run


def _newest_check_run(head, name, github_get):
    """Read the newest exact-head run of one check by id, or None."""
    try:
        checks = github_get(f'commits/{head}/check-runs?per_page=100')
    except Exception:
        return None
    runs = checks.get('check_runs') if type(checks) is dict else None
    if type(runs) is not list:
        return None
    candidates = [item for item in runs if type(item) is dict and
                  item.get('head_sha') == head and item.get('name') == name and
                  type(item.get('id')) is int and item['id'] >= 1]
    if not candidates:
        return None
    newest = max(candidates, key=lambda item: item['id'])
    if newest.get('status') != 'completed':
        return None
    return _read_check_run(head, name, newest['id'], github_get)


def _test_fail_count(record, number, store=None):
    """EC2 and CI repairs used, counted as review_repair counts them.

    #1502 WP-D L1 (I2, F1): a Task alone in its chain (no continues and no
    successor) counts its repairs on this PR; a Task in a chain counts every
    EC2 and CI repair of every chain Task, predecessors and successors and its
    own, on any PR, as review_repair does under the chain lock. A chain link or
    store scan in doubt (or no store) gives repair_policy.UNKNOWN, never 0.
    """
    return lineage_counts.lineage_counts(
        store, record, base_family=f'pr-{number}', include_successors=True)['test_fails']


def _live_repair_claim(record, head):
    """True when this Task holds a live repair claim on head (review_repair replays it)."""
    claims = record.get('review_repair_claims', [])
    return type(claims) is list and any(
        type(item) is dict and item.get('head_sha') == head and
        item.get('state') in ('CLAIMED', 'DISPATCHED', 'UNKNOWN') for item in claims)


def _test_family_used_up(record, number, head, store=None):
    """True when policy test_fail_max stops a new EC2 or CI repair on this head.

    A live claim on the head replays in review_repair, so it is left to that
    path. A policy that cannot be read is left to review_repair's own refusal.
    """
    if _live_repair_claim(record, head):
        return False
    try:
        policy = repair_policy.load_policy()
    except Exception:
        return False
    return repair_policy.test_failure_action(
        test_fail_count=_test_fail_count(record, number, store), policy=policy) == 'STOPPED'


_MAC_DETAILS_URL_RE = re.compile(r'/actions/runs/([0-9]+)/job/([0-9]+)\Z')
_CANCEL_CONCLUSIONS = frozenset({'cancelled', 'startup_failure'})
_LIVE_MAC_STATUSES = ('queued', 'in_progress', 'waiting', 'pending', 'requested')
_ALLOWED_JOB_CONCLUSIONS = frozenset({
    'success', 'failure', 'cancelled', 'skipped',
    'timed_out', 'startup_failure', 'neutral', 'action_required'
})
MAC_CI_EVIDENCE_UNAVAILABLE = 'MAC_CI_EVIDENCE_UNAVAILABLE'


def _cancelled_without_runner(job):
    """True when a job was cancelled without a runner or any step run."""
    return (job.get('conclusion') == 'cancelled' and
            not job.get('runner_name') and not job.get('steps'))


def _mac_capacity_check(run, head, github_get, number=None, *, profile=_UNSET):
    """Classify a Mac check run for live rerun, capacity cancel, unread evidence, or refusal.

    Returns (kind, routed) where kind is one of:
    - 'CAPACITY': ('WAITING_ENV', ['CI_ENV_MAC_CAPACITY_CANCELLED'], evidence)
    - 'RERUN_PENDING': ('WAITING_CI', ['MAC_CI_RERUN_PENDING'], None)
    - 'UNREAD': evidence could not be read, was unusable, or listing was unsettled
    - 'REFUSED': deliberate trust refusal (PR touches .github/, wrong head/workflow, job id mismatch)
    - 'NOT_CAPACITY': complete settled evidence that is not a capacity cancel
    """
    if profile is _UNSET:
        try:
            resolved = _default_ci_profile()
        except mac_full_due.ProfileError:
            return ('NOT_CAPACITY', None)
        mac_check = _MAC_CHECK if '_MAC_CHECK' in globals() else resolved.macos_check
        mac_workflow = '.github/workflows/' + resolved.macos_workflow_file
    else:
        try:
            resolved = _resolve_ci_profile(profile)
        except mac_full_due.ProfileError:
            return ('NOT_CAPACITY', None)
        mac_check = resolved.macos_check
        mac_workflow = '.github/workflows/' + resolved.macos_workflow_file
    if type(run) is not dict or run.get('name') != mac_check:
        return ('NOT_CAPACITY', None)
    if type(run.get('id')) is not int or run['id'] < 1:
        return ('NOT_CAPACITY', None)
    details_url = run.get('details_url')
    if type(details_url) is not str:
        return ('NOT_CAPACITY', None)
    match = _MAC_DETAILS_URL_RE.search(details_url)
    if not match:
        return ('NOT_CAPACITY', None)
    try:
        run_id = int(match.group(1))
        job_id = int(match.group(2))
    except (ValueError, TypeError):
        return ('NOT_CAPACITY', None)
    if run_id < 1 or job_id < 1:
        return ('NOT_CAPACITY', None)
    if type(number) is not int or number < 1:
        return ('NOT_CAPACITY', None)

    # Trust 1: files, code = _pr_files(number, github_get); code not None -> UNREAD.
    # Every entry must be a dict with a str 'filename'; if any 'filename' or str
    # 'previous_filename' starts with '.github/' -> REFUSED.
    files, code = _pr_files(number, github_get)
    if code is not None or type(files) is not list:
        return ('UNREAD', None)
    for entry in files:
        if type(entry) is not dict:
            return ('UNREAD', None)
        filename = entry.get('filename')
        if type(filename) is not str:
            return ('UNREAD', None)
        if filename.startswith('.github/'):
            return ('REFUSED', None)
        previous_filename = entry.get('previous_filename')
        if type(previous_filename) is str and previous_filename.startswith('.github/'):
            return ('REFUSED', None)

    # Trust 2: github_get(f'actions/runs/{run_id}') in try/except Exception -> must be
    # a dict with head_sha == head and path == the profile's Mac workflow file.
    try:
        workflow_run = github_get(f'actions/runs/{run_id}')
    except Exception:
        return ('UNREAD', None)
    if type(workflow_run) is not dict:
        return ('UNREAD', None)
    wf_head = workflow_run.get('head_sha')
    wf_path = workflow_run.get('path')
    if type(wf_head) is not str or not wf_head or type(wf_path) is not str or not wf_path:
        return ('UNREAD', None)
    if wf_head != head or wf_path != mac_workflow:
        return ('REFUSED', None)

    try:
        payload = github_get(f'actions/runs/{run_id}/jobs?per_page=100')
    except Exception:
        return ('UNREAD', None)
    if type(payload) is not dict:
        return ('UNREAD', None)
    jobs = payload.get('jobs')
    if type(jobs) is not list:
        return ('UNREAD', None)
    total_count = payload.get('total_count')
    if (type(total_count) is not int or isinstance(total_count, bool) or
            total_count != len(jobs) or total_count > 100 or total_count < 0):
        return ('UNREAD', None)
    unfinished = False
    for job in jobs:
        if type(job) is not dict:
            return ('UNREAD', None)
        name = job.get('name')
        conclusion = job.get('conclusion')
        head_sha = job.get('head_sha')
        if type(name) is not str or not name or type(head_sha) is not str or not head_sha:
            return ('UNREAD', None)
        if head_sha != head:
            return ('REFUSED', None)
        if 'conclusion' in job and conclusion is None and job.get('status') in _LIVE_MAC_STATUSES:
            unfinished = True
        elif type(conclusion) is not str or conclusion not in _ALLOWED_JOB_CONCLUSIONS:
            return ('UNREAD', None)

    # A rerun replaces the old job IDs and may not have created the final
    # check yet. Validate the whole response before acting on any live job.
    if unfinished:
        if (run.get('head_sha') == head and
                ('status' not in workflow_run or workflow_run['status'] in _LIVE_MAC_STATUSES) and
                all(type(job.get('id')) is int and job['id'] > 0 and
                    (job['conclusion'] is None or job.get('status', 'completed') == 'completed')
                    for job in jobs)):
            return ('RERUN_PENDING', ('WAITING_CI', ['MAC_CI_RERUN_PENDING'], None))
        return ('UNREAD', None)

    # #4503: right after a rerun the live workflow run can list no jobs yet,
    # or not yet select or the Mac check. That is a pending rerun, not a
    # settled non-capacity failure. Without a live status, keep main's answer.
    live_workflow = workflow_run.get('status') in _LIVE_MAC_STATUSES
    select_jobs = [j for j in jobs if j.get('name') == 'select']
    if len(select_jobs) != 1:
        if not select_jobs and live_workflow:
            return ('RERUN_PENDING', ('WAITING_CI', ['MAC_CI_RERUN_PENDING'], None))
        return ('NOT_CAPACITY', None)
    select_job = select_jobs[0]

    mac_jobs = [j for j in jobs if j.get('name') == mac_check]
    if len(mac_jobs) != 1:
        if not mac_jobs and live_workflow:
            return ('RERUN_PENDING', ('WAITING_CI', ['MAC_CI_RERUN_PENDING'], None))
        return ('NOT_CAPACITY', None)
    mac_job = mac_jobs[0]
    # Trust 3: the job id parsed from details_url must equal the int 'id' of the single
    # job named mac_check in the jobs list; mismatch or missing -> REFUSED.
    mac_job_id = mac_job.get('id')
    if type(mac_job_id) is not int or mac_job_id != job_id:
        return ('REFUSED', None)
    # #3782, #4374: the required Mac job completed cancelled with no runner name
    # and no steps, so no runner ever took it (arm64 capacity). select either
    # succeeded (choosing the subset) or was itself cancelled with nothing failed
    # or timed out in the run.
    if (mac_job.get('status') == 'completed' and
            _cancelled_without_runner(mac_job)):
        if (select_job.get('conclusion') not in ('success', 'cancelled') or
                any(job.get('conclusion') in ('failure', 'timed_out') for job in jobs)):
            return ('NOT_CAPACITY', None)
        jobs_summary = {job['name'][:100]: job['conclusion'] for job in jobs[:100]}
        evidence = {
            'check': run['name'],
            'check_run_id': run['id'],
            'head': head,
            'workflow_run_id': run_id,
            'jobs': jobs_summary,
        }
        return ('CAPACITY', ('WAITING_ENV', ['CI_ENV_MAC_CAPACITY_CANCELLED'], evidence))
    if mac_job.get('conclusion') != 'failure':
        return ('NOT_CAPACITY', None)

    steps = mac_job.get('steps')
    if type(steps) is not list:
        return ('NOT_CAPACITY', None)
    if any(type(s) is not dict for s in steps):
        return ('NOT_CAPACITY', None)
    failed_steps = [s for s in steps if s.get('conclusion') == 'failure']
    if len(failed_steps) != 1 or failed_steps[0].get('name') != 'Shard results':
        return ('NOT_CAPACITY', None)

    failed_jobs = [j for j in jobs if j.get('conclusion') == 'failure']
    if len(failed_jobs) != 1 or failed_jobs[0] is not mac_job:
        return ('NOT_CAPACITY', None)

    select_conclusion = select_job.get('conclusion')
    shards_jobs = [j for j in jobs if j.get('name', '').startswith('shards')]

    if any(j.get('conclusion') == 'timed_out' for j in jobs):
        return ('NOT_CAPACITY', None)

    is_capacity = False
    if select_conclusion in _CANCEL_CONCLUSIONS:
        is_capacity = True
    elif select_conclusion == 'success' and shards_jobs:
        if (all(j.get('conclusion') in (_CANCEL_CONCLUSIONS | {'skipped'})
                for j in shards_jobs) and
                any(j.get('conclusion') in _CANCEL_CONCLUSIONS
                    for j in shards_jobs)):
            is_capacity = True
        elif (all(j.get('conclusion') in ('success', 'skipped') or
                  _cancelled_without_runner(j)
                  for j in shards_jobs) and
              any(_cancelled_without_runner(j) for j in shards_jobs)):
            is_capacity = True

    if not is_capacity:
        return ('NOT_CAPACITY', None)

    jobs_summary = {job['name'][:100]: job['conclusion'] for job in jobs[:100]}
    evidence = {
        'check': run['name'],
        'check_run_id': run['id'],
        'head': head,
        'workflow_run_id': run_id,
        'jobs': jobs_summary,
    }
    return ('CAPACITY', ('WAITING_ENV', ['CI_ENV_MAC_CAPACITY_CANCELLED'], evidence))


def _mac_capacity_cancel(run, head, github_get, number=None, *, profile=_UNSET):
    """Identify a live rerun (#4155) or Mac capacity cancellation (#1786).

    Accepted cancellation is interrupted CI evidence, not verified capacity
    causation. Return ('WAITING_ENV', ['CI_ENV_MAC_CAPACITY_CANCELLED'],
    evidence) when positive sibling-job evidence shows select or shards were
    cancelled with no failed test job. A live rerun returns WAITING_CI.
    Otherwise return None (fail closed to
    today's routing). An explicit ``profile`` names the Mac check and workflow
    file; one that does not validate returns None (#2793 A13.0 slice 6).
    """
    kind, routed = _mac_capacity_check(run, head, github_get, number, profile=profile)
    if kind in ('CAPACITY', 'RERUN_PENDING'):
        return routed
    return None


_UNITTEST_FAIL_RE = re.compile(r'(?:^|\n)\s*(?:FAIL|ERROR):\s+([^\s(]+)\s+\(([^()\s]+)\)')
_TEST_PY_PATH_RE = re.compile(
    r'(?<![A-Za-z0-9_])((?:[A-Za-z0-9_.-]+/)*test_[A-Za-z0-9_]{1,120}\.py)(?![A-Za-z0-9_])')
_FAILED_MODULES_LINE_RE = re.compile(
    r'(?i)(?:failing|failed)[_\s]+(?:test[_\s]+)?modules?\s*[:=]\s*([^\n]+)')
_TEST_MODULE_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9_])(test_[A-Za-z0-9_]{1,120})(?![A-Za-z0-9_])')


def _failing_test_modules(run):
    """Extract candidate failing test module names/paths from a check run's output."""
    output = run.get('output') if type(run) is dict else None
    if type(output) is not dict:
        return []
    parts = [output.get(key) for key in ('title', 'summary', 'text')
             if type(output.get(key)) is str and output.get(key)]
    if not parts:
        return []
    text = '\n'.join(parts)
    found = []
    seen = set()

    def add(item):
        if item not in seen:
            seen.add(item)
            found.append(item)

    for match in _UNITTEST_FAIL_RE.finditer(text):
        method, dotted = match.group(1), match.group(2)
        segments = dotted.split('.')
        if len(segments) > 1 and segments[-1] == method:
            segments = segments[:-1]
        for seg in segments:
            if _TEST_MODULE_TOKEN_RE.fullmatch(seg) and seg != method:
                add(seg)
    for match in _TEST_PY_PATH_RE.finditer(text):
        add(match.group(1))
    for match in _FAILED_MODULES_LINE_RE.finditer(text):
        for token in _TEST_MODULE_TOKEN_RE.finditer(match.group(1)):
            add(token.group(1))
    return found


def _pr_changed_paths(number, github_get):
    """Return all changed/previous paths for PR number, or None if unreadable."""
    if type(number) is not int or number < 1 or not callable(github_get):
        return None
    files, files_code = _pr_files(number, github_get)
    if files_code is not None or type(files) is not list or not files:
        return None
    paths = []
    for item in files:
        if type(item) is not dict:
            return None
        filename = item.get('filename')
        if type(filename) is not str or not filename:
            return None
        paths.append(filename)
        previous = item.get('previous_filename')
        if previous is not None:
            if type(previous) is not str or not previous:
                return None
            paths.append(previous)
    return paths


def _declared_test_modules(record):
    """Return the Task's declared test modules as a tuple, or None if unreadable."""
    if type(record) is not dict or not record:
        return None
    try:
        modules = remote_test.remote_required_modules(record)
    except Exception:
        return None
    if modules is None:
        # #2793: unusable TestProfile; the overlap check must report unknown.
        return None
    if type(modules) not in (list, tuple, set, frozenset):
        return None
    result = tuple(modules)
    if any(type(m) is not str for m in result):
        return None
    return result


def _shard_log_failing_modules(shard_job_ids, job_log_fetch=None):
    """Extract candidate failing test module names from the first usable failed shard log."""
    if not shard_job_ids:
        return []
    fetch = _read_ci_job_log if job_log_fetch is None else job_log_fetch
    for shard_job_id in shard_job_ids:
        try:
            log_text = _ci_job_log_text(fetch(shard_job_id))
        except Exception:
            continue
        if log_text is None:
            continue
        if not _failing_test_names(log_text):
            continue
        return _ci_log_failing_modules(log_text)
    return []


# #3251: a failing test module that imports a changed llmtool module overlaps
# the PR. Its source is read at the PR head; both bounds keep the read small.
_OVERLAP_SOURCE_MAX_BYTES = 1048576
_OVERLAP_SOURCE_MAX_MODULES = 8
_OVERLAP_HEAD_RE = re.compile(r'[0-9a-f]{40}')

# #2793: the test folders the four module-to-path places below use come from
# the project test layout. Each place keeps its own module-name rule and its own
# candidate order; the layout gives folders only.
_TEST_LAYOUT = _default_test_layout()


def _unittest_folder(layout=None):
    """The layout's first unit test folder (the default layout when None)."""
    return (_TEST_LAYOUT if layout is None else layout).unittest_dirs[0]


def _expand_short_test_path(path, layout=None):
    """Expand the short form '<last part of unit test folder>/...' or return None.

    With the default layout 'tests/x.py' becomes 'tools/llmtool/tests/x.py'.
    A unit test folder without a parent has no short form to expand.
    """
    parent, sep, last = _unittest_folder(layout).rpartition('/')
    if sep and path.startswith(f'{last}/'):
        return f'{parent}/{path}'
    return None


def _failing_test_dependencies(failing_modules, head, github_get, *, layout=None):
    """Return {test module: llmtool module names it imports} read at head.

    A module whose source cannot be read, is too large or does not parse is left
    out, so a failure never becomes an overlap by guess. Returns {} when the head
    is unknown or nothing could be read.
    """
    if (type(head) is not str or not _OVERLAP_HEAD_RE.fullmatch(head) or
            not callable(github_get) or type(failing_modules) not in (list, tuple)):
        return {}
    found = {}
    for module in failing_modules[:_OVERLAP_SOURCE_MAX_MODULES]:
        if type(module) is not str or not _TEST_MODULE_TOKEN_RE.fullmatch(module):
            continue
        path = f'{_unittest_folder(layout)}/{module}.py'
        try:
            payload = github_get(f'contents/{path}?ref={head}')
            if (type(payload) is not dict or payload.get('encoding') != 'base64' or
                    type(payload.get('size')) is not int or
                    not 0 < payload['size'] <= _OVERLAP_SOURCE_MAX_BYTES or
                    type(payload.get('content')) is not str):
                continue
            raw = base64.b64decode(payload['content'], validate=False)
            if len(raw) > _OVERLAP_SOURCE_MAX_BYTES:
                continue
            names = main_incident_graph.imports(path, raw.decode('utf-8'))
        except Exception:
            continue
        if names is not None:
            found[module] = sorted(name for name in names if name.startswith('llmtool.'))
    return found


def _ci_failure_overlap_status(run, record, number, github_get, *,
                               shard_job_ids=(), job_log_fetch=None, head=None):
    """Return (overlap_status, failing_modules) using ci_failure_overlap.overlap."""
    failing_modules = _failing_test_modules(run)
    if not failing_modules and shard_job_ids:
        failing_modules = _shard_log_failing_modules(
            shard_job_ids, job_log_fetch=job_log_fetch)
    if not failing_modules:
        return ci_failure_overlap.UNKNOWN, []
    declared_modules = _declared_test_modules(record)
    if declared_modules is None:
        return ci_failure_overlap.UNKNOWN, failing_modules
    changed_paths = _pr_changed_paths(number, github_get)
    if changed_paths is None:
        return ci_failure_overlap.UNKNOWN, failing_modules
    status = ci_failure_overlap.overlap(failing_modules, changed_paths, declared_modules)
    if status == ci_failure_overlap.NO_OVERLAP:
        # #3251: read test sources only when the existing rules found no overlap.
        dependencies = _failing_test_dependencies(failing_modules, head, github_get)
        if dependencies:
            status = ci_failure_overlap.overlap(
                failing_modules, changed_paths, declared_modules, dependencies)
    return status, failing_modules


_UNITTEST_TEST_NAME_RE = re.compile(
    r'(?:^|\n)\s*(?:FAIL|ERROR):\s+([^\s(]+)(?:\s+\(([^()\s]+)\))?')
_PYTEST_TEST_NAME_RE = re.compile(
    r'(?:^|\n)\s*(?:FAILED|ERROR)\s+([^\s]+::[^\s]+?)(?:\s+-\s+|\s*$)')


def _failing_test_names(text):
    """Extract bounded failing test names from unittest or pytest output."""
    if type(text) is not str or not text.strip():
        return []
    found = []
    seen = set()

    def add(name):
        cleaned = re.sub(r'[\r\n\t]+', ' ', name).strip()[:256]
        if cleaned and cleaned not in seen and len(found) < 20:
            seen.add(cleaned)
            found.append(cleaned)

    for match in _UNITTEST_TEST_NAME_RE.finditer(text):
        method, scope = match.group(1), match.group(2)
        add(f'{method} ({scope})' if scope else method)
    for match in _PYTEST_TEST_NAME_RE.finditer(text):
        add(match.group(1))
    return found


def _admissible_test_module_path(path, d6_root):
    if not review_repair._admissible_repair_read_path(path):
        return False
    if type(d6_root) is str and os.path.isdir(d6_root):
        try:
            root_real = Path(d6_root).resolve()
            candidate = (root_real / path).resolve()
            return candidate.is_relative_to(root_real) and candidate.is_file()
        except (OSError, ValueError):
            return False
    return True


def _resolve_admissible_test_modules(candidates, d6_root, *, layout=None):
    """Resolve candidate test module names/paths to admissible repo-relative paths."""
    if type(candidates) not in (list, tuple) or not candidates:
        return []
    search_dirs = (_TEST_LAYOUT if layout is None else layout).search_dirs
    resolved = []
    seen = set()
    has_root = type(d6_root) is str and os.path.isdir(d6_root)
    for item in candidates:
        if len(resolved) >= review_repair._MAX_EXTRA_READ_PATHS:
            break
        if type(item) is not str or not item:
            continue
        if item.endswith('.py'):
            paths = [_expand_short_test_path(item, layout) or item]
        elif _TEST_MODULE_TOKEN_RE.fullmatch(item):
            if not has_root:
                continue
            paths = [f'{directory}/{item}.py' for directory in search_dirs]
        else:
            continue
        for cand in paths:
            if cand not in seen and _admissible_test_module_path(cand, d6_root):
                seen.add(cand)
                resolved.append(cand)
                break
    return resolved


def _ci_run_identity(run):
    """Return (workflow_run_id, job_id) from details_url when available."""
    details_url = run.get('details_url') if type(run) is dict else None
    if type(details_url) is not str:
        return None, None
    match = _MAC_DETAILS_URL_RE.search(details_url)
    if not match:
        return None, None
    try:
        workflow_run_id = int(match.group(1))
        job_id = int(match.group(2))
    except (ValueError, TypeError):
        return None, None
    if workflow_run_id < 1 or job_id < 1:
        return None, None
    return workflow_run_id, job_id


# #1019: the Linux aggregate check only reports its shard jobs' results, so the
# failing tests are in the failed shard job's log, not in the aggregate job's.
_LINUX_SHARD_JOB_RE = re.compile(r'linux shard [1-3]/3 \([0-9]+\.[0-9]+\)')
# The Mac full-suite workflow runs its tests in shard jobs named 'shards ...'.
_MAC_SHARD_JOB_RE = re.compile(r'shards.*')


def _failed_shard_job_ids(run, head, github_get, shard_re):
    """Ids of the failed shard jobs of this aggregate check's own run attempt.

    Return [] unless one complete job listing of that workflow run holds the
    aggregate job itself on this head. Only a completed, failed shard job of the
    same run, attempt and head counts. Ids are in shard name order.
    """
    run_id, job_id = _ci_run_identity(run)
    if run_id is None or job_id != run.get('id'):
        return []
    try:
        listing = github_get(f'actions/runs/{run_id}/jobs?per_page=100')
    except Exception:
        return []
    jobs = listing.get('jobs') if type(listing) is dict else None
    if (type(jobs) is not list or not 1 <= len(jobs) <= 100 or
            type(listing.get('total_count')) is not int or
            listing['total_count'] != len(jobs) or
            any(type(job) is not dict for job in jobs)):
        return []

    def bound(job):
        return (type(job.get('id')) is int and job['id'] >= 1 and
                job.get('run_id') == run_id and job.get('head_sha') == head and
                job.get('status') == 'completed' and job.get('conclusion') == 'failure')

    aggregate = [job for job in jobs if job.get('id') == job_id]
    if (len(aggregate) != 1 or not bound(aggregate[0]) or
            aggregate[0].get('name') != run.get('name')):
        return []
    attempt = aggregate[0].get('run_attempt')
    if type(attempt) is not int or attempt < 1:
        return []
    shards = [job for job in jobs if bound(job) and job.get('run_attempt') == attempt and
              type(job.get('name')) is str and shard_re.fullmatch(job['name'])]
    return [job['id'] for job in sorted(shards, key=lambda job: (job['name'], job['id']))]


def _failed_linux_shard_job_ids(run, head, github_get):
    """Ids of the failed Linux shard jobs of this aggregate check's own attempt."""
    return _failed_shard_job_ids(run, head, github_get, _LINUX_SHARD_JOB_RE)


def _failed_mac_shard_job_ids(run, head, github_get):
    """Ids of the failed Mac shard jobs of this aggregate check's own attempt."""
    return _failed_shard_job_ids(run, head, github_get, _MAC_SHARD_JOB_RE)


def _failed_check_shard_job_ids(run, head, github_get, linux_check, mac_check):
    """Failed shard job ids behind this failed code check, or []."""
    name = run.get('name') if type(run) is dict else None
    if name == linux_check:
        return _failed_linux_shard_job_ids(run, head, github_get)
    if name == mac_check:
        return _failed_mac_shard_job_ids(run, head, github_get)
    return []


def _ci_job_log_details(job_id, d6_root, fetch):
    """(excerpt, failing_tests, failing_modules) from one job log, or None.

    None means the log is unreadable or names no failing test.
    """
    try:
        log_text = _ci_job_log_text(fetch(job_id))
    except Exception:
        return None
    if log_text is None:
        return None
    failing_tests = _failing_test_names(log_text)
    if not failing_tests:
        return None
    # Outside the try: a screen refusal is never swallowed.
    return (_ci_log_excerpt(log_text), failing_tests,
            _resolve_admissible_test_modules(_ci_log_failing_modules(log_text), d6_root))


# #3549: a job can fail in a step that is not a test, for example a step that
# checks the working tree is clean. An Actions job log opens each step with
# '##[group]Run <command or action>' and marks the failure with '##[error]'.
# The step that holds the first error line is the failed step. Its name, the
# job name and a bounded part of its message become the excerpt, which goes
# through _ci_log_excerpt: the same screen and size bound as a test excerpt.
_ACTIONS_STEP_RE = re.compile(r'\s*##\[group\]Run (.+)')
_ACTIONS_ERROR_PREFIX = '##[error]'
_ACTIONS_JOB_NAME_RE = re.compile(r'(?m)^\s*Complete job name: (.+)$')
_CI_STEP_LABEL_MAX_CHARS = 200
_CI_STEP_ERROR_MAX_LINES = 5
# Characters that str.splitlines treats as a line break; a label stays one line.
_CI_STEP_LABEL_BREAK_RE = re.compile('[\n\r\x0b\x0c\x1c\x1d\x1e\x85  ]+')

_ACTIONS_ENDGROUP = '##[endgroup]'
# #3549 F1: a step whose command block runs tests is a test step, even when its
# log names no failing test (for example a test command that collected no tests,
# or a multiline wrapper that runs a syntax check or shell bookkeeping before the
# test runner). Such a step keeps the details from before #3549. The markers are
# deliberately broad: an ambiguous step counts as a test step, never as proof of
# a non-test failure.
_CI_TEST_COMMAND_RE = re.compile(
    r'(?<![A-Za-z0-9_])(?:'
    r'unittest|pytest|py\.test|TextTestRunner|TestLoader|nose2|nosetests|tox|ctest|'
    r'run_?tests?|test_[A-Za-z0-9_]*\.py|'
    r'(?:go|cargo|npm|yarn|pnpm|make|mvn|gradle)\s+(?:run\s+)?(?:test|check)[A-Za-z0-9_-]*'
    r')(?![A-Za-z0-9_])')


def _ci_step_label(value):
    """One bounded line naming a job or a step, or ''."""
    if type(value) is not str:
        return ''
    return _CI_STEP_LABEL_BREAK_RE.sub(' ', value).strip()[:_CI_STEP_LABEL_MAX_CHARS].strip()


def _ci_step_runs_tests(command_lines):
    """True when a step's command block (its Run line to ##[endgroup]) runs tests."""
    return any(_CI_TEST_COMMAND_RE.search(line) for line in command_lines)


def _ci_log_failed_step(text):
    """(step, error_lines, output_lines, runs_tests) of the first failed step, or None.

    runs_tests classifies the failed step itself from its whole command block,
    so an earlier passing test step never hides a later non-test failure.
    """
    if type(text) is not str:
        return None
    lines = text.splitlines()
    error_at = next((index for index, line in enumerate(lines)
                     if line.lstrip().startswith(_ACTIONS_ERROR_PREFIX)), None)
    if error_at is None:
        return None
    for start in range(error_at, -1, -1):
        match = _ACTIONS_STEP_RE.fullmatch(lines[start])
        if match is not None:
            break
    else:
        return None
    step = _ci_step_label(match.group(1))
    if not step:
        return None
    command_end = next((index for index in range(start + 1, error_at)
                        if lines[index].strip() == _ACTIONS_ENDGROUP), error_at)
    runs_tests = _ci_step_runs_tests(lines[start:command_end])
    end = error_at
    while (end < len(lines) and end - error_at < _CI_STEP_ERROR_MAX_LINES and
           lines[end].lstrip().startswith(_ACTIONS_ERROR_PREFIX)):
        end += 1
    return step, lines[error_at:end], lines[start + 1:error_at], runs_tests


def _ci_utf8_prefix(line, max_bytes):
    """The longest UTF-8-safe prefix of line within max_bytes, or ''."""
    if max_bytes < 1:
        return ''
    return line.encode('utf-8', errors='replace')[:max_bytes].decode('utf-8', errors='ignore')


def _ci_step_excerpt(job_name, step, error_lines, output_lines):
    """Bounded excerpt: the job and step line, the error lines, then the output tail.

    The error lines come first so the packet's own character cap keeps them.
    An error line larger than the bytes left keeps a UTF-8-safe prefix (#3549
    F2), so the step's message is never dropped for its size alone.
    The result goes through _ci_log_excerpt, so the screen and the byte and line
    bounds are exactly those of a test excerpt.
    """
    max_lines = min(repair_policy.ci_excerpt_max_lines(),
                    review_repair.CI_EXCERPT_MAX_LINES)
    header = f'failed_job={job_name} failed_step={step}'
    if max_lines < 1:
        return ''
    kept = [header]
    budget = review_repair.CI_EXCERPT_MAX_BYTES - len(header.encode('utf-8', errors='replace'))
    for line in error_lines:
        if len(kept) >= max_lines:
            break
        size = len(line.encode('utf-8', errors='replace')) + 1
        if size > budget:
            prefix = _ci_utf8_prefix(line, budget - 1)
            if prefix.strip():
                kept.append(prefix)
            # The message filled the byte bound: no output tail follows it.
            budget = 0
            break
        kept.append(line)
        budget -= size
    tail = []
    for line in reversed(output_lines):
        size = len(line.encode('utf-8', errors='replace')) + 1
        if len(kept) + len(tail) >= max_lines or size > budget:
            break
        tail.append(line)
        budget -= size
    kept.extend(reversed(tail))
    return _ci_log_excerpt('\n'.join(kept))


def _ci_step_failure_details(run, job_id, shard_job_ids, fetch):
    """(excerpt, job_id) of the first failed non-test step, or None.

    Failed shard jobs come first, then the check run's own job. fetch is the
    cached reader, so no log is read twice and no new request is made.
    #3549 F1: when any of these jobs failed in a step that runs tests (a test
    failure that names no test), return None so the details stay as before;
    a failed shard test step never promotes the aggregate's checker step.
    """
    candidates = [(shard_job_id, None) for shard_job_id in shard_job_ids]
    if job_id is not None:
        candidates.append((job_id, run.get('name') if type(run) is dict else None))
    found = []
    for target, known_name in candidates:
        try:
            log_text = _ci_job_log_text(fetch(target))
        except Exception:
            continue
        if log_text is None:
            continue
        failed = _ci_log_failed_step(log_text)
        if failed is None:
            continue
        step, error_lines, output_lines, runs_tests = failed
        if runs_tests:
            return None
        found.append((target, known_name, log_text, (step, error_lines, output_lines)))
    for target, known_name, log_text, failed in found:
        job_name = _ci_step_label(known_name)
        if not job_name:
            named = _ACTIONS_JOB_NAME_RE.search(log_text)
            job_name = _ci_step_label(named.group(1)) if named else ''
        if not job_name:
            job_name = f'job {target}'
        # Outside the try: a screen refusal is never swallowed.
        excerpt = _ci_step_excerpt(job_name, *failed)
        if excerpt.strip():
            return excerpt, target
    return None


def _ci_failure_details(run, d6_root, job_log_fetch=None, log_fetch=None, shard_job_ids=()):
    """Build failing_tests, failing_modules, workflow_run_id, job_id, details_unavailable.

    #1019: shard_job_ids are the failed shard jobs behind an aggregate check. The
    first whose log names a failing test supplies the details and the job_id.
    Without one, the check run's own output and job log are used.
    #3549: when no failing test is named anywhere, the first failed step that is
    not a test (shards first, then the check's own job) supplies the excerpt and
    the job_id. Logs are read once each and no other log is read. A failed step
    that runs tests but names none keeps the details from before #3549.
    """
    if job_log_fetch is None:
        job_log_fetch = log_fetch
    raw_fetch = _read_ci_job_log if job_log_fetch is None else job_log_fetch
    fetched_logs = {}

    def fetch(target_job_id):
        if target_job_id not in fetched_logs:
            try:
                fetched_logs[target_job_id] = (True, raw_fetch(target_job_id))
            except Exception as exc:
                fetched_logs[target_job_id] = (False, exc)
        ok, payload = fetched_logs[target_job_id]
        if not ok:
            raise payload
        return payload

    shard_job_ids = tuple(shard_job_ids or ())
    workflow_run_id, job_id = _ci_run_identity(run)
    for shard_job_id in shard_job_ids:
        found = _ci_job_log_details(shard_job_id, d6_root, fetch)
        if found is not None:
            excerpt, failing_tests, failing_modules = found
            return excerpt, failing_tests, failing_modules, workflow_run_id, shard_job_id, False
    output = run.get('output') if type(run) is dict else None
    parts = ([output.get(k) for k in ('title', 'summary', 'text')
              if type(output.get(k)) is str and output.get(k)]
             if type(output) is dict else [])
    raw_text = '\n'.join(parts)
    failing_tests = _failing_test_names(raw_text)
    failing_modules = _resolve_admissible_test_modules(_failing_test_modules(run), d6_root)
    excerpt = _ci_excerpt(run)
    # #2761: only a check-run output with no failing test falls back to the
    # failed job's Actions log. A present output failure is used as before.
    if not failing_tests and job_id is not None:
        found = _ci_job_log_details(job_id, d6_root, fetch)
        if found is not None:
            excerpt, failing_tests, failing_modules = found
    if not failing_tests:
        step_failure = _ci_step_failure_details(run, job_id, shard_job_ids, fetch)
        if step_failure is not None:
            excerpt, job_id = step_failure
    details_unavailable = not excerpt.strip() and not failing_tests
    return excerpt, failing_tests, failing_modules, workflow_run_id, job_id, details_unavailable


def _remote_receipt_module_candidates(receipt, excerpt_str):
    """Candidate failing test module names/paths named by one FAIL receipt."""
    module_candidates = []
    if type(receipt.get('failures')) is list:
        module_candidates.extend(item for item in receipt['failures'] if type(item) is str)
    if type(receipt.get('module_results')) is list:
        for entry in receipt['module_results']:
            if (type(entry) is dict and type(entry.get('module')) is str and
                    entry.get('final') not in ('OK', None) and
                    not str(entry.get('final')).startswith('OK (')):
                module_candidates.append(entry['module'])
    module_candidates.extend(_failing_test_modules({'output': {'summary': excerpt_str}}))
    return module_candidates


def _remote_test_failure_details(receipt, executor_task, d6_root):
    """Build remote_test_details and extra_read_paths for an EC2/hosted/local FAIL receipt."""
    if type(receipt) is not dict:
        return {'check_name': 'EC2 remote-test', 'run_identity': f'executor={executor_task}',
                'failing_tests': [], 'failing_modules': [], 'details_unavailable': True}, []
    actions = receipt.get('actions')
    hosted_run_id = (actions.get('run_id')
                     if type(actions) is dict and type(actions.get('run_id')) is int and
                     not isinstance(actions.get('run_id'), bool) and actions['run_id'] > 0
                     else None)
    # #3560 slice S2 (R5), review F2: a local FAIL receipt names the local
    # backend in the repair details; EC2 and hosted names are unchanged.
    local = (hosted_run_id is None and
             selfdev_test_backend.is_local_backend(
                 selfdev_test_backend.attempt_backend(receipt)))
    if hosted_run_id is not None:
        check_name = f'remote-test (GitHub-hosted run {hosted_run_id})'
    elif local:
        check_name = 'local exact-head test'
    else:
        check_name = 'EC2 remote-test'
    digest = receipt.get('receipt_digest')
    short_digest = digest[:8] if type(digest) is str and len(digest) >= 8 else 'unknown'
    run_parts = [f'receipt={short_digest}']
    place = _attempt_host(receipt)
    if place and test_place_selection.recorded_kind(place):
        run_parts.append(f'place={place}')
    if hosted_run_id is not None:
        run_parts.append(f'run={hosted_run_id}')
    elif local:
        run_parts.append('backend=local')
    run_parts.append(f'executor={executor_task}')
    excerpt = receipt.get('failure_excerpt')
    excerpt_str = excerpt if type(excerpt) is str else ''
    failing_tests = _failing_test_names(excerpt_str)
    module_candidates = _remote_receipt_module_candidates(receipt, excerpt_str)
    failing_modules = _resolve_admissible_test_modules(module_candidates, d6_root)
    details = {
        'check_name': check_name,
        'run_identity': ' '.join(run_parts),
        'failing_tests': failing_tests,
        'failing_modules': failing_modules,
        'details_unavailable': not excerpt_str.strip() and not failing_tests,
    }
    return details, failing_modules


# #3319: a counted test repair cannot reach a failing test module that lies
# outside the Task write list. When the next failure lists the same such modules
# as the failure the last counted repair answered, advance stops and names the
# PM spec correction instead of spending another counted repair.
SAME_OUT_OF_WRITE_FAILURE = 'SAME_FAILURE_OUTSIDE_WRITE_SCOPE'
SAME_OUT_OF_WRITE_NEXT = (
    'the PM records a PM_SPEC_CORRECTION or a split child that adds these failing '
    'test modules to write; no further counted repair is opened')
_TEST_MODULE_SEARCH_DIRS = _TEST_LAYOUT.search_dirs


def _failing_module_stems(modules):
    """Sorted distinct test module names, or None when the list is empty or unclear."""
    if type(modules) not in (list, tuple) or not modules:
        return None
    stems = [ci_failure_overlap._module_name(item) for item in modules]
    if None in stems:
        return None
    return sorted(set(stems))


def _task_write_paths(record):
    """The Task's write paths as a list of strings, or None when unreadable."""
    developer = record.get('developer') if type(record) is dict else None
    paths = developer.get('write_paths') if type(developer) is dict else None
    if (type(paths) is not list or not paths or
            any(type(item) is not str or not item.strip() for item in paths)):
        return None
    return paths


def _module_candidate_paths(module, *, layout=None):
    """The repository paths one failing module may live at.

    A module given with a directory part is one known path. A bare module name
    may live in any of the test directories, so each is a candidate.
    """
    if type(module) is str and '/' in module:
        path = module.strip()
        while path.startswith('./'):
            path = path[2:]
        path = _expand_short_test_path(path, layout) or path
        return [path]
    stem = ci_failure_overlap._module_name(module)
    if stem is None:
        return []
    search_dirs = _TEST_MODULE_SEARCH_DIRS if layout is None else layout.search_dirs
    return [f'{directory}/{stem}.py' for directory in search_dirs]


def _module_matches(first, second):
    """True when two failing-module names can only be the same file.

    Two known paths are the same file only when the full repository paths are
    equal; the same base name in another directory is a different file. A bare
    name does not say which directory failed, so it never proves it is the same
    file as a known path (the caller resolves a bare name to its one existing
    path first, when it can). Two bare names are the same only when equal.
    """
    first_paths = _module_candidate_paths(first)
    second_paths = _module_candidate_paths(second)
    if not first_paths or not second_paths:
        return False
    first_known = type(first) is str and '/' in first
    second_known = type(second) is str and '/' in second
    if first_known != second_known:
        return False
    return first_paths == second_paths


def _resolve_bare_modules(modules, d6_root):
    """Each bare module name as its one existing repository path, when the D6 shows one.

    A bare name stays bare when the D6 root is unavailable or when zero or
    several candidate files exist, so an uncertain name never becomes a path.
    """
    if type(d6_root) is not str or not os.path.isdir(d6_root):
        return list(modules)
    resolved = []
    for module in modules:
        if type(module) is str and '/' not in module:
            found = [path for path in _module_candidate_paths(module)
                     if _admissible_test_module_path(path, d6_root)]
            if len(found) == 1:
                resolved.append(found[0])
                continue
        resolved.append(module)
    return resolved


def _distinct_modules(modules):
    """The modules without repeats of the same file, in order.

    A bare name is dropped when the same list also holds a known path it may
    stand for (a log naming both ``test_x`` and ``tools/llmtool/tests/test_x.py``
    is one failing file).
    """
    seen, kept = set(), []
    for module in modules:
        key = tuple(_module_candidate_paths(module))
        if key not in seen:
            seen.add(key)
            kept.append(module)
    known = {_module_candidate_paths(item)[0] for item in kept
             if type(item) is str and '/' in item and _module_candidate_paths(item)}
    return [item for item in kept
            if (type(item) is str and '/' in item) or
            not any(path in known for path in _module_candidate_paths(item))]


_MAX_COMPARED_MODULES = 20


def _module_sets_match(first, second, d6_root=None):
    """True when two failing-module lists name the same files, one for one.

    Known repository paths are compared whole, never by base name. A bare name
    that the D6 shows to be one existing file counts as that file; otherwise it
    never matches a path. Any doubt (a malformed name, a different count, a very
    long list) says False.
    """
    if type(first) not in (list, tuple) or type(second) not in (list, tuple):
        return False
    first, second = _distinct_modules(first), _distinct_modules(second)
    if len(first) <= _MAX_COMPARED_MODULES and len(second) <= _MAX_COMPARED_MODULES:
        first = _resolve_bare_modules(first, d6_root)
        second = _resolve_bare_modules(second, d6_root)
    if (not first or len(first) != len(second) or len(first) > _MAX_COMPARED_MODULES or
            any(not _module_candidate_paths(item) for item in first + second)):
        return False

    def pair_up(index, used):
        if index == len(first):
            return True
        for other_index, other in enumerate(second):
            if other_index not in used and _module_matches(first[index], other):
                if pair_up(index + 1, used | {other_index}):
                    return True
        return False

    return pair_up(0, frozenset())


def _listed_path(raw):
    """One Task write or read path without surrounding blanks and leading './'."""
    path = raw.strip() if type(raw) is str else ''
    while path.startswith('./'):
        path = path[2:]
    return path


def _in_source_package(path):
    """True when a repository path lies in the llmtool source package.

    The llmtool package is the code under test, not a place a test run
    discovers test modules, so a same-named file there is a different file
    from a failing test module (#3319).
    """
    return path.startswith(ci_failure_overlap._LLMTOOL_SOURCE_PREFIX)


def _listed_module_files(module, listed_paths, *, any_directory=False):
    """The Task's listed files whose file name is a bare failing module's file.

    A failure log names a module by bare name, which says nothing about its
    directory. A file the Task itself lists (write or read) whose file name is
    ``<module>.py`` is that module's file, wherever its directory is (for
    example tools/treeguard/tests or tools/custom/specs). A same-named file in
    the llmtool source package (tools/llmtool/llmtool/test_x.py) is a
    different file, as before #3610; any_directory=True lists it as well. A
    known path, a directory, a glob or an unclear name gives no file.
    """
    if type(module) is not str or '/' in module or type(listed_paths) not in (list, tuple):
        return []
    stem = ci_failure_overlap._module_name(module)
    if stem is None:
        return []
    found = set()
    for raw in listed_paths:
        path = _listed_path(raw)
        if (not path or path.endswith('/') or
                any(mark in path for mark in '*?[')):
            continue
        if not any_directory and _in_source_package(path):
            continue
        if path.rsplit('/', 1)[-1] == f'{stem}.py':
            found.add(path)
    return sorted(found)


def _bare_module_unnameable(module, listed_paths, d6_root):
    """True when a read stop could only name files the D6 shows do not exist.

    A bare name stays a set of fixed-directory candidates when the D6 holds
    none of them. When the Task's own lists also hold a file of that file
    name, naming those absent candidates would ask for a correction that
    cannot be made, so the read side treats the name as doubt.
    """
    if (type(module) is not str or '/' in module or
            type(d6_root) is not str or not os.path.isdir(d6_root)):
        return False
    if not _listed_module_files(module, listed_paths, any_directory=True):
        return False
    candidates = _module_candidate_paths(module)
    return bool(candidates) and not any(_d6_holds_file(path, d6_root) for path in candidates)


def _module_in_write(module, write_paths, listed_paths=None):
    """True when a write path names the module or holds it. Any doubt says True.

    A write file counts only when its full repository path is the module's path
    (or one of its candidate paths); the same base name in another directory is
    a different file. When listed_paths (the Task's own write and read files)
    is given, a bare module name is also that write file when listed_paths
    hold exactly one file of that file name outside the llmtool source
    package (_listed_module_files) and it is in write_paths; two listed files
    of that file name in different directories (a source-package file
    included) are doubt, so True. Without
    listed_paths the judgement is the fixed test directories only.
    """
    candidates = _module_candidate_paths(module)
    if not candidates:
        return True
    for raw in write_paths:
        path = _listed_path(raw)
        if path in ('', '.', '/') or any(mark in path for mark in '*?['):
            return True
        base = path.rstrip('/').rsplit('/', 1)[-1]
        if path.endswith('/') or not base.endswith('.py'):
            directory = path.rstrip('/')
            if any(item.startswith(directory + '/') for item in candidates):
                return True
        elif path in candidates:
            return True
    if listed_paths is None:
        return False
    # Two listed files of that file name are doubt even when one of them lies
    # in the llmtool source package: which one the bare name means is unknown.
    if len(_listed_module_files(module, listed_paths, any_directory=True)) > 1:
        return True
    listed = _listed_module_files(module, listed_paths)
    if len(listed) == 1:
        return listed[0] in {_listed_path(raw) for raw in write_paths}
    return False


def _d6_holds_file(path, d6_root):
    """True when the D6 root shows path as an existing file inside it."""
    if type(d6_root) is not str or not os.path.isdir(d6_root) or type(path) is not str:
        return False
    try:
        root_real = Path(d6_root).resolve()
        candidate = (root_real / path).resolve()
        return candidate.is_relative_to(root_real) and candidate.is_file()
    except (OSError, ValueError):
        return False


def _module_in_scope(module, paths, listed_paths, d6_root=None):
    """True when paths name or hold one failing module. Any doubt says True.

    A bare name the D6 shows as one existing file in a fixed test directory is
    that file and is judged by its full path, as before #3610's listed-file
    match; when another listed file of that file name also exists in the D6,
    the name is doubt. Otherwise a bare name is matched to the Task's own
    listed files (_module_in_write with listed_paths).
    """
    if type(module) is str and '/' not in module:
        resolved = _resolve_bare_modules([module], d6_root)[0]
        if resolved != module:
            others = [path for path in _listed_module_files(module, listed_paths)
                      if path != resolved]
            if any(_d6_holds_file(path, d6_root) for path in others):
                return True
            return _module_in_write(resolved, paths, listed_paths)
    return _module_in_write(module, paths, listed_paths)


def _outside_write_stems(record, modules, d6_root=None):
    """The failing module names when every one lies outside the write list, else None."""
    stems = _failing_module_stems(modules)
    write_paths = _task_write_paths(record)
    if stems is None or write_paths is None:
        return None
    # One file named twice (bare name and full path) is judged by the full path:
    # the bare name must not stand for another directory's file that a write path
    # happens to share the base name with.
    # A bare name is matched to the Task's own listed files (write and read) as
    # well, so a test file outside the two fixed test directories is judged as
    # the file it is; two listed files of that name are doubt, so no stop. A
    # bare name the D6 shows as one fixed-directory file stays that file.
    read_paths = _task_read_paths(record)
    listed = list(write_paths) + (list(read_paths) if read_paths is not None else [])
    if any(_module_in_scope(module, write_paths, listed, d6_root)
           for module in _distinct_modules(modules)):
        return None
    return stems


# #3610: the read-list side of #3319. A failing test file outside the Task read
# list is one the Developer cannot even see, so a counted repair cannot answer
# it. When the same such set fails again after the last counted repair, advance
# stops with this code and names the files, so the PM can widen read.
SAME_OUT_OF_READ_FAILURE = 'SAME_FAILURE_OUTSIDE_READ_SCOPE'
SAME_OUT_OF_READ_NEXT = (
    'the PM records a PM_SPEC_CORRECTION or a split child that adds these failing '
    'test files to read (and to write when the repair must edit them); no further '
    'counted repair is opened')


def _task_read_paths(record):
    """The Task's read paths as a list of strings, or None when unreadable."""
    developer = record.get('developer') if type(record) is dict else None
    paths = developer.get('read_paths') if type(developer) is dict else None
    if (type(paths) is not list or not paths or
            any(type(item) is not str or not item.strip() for item in paths)):
        return None
    return paths


def _outside_read_stems(record, modules, d6_root=None):
    """The failing module names when every one lies outside read, else None.

    The Developer may read its read and its write paths, so both count as
    visible. An unreadable read or write list, or any doubt about one module,
    says None, so the existing routing runs unchanged.
    """
    stems = _failing_module_stems(modules)
    read_paths = _task_read_paths(record)
    write_paths = _task_write_paths(record)
    if stems is None or read_paths is None or write_paths is None:
        return None
    visible = list(read_paths) + list(write_paths)
    # A bare name is also matched to the Task's own listed files by file name,
    # so a visible test file outside the fixed test directories counts as seen.
    # A bare name whose only nameable files the D6 shows absent, while the
    # Task lists a file of that name, is doubt: the stop must not name them.
    if any(_module_in_scope(module, visible, visible, d6_root) or
           _bare_module_unnameable(module, visible, d6_root)
           for module in _distinct_modules(modules)):
        return None
    return stems


def _outside_read_files(modules, d6_root):
    """The repository paths of the failing test files, for the PM to add to read.

    A bare name the D6 shows as one file is that file; otherwise every test
    directory it may live in is named.
    """
    files = []
    for module in _resolve_bare_modules(_distinct_modules(modules), d6_root):
        files.extend(_module_candidate_paths(module))
    return sorted(set(files))


def _listed_stop_names(record, modules, stems, d6_root):
    """The stem names for the write stop, each with its one Task-listed file.

    A bare name that stays bare (no full path beside it, no single file the D6
    shows in a fixed test directory) and that the Task's write and read lists
    hold exactly one file of (_listed_module_files) is named with that real
    path, so the PM can correct the Task. A listed file the D6 shows absent is
    never named. Every other name is the stem alone, as before.
    """
    write_paths = _task_write_paths(record) or []
    read_paths = _task_read_paths(record) or []
    listed = list(write_paths) + list(read_paths)
    has_root = type(d6_root) is str and os.path.isdir(d6_root)
    files = {}
    for module in _resolve_bare_modules(_distinct_modules(modules), d6_root):
        if type(module) is not str or '/' in module:
            continue
        found = _listed_module_files(module, listed)
        if len(found) == 1 and (not has_root or _d6_holds_file(found[0], d6_root)):
            files[ci_failure_overlap._module_name(module)] = found[0]
    return [f'{stem} ({files[stem]})' if stem in files else stem for stem in stems]


TEST_REPAIR_SCOPE_NEXT = (
    'the PM records a PM_SPEC_CORRECTION that adds these failing test files to '
    'read (and to write when the repair must edit them); no repair was claimed '
    'or counted')


def _test_repair_scope_stop(exc):
    """#3775: (step, codes, result) for a TEST_REPAIR_SCOPE_MISSING repair refusal.

    The result names the failing test files the refusal carries (at most
    review_repair.TEST_REPAIR_SCOPE_MAX_PATHS) and the PM's next step.
    """
    return _test_repair_scope_result(getattr(exc, 'review_repair_paths', None))


def _test_repair_scope_precheck(record, executor_task, d6, failure_receipt):
    """#3775 security v93 F1: the scope stop, judged before advance's shortcuts.

    For a new test repair on a FAIL receipt, a failing test module in neither
    the Task read nor write stops with TEST_REPAIR_SCOPE_MISSING before the
    same-failure (#3319) and repair-limit (TEST_FAIL_LIMIT_REACHED) shortcuts,
    so those older codes never hide it. A live repair claim on the head is left
    to review_repair, which replays it before its own gate. Returns the
    (step, codes, result) stop, or None when the repair path is unchanged.

    #4106: judged first here, a failing module that ran no test and has no file
    of its name tracked at the head stops with TEST_FILE_ABSENT_AT_HEAD, also
    when another failing module is tracked, so the absent file never reaches a
    Developer.
    """
    head = d6.get('result_head') if type(d6) is dict else None
    if type(record) is not dict or type(head) is not str or _live_repair_claim(record, head):
        return None
    absent = _test_files_absent(record, executor_task, head,
                                lambda: review_repair.no_test_modules(failure_receipt))
    if absent:
        return _test_file_absent_result(absent, head)
    try:
        details, _extra_read = _remote_test_failure_details(
            failure_receipt, executor_task, d6.get('root'))
    except Exception:
        # The receipt's own failing modules still decide (review_repair reads both).
        details = None
    try:
        missing = review_repair.test_repair_scope_missing(
            record, record.get('developer'), failure_receipt, details,
            executor_task, head)
    except Exception:
        return None
    if not missing:
        return None
    return _test_repair_scope_result(missing)


def _ci_test_repair_scope_precheck(record, executor_task, d6, failing_modules, run,
                                   no_test_modules=()):
    """#3775: the scope stop for a hosted workflow job failure, before the shortcuts.

    failing_modules are the failing test modules advance read from the failed
    check. As for a FAIL receipt, a module that maps to exactly one tracked test
    file in neither the Task read nor write stops with TEST_REPAIR_SCOPE_MISSING
    before the same-failure and repair-limit shortcuts; a live repair claim on
    the head is left to review_repair's replay. Returns the (step, codes,
    result) stop naming the check, or None when the repair path is unchanged.

    #4106: no_test_modules are the modules the check shows ran no test
    (_ci_no_test_modules). One with no file of its name tracked at the head
    stops first with TEST_FILE_ABSENT_AT_HEAD, whatever the other modules are.
    """
    head = d6.get('result_head') if type(d6) is dict else None
    if type(record) is not dict or type(head) is not str or _live_repair_claim(record, head):
        return None
    absent = _test_files_absent(record, executor_task, head, lambda: list(no_test_modules or ()))
    if absent:
        return _ci_test_repair_scope_result(_test_file_absent_result(absent, head), run, head)
    if type(failing_modules) is not list or not failing_modules:
        return None
    try:
        missing = review_repair.test_repair_scope_missing(
            record, record.get('developer'), None,
            review_repair.ci_failure_scope_details({'failing_modules': failing_modules}),
            executor_task, head)
    except Exception:
        return None
    if not missing:
        return None
    return _ci_test_repair_scope_result(_test_repair_scope_result(missing), run, head)


def _ci_test_repair_scope_result(stop, run, head):
    """A CI TEST_REPAIR_SCOPE_MISSING stop whose result also names the check and head."""
    step, codes, result = stop
    if type(run) is dict:
        result = dict(result, check=run.get('name'), check_run_id=run.get('id'), head=head)
    return step, codes, result


def _test_repair_scope_result(raw):
    """(step, codes, result) of a TEST_REPAIR_SCOPE_MISSING stop naming raw's files."""
    code = review_repair.TEST_REPAIR_SCOPE_MISSING
    files = ([path for path in raw if type(path) is str and path]
             [:review_repair.TEST_REPAIR_SCOPE_MAX_PATHS]
             if type(raw) in (list, tuple) else [])
    result = {
        'code': code,
        'failing_test_files': files,
        'next_step': TEST_REPAIR_SCOPE_NEXT,
        'message': (
            f"The failing test files ({', '.join(files) or 'unavailable'}) are in "
            f"neither the Task read nor write list, so no repair can answer them. "
            f"Next step: {TEST_REPAIR_SCOPE_NEXT}."),
    }
    return 'STOPPED', [code], result


TEST_FILE_ABSENT_NEXT = (
    'the PM brings the PR branch up to date with main so the tests run again on '
    'the new head; no test repair was claimed or counted')


def _test_files_absent(record, executor_task, head, modules_call):
    """#4106: review_repair.test_files_absent_at_head on modules_call(); [] on any error."""
    try:
        return review_repair.test_files_absent_at_head(
            record, modules_call(), executor_task, head)
    except Exception:
        return []


def _test_file_absent_result(raw, head):
    """#4106: (step, codes, result) of a TEST_FILE_ABSENT_AT_HEAD stop naming raw's modules."""
    code = review_repair.TEST_FILE_ABSENT_AT_HEAD
    modules = ([item for item in raw if type(item) is str and item]
               [:review_repair.TEST_FILE_ABSENT_MAX_MODULES]
               if type(raw) in (list, tuple) else [])
    head = head if type(head) is str else None
    result = {
        'code': code,
        'absent_test_modules': modules,
        'head': head,
        'next_step': TEST_FILE_ABSENT_NEXT,
        'message': (
            f"The failing test modules ({', '.join(modules) or 'unavailable'}) ran no "
            f"test and no test file of that name is tracked at head "
            f"{head or 'unavailable'}, so the branch is behind. "
            f"Next step: {TEST_FILE_ABSENT_NEXT}."),
    }
    return 'STOPPED', [code], result


def _test_file_absent_stop(exc):
    """#4106: the stop for a TEST_FILE_ABSENT_AT_HEAD repair refusal."""
    return _test_file_absent_result(getattr(exc, 'review_repair_modules', None),
                                    getattr(exc, 'review_repair_head', None))


def _ci_no_test_modules(run, shard_job_ids, fetch, *, shard_logs=False):
    """#4106: the test modules a failed check shows ran no test (unittest loader failures).

    Read from the check run's own output and, when that names no failing test,
    from the failed shard job logs and then the check's own job log, stopping
    at the first log that names a failing test, as _ci_failure_details reads
    them. A log that cannot be read is skipped; fetch is the caller's cache.

    Security v91 F2: with shard_logs, an output that names failing tests also
    has every failed shard job log read, so an absent module in any shard is found.
    Security v91 F1 (head 2e8dcc85): with shard_logs, an output that names no
    failing test also has every failed shard job log read, not only up to the
    first one naming a failure; the check's own job log is then read only when
    no shard log named a failing test, as before.
    """
    output = run.get('output') if type(run) is dict else None
    parts = ([output.get(key) for key in ('title', 'summary', 'text')
              if type(output.get(key)) is str and output.get(key)]
             if type(output) is dict else [])
    text = '\n'.join(parts)
    if not _failing_test_names(text):
        _workflow_run_id, job_id = _ci_run_identity(run)
        named = False
        if shard_logs:
            for target in shard_job_ids or ():
                try:
                    log_text = _ci_job_log_text(fetch(target))
                except Exception:
                    continue
                if type(log_text) is str and log_text:
                    text = text + '\n' + log_text
                    if _failing_test_names(log_text):
                        named = True
            job_ids = [job_id] if job_id is not None and not named else []
        else:
            job_ids = list(shard_job_ids or ()) + ([job_id] if job_id is not None else [])
        for target in job_ids:
            try:
                log_text = _ci_job_log_text(fetch(target))
            except Exception:
                continue
            if type(log_text) is str and _failing_test_names(log_text):
                text = text + '\n' + log_text
                break
    elif shard_logs:
        for target in shard_job_ids or ():
            try:
                log_text = _ci_job_log_text(fetch(target))
            except Exception:
                continue
            if type(log_text) is str and log_text:
                text = text + '\n' + log_text
    return review_repair.loader_failed_modules(text)


def _same_failure_code(result):
    """The stop code of a repeated out-of-scope failure result."""
    if type(result) is dict and 'outside_read_files' in result:
        return SAME_OUT_OF_READ_FAILURE
    return SAME_OUT_OF_WRITE_FAILURE


_HEX64 = re.compile(r'[0-9a-f]{64}')


def _last_counted_test_repair(related, number, head):
    """The newest counted test repair claim, or None.

    Only the newest live claim of this PR counts, and only when it is a test
    (EC2 or CI) repair that was dispatched for another head than the current one
    and that names the identity of the failure it answered (packet_sha256).
    A replaced (FAILED) claim is skipped.
    """
    claims = related.get('repair_claims', []) if type(related) is dict else []
    if type(claims) is not list:
        return None
    live = [item for item in claims if type(item) is dict and
            item.get('pr') == number and item.get('state') != 'FAILED']
    if not live:
        return None
    last = live[-1]
    previous_head = last.get('head_sha')
    answered = last.get('packet_sha256')
    if (review_repair.ec2_claim_kind(last) is None or last.get('state') != 'DISPATCHED' or
            type(previous_head) is not str or _HEX40.fullmatch(previous_head) is None or
            previous_head == head or
            type(answered) is not str or _HEX64.fullmatch(answered) is None):
        return None
    return last


def _same_out_of_write_failure(record, related, number, head, current_modules,
                               previous_failures, d6_root=None):
    """Return the stop result for a repeated out-of-write failure set, else None.

    current_modules are the failing modules of this failure. previous_failures is
    called with the head of the last counted test repair and returns the failures
    recorded on that head, one per path (EC2 or hosted receipt, hosted CI check)
    as an (identity, failing modules) pair, or None for a path that cannot be
    read. The identity is the packet identity a repair claim stores, so only the
    failure the last counted repair answered is compared; a different failure on
    the same head never matches. The stop fires when that failure lists the
    current set. Any doubt, a module inside the write list, or a different set
    returns None, so the existing routing runs unchanged. d6_root lets a bare
    module name be resolved to its one existing file. Callers run this before
    the repair-count limit, so a repeated failure gives this stop even on the
    last counted repair.

    #3610: when every failing file is also outside the Task read list (read and
    write both unseen), the result names those files under outside_read_files
    and the caller stops with SAME_OUT_OF_READ_FAILURE instead
    (_same_failure_code). Otherwise the #3319 result is returned unchanged.
    """
    current = _outside_write_stems(record, current_modules, d6_root)
    if current is None:
        return None
    # #3610: every failing file outside read is outside write as well (the
    # Developer reads read and write), so the read stop is the narrower case of
    # this one and is chosen first. It is judged on the record alone, so the
    # same inputs always give the same code.
    outside_read = _outside_read_stems(record, current_modules, d6_root)
    claim = _last_counted_test_repair(related, number, head)
    if claim is None:
        return None
    previous_head, answered = claim['head_sha'], claim['packet_sha256']
    try:
        matched = False
        for found in previous_failures(previous_head):
            if (type(found) is tuple and len(found) == 2 and found[0] == answered and
                    _failing_module_stems(found[1]) is not None and
                    _module_sets_match(found[1], current_modules, d6_root)):
                matched = True
                break
    except Exception:
        return None
    if not matched:
        return None
    names = ', '.join(current)
    if outside_read is not None:
        files = _outside_read_files(current_modules, d6_root)
        return {
            'failing_modules': current,
            'outside_read_files': files,
            'head': head,
            'previous_head': previous_head,
            'next_step': SAME_OUT_OF_READ_NEXT,
            'message': (
                f"The failing test files ({', '.join(files)}) are outside the Task "
                f"read list, so the Developer cannot see them, and the failing set "
                f"({names}) is the same as after the last counted repair (failed "
                f"head {previous_head}); no further counted repair is opened. Next "
                f"step: {SAME_OUT_OF_READ_NEXT}."),
        }
    # A bare name that is one of the Task's own listed (read-only) files is
    # named with that real path; the sentence is otherwise unchanged.
    write_names = ', '.join(_listed_stop_names(record, current_modules, current, d6_root))
    return {
        'failing_modules': current,
        'head': head,
        'previous_head': previous_head,
        'next_step': SAME_OUT_OF_WRITE_NEXT,
        'message': (
            f"The failing test modules ({write_names}) are outside the Task write list and "
            f"are the same as after the last counted repair (failed head "
            f"{previous_head}); no further counted repair is opened. Next step: "
            f"{SAME_OUT_OF_WRITE_NEXT}."),
    }


def _ci_check_failing_modules(run, head, linux_check, github_get, job_log_fetch,
                              mac_check=None):
    """Failing test modules of one failed check run, as the CI routing reads them."""
    modules = _failing_test_modules(run)
    if (not modules and run.get('conclusion') == 'failure' and
            run.get('name') in (linux_check, mac_check)):
        shard_job_ids = _failed_check_shard_job_ids(
            run, head, github_get, linux_check, mac_check)
        if shard_job_ids:
            modules = _shard_log_failing_modules(shard_job_ids, job_log_fetch=job_log_fetch)
    return modules


def _claim_packet_sha(packet):
    """The packet_sha256 a repair claim stores for a remote-test packet."""
    return hashlib.sha256(json.dumps(
        packet, ensure_ascii=True, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def _ci_claim_identity_sha(record, number, executor_task, head, check_name, check_run_id):
    """The packet_sha256 a repair claim stores for one failed CI check run.

    It is the identity review_repair._ci_failure binds: Task, PR, executor, head,
    check name and check run.
    """
    identity = {'kind': 'CI', 'task': record['task_id'], 'pr': number,
                'executor_task': executor_task, 'head': head, 'check_name': check_name,
                'check_run_id': check_run_id, 'conclusion': 'failure'}
    return hashlib.sha256(json.dumps(
        identity, ensure_ascii=True, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def _previous_ci_failure(record, number, executor_task, name, previous_head, linux_check,
                         github_get, job_log_fetch, mac_check=None):
    """(claim identity, failing modules) of the named check at previous_head, or None."""
    if type(name) is not str or not callable(github_get):
        return None
    previous_run = _newest_check_run(previous_head, name, github_get)
    if (type(previous_run) is not dict or
            previous_run.get('conclusion') not in ('failure', 'timed_out')):
        return None
    run_id = previous_run.get('id')
    if (type(run_id) is not int or isinstance(run_id, bool) or run_id < 1 or
            previous_run.get('name') != name):
        return None
    modules = _ci_check_failing_modules(
        previous_run, previous_head, linux_check, github_get, job_log_fetch,
        mac_check=mac_check)
    return (_ci_claim_identity_sha(record, number, executor_task, previous_head, name, run_id),
            modules)


def _receipt_failing_modules(receipt, d6_root):
    """Resolved failing module paths of a FAIL receipt, or None unless all resolve."""
    if type(receipt) is not dict:
        return None
    excerpt = receipt.get('failure_excerpt')
    candidates = _remote_receipt_module_candidates(
        receipt, excerpt if type(excerpt) is str else '')
    wanted = _failing_module_stems(candidates)
    resolved = _resolve_admissible_test_modules(candidates, d6_root)
    if wanted is None or _failing_module_stems(resolved) != wanted:
        return None
    return resolved


def _previous_receipt_failure(record, number, executor_task, d6, previous_head):
    """(claim identity, failing modules) of the FAIL receipt on previous_head, or None.

    The identity is the packet_sha256 the repair claim for that receipt stores,
    built by the same review_repair packet builder and details as the repair.
    """
    status, _, previous_receipt = _remote_repair_status(
        record, dict(d6, result_head=previous_head))
    if status != 'FAIL':
        return None
    modules = _receipt_failing_modules(previous_receipt, d6.get('root'))
    if modules is None:
        return None
    details, _ = _remote_test_failure_details(previous_receipt, executor_task, d6.get('root'))
    packet = review_repair._remote_test_failure(
        record, executor_task=executor_task, pr_number=number,
        receipt=previous_receipt, details=details)
    return _claim_packet_sha(packet), modules


def _previous_completion_failure(record, number, executor_task, previous_head):
    """(claim identity, failing test paths) of the completion failure on previous_head, or None.

    #3494: read from the stored completion record the caller holds, which is
    rebuilt on every completion call. It answers only while that record still
    holds the failure of previous_head; any other state gives None, so the
    existing routing runs unchanged.
    """
    source = task_submission_cli.completion_test_failure_source(
        record, executor_task=executor_task)
    if source['head'] != previous_head:
        return None
    paths = [item['path'] for item in source['failing_tests']]
    identity = review_repair.completion_test_identity_sha(
        task_id=record['task_id'], pr_number=number, executor_task=executor_task,
        head=previous_head,
        failures=[(item['path'], item['output_sha256']) for item in source['failing_tests']])
    return identity, paths


def _previous_failures(record, number, executor_task, d6, previous_head, *, check_names,
                       linux_check, github_get, job_log_fetch, mac_check=None):
    """Yield the failures on previous_head the last counted repair may have answered.

    The earlier failure may be an EC2 or hosted remote-test receipt, a failed
    hosted-CI check or a failed LOCAL completion test run (#3494), whichever path
    the current failure arrives on, so all are read: the receipt first, then each
    named check, then the stored completion failure. Each is an (identity,
    failing modules) pair; the caller keeps only the one whose identity is the
    failure the repair claim answered. A source that cannot be read yields None,
    never a guess.
    """
    try:
        yield _previous_receipt_failure(record, number, executor_task, d6, previous_head)
    except Exception:
        yield None
    for name in check_names:
        try:
            yield _previous_ci_failure(
                record, number, executor_task, name, previous_head, linux_check,
                github_get, job_log_fetch, mac_check=mac_check)
        except Exception:
            yield None
    try:
        yield _previous_completion_failure(record, number, executor_task, previous_head)
    except Exception:
        yield None


def _same_out_of_write_remote_failure(record, related, number, executor_task, d6, receipt, *,
                                      profile=None, github_get=None, job_log_fetch=None):
    """#3319 for an EC2 or hosted remote-test FAIL receipt on the current head.

    profile is the resolved CI profile (None when unavailable); with github_get
    it lets the earlier failure be found on the hosted-CI checks as well.
    """
    d6_root = d6.get('root') if type(d6) is dict else None
    head = d6.get('result_head') if type(d6) is dict else None
    current = _receipt_failing_modules(receipt, d6_root)
    if current is None:
        return None
    if profile is None:
        check_names, linux_check, mac_check = (), None, None
    else:
        linux_check = profile.linux_code_check
        mac_check = profile.macos_check
        check_names = (linux_check, mac_check)
    fetch = _read_ci_job_log if job_log_fetch is None else job_log_fetch

    def previous(previous_head):
        return _previous_failures(
            record, number, executor_task, d6, previous_head, check_names=check_names,
            linux_check=linux_check, github_get=github_get, job_log_fetch=fetch,
            mac_check=mac_check)

    return _same_out_of_write_failure(
        record, related, number, head, current, previous, d6_root)


def _ci_rerun_event_id(task_id, head, check_name, status):
    """Deterministic 32-hex event ID for one CI rerun marker on a Task."""
    return hashlib.sha256(
        f'GITHUB\0ci_rerun\0{task_id}\0{head}\0{check_name}\0{status}'.encode('utf-8')
    ).hexdigest()[:32]


def _has_ci_rerun_marker(record, task_id, head, check_name, status=CI_RERUN_REQUESTED):
    """True when the Task already records this CI rerun marker for (head, check_name)."""
    if type(record) is not dict or type(task_id) is not str or type(head) is not str or type(check_name) is not str:
        return False
    target = _ci_rerun_event_id(task_id, head, check_name, status)
    events = record.get('completion_events')
    tombstones = record.get('completion_event_tombstones')
    known = (list(events) if type(events) is list else []) + (
        list(tombstones) if type(tombstones) is list else [])
    return any(type(item) is dict and item.get('event_id') == target for item in known)


_CI_RERUN_SIDECAR_MAX_BYTES = 1024 * 1024


def _ci_rerun_sidecar_name(store, task_id):
    """Filename for the Task's CI rerun metadata sidecar in store, or None."""
    if (store is None or
            not callable(getattr(store, '_dirfd', None)) or
            not callable(getattr(store, '_read_sidecar_at', None)) or
            not callable(getattr(store, '_write_sidecar_at', None))):
        return None
    if type(task_id) is not str or TASK_ID.fullmatch(task_id) is None:
        return None
    return f'.{task_id}.ci-rerun.json'


def _read_ci_rerun_sidecar(store, task_id):
    """Read the Task's CI rerun sidecar dict, or {} when absent/unreadable."""
    name = _ci_rerun_sidecar_name(store, task_id)
    if name is None:
        return {}
    directory = None
    try:
        directory = store._dirfd(create=False)
        if directory is None:
            return {}
        data = store._read_sidecar_at(
            directory, name,
            max_bytes=_CI_RERUN_SIDECAR_MAX_BYTES,
            code='CI_RERUN_RECORD',
        )
        return data if type(data) is dict else {}
    except Exception:
        return {}
    finally:
        if directory is not None:
            os.close(directory)


def _ci_rerun_attempt_1_entry(store, task_id, head, check_name):
    """Return the stored attempt_1 dict from the CI rerun sidecar, or None."""
    data = _read_ci_rerun_sidecar(store, task_id)
    by_head = data.get(head) if type(data) is dict else None
    entry = by_head.get(check_name) if type(by_head) is dict else None
    attempt_1 = entry.get('attempt_1') if type(entry) is dict else None
    return attempt_1 if type(attempt_1) is dict else None


def _write_ci_rerun_sidecar(store, task_id, head, check_name, entry):
    """Persist CI rerun attempt metadata beside the Task record; raise if persistence fails."""
    name = _ci_rerun_sidecar_name(store, task_id)
    if name is None:
        raise LLMToolError('CI_RERUN_RECORD_UNAVAILABLE')
    directory = store._dirfd(create=True)
    try:
        existing = store._read_sidecar_at(
            directory, name,
            max_bytes=_CI_RERUN_SIDECAR_MAX_BYTES,
            code='CI_RERUN_RECORD',
        )
        data = existing if type(existing) is dict else {}
        by_head = data.get(head)
        if type(by_head) is not dict:
            by_head = {}
        by_head[check_name] = entry
        data[head] = by_head
        raw = _json_bytes(data)
        if len(raw) > _CI_RERUN_SIDECAR_MAX_BYTES:
            raise LLMToolError('CI_RERUN_RECORD_UNAVAILABLE')
        store._write_sidecar_at(directory, name, raw, code='CI_RERUN_RECORD')
    finally:
        os.close(directory)


def _update_ci_rerun_sidecar(store, task_id, head, check_name, **fields):
    """Update fields in an existing CI rerun sidecar entry; ignore write errors."""
    data = _read_ci_rerun_sidecar(store, task_id)
    by_head = data.get(head)
    entry = by_head.get(check_name) if type(by_head) is dict else None
    if type(entry) is not dict:
        return
    updated = dict(entry, **fields)
    try:
        _write_ci_rerun_sidecar(store, task_id, head, check_name, updated)
    except Exception:
        pass


def _update_ci_rerun_sidecar_outcome(store, task_id, head, check_name, outcome, attempt_2=None):
    """Update the outcome (and optional attempt_2 details) in the CI rerun sidecar."""
    fields = {
        'outcome': outcome,
        'outcome_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
    if attempt_2 is not None:
        fields['attempt_2'] = attempt_2
    _update_ci_rerun_sidecar(store, task_id, head, check_name, **fields)


def _ci_rerun_pass_pending(record, task_id, head, check_name):
    """True when an accepted CI rerun on (head, check_name) has no final marker yet."""
    return (
        _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_REQUESTED) and
        _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_ACCEPTED) and
        not _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_REFUSED) and
        not _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_PASSED) and
        not _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_FAILED))


def _record_ci_rerun_passed(store, record, task_id, number, head, check_name):
    """Record that the accepted CI rerun on (head, check_name) passed."""
    try:
        _record_ci_rerun_marker(
            store, record, task_id, number, head, check_name, CI_RERUN_PASSED)
        _update_ci_rerun_sidecar_outcome(
            store, task_id, head, check_name, CI_RERUN_PASSED)
    except Exception:
        pass


def _record_ci_rerun_marker(store, record, task_id, number, head, check_name, status,
                            *, workflow_run_id=None):
    """Record a durable CI rerun marker on the Task via github_events._record."""
    if store is None or type(record) is not dict or type(number) is not int or number < 1:
        raise LLMToolError('CI_RERUN_RECORD_UNAVAILABLE')
    event_id = _ci_rerun_event_id(task_id, head, check_name, status)
    return github_events._record(
        store, record, 'github-task-advance', event_id, number,
        workflow_run_id, 'ci_rerun', status, head)


def _ci_rerun_pr_changed_test_stems(number, github_get):
    """Return the set of test module stems added or changed by the PR, or None on doubt."""
    resolved = _admission_test_profile()
    if resolved is None:
        return None
    files, files_code = _pr_files(number, github_get)
    if files_code is not None or type(files) is not list:
        return None
    stems = set()
    for item in files:
        if type(item) is not dict:
            return None
        path, status = item.get('filename'), item.get('status')
        if type(path) is not str or not path:
            return None
        if status == 'removed':
            continue
        try:
            stem = _admission_test_module_stem(resolved, path)
        except Exception:
            return None
        if stem is not None:
            stems.add(stem)
    return stems


def _failing_module_is_pr_changed_test(failing_modules, pr_changed_stems):
    """True when any failing module is a PR-changed test module, or when PR tests are unknown."""
    if pr_changed_stems is None:
        return True
    if not failing_modules or not pr_changed_stems:
        return False
    for module in failing_modules:
        stem = ci_failure_overlap._module_name(module)
        if stem is None or stem in pr_changed_stems:
            return True
    return False


def _rerun_ci_failed_jobs(workflow_run_id, *, gh_runner=None, root=None):
    """Request GitHub Actions to re-run failed jobs of workflow_run_id."""
    if type(workflow_run_id) is not int or isinstance(workflow_run_id, bool) or workflow_run_id < 1:
        raise LLMToolError('CI_RERUN_REFUSED')
    slug = task_completion._trusted_slug()
    if type(slug) is not str or re.fullmatch(
            r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', slug) is None:
        raise LLMToolError('CI_RERUN_REFUSED')
    runner = _publish_run_gh if gh_runner is None else gh_runner
    result = runner(root or os.getcwd(), [
        'api', '--method', 'POST',
        f'repos/{slug}/actions/runs/{workflow_run_id}/rerun-failed-jobs'])
    if getattr(result, 'returncode', 1) != 0:
        raise LLMToolError('CI_RERUN_REFUSED')


def _screen_ci_failing_tests(failing_tests):
    """Screen CI failing test identifiers with the same screen CI repair applies."""
    if failing_tests:
        task_submission_cli._screen_text(
            ', '.join(failing_tests), review_repair.CI_EXCERPT_MAX_BYTES + 1024)


def _is_later_ci_rerun_attempt(store, task_id, head, check_name, run, github_get):
    """True when run is completed and shown to be a later attempt than attempt_1."""
    if type(run) is not dict or run.get('status') != 'completed':
        return False
    attempt_1 = _ci_rerun_attempt_1_entry(store, task_id, head, check_name)
    if attempt_1 is None:
        return False
    prev_check_id = attempt_1.get('check_run_id')
    curr_check_id = run.get('id')
    if (type(prev_check_id) is not int or isinstance(prev_check_id, bool) or prev_check_id < 1 or
            type(curr_check_id) is not int or isinstance(curr_check_id, bool) or curr_check_id < 1):
        return False
    if curr_check_id > prev_check_id:
        return True
    if curr_check_id < prev_check_id or not callable(github_get):
        return False
    wf_id, job_id = _ci_run_identity(run)
    if wf_id is None or job_id is None:
        return False
    prev_attempt = attempt_1.get('workflow_attempt', 1)
    if type(prev_attempt) is not int or isinstance(prev_attempt, bool) or prev_attempt < 1:
        prev_attempt = 1
    try:
        listing = github_get(f'actions/runs/{wf_id}/jobs?per_page=100')
    except Exception:
        return False
    jobs = listing.get('jobs') if type(listing) is dict else None
    if type(jobs) is not list:
        return False
    for job in jobs:
        if (type(job) is dict and job.get('id') == job_id and
                job.get('run_id') == wf_id and job.get('head_sha') == head and
                job.get('status') == 'completed'):
            run_attempt = job.get('run_attempt')
            if type(run_attempt) is int and not isinstance(run_attempt, bool) and run_attempt > prev_attempt:
                return True
    return False


def _ci_rerun_attempt_1_details(store, task_id, head, check_name, current_run,
                                d6_root, github_get, job_log_fetch):
    """Return attempt-1 evidence dict for rerun_attempt, reading sidecar then GitHub."""
    attempt_1 = _ci_rerun_attempt_1_entry(store, task_id, head, check_name)
    if attempt_1 is not None:
        out = {'attempt': 1, 'failing_tests': list(attempt_1.get('failing_tests') or [])}
        if type(attempt_1.get('failing_modules')) is list:
            out['failing_modules'] = list(attempt_1['failing_modules'])
        for key in ('check_run_id', 'workflow_run_id', 'job_id'):
            val = attempt_1.get(key)
            if type(val) is int and not isinstance(val, bool) and val >= 1:
                out[key] = val
        return out
    if callable(github_get) and type(current_run) is dict and type(current_run.get('id')) is int:
        try:
            checks = github_get(f'commits/{head}/check-runs?per_page=100')
        except Exception:
            checks = None
        runs = checks.get('check_runs') if type(checks) is dict else None
        if type(runs) is list:
            earlier = [
                item for item in runs
                if type(item) is dict and item.get('head_sha') == head and
                item.get('name') == check_name and
                type(item.get('id')) is int and item['id'] < current_run['id'] and
                item.get('status') == 'completed' and item.get('conclusion') == 'failure'
            ]
            if earlier:
                prev = max(earlier, key=lambda item: item['id'])
                prev_run = _read_check_run(head, check_name, prev['id'], github_get) or prev
                _ex, prev_tests, prev_mods, prev_wf, prev_job, _unavail = _ci_failure_details(
                    prev_run, d6_root, job_log_fetch=job_log_fetch, shard_job_ids=())
                _screen_ci_failing_tests(prev_tests)
                out = {'attempt': 1, 'check_run_id': prev['id'],
                       'failing_tests': prev_tests}
                if prev_mods:
                    out['failing_modules'] = prev_mods
                if type(prev_wf) is int and prev_wf >= 1:
                    out['workflow_run_id'] = prev_wf
                if type(prev_job) is int and prev_job >= 1:
                    out['job_id'] = prev_job
                return out
    return {'attempt': 1, 'failing_tests': []}


def _route_ci_failure(*, store, record, task_id, executor_task, number, d6, related,
                      run, fail_code, github_get, repair_review_call,
                      job_log_fetch=None, profile=_UNSET, plan=False,
                      ci_rerun_call=None, publish_gh_runner=None):
    """#1502 WP-D D11: route one completed exact-head required check that did not pass.

    Return (step, codes, result), or None when the conclusion keeps today's
    CI_FAILED result (neutral, skipped, stale, action_required). For a Linux
    code check ``failure`` when ``ci_rerun_before_repair_max`` allows, no rerun
    marker exists on the Task for this head and check, and no failing module is
    a PR-changed test module, records the marker and asks GitHub once to rerun
    failed jobs, returning WAITING_CI (#4045). Otherwise a failure goes back to
    the original Developer through review_repair on the shared EC2/CI count; an
    ENV conclusion waits uncounted without re-running CI.
    An explicit ``profile`` names the Mac check; one that does not validate
    refuses with MERGE_CI_PROFILE_INVALID (#2793 A13.0 slice 6).
    """
    if profile is _UNSET:
        try:
            resolved = _default_ci_profile()
        except mac_full_due.ProfileError:
            return 'REFUSED', [MERGE_CI_PROFILE_INVALID], None
        mac_check = _MAC_CHECK if '_MAC_CHECK' in globals() else resolved.macos_check
        linux_check = (_LINUX_FLAG_CHECKS[0] if '_LINUX_FLAG_CHECKS' in globals()
                       else resolved.linux_code_check)
    else:
        try:
            profile = _resolve_ci_profile(profile)
        except mac_full_due.ProfileError:
            return 'REFUSED', [MERGE_CI_PROFILE_INVALID], None
        mac_check, linux_check = profile.macos_check, profile.linux_code_check
    head = d6['result_head']
    conclusion = run['conclusion']
    # #3782: a cancelled required Mac job that no runner ever took is routed
    # through the existing Mac capacity classification, not a bare CI_ENV_CANCELLED.
    if conclusion == 'cancelled' and run.get('name') == mac_check:
        mac_capacity = _mac_capacity_cancel(run, head, github_get, number, profile=profile)
        if mac_capacity is not None:
            return mac_capacity
    if conclusion in _CI_ENV_CONCLUSIONS:
        return ('WAITING_ENV', ['CI_ENV_' + conclusion.upper()],
                {'check': run['name'], 'check_run_id': run['id'], 'head': head})
    if conclusion not in ('failure', 'timed_out'):
        return None
    if conclusion == 'failure' and run.get('name') == mac_check:
        mac_kind, mac_routed = _mac_capacity_check(
            run, head, github_get, number, profile=profile)
        if mac_kind in ('CAPACITY', 'RERUN_PENDING'):
            return mac_routed
        if mac_kind == 'UNREAD':
            return (
                'WAITING_CI',
                [MAC_CI_EVIDENCE_UNAVAILABLE],
                {
                    'check': run['name'],
                    'check_run_id': run['id'],
                    'head': head,
                },
            )
    action = _remote_fail_action(related, head)
    if action == 'REPAIR_OUTCOME_UNKNOWN':
        unknown = _unknown_repair_detail(related, head)
        if unknown is not None:
            return action, [action, unknown['reason']], unknown
        return action, [action], None
    if action == 'WAITING_REPAIR':
        return action, [action], None
    if action == 'DEVELOPER_START_FAILED':
        # #2188: the PM decides; no automatic retry and no new repair claim.
        return action, [action], _start_failed_repair(related, head)
    if action == 'DEVELOPER_ATTENTION':
        return action, ['REPAIR_TASK_RECORD_UNAVAILABLE'], None
    if action == 'PUBLISH':
        # The repair answered but the head did not move: nothing to publish.
        return 'REPAIR_RESULT_NOT_PUBLISHED', ['REPAIR_RESULT_NOT_PUBLISHED'], None
    if action == TEST_REPAIR_NO_CHANGE_STOP:
        # #3268: a no-change answer to a test repair is not retried.
        return action, [action], None
    retry_claim_id = None
    shard_job_ids = None
    fetch_log = _read_ci_job_log if job_log_fetch is None else job_log_fetch
    fetched_logs = {}

    def cached_job_log_fetch(target_job_id):
        if target_job_id not in fetched_logs:
            try:
                fetched_logs[target_job_id] = (True, fetch_log(target_job_id))
            except Exception as exc:
                fetched_logs[target_job_id] = (False, exc)
        ok, payload = fetched_logs[target_job_id]
        if not ok:
            raise payload
        return payload

    if action == 'REPAIR_RETRY':
        retry = next((item for item in reversed(related.get('repair_claims', []))
                      if type(item) is dict and item.get('head_sha') == head and
                      item.get('state') == 'DISPATCHED'), None)
        retry_claim_id = retry.get('repair_task_id') if type(retry) is dict else None
        if type(retry_claim_id) is not str:
            return 'CI_FAILED', [fail_code, 'REPAIR_CLAIM_UNAVAILABLE'], None
    else:
        if (not _failing_test_modules(run) and conclusion == 'failure' and
                run.get('name') in (linux_check, mac_check)):
            shard_job_ids = _failed_check_shard_job_ids(
                run, head, github_get, linux_check, mac_check)
        overlap_status, failing_modules = _ci_failure_overlap_status(
            run, record, number, github_get,
            shard_job_ids=shard_job_ids or (), job_log_fetch=cached_job_log_fetch,
            head=head)
        if overlap_status == ci_failure_overlap.NO_OVERLAP:
            # #4106 security v91 F1: a module that ran no test with no file tracked
            # at the head wins over the out-of-scope wait. Judged only from what is
            # already known: the check output and the logs the overlap read fetched.
            if not _live_repair_claim(record, head):

                def fetched_only(target_job_id):
                    if target_job_id not in fetched_logs:
                        raise LookupError('job log not fetched')
                    return cached_job_log_fetch(target_job_id)

                absent_stop = _ci_test_repair_scope_precheck(
                    record, executor_task, d6, [], run,
                    no_test_modules=_ci_no_test_modules(
                        run, shard_job_ids or (), fetched_only))
                if absent_stop is not None:
                    return absent_stop
            return (
                'WAITING_ENV',
                ['CI_FAILURE_OUTSIDE_PR_SCOPE'],
                {
                    'check': run['name'],
                    'check_run_id': run['id'],
                    'head': head,
                    'failing_modules': failing_modules,
                    'message': (
                        f"Failing test modules ({', '.join(failing_modules)}) are "
                        f"outside the PR's scope (NO_OVERLAP); no counted CI repair "
                        f"was opened. Wait or rerun CI."
                    ),
                },
            )
        # #3775: a failing test module in neither read nor write stops before the
        # same-failure and repair-limit shortcuts below; nothing is claimed or counted.
        # #4106: a module that ran no test with no file tracked at the head stops
        # first (TEST_FILE_ABSENT_AT_HEAD); a live claim is left to the replay.
        # Security v91 F2: the failed shard logs are read for it also when the
        # check output names failing tests, through the same per-job cache.
        if _live_repair_claim(record, head):
            no_test = []
        else:
            if (shard_job_ids is None and conclusion == 'failure' and
                    run.get('name') in (linux_check, mac_check)):
                shard_job_ids = _failed_check_shard_job_ids(
                    run, head, github_get, linux_check, mac_check)
            no_test = _ci_no_test_modules(run, shard_job_ids or (), cached_job_log_fetch,
                                          shard_logs=True)
        scope_stop = _ci_test_repair_scope_precheck(
            record, executor_task, d6, failing_modules, run, no_test_modules=no_test)
        if scope_stop is not None:
            return scope_stop
        # #3319: the same failing set outside write as after the last counted repair.
        # The earlier failure may be on this check, the other CI check, or an EC2 or
        # hosted remote-test receipt, so all three are read. It is judged before the
        # repair-count limit, so the last counted repair's repeat still names the
        # module set and the PM next step.
        same_failure = _same_out_of_write_failure(
            record, related, number, head, failing_modules,
            lambda previous_head: _previous_failures(
                record, number, executor_task, d6, previous_head,
                check_names=tuple(dict.fromkeys(
                    (run.get('name'), linux_check, mac_check))),
                linux_check=linux_check, github_get=github_get,
                job_log_fetch=cached_job_log_fetch, mac_check=mac_check),
            d6.get('root') if type(d6) is dict else None)
        if same_failure is not None:
            # #3610: outside read gives its own code; see _same_out_of_write_failure.
            return 'STOPPED', [_same_failure_code(same_failure)], same_failure
        if _test_family_used_up(record, number, head, store):
            return 'STOPPED', ['TEST_FAIL_LIMIT_REACHED'], None
    if type(d6.get('root')) is not str:
        return 'REFUSED', ['D6_BINDING_UNAVAILABLE'], None
    check_name = run.get('name')
    already_rerun = _has_ci_rerun_marker(record, task_id, head, check_name)
    if (action == 'REPAIR_REVIEW' and conclusion == 'failure' and
            check_name in (linux_check, mac_check) and not already_rerun):
        try:
            rerun_max = repair_policy.ci_rerun_before_repair_max()
        except Exception:
            rerun_max = 0
        if type(rerun_max) is int and rerun_max > 0:
            workflow_run_id, _job_id = _ci_run_identity(run)
            can_record = plan or (
                store is not None and
                callable(getattr(store, 'record_completion_event', None)) and
                type(record) is dict and bool(record))
            if workflow_run_id is not None and can_record:
                pr_changed_stems = _ci_rerun_pr_changed_test_stems(number, github_get)
                rerun_failing_modules = failing_modules
                if check_name == mac_check and not rerun_failing_modules:
                    if shard_job_ids is None:
                        shard_job_ids = _failed_mac_shard_job_ids(
                            run, head, github_get)
                    (_mac_excerpt, mac_tests, mac_modules, _mac_wf_id,
                     _mac_job_id, _mac_unavailable) = _ci_failure_details(
                        run, d6.get('root'), job_log_fetch=cached_job_log_fetch,
                        shard_job_ids=shard_job_ids or ())
                    _screen_ci_failing_tests(mac_tests)
                    rerun_failing_modules = mac_modules
                mac_modules_unreadable = (
                    check_name == mac_check and not rerun_failing_modules)
                if (not mac_modules_unreadable and
                        not _failing_module_is_pr_changed_test(
                            rerun_failing_modules, pr_changed_stems)):
                    if plan:
                        return ('WAITING_CI', [CI_RERUN_REQUESTED],
                                {'check': check_name, 'check_run_id': run['id'],
                                 'head': head, 'workflow_run_id': workflow_run_id})
                    if shard_job_ids is None and check_name in (linux_check, mac_check):
                        shard_job_ids = _failed_check_shard_job_ids(
                            run, head, github_get, linux_check, mac_check)
                    (_excerpt, attempt1_tests, attempt1_modules,
                     _wf_id, attempt1_job_id, _unavail) = _ci_failure_details(
                        run, d6.get('root'), job_log_fetch=cached_job_log_fetch,
                        shard_job_ids=shard_job_ids)
                    _screen_ci_failing_tests(attempt1_tests)
                    recorded = False
                    try:
                        _record_ci_rerun_marker(
                            store, record, task_id, number, head, check_name,
                            CI_RERUN_REQUESTED, workflow_run_id=workflow_run_id)
                        _write_ci_rerun_sidecar(
                            store, task_id, head, check_name, {
                                'head': head,
                                'check_name': check_name,
                                'workflow_run_id': workflow_run_id,
                                'accepted': False,
                                'outcome': None,
                                'attempt_1': {
                                    'attempt': 1,
                                    'check_run_id': run['id'],
                                    'workflow_run_id': workflow_run_id,
                                    'job_id': attempt1_job_id,
                                    'failing_tests': attempt1_tests,
                                    'failing_modules': attempt1_modules,
                                    'recorded_at': datetime.now(timezone.utc).strftime(
                                        '%Y-%m-%dT%H:%M:%SZ'),
                                },
                            })
                        recorded = True
                    except Exception:
                        recorded = False
                    if recorded:
                        invoke_rerun = ci_rerun_call or (
                            lambda wf_id: _rerun_ci_failed_jobs(
                                wf_id, gh_runner=publish_gh_runner,
                                root=d6.get('root')))
                        try:
                            invoke_rerun(workflow_run_id)
                        except Exception:
                            try:
                                _record_ci_rerun_marker(
                                    store, record, task_id, number, head, check_name,
                                    CI_RERUN_REFUSED, workflow_run_id=workflow_run_id)
                            except Exception:
                                pass
                            _update_ci_rerun_sidecar_outcome(
                                store, task_id, head, check_name, CI_RERUN_REFUSED)
                        else:
                            try:
                                _record_ci_rerun_marker(
                                    store, record, task_id, number, head, check_name,
                                    CI_RERUN_ACCEPTED, workflow_run_id=workflow_run_id)
                            except Exception:
                                pass
                            _update_ci_rerun_sidecar(
                                store, task_id, head, check_name,
                                accepted=True,
                                accepted_at=datetime.now(timezone.utc).strftime(
                                    '%Y-%m-%dT%H:%M:%SZ'))
                            return ('WAITING_CI', [CI_RERUN_REQUESTED],
                                    {'check': check_name, 'check_run_id': run['id'],
                                     'head': head, 'workflow_run_id': workflow_run_id})
    attempt_1_entry = (
        _ci_rerun_attempt_1_entry(store, task_id, head, check_name)
        if already_rerun and check_name in (linux_check, mac_check) and
        conclusion == 'failure'
        else None)
    is_accepted_rerun = (
        attempt_1_entry is not None and
        _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_ACCEPTED) and
        not _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_REFUSED)
    )
    if (is_accepted_rerun and
            not _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_FAILED) and
            not _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_PASSED) and
            not _is_later_ci_rerun_attempt(store, task_id, head, check_name, run, github_get)):
        workflow_run_id, _job_id = _ci_run_identity(run)
        return ('WAITING_CI', [CI_RERUN_REQUESTED],
                {'check': check_name, 'check_run_id': run['id'],
                 'head': head, 'workflow_run_id': workflow_run_id})
    profile = (record.get('developer') or {}).get('provider_profile')
    if profile in ('codex', 'claude') and shutil.which(profile) is None:
        return 'RUNTIME_NOT_ON_PATH', ['RUNTIME_NOT_ON_PATH'], None
    if plan:
        # #1019: a repair would start here; a lineage that bars it refuses.
        planned = _plan_action(record, 'REPAIR_REVIEW', [])
        if planned['step'] == 'REFUSED':
            return 'REFUSED', planned['codes'], None
        _probe_test_repair(TEST_REPAIR_KIND_CI, action == 'REPAIR_RETRY')
        return 'CI_FAILED', [], None
    if shard_job_ids is None:
        shard_job_ids = (
            _failed_check_shard_job_ids(run, head, github_get, linux_check, mac_check)
            if conclusion == 'failure' and run.get('name') in (linux_check, mac_check)
            else [])
    excerpt, failing_tests, failing_modules, workflow_run_id, job_id, details_unavailable = (
        _ci_failure_details(run, d6.get('root'), job_log_fetch=cached_job_log_fetch,
                            shard_job_ids=shard_job_ids))
    ci_failure = {
        'head': head,
        'check_name': run['name'],
        'check_run_id': run['id'],
        'conclusion': 'failure',
        'excerpt': excerpt,
        'failing_tests': failing_tests,
        'failing_modules': failing_modules,
        'details_unavailable': details_unavailable,
    }
    if workflow_run_id is not None and job_id is not None:
        ci_failure['workflow_run_id'] = workflow_run_id
        ci_failure['job_id'] = job_id
    if is_accepted_rerun:
        _screen_ci_failing_tests(failing_tests)
        if not _has_ci_rerun_marker(record, task_id, head, check_name, CI_RERUN_FAILED):
            try:
                _record_ci_rerun_marker(
                    store, record, task_id, number, head, check_name,
                    CI_RERUN_FAILED, workflow_run_id=workflow_run_id)
            except Exception:
                pass
        _update_ci_rerun_sidecar_outcome(
            store, task_id, head, check_name, CI_RERUN_FAILED, attempt_2={
                'attempt': 2,
                'check_run_id': run['id'],
                'workflow_run_id': workflow_run_id,
                'job_id': job_id,
                'failing_tests': failing_tests,
                'failing_modules': failing_modules,
                'recorded_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            })
        ci_failure['rerun_attempt'] = _ci_rerun_attempt_1_details(
            store, task_id, head, check_name, run, d6.get('root'),
            github_get, cached_job_log_fetch)
    invoke = repair_review_call or review_repair.repair_review
    try:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            value = invoke(store=store, task_id=task_id, executor_task=executor_task,
                           pr_number=number, auto_review=False, github_get=github_get,
                           retry_claim_id=retry_claim_id, ci_failure=ci_failure,
                           auto=True)
        emitted = captured.getvalue().strip()
        try:
            result = json.loads(emitted) if emitted else value
        except (TypeError, ValueError):
            result = value
    except Exception as exc:
        code = _refusal(exc, 'review_repair_code')
        if code == 'REPAIR_LIMIT_REACHED':
            return 'STOPPED', ['TEST_FAIL_LIMIT_REACHED'], None
        if code == review_repair.TEST_REPAIR_SCOPE_MISSING:
            # #3775: a failing test module in neither read nor write; nothing
            # was claimed or counted.
            return _ci_test_repair_scope_result(_test_repair_scope_stop(exc), run, head)
        if code == review_repair.TEST_FILE_ABSENT_AT_HEAD:
            # #4106: the branch is behind; nothing was claimed or counted.
            return _ci_test_repair_scope_result(_test_file_absent_stop(exc), run, head)
        return 'CI_FAILED', [fail_code, code], None
    # No codes: task drive goes on to WAITING_REPAIR like the EC2 repair path.
    return 'CI_FAILED', [], result


def _completion_test_source(record, d6, executor_task):
    """The stored LOCAL completion test failure on the current head, or None.

    #3494: None unless the stored completion record is admitted by
    task_submission_cli.completion_test_failure_source and names the D6 head.
    Nothing here runs a test.
    """
    head = d6.get('result_head') if type(d6) is dict else None
    try:
        source = task_submission_cli.completion_test_failure_source(
            record, executor_task=executor_task)
    except Exception:
        return None
    return source if source['head'] == head else None


def _completion_test_hold(record, d6, executor_task, related):
    """True when the stored failure already has a repair claim on this head.

    The claim's own state then decides the next step, so the completion step does
    not run the same local tests again while that repair is open.
    """
    if _completion_test_source(record, d6, executor_task) is None:
        return False
    return _remote_fail_action(related, d6['result_head']) != 'REPAIR_REVIEW'


def _completion_route_refused(routed):
    """True when a routed completion failure carries the refusal of its repair dispatch."""
    return routed[0] == 'WAITING_EXECUTOR'


def _route_completion_test_failure(*, store, record, fresh, task_id, executor_task, number,
                                   d6, related, github_get, repair_review_call,
                                   job_log_fetch=None, profile=None):
    """#3494: route a stored LOCAL completion test failure to a repair.

    record is the Task as this step began, fresh the Task after the completion
    step. Return (step, codes, result), or None when fresh holds no admitted
    failure, in which case the step keeps its WAITING_EXECUTOR / TEST_FAILED stop
    for the PM. The failure goes back to the original Developer through
    review_repair on the shared EC2/CI/completion count; no test runs here.
    """
    source = _completion_test_source(fresh, d6, executor_task)
    if source is None:
        return None
    head = d6['result_head']
    action = _remote_fail_action(related, head)
    if action == 'REPAIR_OUTCOME_UNKNOWN':
        unknown = _unknown_repair_detail(related, head)
        if unknown is not None:
            return action, [action, unknown['reason']], unknown
        return action, [action], None
    if action == 'WAITING_REPAIR':
        return action, [action], None
    if action == 'DEVELOPER_START_FAILED':
        return action, [action], _start_failed_repair(related, head)
    if action == 'DEVELOPER_ATTENTION':
        return action, ['REPAIR_TASK_RECORD_UNAVAILABLE'], None
    if action == 'PUBLISH':
        # The repair answered but the head did not move: nothing to publish.
        return 'REPAIR_RESULT_NOT_PUBLISHED', ['REPAIR_RESULT_NOT_PUBLISHED'], None
    if action == TEST_REPAIR_NO_CHANGE_STOP:
        return action, [action], None
    retry_claim_id = None
    if action == 'REPAIR_RETRY':
        retry = next((item for item in reversed(related.get('repair_claims', []))
                      if type(item) is dict and item.get('head_sha') == head and
                      item.get('state') == 'DISPATCHED'), None)
        retry_claim_id = retry.get('repair_task_id') if type(retry) is dict else None
        if type(retry_claim_id) is not str:
            return 'WAITING_EXECUTOR', ['TEST_FAILED', 'REPAIR_CLAIM_UNAVAILABLE'], None
    else:
        # #3319: the same failing set outside write as after the last counted
        # repair; judged before the repair-count limit.
        if profile is None:
            check_names, linux_check, mac_check = (), None, None
        else:
            linux_check = profile.linux_code_check
            mac_check = profile.macos_check
            check_names = (linux_check, mac_check)
        fetch = _read_ci_job_log if job_log_fetch is None else job_log_fetch
        paths = [item['path'] for item in source['failing_tests']]
        same_failure = _same_out_of_write_failure(
            record, related, number, head, paths,
            lambda previous_head: _previous_failures(
                record, number, executor_task, d6, previous_head,
                check_names=check_names, linux_check=linux_check,
                github_get=github_get, job_log_fetch=fetch,
                mac_check=mac_check),
            d6.get('root') if type(d6) is dict else None)
        if same_failure is not None:
            return 'STOPPED', [_same_failure_code(same_failure)], same_failure
        if _test_family_used_up(fresh, number, head, store):
            return 'STOPPED', ['TEST_FAIL_LIMIT_REACHED'], None
    if type(d6.get('root')) is not str:
        return 'REFUSED', ['D6_BINDING_UNAVAILABLE'], None
    provider = (fresh.get('developer') or {}).get('provider_profile')
    if provider in ('codex', 'claude') and shutil.which(provider) is None:
        return 'RUNTIME_NOT_ON_PATH', ['RUNTIME_NOT_ON_PATH'], None
    invoke = repair_review_call or review_repair.repair_review
    try:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            value = invoke(store=store, task_id=task_id, executor_task=executor_task,
                           pr_number=number, auto_review=False, github_get=github_get,
                           retry_claim_id=retry_claim_id, completion_test_failure=source,
                           auto=True)
        emitted = captured.getvalue().strip()
        try:
            result = json.loads(emitted) if emitted else value
        except (TypeError, ValueError):
            result = value
    except Exception as exc:
        code = _refusal(exc, 'review_repair_code')
        if code == 'REPAIR_LIMIT_REACHED':
            return 'STOPPED', ['TEST_FAIL_LIMIT_REACHED'], None
        if code == 'DIRECT_DISPATCH_LEASE_BUSY':
            return 'WAITING_REPAIR', [code], None
        # Any other refusal leaves the stop for the PM as it was, with the reason.
        return 'WAITING_EXECUTOR', ['TEST_FAILED', code], None
    # No codes: task drive goes on to WAITING_REPAIR like the EC2 repair path.
    return 'REPAIR_REVIEW', [], result


def _receipt_not_executed(receipt):
    """Return True only when receipt is a FAIL with ran_total 0 and empty failures list."""
    if type(receipt) is not dict:
        return False
    return (receipt.get('result') == 'FAIL' and
            type(receipt.get('ran_total')) is int and
            receipt['ran_total'] == 0 and
            receipt.get('failures') == [])


# #2602 item (p): an EC2 FAIL for an exact head whose requested test modules do
# not exist at that head is a stale base, not a defect. Advance sends the PM to
# update the branch from main instead of spending a counted repair.
REMOTE_TEST_MODULES_ABSENT_AT_HEAD = 'REMOTE_TEST_MODULES_ABSENT_AT_HEAD'
_STALE_BASE_MODULE_LIMIT = 100
_STALE_BASE_LIST_MAX = 10
_TEST_MODULE_NAME = re.compile(
    r'(?:tools/llmtool/tests/)?(test_[A-Za-z0-9_]{1,100})(?:\.py)?\Z')


def _test_module_path(module, *, layout=None):
    """Return <unit test folder>/<test>.py for a requested module, or None.

    With the default layout the folder is tools/llmtool/tests.
    """
    if type(module) is not str:
        return None
    match = _TEST_MODULE_NAME.fullmatch(module)
    if match is None:
        return None
    return f'{_unittest_folder(layout)}/{match.group(1)}.py'


def _test_module_presence(paths, head, github_get):
    """Return {path: present} from one complete exact-head git tree read.

    Absence is proved only by a complete, untruncated tree that omits the path.
    A read error, a truncated tree, a malformed entry or an untrustworthy head
    returns None, so the caller keeps the existing behaviour (fails closed).
    """
    if (not callable(github_get) or type(head) is not str or
            _HEX40.fullmatch(head) is None):
        return None
    try:
        answer = github_get(f'git/trees/{head}?recursive=1')
    except Exception:
        return None
    if (type(answer) is not dict or answer.get('truncated') is not False or
            type(answer.get('tree')) is not list):
        return None
    found = {}
    for entry in answer['tree']:
        if type(entry) is not dict or type(entry.get('path')) is not str:
            return None
        path = entry['path']
        if path not in paths:
            continue
        # A path must be exactly one blob; a directory, duplicate or any other
        # shape cannot prove the module is a file at this head.
        if entry.get('type') != 'blob' or path in found:
            return None
        found[path] = True
    return {path: found.get(path, False) for path in paths}


def _receipt_present_module_failed(receipt, present_modules):
    """True when the receipt records a failure of a requested module that exists."""
    stems = set()
    for module in present_modules:
        path = _test_module_path(module)
        if path is not None:
            stems.add(path.rsplit('/', 1)[-1][:-3])
    if not stems:
        return False

    def names_module(value):
        if type(value) is not str:
            return False
        return any(re.search(rf'(?<![A-Za-z0-9_]){re.escape(stem)}(?![A-Za-z0-9_])',
                             value)
                   for stem in stems)

    failures = receipt.get('failures')
    if type(failures) is list and any(names_module(item) for item in failures):
        return True
    module_results = receipt.get('module_results')
    if type(module_results) is list:
        for item in module_results:
            if type(item) is not dict or not names_module(item.get('module')):
                continue
            final = item.get('final')
            ran = item.get('ran')
            if (type(ran) is int and not isinstance(ran, bool) and ran > 0 and
                    final != 'OK'):
                return True
            if type(final) is str and final != 'OK':
                return True
    return names_module(receipt.get('failure_excerpt'))


def _stale_base_remote_fail(receipt, head, github_get):
    """Return stale-base details when absent modules explain an exact-head FAIL.

    None keeps the existing EC2 repair routing: every requested module exists,
    a module that exists also failed, the run executed tests, or presence at
    the head cannot be established. A positive ran_total means a test ran and
    failed, so absence alone cannot explain the FAIL.
    """
    if (type(receipt) is not dict or receipt.get('result') != 'FAIL' or
            receipt.get('source_sha') != head):
        return None
    modules = receipt.get('modules')
    if (type(modules) is not list or not modules or
            len(modules) > _STALE_BASE_MODULE_LIMIT):
        return None
    ran_total = receipt.get('ran_total')
    if type(ran_total) is not int or isinstance(ran_total, bool) or ran_total != 0:
        return None
    path_by_module = {}
    for module in modules:
        path = _test_module_path(module)
        if path is None:
            return None
        path_by_module[module] = path
    presence = _test_module_presence(tuple(path_by_module.values()), head, github_get)
    if presence is None:
        return None
    present = [module for module, path in path_by_module.items() if presence[path]]
    absent = [module for module, path in path_by_module.items() if not presence[path]]
    if not absent or _receipt_present_module_failed(receipt, present):
        return None
    ordered = sorted(set(absent))
    shown = ordered[:_STALE_BASE_LIST_MAX]
    count = len(ordered)
    suffix = '' if count <= len(shown) else f' (+{count - len(shown)} more)'
    next_step = 'update the PR branch from main, then rerun EC2'
    return {
        'message': (f'{REMOTE_TEST_MODULES_ABSENT_AT_HEAD}: {count} requested test '
                    f'module(s) do not exist at head {head}: '
                    f'{", ".join(shown)}{suffix}. Next step: {next_step}.'),
        'absent_modules': shown,
        'absent_count': count,
        'head': head,
        'next_step': next_step,
    }


def _remote_test_receipt_summary(record, head):
    receipts = record.get('remote_test_receipts', []) if type(record) is dict else []
    if type(receipts) is not list:
        return None
    for receipt in reversed(receipts):
        if type(receipt) is not dict or receipt.get('source_sha') != head:
            continue
        digest = receipt.get('receipt_digest')
        modules = receipt.get('modules')
        elapsed = receipt.get('elapsed_s')
        if (type(digest) is not str or re.fullmatch(r'[0-9a-f]{64}', digest) is None or
                receipt.get('result') not in ('PASS', 'FAIL', 'TIMEOUT', 'SHA_MISMATCH') or
                type(modules) is not list or not modules or
                any(type(module) is not str or
                    re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', module) is None
                    for module in modules) or
                type(receipt.get('ran_total')) is not int or receipt['ran_total'] < 0 or
                type(elapsed) not in (int, float) or not math.isfinite(elapsed) or
                elapsed < 0):
            return None
        digest_input = dict(receipt)
        digest_input.pop('receipt_digest', None)
        try:
            if hashlib.sha256(_json_bytes(digest_input)).hexdigest() != digest:
                return None
        except Exception:
            return None
        actions = receipt.get('actions')
        hosted_run_id = (actions.get('run_id')
                         if type(actions) is dict and type(actions.get('run_id')) is int and actions['run_id'] > 0
                         else None)
        if receipt['result'] == 'PASS':
            required = remote_test.remote_required_modules(record)
            # None: unusable TestProfile, so no PASS receipt can be summarized.
            if required is None or not remote_test.pass_receipt_covers(receipt, required):
                return None
        summary_result = ('NOT_EXECUTED'
                          if _receipt_not_executed(receipt)
                          else receipt.get('result'))
        summary = {
            'result': summary_result,
            'modules': receipt.get('modules'),
            'ran_total': receipt.get('ran_total'),
            'elapsed_s': receipt.get('elapsed_s'),
            'receipt_digest': digest[:8],
            'hosted_run_id': hosted_run_id,
        }
        # #3560 slice S2 (R5): a local receipt's summary names its backend; EC2
        # and hosted summaries keep their keys.
        if test_place_selection.recorded_kind(receipt.get('host')) in ('ci', 'local'):
            summary['host'] = receipt['host']
        if (hosted_run_id is None and
                selfdev_test_backend.is_local_backend(
                    selfdev_test_backend.attempt_backend(receipt))):
            summary['backend'] = selfdev_test_backend.BACKEND_LOCAL
        elif hosted_run_id is None:
            # #3920: an EC2 summary names the host that ran it; a receipt from
            # before host names ran on the original host, ec2-1.
            summary['host'] = remote_test_host_name(receipt)
        return summary
    return None


def _attempt_host(remote_result):
    """#3920: the host name a remote-test reply names (receipt or outcome), else None."""
    if type(remote_result) is not dict:
        return None
    host = remote_result.get('host')
    if remote_test.valid_host_name(host) or test_place_selection.recorded_kind(host):
        return test_place_selection.display(host)
    outcome = remote_result.get('outcome')
    host = outcome.get('host') if type(outcome) is dict else None
    if remote_test.valid_host_name(host) or test_place_selection.recorded_kind(host):
        return test_place_selection.display(host)
    return None


def remote_test_host_name(attempt):
    """#3920: the EC2 host name of one receipt or outcome; ec2-1 when it names none."""
    host = attempt.get('host') if type(attempt) is dict else None
    if remote_test.valid_host_name(host) or test_place_selection.recorded_kind(host):
        return test_place_selection.display(host)
    return test_place_selection.display(remote_test.DEFAULT_HOST_NAME)


def _post_remote_test_comment(gh_runner, root, number, task_id, d6, head, summary):
    modules = ','.join(summary['modules'])
    hosted_run_id = summary.get('hosted_run_id')
    prefix = (f"remote-test (GitHub-hosted run {hosted_run_id}), result="
              if hosted_run_id is not None
              else f"EC2 remote-test (host {remote_test_host_name(summary)}), result=")
    if hosted_run_id is None and summary.get('backend') == selfdev_test_backend.BACKEND_LOCAL:
        # #3560 slice S2 (R5): a local attempt ran on the user's own machine.
        prefix = "local exact-head test (own machine), result="
    if (hosted_run_id is not None or summary.get('backend') == 'local') and 'host' in summary:
        prefix = f"Place {summary['host']}, " + prefix
    body = ('<!-- activity: type=task actor=PM target=PR status=TRACKING -->\n'
            f"{prefix}{summary['result']}, modules={modules}, "
            f"tests run={summary['ran_total']}, seconds={summary['elapsed_s']}, "
            f"receipt={summary['receipt_digest']}, Task={task_id}, D6={d6.get('task_id')}, head={head}")
    response = gh_runner(root, ['pr', 'comment', str(number), '--body', body])
    if getattr(response, 'returncode', 1) != 0:
        raise _PublishRefusal('REMOTE_TEST_COMMENT_FAILED')


def _post_review_verdict_comment(gh_runner, root, number, review_text):
    response = gh_runner(root, ['pr', 'comment', str(number), '--body', review_text])
    if getattr(response, 'returncode', 1) != 0:
        raise _PublishRefusal('REVIEW_VERDICT_COMMENT_FAILED')


# #1705: dispatch_review hands the verdict to this caller to post only in these
# states. Every other verdict_post state means dispatch_review already posted
# or verified the comment, another poster holds the claim, or the text is
# withheld, so posting here would create a second claim-bound comment.
_CALLER_VERDICT_POST_STATES = frozenset(('CALLER_POSTING', 'RECEIPT_UNAVAILABLE'))


def _caller_posts_verdict(result):
    """True only when this caller, not dispatch_review, must post the verdict."""
    if 'verdict_post' not in result:
        # A result without verdict_post predates the #1705 post receipt.
        return True
    verdict_post = result.get('verdict_post')
    return (type(verdict_post) is dict and
            verdict_post.get('state') in _CALLER_VERDICT_POST_STATES)


# #2769: a COMPLETED Codex verdict is not a recorded result until its exact text
# is posted, and a merge PASS must be proven by that posted comment.
MERGE_REVIEW_VERDICT_NOT_POSTED = 'MERGE_REVIEW_VERDICT_NOT_POSTED'


def _codex_verdict_marker(text):
    """Return the structured Reviewer verdict marker of stored text, or None."""
    if type(text) is not str:
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    return task_completion._VERDICT_MARKER.fullmatch(lines[0])


def _completed_codex_claim(claim):
    """True for a COMPLETED formal claim holding structured Reviewer verdict text.

    #1019: the Codex and AGY Reviewer routes both store a structured, fully
    binding verdict and complete the claim before the verdict is posted.
    """
    if (type(claim) is not dict or claim.get('state') != 'COMPLETED' or
            review_result.review_kind(claim) != review_classify.KIND_FORMAL):
        return False
    result = claim.get('review_result')
    if type(result) is not dict:
        return False
    marker = _codex_verdict_marker(result.get('review_text'))
    return marker is not None and marker.group(1) in ('Codex', 'AGY')


def _completed_codex_pass_claim(record, number, head, version=None):
    """Return the newest COMPLETED structured PASS claim for one PR head.

    With a version, only that claim is considered. With None, the highest
    version at the head is returned.
    """
    found = []
    for claim in _claims(record):
        if (type(claim) is not dict or claim.get('pr') != number or
                claim.get('head_sha') != head or
                review_result.review_kind(claim) != review_classify.KIND_FORMAL or
                type(review_classify.recorded_version(claim)) is not int or
                (version is not None and review_classify.recorded_version(claim) != version)):
            continue
        result = claim.get('review_result')
        if (type(result) is not dict or review_classify.formal_result_word(result) != review_classify.WORD_PASS):
            continue
        marker = _codex_verdict_marker(result.get('review_text'))
        if (marker is not None and marker.group(1) in ('Codex', 'AGY') and
                review_classify.classify_verdict_word(
                    marker.group(2), review_classify.PLACE_MARKER_STATUS) == review_classify.WORD_PASS):
            found.append(claim)
    return max(found, key=lambda item: review_classify.recorded_version(item), default=None)


def _verdict_text_version(text):
    """Return the one verdict header version text names, or None when doubtful.

    Only a canonical verdict status line counts. Zero such lines, several
    different versions or a malformed value are not a version proof, so the
    caller keeps such a comment and fails closed.
    """
    if type(text) is not str:
        return None
    versions = set()
    for line in text.splitlines():
        match = review_result._VERDICT_VERSION_HEAD.fullmatch(line.strip())
        if match is not None:
            versions.add(int(match.group(2)))
    return versions.pop() if len(versions) == 1 else None


def _claim_version_comments(comments, claim):
    """Keep only posted copies that may belong to claim's verdict version (#2769).

    A later verdict on the same Task, run, contract and head carries the same
    binding line as an older one. The older copy is a separate result, not a
    conflict for the newer claim, but a body whose version is missing or
    ambiguous stays in the list so doubt still refuses. When the claim's own
    stored text does not prove the claim version, nothing is filtered.
    """
    if type(comments) is not list:
        return comments
    result = claim.get('review_result') if type(claim) is dict else None
    text = result.get('review_text') if type(result) is dict else None
    version = review_classify.recorded_version(claim) if type(claim) is dict else None
    if (type(version) is not int or isinstance(version, bool) or
            _verdict_text_version(text) != version):
        return comments
    kept = []
    for comment in comments:
        body = comment.get('body') if type(comment) is dict else None
        found = _verdict_text_version(body)
        if found is not None and found != version:
            continue
        kept.append(comment)
    return kept


def _review_event_id(task, claim, outcome, comment_id):
    """Hash a REVIEWER event identity, including the real posted comment id."""
    identity = {'task': task.get('task_id'), 'run': task.get('run_id'),
                'head': claim.get('head_sha'), 'version': review_classify.recorded_version(claim),
                'outcome': outcome, 'comment_id': comment_id}
    return hashlib.sha256(json.dumps(
        identity, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:32]


def _verified_posted_verdict_id(task, claim, github_get):
    """Return the exact posted Codex verdict comment id, or None.

    The comment must carry the stored text byte for byte, its binding line, and
    be authored by the verified posting login. An unreadable comment list, a
    conflicting or duplicate copy, or an unresolved login is not a posted
    verdict, so every caller fails closed.
    """
    if type(task) is not dict or type(claim) is not dict:
        return None
    result = claim.get('review_result')
    text = result.get('review_text') if type(result) is dict else None
    number = claim.get('pr')
    if (type(text) is not str or not text or type(number) is not int or
            not 1 <= number <= 9999999):
        return None
    try:
        login = review_dispatch._resolve_github_login()
        binding_line = review_dispatch._verdict_binding_line(
            task, task.get('task_id'), claim, text)
    except Exception:
        return None
    comments, code = _issue_comments(number, github_get)
    if code is not None or type(comments) is not list:
        return None
    comments = _claim_version_comments(comments, claim)
    match, conflict, duplicate = review_dispatch._find_posted_verdict(
        comments, login, text, binding_line)
    if conflict or duplicate or match is None:
        return None
    comment_id = review_dispatch._comment_id(match)
    return (comment_id if type(comment_id) is int and
            not isinstance(comment_id, bool) and comment_id > 0 else None)


def _post_completed_codex(*, store, task, task_id, claim, root, github_get):
    """Post a COMPLETED structured Reviewer verdict once.

    Returns (comment id or None, the post guard's answer or None). #3273: the
    answer is kept so an IN_PROGRESS post can be told from a verdict that was
    not posted; it carries the receipt start time when the guard knows it.
    """
    result = claim.get('review_result')
    text = result.get('review_text') if type(result) is dict else None
    if type(text) is not str or not text:
        return None, None

    def lister(pr_number):
        comments, code = _issue_comments(pr_number, github_get)
        if code is not None or type(comments) is not list:
            raise review_dispatch._PostError('VERDICT_POST_LIST_FAILED')
        return _claim_version_comments(comments, claim)

    def allowed():
        try:
            reviewer_key = review_dispatch._claim_reviewer_key(claim)
            if reviewer_key is None:
                return False
            return review_dispatch._policy(task, reviewer_key).allowed
        except Exception:
            return False

    output = review_dispatch._ensure_verdict_posted(
        store=store, task=task, task_id=task_id, claim=claim, text=text,
        login_resolver=review_dispatch._resolve_github_login, root=root,
        lister=lister, poster=review_dispatch._create_issue_comment,
        clock=time.time, allowed=allowed, report_start=True)
    if type(output) is not dict or output.get('state') not in (
            'POSTED', 'ALREADY_POSTED'):
        return None, output
    comment_id = output.get('comment_id')
    return (comment_id if type(comment_id) is int and
            not isinstance(comment_id, bool) and comment_id > 0 else None), output


def _ensure_completed_codex_posted(**kwargs):
    """Post a COMPLETED structured Reviewer verdict once; return its comment id."""
    return _post_completed_codex(**kwargs)[0]


# #3256: GitHub can list a just-posted verdict comment a moment late. When the
# first read returns no comment id, read again this many times, this long apart.
VERDICT_REREAD_COUNT = 2
VERDICT_REREAD_DELAY_SECONDS = 1.5
VERDICT_NOT_POSTED_NEXT = ('re-run task advance or task drive; llmtool posts the '
                           'Codex verdict, there is no reviewer to resume')

# #3273: another poster holds the verdict post (a fresh caller POSTING receipt
# younger than the stale window, or a held post lock). Advance waits for it
# instead of calling the verdict not posted; task drive treats this step as a
# waiting state.
VERDICT_POST_WAIT_STEP = 'WAITING_VERDICT_POST'
VERDICT_POST_IN_PROGRESS = 'REVIEW_VERDICT_POST_IN_PROGRESS'
VERDICT_POST_IN_PROGRESS_NEXT = ('re-run task advance or task drive; another poster is '
                                 'posting the Codex verdict')


def _verdict_reread_pause(seconds):
    time.sleep(seconds)


def _post_completed_codex_reread(**kwargs):
    """Run _post_completed_codex, re-reading a bounded number of times.

    Each pass goes through the same posting guard, so a verdict already posted
    or receipted is matched by its marker and never posted twice. An exception
    is not retried. Returns (comment id or None, the last guard answer or None).
    """
    comment_id, output = _post_completed_codex(**kwargs)
    for _ in range(VERDICT_REREAD_COUNT):
        if comment_id is not None:
            break
        _verdict_reread_pause(VERDICT_REREAD_DELAY_SECONDS)
        comment_id, output = _post_completed_codex(**kwargs)
    return comment_id, output


def _ensure_completed_codex_posted_reread(**kwargs):
    """Like _post_completed_codex_reread, but return only the comment id."""
    return _post_completed_codex_reread(**kwargs)[0]


def _utc_stamp(seconds, *, round_up=False):
    """A UTC time stamp for epoch seconds, or None when they are not a time.

    The stamp has whole-second precision. By default the fraction is dropped;
    with round_up it is rounded up, so a time that means "not before" is never
    shown earlier than it is (#3273).
    """
    if (type(seconds) not in (int, float) or isinstance(seconds, bool) or
            not math.isfinite(seconds)):
        return None
    try:
        whole = math.ceil(seconds) if round_up else math.floor(seconds)
        return datetime.fromtimestamp(whole, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    except (OverflowError, OSError, ValueError):
        return None


def _verdict_post_wait(output):
    """The wait detail for an IN_PROGRESS post answer, or None for any other answer.

    With a known receipt start time it names that time and the earliest takeover
    time (start plus the unchanged stale window). Without one (only the lock is
    held) it says the post is in progress and names no time.
    """
    if type(output) is not dict or output.get('state') != 'IN_PROGRESS':
        return None
    wait = {'state': 'IN_PROGRESS'}
    started = output.get('started_at')
    started_stamp = _utc_stamp(started)
    takeover_stamp = (None if started_stamp is None else _utc_stamp(
        started + review_dispatch._VERDICT_POST_STALE_SECONDS, round_up=True))
    if started_stamp is not None and takeover_stamp is not None:
        wait['receipt_started_at'] = started_stamp
        wait['earliest_takeover_at'] = takeover_stamp
    return wait


def _verdict_post_wait_result(claim, wait):
    """The advance result body for a verdict post that is in progress."""
    return {'reviewer_task': claim.get('reviewer_task'),
            'reviewer_session_id': claim.get('native_session_id'),
            'pr': claim.get('pr'), 'head_sha': claim.get('head_sha'),
            'version': review_classify.recorded_version(claim), 'verdict_post': dict(wait)}


def _verdict_post_wait_next(result):
    """The next action for a WAITING_VERDICT_POST result."""
    wait = result.get('verdict_post') if type(result) is dict else None
    takeover = wait.get('earliest_takeover_at') if type(wait) is dict else None
    if type(takeover) is str:
        return f'{VERDICT_POST_IN_PROGRESS_NEXT}; it can be taken over at {takeover}'
    return VERDICT_POST_IN_PROGRESS_NEXT


def _post_lock_held(directory, name):
    """True only when another holder has the claim's existing post lock.

    #3273 plan only. It never creates a file or directory: a missing lock file
    is not held. It tries a shared, non-blocking lock on the existing file and
    drops it at once; the real poster's exclusive try-lock sees this only as an
    in-progress wait, so it still never posts twice. Anything unreadable gives
    False.
    """
    try:
        import fcntl
        path = Path(directory) / (name + '.lock')
        flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
                 getattr(os, 'O_CLOEXEC', 0))
        fd = os.open(str(path), flags)
    except (ImportError, OSError):
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        os.close(fd)


def _planned_verdict_post_wait(store, record, claim):
    """#3273 plan only: the wait detail when another poster holds the post.

    Like the real post guard it checks the post lock first: a held lock is an
    in-progress wait with no time. Otherwise a fresh caller receipt names its
    start and the earliest takeover. It reads only: no directory, lock or file
    is made. Anything unreadable gives None.
    """
    try:
        root = getattr(store, 'root', None)
        if not isinstance(root, Path):
            return None
        task_id = record.get('task_id')
        text = claim['review_result']['review_text']
        directory = root.parent / review_dispatch._VERDICT_POSTS_DIR
        name = review_dispatch._verdict_post_name(task_id, claim)
        if _post_lock_held(directory, name):
            return _verdict_post_wait({'state': 'IN_PROGRESS'})
        receipt = review_dispatch._read_receipt(directory, name)
        if receipt is None:
            return None
        review_dispatch._check_receipt(
            receipt, review_dispatch._receipt_identity(task_id, claim, text))
        review_dispatch._verdict_binding_line(record, task_id, claim, text)
    except Exception:
        return None
    if (receipt['state'] == 'POSTING' and receipt['owner'] == 'caller' and
            time.time() - receipt['started_at'] <
            review_dispatch._VERDICT_POST_STALE_SECONDS):
        return _verdict_post_wait({'state': 'IN_PROGRESS',
                                   'started_at': receipt['started_at']})
    return None


def _record_completed_codex_result(*, store, task, claim, comment_id):
    """Record one COMPLETED Codex event bound to its real posted comment id."""
    latest, _legacy_event_id = review_result._completed_claim_result(
        task, claim, version=review_classify.recorded_version(claim))
    outcome = latest[2]
    event_id = _review_event_id(task, claim, outcome, comment_id)
    payload = {'outcome': outcome, 'head': claim.get('head_sha'),
               'version': review_classify.recorded_version(claim), 'comment_id': comment_id,
               'findings_count': latest[3]}
    payload_sha256 = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    saved = store.record_completion_event(
        task.get('task_id'), event_id=event_id, run_id=task.get('run_id'),
        session_id='review-' + event_id, source='REVIEWER',
        source_sha=claim.get('head_sha'), sequence=0,
        payload_sha256=payload_sha256, review_kind='formal')
    return {'state': outcome, 'event_id': event_id,
            'created': saved['created'], 'comment_id': comment_id,
            'head': claim.get('head_sha'), 'version': review_classify.recorded_version(claim)}


def _head_record_claim(record, number, head):
    """Return the newest non-ruling review claim for one PR head, or None."""
    return _head_review_claim(record, number, head)


def _merge_pass_claim(record, number, head, events):
    candidates = []
    for claim in _claims(record):
        if (type(claim) is not dict or claim.get('pr') != number or
                claim.get('head_sha') != head or
                review_result.review_kind(claim) != review_classify.KIND_FORMAL or
                claim.get('state') not in ('COMPLETED', 'DISPATCHED') or
                type(review_classify.recorded_version(claim)) is not int):
            continue
        result = claim.get('review_result')
        outcome = next((event.get('outcome') or event.get('state') for event in events
                        if type(event) is dict and event.get('source') == 'REVIEWER' and
                        event.get('source_sha') == head and
                        review_result.review_kind(event) == review_classify.KIND_FORMAL and
                        review_classify.recorded_version(event) == review_classify.recorded_version(claim)), None)
        if outcome is None:
            continue
        if claim.get('state') == 'COMPLETED':
            if type(result) is not dict:
                continue
            verdict = review_classify.formal_result_word(result)
        else:
            # Claude Reviewer dispatches remain DISPATCHED and keep the
            # classified verdict only in the matching REVIEWER completion event.
            verdict = review_classify.WORD_PASS if review_classify.classify_event_outcome(outcome) == review_classify.WORD_PASS else None
        candidates.append((review_classify.recorded_version(claim), verdict, outcome))
    if not candidates:
        return None
    passes = [item[0] for item in candidates
              if item[1] == review_classify.WORD_PASS and review_classify.classify_event_outcome(item[2]) == review_classify.WORD_PASS]
    if not passes:
        return 'MERGE_REVIEW_NOT_PASS'
    top = max(passes)
    # Any newer formal claim on this PR and head, in any state and with or without
    # a REVIEWER event, vetoes the PASS; so does a claim with no integer version.
    for claim in _claims(record):
        if (type(claim) is not dict or claim.get('pr') != number or
                claim.get('head_sha') != head):
            continue
        # #2680: a claim is left out only when the security gate reads it: a
        # security claim, or one of no formal kind in the security version
        # range (a ruling there is no verdict; any other is refused there).
        # Any other claim of unknown kind vetoes like a formal one.
        kind = review_classify.classify_item_kind(claim)
        version = review_classify.recorded_version(claim)
        if (kind == review_classify.KIND_SECURITY or
                (kind != review_classify.KIND_FORMAL and type(version) is int and
                 review_classify.is_security_version(version))):
            continue
        if type(version) is not int or version > top:
            return 'MERGE_NEWER_REVIEW_EXISTS'
    if any(item[0] == top and (item[1] != review_classify.WORD_PASS or
                               review_classify.classify_event_outcome(item[2]) != review_classify.WORD_PASS)
           for item in candidates):
        return 'MERGE_REVIEW_NOT_PASS'
    if any(type(event) is dict and event.get('source') == 'REVIEWER' and
           event.get('source_sha') == head and
           review_result.review_kind(event) == review_classify.KIND_FORMAL and
           type(review_classify.recorded_version(event)) is int and
           review_classify.recorded_version(event) > top for event in events):
        return 'MERGE_NEWER_REVIEW_EXISTS'
    return top


_VERDICT_VERSION_RE = re.compile(r'Version:\s*v([0-9]+)\b')
_SECURITY_VERSION_MIN = 91

# #2602 item n: the formal review dispatch applies the same exact-head security
# verdict check as the merge gate before it starts a Reviewer. These steps name
# the two refusals: a same-head non-PASS verdict, and unreadable/incomplete
# security evidence (never treated as "no verdict").
REVIEW_SECURITY_NOT_PASS = 'REVIEW_SECURITY_NOT_PASS'
REVIEW_SECURITY_UNKNOWN = 'REVIEW_SECURITY_UNKNOWN'


def _security_merge_refusal(code, *, number=None, head=None, task_id=None):
    """Build a MERGE_REFUSED dict for a security gate refusal with an explicit next step."""
    target = f'PR #{number} head {head}' if number is not None and head is not None else 'this PR head'
    if code == 'MERGE_SECURITY_REVIEW_NOT_PASS':
        next_step = (
            'Fix the security findings and publish a new head, or record a PASS '
            'security verdict at this exact head.'
        )
        message = f'{target} has a non-PASS security verdict. Next step: {next_step}'
    else:
        next_step = (
            'Ensure PR comments and security review records are readable and complete '
            'with a recorded PASS security verdict at this exact head, or publish a new head.'
        )
        limit = review_dispatch._VERDICT_COMMENT_PAGES * _ISSUE_COMMENTS_PER_PAGE
        message = (
            f'{target} has unreadable, incomplete, or mismatched security review data '
            f'(all PR comments are read page by page, up to {limit}; a read error, a '
            f'malformed page, more than {limit} comments, or a malformed security verdict '
            f'comment refuses). Next step: {next_step}'
        )
    result = {'message': message, 'next_step': next_step}
    if task_id is not None:
        result['task_id'] = task_id
    if number is not None:
        result['pr'] = number
    if head is not None:
        result['head'] = head
    return {'step': 'MERGE_REFUSED', 'codes': [code], 'result': result}


_RULING_COMMENT_MAX_BYTES = 65536


def _is_ruling_comment(comment, body):
    """True only for a strictly well-formed, unedited dispute ruling comment (#2087 A1).

    The first three non-empty lines are the ruling marker, a ruling header (legacy
    or versioned) and the Codex binding line, in that order. The binding head
    equals the header HEAD (not necessarily the current PR head), the marker
    status equals the header outcome, the body has exactly one Ruling line, exactly
    one dispute_ruling marker line, no
    review_verdict marker line, no Verdict: line, no verdict version-and-head
    line, and no security-review version marker (v91+), is at most 65536 UTF-8
    bytes, and was never edited. Anything else is not a ruling comment and is
    classified as a possible security verdict.
    """
    try:
        if type(comment) is not dict or type(body) is not str:
            return False
        if len(body.encode('utf-8', 'surrogatepass')) > _RULING_COMMENT_MAX_BYTES:
            return False
        created_at = comment.get('created_at')
        updated_at = comment.get('updated_at')
        if (type(created_at) is not str or type(updated_at) is not str or
                not created_at or updated_at != created_at):
            return False
        # One single line splitting (str.splitlines: newline, CR, CR LF and the other
        # Unicode line boundaries) feeds every line-based condition below, so no
        # separator can hide a line from one condition while another sees it.
        lines = [line for line in body.splitlines() if line.strip()]
        if len(lines) < 3:
            return False
        marker = task_submission_cli._RULING_MARKER.fullmatch(lines[0])
        header = (task_submission_cli._RULING_HEADER.fullmatch(lines[1]) or
                  dispute_arbiter.RULING_HEADER_VERSIONED.fullmatch(lines[1]))
        binding = review_result._CODEX_BINDING.fullmatch(lines[2])
        if marker is None or header is None or binding is None:
            return False
        if binding.group(4) != header.group(header.lastindex):
            return False
        if marker.group(2) != header.group(2):
            return False
        stripped_lines = [line.strip() for line in lines]
        if sum(1 for line in stripped_lines if line.startswith('Ruling: ')) != 1:
            return False
        if sum(1 for line in stripped_lines
               if task_submission_cli._RULING_MARKER.fullmatch(line) is not None or
               'type=dispute_ruling' in line) != 1:
            return False
        for line in stripped_lines:
            if line.startswith('Verdict:'):
                return False
            if (task_completion._VERDICT_MARKER.fullmatch(line) is not None or
                    'type=review_verdict' in line):
                return False
            if review_result._VERDICT_VERSION_HEAD.fullmatch(line) is not None:
                return False
        if any(review_classify.is_security_version(int(v)) for v in _VERDICT_VERSION_RE.findall(body)):
            return False
        return True
    except Exception:
        return False


def _verdict_marker_status(line):
    """The status of a verdict marker line, or None when it is not one.

    #3806: a security verdict comment posted by the #3628 flow starts with the
    security marker (type=security_review_verdict) instead of the formal
    review_verdict marker; both name the verdict status.
    """
    formal = task_completion._VERDICT_MARKER.fullmatch(line)
    if formal is not None:
        return formal.group(2)
    security = review_result._SECURITY_VERDICT_MARKER.fullmatch(line)
    if security is not None:
        return security.group('status')
    return None


def _security_comment_code(comments, head, withdrawn_texts=()):
    """Refuse when any security verdict comment (v91+) at head is not PASS, failing closed.

    A successfully read EMPTY list means this head has no security verdict, so
    the check passes (#2199 A2). Only a malformed read, an incomplete page or a
    malformed comment entry refuses. A well-formed, unedited dispute ruling
    comment is skipped (#2087 A1): it carries a binding line but no verdict.
    """
    if type(comments) is not list:
        return 'MERGE_SECURITY_REVIEW_UNKNOWN'
    if not comments:
        return None
    for comment in comments:
        if type(comment) is not dict:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        body = comment.get('body')
        if type(body) is not str:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        if _is_ruling_comment(comment, body):
            continue
        raw_lines = [line.strip() for line in body.splitlines() if line.strip()]
        marker = _verdict_marker_status(raw_lines[0]) if raw_lines else None
        has_verdict_prefix = any(line.startswith('Verdict:') for line in raw_lines)
        has_binding_prefix = any(line.startswith('LLMTOOL-REVIEW-BINDING ') for line in raw_lines)
        ver_nums = [int(v) for v in _VERDICT_VERSION_RE.findall(body)]
        has_sec_version = any(review_classify.is_security_version(v) for v in ver_nums)
        if not (marker is not None or has_verdict_prefix or has_binding_prefix or has_sec_version):
            continue
        if len(body.encode('utf-8', 'replace')) > 65536:
            if has_sec_version or marker is not None or has_binding_prefix or head in body:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            continue
        status_line = (review_result._VERDICT_VERSION_HEAD.fullmatch(raw_lines[1])
                       if len(raw_lines) >= 2 else None)
        any_status = next((m for line in raw_lines
                           if (m := review_result._VERDICT_VERSION_HEAD.fullmatch(line)) is not None),
                          None)
        binding = next((m for line in raw_lines
                        if (m := review_result._CODEX_BINDING.fullmatch(line)) is not None),
                       None)
        if any_status is None:
            if ver_nums and not any(review_classify.is_security_version(v) for v in ver_nums) and not has_sec_version:
                continue
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        status, raw_version, raw_head = any_status.groups()
        ver = int(raw_version)
        word = review_classify.classify_verdict_word(
            status, review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
        if not review_classify.is_security_version(ver):
            continue
        if binding is not None and binding.group(4) != raw_head:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        # #3806: a security verdict carries its own binding line (#3628).
        security_binding = next(
            (m for line in raw_lines
             if (m := review_result._SECURITY_BINDING.fullmatch(line)) is not None), None)
        if security_binding is not None and security_binding.group(4) != raw_head:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        if raw_head != head:
            continue
        # A posted copy of the resolved claim may use marker FIX and
        # verdict FAIL. Still check its comment identity and edit history.
        resolved = (body in withdrawn_texts and word in _SECURITY_FIX_WORDS and
                    review_classify.classify_verdict_word(
                        marker, review_classify.PLACE_MARKER_STATUS) in _SECURITY_FIX_WORDS)
        if status_line is None or marker is None or (marker != status and not resolved):
            if word in (review_classify.WORD_FIX, review_classify.WORD_FAIL, review_classify.WORD_BLOCKED):
                return 'MERGE_SECURITY_REVIEW_NOT_PASS'
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        comment_id = comment.get('id')
        if type(comment_id) is not int or isinstance(comment_id, bool) or comment_id < 0:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        created_at = comment.get('created_at')
        updated_at = comment.get('updated_at', created_at)
        if (type(created_at) is not str or type(updated_at) is not str or
                not created_at or not updated_at):
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        if updated_at != created_at:
            return 'MERGE_SECURITY_REVIEW_NOT_PASS'
        if resolved or review_classify.eligible_to_pass(word):
            continue
        if word in (review_classify.WORD_FIX, review_classify.WORD_FAIL, review_classify.WORD_BLOCKED):
            return 'MERGE_SECURITY_REVIEW_NOT_PASS'
        return 'MERGE_SECURITY_REVIEW_UNKNOWN'
    return None


# #3795: TaskStore inbox states of a persisted completion event (task_store).
_INBOX_EVENT_STATES = frozenset(('PENDING', 'PM_CONSUMED', 'ACKED'))


def _security_findings_withdrawn(record, number, head, version, text):
    """Only stable, unambiguous blocking IDs can be resolved by a ruling."""
    blocking = review_result.blocking_findings(text)
    return bool(blocking) and set(blocking) <= review_repair.withdrawn_findings(
        record, number, head, version)


def _merge_security_claim(record, number, head, events, github_get=None):
    """Refuse when any security verdict at (number, head) is not PASS, failing closed.

    A persisted security REVIEWER event has no outcome (only its inbox state).
    It is skipped only when a COMPLETED security claim at this head recorded
    PASS; without such a claim it still fails closed (#3795).

    #3891: a withheld security review is a COMPLETED security claim with
    verdict BLOCKED and empty review_text. It records no verdict, so it is
    skipped, but withheld claims alone never pass: a real security PASS at the
    exact head is still required.
    """
    security_pass_claim = False
    security_withheld_claim = False
    withdrawn_texts = set()
    try:
        if type(record) is not dict:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        raw_claims = record.get('review_dispatch_claim')
        if raw_claims is None:
            claims = []
        elif type(raw_claims) is dict:
            claims = [raw_claims]
        elif type(raw_claims) is list:
            claims = raw_claims
        else:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        if events is None:
            event_list = []
        elif type(events) is list:
            event_list = events
        else:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        for claim in claims:
            if type(claim) is not dict:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            if review_classify.has_purpose(claim):
                # #2087 A3: a ruling claim is not a verdict; it neither refuses nor passes.
                continue
            if claim.get('pr') != number or claim.get('head_sha') != head:
                continue
            if review_result.is_lost_security_attempt(claims, claim):
                # A lost duplicate attempt after a bound PASS recorded nothing.
                continue
            kind = review_result.review_kind(claim)
            if kind is None:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            if kind != review_classify.KIND_SECURITY:
                continue
            if review_classify.is_withheld_security_review(claim):
                # #3891: a withheld security review (#981) is stored as a
                # COMPLETED security claim with verdict BLOCKED and empty text.
                # It records no verdict, so it neither refuses nor passes; the
                # head still needs a real security PASS.
                security_withheld_claim = True
                continue
            if claim.get('state') != 'COMPLETED':
                return 'MERGE_SECURITY_REVIEW_NOT_PASS'
            result = claim.get('review_result')
            if type(result) is not dict:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            if 'head' in result and result.get('head') != head:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            verdict = review_classify.formal_result_word(result)
            if review_classify.eligible_to_pass(verdict):
                security_pass_claim = True
                continue
            if verdict in _SECURITY_FIX_WORDS:
                version = review_classify.classify_item_version(claim)
                text = result.get('review_text')
                if _security_findings_withdrawn(record, number, head, version, text):
                    # Only the exact, bound verdict can resolve a posted copy.
                    review_result._completed_claim_result(record, claim, version=version)
                    withdrawn_texts.add(text)
                    continue
            if verdict != review_classify.UNKNOWN:
                return 'MERGE_SECURITY_REVIEW_NOT_PASS'
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        for event in event_list:
            if type(event) is not dict:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            if event.get('source') != 'REVIEWER' or event.get('source_sha') != head:
                continue
            kind = review_result.review_kind(event)
            if kind is None:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            session_id = event.get('session_id')
            if type(session_id) is str and session_id.startswith('secreview-') and kind != review_classify.KIND_SECURITY:
                return 'MERGE_SECURITY_REVIEW_UNKNOWN'
            if kind != review_classify.KIND_SECURITY:
                continue
            if ((security_pass_claim or security_withheld_claim or withdrawn_texts) and
                    'outcome' not in event and
                    event.get('state') in _INBOX_EVENT_STATES):
                # #3795: a persisted security REVIEWER event is the inbox
                # delivery record; it never carries a verdict. Its verdict is
                # the bound security claim at this head, checked above. #3891:
                # a withheld claim is also bound here, and its persisted event
                # still carries no verdict.
                continue
            outcome = event.get('outcome') or event.get('state')
            if review_classify.classify_event_outcome(outcome) == review_classify.WORD_PASS:
                continue
            if review_classify.classify_event_outcome(outcome) != review_classify.UNKNOWN:
                return 'MERGE_SECURITY_REVIEW_NOT_PASS'
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        # A ruling removes the finding, never the requirement for a fresh,
        # bound PASS. The dispatch gate validates the latest claim at this head.
        if withdrawn_texts and not review_dispatch._head_has_security_pass(
                record, claims, number, head):
            return 'MERGE_SECURITY_REVIEW_NOT_PASS'
        if security_withheld_claim and not security_pass_claim:
            # #3891: withheld claims alone never pass. A real security PASS at
            # this exact head is still required.
            return 'MERGE_SECURITY_REVIEW_NOT_PASS'
        if not callable(github_get):
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        if type(number) is not int or number < 1 or type(head) is not str or _HEX40.fullmatch(head) is None:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        comments, _code = _issue_comments(number, github_get)
        if comments is None:
            return 'MERGE_SECURITY_REVIEW_UNKNOWN'
        return _security_comment_code(comments, head, withdrawn_texts)
    except Exception:
        return 'MERGE_SECURITY_REVIEW_UNKNOWN'


# A recorded Owner acceptance is a PM relay comment in this repository.
_OWNER_ACCEPTANCE_MARKER = ('<!-- activity: type=pm_progress actor=PM target=Owner '
                            'status=ANSWERED -->')
_OWNER_ACCEPTANCE_URL = re.compile(
    r'https://github\.com/([^/#?\s]+/[^/#?\s]+)/(?:issues|pull)/([1-9][0-9]*)'
    r'#issuecomment-([1-9][0-9]*)')
_UTC_TIME = re.compile(
    r'([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})'
    r'(?:\.([0-9]{1,6}))?(?:Z|\+00:00)')


def _utc_time(value):
    """Parse an ISO 8601 UTC time; return None when it does not parse."""
    match = _UTC_TIME.fullmatch(value) if type(value) is str else None
    if match is None:
        return None
    fraction = (match.group(7) or '').ljust(6, '0')
    try:
        return datetime(*(int(part) for part in match.groups()[:6]), int(fraction),
                        tzinfo=timezone.utc)
    except ValueError:
        return None


def _comment_after_commit_code(sha, created_at, github_get):
    """Require the comment to be created strictly after the commit sha.

    Return None, MERGE_OWNER_ACCEPTANCE_UNAVAILABLE or MERGE_OWNER_ACCEPTANCE_STALE.
    """
    try:
        commit = github_get(f'commits/{sha}')
    except Exception:
        return 'MERGE_OWNER_ACCEPTANCE_UNAVAILABLE'
    detail = commit.get('commit') if type(commit) is dict else None
    commit_times = []
    for role in ('author', 'committer'):
        person = detail.get(role) if type(detail) is dict else None
        moment = _utc_time(person.get('date') if type(person) is dict else None)
        if moment is None:
            return 'MERGE_OWNER_ACCEPTANCE_UNAVAILABLE'
        commit_times.append(moment)
    created = _utc_time(created_at)
    if created is None:
        return 'MERGE_OWNER_ACCEPTANCE_UNAVAILABLE'
    # The acceptance must come strictly after the commit.
    if created <= max(commit_times):
        return 'MERGE_OWNER_ACCEPTANCE_STALE'
    return None


# Carry checks, in the order they run and are reported (#1237).
_CARRY_CHECKS = ('descendant', 'non_test', 'new_file', 'test_deleted',
                 'assertion_removed', 'skip_added')
_CARRY_TEST_HELPERS = frozenset(
    f'tools/llmtool/tests/{name}' for name in
    ('tui_pty_driver.py', 'notification_fixture.py', 'review_trust_fixture.py'))
_CARRY_TEST_DEF = re.compile(r'\bdef\s+(test\w*)')
_CARRY_REMOVED_BAD = re.compile(r'assert|skip|expectedfailure', re.IGNORECASE)
_CARRY_ADDED_BAD = re.compile(r'skip|expectedfailure', re.IGNORECASE)


def _carry_test_file(path):
    """Return whether path is a plain test file a carry may touch."""
    if type(path) is not str:
        return False
    if (re.fullmatch(r'(?:tools/llmtool/tests|scripts)/test_[^/]*\.py', path) is None and
            path not in _CARRY_TEST_HELPERS):
        return False
    try:
        # Any doubt about the rule list counts as sensitive.
        return sensitive_paths.is_sensitive(path) is False
    except Exception:
        return False


def _carry_compare(base, target, github_get):
    """Read one compare; return (answer, entries) or None when unknown."""
    try:
        answer = github_get(f'compare/{base}...{target}?per_page=100')
    except Exception:
        return None
    files = answer.get('files') if type(answer) is dict else None
    if type(files) is not list or len(files) >= 100:
        return None
    for entry in files:
        if (type(entry) is not dict or type(entry.get('filename')) is not str or
                type(entry.get('status')) is not str):
            return None
        if 'previous_filename' in entry and type(entry['previous_filename']) is not str:
            return None
    return answer, files


def _carry_paths(entries):
    paths = set()
    for entry in entries:
        paths.add(entry['filename'])
        if 'previous_filename' in entry:
            paths.add(entry['previous_filename'])
    return paths


def _carry_patch_lines(patch):
    """Split a patch into (removed, added) line texts; '@@' lines are skipped."""
    removed, added = [], []
    for line in patch.split('\n'):
        if line.startswith('@@'):
            continue
        if line.startswith('-'):
            removed.append(line[1:])
        elif line.startswith('+'):
            added.append(line[1:])
    return removed, added


def _acceptance_carry_code(h0, head, created_at, github_get, carry_out):
    """Check that the acceptance at old head h0 may carry to head (#1237).

    Return None and fill carry_out when the PR's own changes from h0 to head
    only edit test files already in the PR, else one refusal code.
    """
    time_code = _comment_after_commit_code(h0, created_at, github_get)
    if time_code:
        return time_code
    try:
        branch = github_get('branches/main')
    except Exception:
        return 'MERGE_ACCEPTANCE_CARRY_DIFF_UNKNOWN'
    commit = branch.get('commit') if type(branch) is dict else None
    main_sha = commit.get('sha') if type(commit) is dict else None
    if type(main_sha) is not str or _HEX40.fullmatch(main_sha) is None:
        return 'MERGE_ACCEPTANCE_CARRY_DIFF_UNKNOWN'
    reads = [_carry_compare(main_sha, h0, github_get),
             _carry_compare(main_sha, head, github_get),
             _carry_compare(h0, head, github_get)]
    if any(item is None for item in reads):
        return 'MERGE_ACCEPTANCE_CARRY_DIFF_UNKNOWN'
    (main_h0, s0_entries), (_main_h1, s1_entries), (h0_h1, d_entries) = reads
    if main_h0.get('status') not in ('ahead', 'diverged'):
        return 'MERGE_ACCEPTANCE_CARRY_DIFF_UNKNOWN'
    base = h0_h1.get('merge_base_commit')
    if (h0_h1.get('status') != 'ahead' or type(base) is not dict or
            base.get('sha') != h0):
        return 'MERGE_ACCEPTANCE_CARRY_NOT_DESCENDANT'
    s0 = _carry_paths(s0_entries)
    s1 = _carry_paths(s1_entries)
    # A D entry that touches no PR path came only from merging main.
    own = sorted((entry for entry in d_entries
                  if entry['filename'] in s0 or entry['filename'] in s1 or
                  entry.get('previous_filename') in s0 or
                  entry.get('previous_filename') in s1),
                 key=lambda entry: entry['filename'])
    own_paths = sorted(_carry_paths(own) | (s1 - s0))
    if any(not _carry_test_file(path) for path in own_paths):
        return 'MERGE_ACCEPTANCE_CARRY_NON_TEST'
    if any(path not in s0 for path in own_paths):
        return 'MERGE_ACCEPTANCE_CARRY_NEW_FILE'
    if any(entry['status'] == 'removed' for entry in own):
        return 'MERGE_ACCEPTANCE_CARRY_TEST_DELETED'
    if any(entry['status'] != 'modified' or type(entry.get('patch')) is not str or
           type(entry.get('additions')) is not int or
           type(entry.get('deletions')) is not int for entry in own):
        return 'MERGE_ACCEPTANCE_CARRY_DIFF_UNKNOWN'
    patches = [_carry_patch_lines(entry['patch']) for entry in own]
    for removed, added in patches:
        kept = {match.group(1) for line in added
                for match in [_CARRY_TEST_DEF.search(line)] if match}
        if any(match.group(1) not in kept for line in removed
               for match in [_CARRY_TEST_DEF.search(line)] if match):
            return 'MERGE_ACCEPTANCE_CARRY_TEST_DELETED'
    # Fail closed: a moved or reworded assertion line also refuses.
    if any(_CARRY_REMOVED_BAD.search(line) for removed, _added in patches
           for line in removed):
        return 'MERGE_ACCEPTANCE_CARRY_ASSERTION_REMOVED'
    if any(_CARRY_ADDED_BAD.search(line) for _removed, added in patches
           for line in added):
        return 'MERGE_ACCEPTANCE_CARRY_SKIP_ADDED'
    carry_out.update({
        'h0': h0,
        'h1': head,
        'files': [{'path': entry['filename'], 'additions': entry['additions'],
                   'deletions': entry['deletions']} for entry in own],
        'checks': {name: 'PASS' for name in _CARRY_CHECKS},
    })
    return None


def _owner_acceptance_code(url, number, head, github_get, *, carry_out=None):
    """Check one Owner acceptance comment for this PR and head.

    Return None when it is valid, else one refusal code. Checks run in order:
    reference, read, html_url, edited, author, marker, PR, head, time.
    When the body does not name head but names exactly one other full SHA
    and carry_out is a dict, carry mode replaces the head step (#1237); on a
    carry pass carry_out gets the evidence.
    """
    match = _OWNER_ACCEPTANCE_URL.fullmatch(url) if type(url) is str else None
    if match is None:
        return 'MERGE_OWNER_ACCEPTANCE_REF_INVALID'
    try:
        slug = task_completion._trusted_slug()
    except Exception:
        return 'MERGE_OWNER_ACCEPTANCE_UNAVAILABLE'
    if type(slug) is not str or match.group(1) != slug:
        return 'MERGE_OWNER_ACCEPTANCE_REF_INVALID'
    try:
        comment = github_get(f'issues/comments/{match.group(3)}')
    except Exception:
        return 'MERGE_OWNER_ACCEPTANCE_UNAVAILABLE'
    if type(comment) is not dict or any(
            type(comment.get(key)) is not str
            for key in ('body', 'html_url', 'created_at', 'updated_at')):
        return 'MERGE_OWNER_ACCEPTANCE_UNAVAILABLE'
    user = comment.get('user')
    if type(user) is not dict or type(user.get('login')) is not str:
        return 'MERGE_OWNER_ACCEPTANCE_UNAVAILABLE'
    if comment['html_url'] != url:
        return 'MERGE_OWNER_ACCEPTANCE_REF_INVALID'
    if comment['updated_at'] != comment['created_at']:
        return 'MERGE_OWNER_ACCEPTANCE_EDITED'
    # Only a person on a configured PM relay posting login counts; never a bot.
    if (user.get('type') != 'User' or user['login'] not in
            (github_identity.owner_login(), github_identity.ai_login())):
        return 'MERGE_OWNER_ACCEPTANCE_AUTHOR'
    body = comment['body']
    first_line = body.split('\n', 1)[0]
    if first_line.endswith('\r'):
        first_line = first_line[:-1]
    if first_line != _OWNER_ACCEPTANCE_MARKER:
        return 'MERGE_OWNER_ACCEPTANCE_MARKER'
    # '#17' must not match '#170' or 'x#17'.
    if type(number) is not int or not any(
            found.start() == 0 or not body[found.start() - 1].isalnum()
            for found in re.finditer(rf'#{number}(?!\d)', body)):
        return 'MERGE_OWNER_ACCEPTANCE_PR_MISMATCH'
    if type(head) is not str or _HEX40.fullmatch(head) is None:
        return 'MERGE_OWNER_ACCEPTANCE_HEAD_MISMATCH'
    # The full lowercase head, not part of a longer hex run.
    if re.search(rf'(?<![0-9a-fA-F]){head}(?![0-9a-fA-F])', body) is not None:
        return _comment_after_commit_code(head, comment['created_at'], github_get)
    # Without a place for its evidence, carry mode does not run.
    if type(carry_out) is not dict:
        return 'MERGE_OWNER_ACCEPTANCE_HEAD_MISMATCH'
    named = set(re.findall(r'(?<![0-9a-fA-F])[0-9a-f]{40}(?![0-9a-fA-F])', body))
    if not named:
        return 'MERGE_OWNER_ACCEPTANCE_HEAD_MISMATCH'
    if len(named) > 1:
        return 'MERGE_ACCEPTANCE_CARRY_HEAD_AMBIGUOUS'
    return _acceptance_carry_code(named.pop(), head, comment['created_at'], github_get,
                                  carry_out)


# #4139: the merge step's refusal while the formal review PASS is not required
# and the Task's completion is not ready at the exact head.
MERGE_COMPLETION_NOT_READY = 'MERGE_COMPLETION_NOT_READY'


def _completion_ready_at(record, head):
    """#4139: True when the stored completion is PM_EVIDENCE_READY at this exact head."""
    completion = record.get('completion') if type(record) is dict else None
    evidence = completion.get('evidence') if type(completion) is dict else None
    result = evidence.get('result') if type(evidence) is dict else None
    review_ci = evidence.get('review_pr_ci') if type(evidence) is dict else None
    return (type(completion) is dict and completion.get('state') == 'PM_EVIDENCE_READY' and
            type(result) is dict and type(review_ci) is dict and
            type(head) is str and result.get('result_head') == head and
            review_ci.get('head_sha') == head)


# #3830 T3 (docs/design/single-ai-mode-3830.md section 4.4): the merge gate's
# two same-family refusals.
MERGE_SAME_FAMILY_MODE_OFF = 'MERGE_SAME_FAMILY_MODE_OFF'
MERGE_SAME_FAMILY_LABEL_MISSING = 'MERGE_SAME_FAMILY_LABEL_MISSING'


def _counted_pass_texts(record, number, head, review_version):
    """#3830 T3: ``(claim, stored text)`` of each PASS that counted for this head.

    The formal PASS claims at ``review_version`` (none when no formal PASS
    counted: an Owner exception, or no formal PASS required, #4139), then every
    COMPLETED security claim at the head whose stored word is PASS, as the
    security gate counts it. A claim that holds no stored text (a Claude claim
    with only its PR comment) is left out: the review outcome reading checks
    its comment.
    """
    counted = []
    for claim in _claims(record):
        if (type(claim) is not dict or review_classify.has_purpose(claim) or
                claim.get('pr') != number or claim.get('head_sha') != head or
                claim.get('state') != 'COMPLETED'):
            continue
        kind = review_result.review_kind(claim)
        if kind == review_classify.KIND_FORMAL:
            if (type(review_version) is not int or
                    review_classify.recorded_version(claim) != review_version):
                continue
        elif kind != review_classify.KIND_SECURITY:
            continue
        result = claim.get('review_result')
        if type(result) is not dict or not review_classify.eligible_to_pass(
                review_classify.formal_result_word(result)):
            continue
        text = result.get('review_text')
        if type(text) is str:
            counted.append((claim, text))
    return counted


def _same_family_merge_gate(record, number, head, review_version):
    """#3830 T3: ``(refusal code or None, same-family field or None)`` for a merge.

    Design note section 4.4. Only the PASSes that counted are looked at.
    With the mode off (or its value malformed) a counted PASS whose stored text
    carries the same-family label refuses ``MERGE_SAME_FAMILY_MODE_OFF``; one
    without it goes on as on main, and no family is read. With the mode on a
    PASS by a Reviewer of a family that wrote the head counts only with the
    label naming that family as author and reviewer, else it refuses
    ``MERGE_SAME_FAMILY_LABEL_MISSING``; so does a labelled PASS whose family
    cannot be established. A cross-family PASS is as on main. The field is
    that of the first accepted same-family PASS, else None.
    """
    counted = _counted_pass_texts(record, number, head, review_version)
    if not counted:
        return None, None
    from . import same_family_verdict, single_ai_mode, reviewer_families
    if not single_ai_mode.enabled():
        if any(review_classify.read_same_family_label(
                text, review_classify.LABEL_PLACE_PASS) is not None
               for _claim, text in counted):
            return MERGE_SAME_FAMILY_MODE_OFF, None
        return None, None
    try:
        families = task_completion._head_writer_families(record)
    except Exception:
        families = None
    known = (isinstance(families, (set, frozenset)) and bool(families) and
             all(type(item) is str and item for item in families))
    field = None
    for claim, text in counted:
        key = review_repair.claim_reviewer(claim)
        family = reviewer_families.REVIEWER_FAMILIES.get(key)
        accepted = same_family_verdict.accepted_label(
            families, key, text, review_classify.WORD_PASS)
        if accepted is not None:
            if field is None:
                field = accepted
            continue
        if known and type(family) is str and family in families:
            return MERGE_SAME_FAMILY_LABEL_MISSING, None
        if (not known or type(family) is not str) and review_classify.read_same_family_label(
                text, review_classify.LABEL_PLACE_PASS) is not None:
            return MERGE_SAME_FAMILY_LABEL_MISSING, None
    return None, field


def _merge_once(*, store, record, number, head, pr, events, github_get,
                gh_runner, root, owner_acceptance=None, owner_exception=None,
                sleep_fn=None, sleep=None, profile=_UNSET, plan=False, guard=None):
    """Run every merge gate, then label, or claim and merge, one exact PR head.

    plan (#1019) runs the same gates and returns the step before any label,
    claim, merge, comment or TaskStore write.
    """
    _sleep = time.sleep if sleep_fn is None and sleep is None else (sleep_fn if sleep_fn is not None else sleep)
    try:
        resolved_profile = _resolve_ci_profile(profile)
    except mac_full_due.ProfileError:
        return _merge_refusal(MERGE_CI_PROFILE_INVALID)
    if type(number) is not int or number < 1:
        return _merge_refusal('MERGE_PR_UNAVAILABLE')
    if type(pr) is not dict or pr.get('number', number) != number:
        return _merge_refusal('MERGE_PR_UNAVAILABLE')
    pr_head = pr.get('head') if type(pr) is dict else None
    if type(pr_head) is not dict or pr_head.get('sha') != head:
        return _merge_refusal('MERGE_STALE_HEAD')
    lineage_refusal = external_action_refusal(record)
    if lineage_refusal is not None:
        # #1502 WP-D D10: a split (PARKED) ROOT is never merged, nor is an ended
        # Task. PR #1794 v91 F1: only no lineage or OPEN merges (I4 allowlist).
        return _merge_refusal(_MERGE_LINEAGE_CODES.get(lineage_refusal,
                                                       'MERGE_LINEAGE_UNKNOWN'))
    if any(type(claim) is dict and claim.get('head_sha') == head and
           claim.get('pr') != number for claim in _claims(record)):
        return _merge_refusal('MERGE_CONFLICTING_PR')
    if owner_exception is not None and pr.get('merged') is True:
        prior = record.get('merge_attempt')
        if type(prior) is dict:
            return _reconcile_exception_merge(store, record, number, head, pr, prior,
                                              owner_exception, github_get,
                                              **({'plan': True} if plan else {}))
    if pr.get('mergeable') is None:
        # GitHub may still be computing mergeability.
        for _ in range(3):
            _sleep(5)
            try:
                pr = github_get(f'pulls/{number}')
            except Exception:
                return _merge_refusal('MERGE_PR_UNAVAILABLE')
            if type(pr) is not dict:
                return _merge_refusal('MERGE_PR_UNAVAILABLE')
            fresh_head = pr.get('head')
            if (type(fresh_head) is not dict or fresh_head.get('sha') != head or
                    pr.get('state') not in (None, 'open') or
                    pr.get('merged') is True):
                break
            if pr.get('mergeable') is not None:
                break
    review_exception = None
    if owner_exception is not None:
        from . import owner_exception as owner_exception_mod
        v_code, v_evidence = owner_exception_mod.verify(
            owner_exception, number, github_get,
        )
        if v_code is not None:
            return _merge_refusal(v_code)
        review_version = None
        review_exception = {
            'type': owner_exception_mod.EXCEPTION_TYPE,
            'url': owner_exception,
            'evidence': v_evidence,
        }
    elif not formal_review_setting.required():
        # #4139 (Owner 2026-12-12): no formal review PASS is asked for or read.
        # The Task's completion must be ready at this exact head (its tests and
        # exact-head CI evidence), and a PR that needs a security review needs
        # its security PASS here (#3628 codes). Every check below is unchanged.
        review_version = None
        if not _completion_ready_at(record, head):
            return _merge_refusal(MERGE_COMPLETION_NOT_READY)
        security_gate = formal_review_setting.security_gate_code(
            record, number, head, github_get=github_get)
        if security_gate is not None:
            return _merge_refusal(security_gate)
    else:
        review_version = _merge_pass_claim(record, number, head, events)
        if type(review_version) is not int:
            if review_version == 'MERGE_REVIEW_NOT_PASS':
                # A COMPLETED Codex PASS with no usable pass result is still not
                # a mergeable PASS until its exact text is posted.
                codex_pass = _completed_codex_pass_claim(record, number, head)
                if (codex_pass is not None and
                        _verified_posted_verdict_id(
                            record, codex_pass, github_get) is None):
                    return _merge_refusal(MERGE_REVIEW_VERDICT_NOT_POSTED)
            return _merge_refusal(review_version or 'MERGE_REVIEW_NOT_PASS')
        codex_pass = _completed_codex_pass_claim(record, number, head, review_version)
        if (codex_pass is not None and
                _verified_posted_verdict_id(record, codex_pass, github_get) is None):
            return _merge_refusal(MERGE_REVIEW_VERDICT_NOT_POSTED)
    security_code = _merge_security_claim(record, number, head, events, github_get=github_get)
    if security_code is not None:
        return _security_merge_refusal(security_code, number=number, head=head)
    # #3830 T3: after the formal and security gates, before the checks gate.
    same_family_code, same_family = _same_family_merge_gate(
        record, number, head, review_version)
    if same_family_code is not None:
        return _merge_refusal(same_family_code)
    acceptance_out = {}
    code = _merge_checks(record, number, head, pr, github_get,
                         allow_missing_macos=True, owner_acceptance=owner_acceptance,
                         acceptance_out=acceptance_out, profile=resolved_profile)
    acceptance_carry = acceptance_out or None
    if code and code not in ('MERGE_MACOS_CHECK_MISSING', 'MERGE_MACOS_CHECK_SKIPPED'):
        if code == 'MERGE_CHECKS_NOT_GREEN':
            # Preserve the merge refusal while identifying an exact-head
            # pending Mac check. Completed failures remain ordinary refusals.
            try:
                checks = github_get(f'commits/{head}/check-runs?per_page=100')
            except Exception:
                checks = None
            check_runs = checks.get('check_runs') if type(checks) is dict else None
            mac_pending = (type(check_runs) is list and any(
                type(item) is dict and item.get('head_sha') == head and
                item.get('name') == resolved_profile.macos_check and
                item.get('status') != 'completed' for item in check_runs))
            all_other_checks_green = (type(check_runs) is list and all(
                type(item) is dict and item.get('head_sha') == head and
                ((item.get('name') == resolved_profile.macos_check and
                  item.get('status') != 'completed') or
                 (item.get('status') == 'completed' and
                  item.get('conclusion') in ('success', 'skipped')))
                for item in check_runs))
            if mac_pending and all_other_checks_green:
                return {'step': 'MERGE_REFUSED', 'codes': [code],
                        'result': {'macos_check_pending': True}}
        return _merge_refusal(code)
    try:
        current_pr = github_get(f'pulls/{number}')
    except Exception:
        return _merge_refusal('MERGE_PR_UNAVAILABLE')
    # Re-fetch when GitHub is still computing mergeability.
    for _ in range(3):
        if type(current_pr) is not dict:
            break
        current_head = current_pr.get('head')
        if (type(current_head) is not dict or current_head.get('sha') != head or
                current_pr.get('number', number) != number):
            break
        if current_pr.get('state') not in (None, 'open') or current_pr.get('merged') is True:
            break
        if current_pr.get('mergeable') is not None:
            break
        _sleep(5)
        try:
            current_pr = github_get(f'pulls/{number}')
        except Exception:
            return _merge_refusal('MERGE_PR_UNAVAILABLE')
    current_head = current_pr.get('head') if type(current_pr) is dict else None
    if (type(current_head) is not dict or current_head.get('sha') != head or
            current_pr.get('number', number) != number):
        return _merge_refusal('MERGE_STALE_HEAD')
    if current_pr.get('state') not in (None, 'open') or current_pr.get('merged') is True:
        return _merge_refusal('MERGE_PR_NOT_OPEN')
    if current_pr.get('mergeable') is not True:
        return _merge_refusal('MERGE_PR_NOT_MERGEABLE')
    main_out = {}
    main_code, behind_by = _merge_main_gate(head, github_get, current_pr, main_out=main_out)
    if main_code:
        return _merge_refusal(main_code)
    if behind_by >= 1:
        # #3210: a head behind main must not import a name main renamed.
        import_refusal = merge_import_gate.check(
            root, main_out.get('main_sha'), head, git_runner=_publish_run_git)
        if import_refusal is not None:
            return import_refusal
    if code in ('MERGE_MACOS_CHECK_MISSING', 'MERGE_MACOS_CHECK_SKIPPED'):
        has_mac_ci = _has_pr_label(current_pr, resolved_profile.mac_label)
        if has_mac_ci is None:
            return _merge_refusal('MERGE_LABELS_UNAVAILABLE')
        if not has_mac_ci:
            if plan:
                return {'step': 'WAITING_CI', 'codes': [],
                        'result': {'pr': number, 'head': head}}
            try:
                labeled = gh_runner(root, ['pr', 'edit', str(number), '--add-label',
                                           resolved_profile.mac_label])
            except Exception:
                labeled = None
            if labeled is None or getattr(labeled, 'returncode', 1) != 0:
                return _merge_refusal('MERGE_MAC_CI_LABEL_FAILED')
            return {'step': 'WAITING_CI', 'codes': [], 'result': {'pr': number, 'head': head}}
        code = ('MERGE_MACOS_CHECK_REQUIRED' if code == 'MERGE_MACOS_CHECK_SKIPPED' else
                'MERGE_REQUIRED_CHECK_MISSING')
    if code:
        return _merge_refusal(code)
    prior = record.get('merge_attempt')
    if prior is not None:
        if prior.get('pr') != number or prior.get('head_sha') != head:
            return _merge_refusal('MERGE_CONFLICTING_PR')
        if prior.get('state') != 'UNKNOWN':
            return _merge_refusal('MERGE_ALREADY_CLAIMED')
        if (current_pr.get('state') != 'open' or current_pr.get('merged') is not False):
            return _merge_refusal('MERGE_ALREADY_CLAIMED')
    if plan:
        # Every gate passed: a real advance claims and merges from here.
        return {'step': 'MERGED', 'codes': [], 'result': None}
    if guard is not None:
        # #4116: the merge has exactly one continuation check, made here
        # immediately before the merge claim and never again before the merge
        # command. A refusal after the claim would leave a claim on the Task
        # record, so the command itself is not checked (see _READ_OR_CLEANUP_GH).
        guard(chain_only=True)
    claimed_at_time = datetime.now(timezone.utc)
    claimed_at = claimed_at_time.isoformat(timespec='microseconds').replace('+00:00', 'Z')
    if prior is not None and claimed_at == prior.get('claimed_at'):
        # Keep a retry distinct even if the clock has not advanced.
        claimed_at = (claimed_at_time + timedelta(microseconds=1)).isoformat(
            timespec='microseconds').replace('+00:00', 'Z')
    claim = {'pr': number, 'head_sha': head, 'state': 'CLAIMED',
             'claimed_at': claimed_at}
    try:
        expected = {'record_sha256': record['record_sha256']}
        if prior is not None:
            expected['merge_attempt'] = prior
        store.compare_and_update(record['task_id'], expected=expected, merge_attempt=claim)
    except Exception as exc:
        # #1502 D10c2 (security v91): the store re-reads the lineage under the Task
        # lock in this same write; a ROOT parked since `record` was read is refused.
        # #1781 (I4): so is a split reservation that landed since then.
        code = getattr(exc, 'task_store_error_code', None)
        if code in ('TASK_STORE_INVALID', 'TASK_STORE_ARTIFACT_SENSITIVE'):
            # #1362: the stored record fails strict re-validation on this write
            # (for example a legacy docs-only test entry). That is not a race.
            return _merge_refusal('MERGE_RECORD_INVALID')
        return _merge_refusal(code if code in ('MERGE_ROOT_PARKED', 'MERGE_LINEAGE_ENDED',
                                               'TASK_LINEAGE_PENDING')
                              else 'MERGE_CLAIM_CONFLICT')
    args = ['pr', 'merge', str(number), '--squash', '--match-head-commit', head]
    try:
        result = gh_runner(root, args)
    except Exception:
        result = None
    if result is None or getattr(result, 'returncode', 1) != 0:
        # The command outcome can be ambiguous. A fresh exact-head merged read
        # resolves it as success; every other read preserves UNKNOWN.
        try:
            resolved_pr = github_get(f'pulls/{number}')
        except Exception:
            resolved_pr = None
        resolved_head = (resolved_pr.get('head')
                         if type(resolved_pr) is dict else None)
        merged = (type(resolved_pr) is dict and
                  resolved_pr.get('number', number) == number and
                  type(resolved_head) is dict and resolved_head.get('sha') == head and
                  resolved_pr.get('merged') is True)
        if merged:
            claim['state'] = 'MERGED'
            warning_codes = []
            update_kwargs = {'merge_attempt': claim}
            if review_exception is not None:
                update_kwargs['review_exception'] = review_exception
                record['review_exception'] = review_exception
            try:
                store.compare_and_update(record['task_id'], expected={'merge_attempt':
                    dict(claim, state='CLAIMED')}, **update_kwargs)
            except Exception:
                try:
                    store.compare_and_update(record['task_id'], expected={'merge_attempt':
                        dict(claim, state='CLAIMED')}, **update_kwargs)
                except Exception:
                    warning_codes.append('MERGE_RESULT_RECORD_FAILED')
            outcome = _merge_success(record, number, head, review_version, gh_runner, root,
                                     warning_codes, owner_acceptance=owner_acceptance,
                                     acceptance_carry=acceptance_carry,
                                     review_exception=review_exception,
                                     github_get=github_get, same_family=same_family)
            outcome['result']['main_behind_by'] = behind_by
            return outcome
        claim['state'] = 'UNKNOWN'
        try:
            store.compare_and_update(record['task_id'], expected={'merge_attempt':
                dict(claim, state='CLAIMED')}, merge_attempt=claim)
        except Exception:
            pass
        return _merge_refusal('MERGE_OUTCOME_UNKNOWN')
    claim['state'] = 'MERGED'
    warning_codes = []
    update_kwargs = {'merge_attempt': claim}
    if review_exception is not None:
        update_kwargs['review_exception'] = review_exception
        record['review_exception'] = review_exception
    try:
        store.compare_and_update(record['task_id'], expected={'merge_attempt':
            dict(claim, state='CLAIMED')}, **update_kwargs)
    except Exception:
        # The remote merge succeeded. A bounded state-record retry cannot
        # repeat the merge and avoids leaving a transient failure as CLAIMED.
        try:
            store.compare_and_update(record['task_id'], expected={'merge_attempt':
                dict(claim, state='CLAIMED')}, **update_kwargs)
        except Exception:
            pass
        warning_codes.append('MERGE_RESULT_RECORD_FAILED')
    outcome = _merge_success(record, number, head, review_version, gh_runner, root,
                             warning_codes, owner_acceptance=owner_acceptance,
                             acceptance_carry=acceptance_carry,
                             review_exception=review_exception,
                             github_get=github_get, same_family=same_family)
    outcome['result']['main_behind_by'] = behind_by
    return outcome


def _reconcile_exception_merge(store, record, number, head, pr, prior, owner_exception,
                              github_get, *, plan=False):
    """Reconcile an owner-exception merge (#1519); no merge, label or comment is sent."""
    if prior.get('pr') != number or prior.get('head_sha') != head:
        return _merge_refusal('MERGE_CONFLICTING_PR')
    if prior.get('state') != 'CLAIMED':
        return _merge_refusal('MERGE_ALREADY_CLAIMED')
    pr_head = pr.get('head') if type(pr) is dict else None
    if (type(pr_head) is not dict or pr_head.get('sha') != head or
            pr.get('state') != 'closed' or pr.get('merged') is not True):
        return _merge_refusal('MERGE_STALE_HEAD')
    from . import owner_exception as owner_exception_mod
    v_code, v_evidence = owner_exception_mod.verify(
        owner_exception, number, github_get, allow_merged=True,
    )
    if v_code is not None:
        return _merge_refusal(v_code)
    if type(v_evidence) is not dict or v_evidence.get('head') != head:
        return _merge_refusal('OWNER_EXCEPTION_SHA_MISMATCH')
    if plan:
        return {'step': 'MERGED', 'codes': ['MERGE_RECONCILED'], 'result': None}
    review_exception = {
        'type': owner_exception_mod.EXCEPTION_TYPE,
        'url': owner_exception,
        'evidence': v_evidence,
    }
    claim = dict(prior, state='MERGED')
    try:
        store.compare_and_update(
            record['task_id'],
            expected={'merge_attempt': prior},
            merge_attempt=claim,
            review_exception=review_exception,
        )
    except Exception:
        return _merge_refusal('MERGE_RESULT_RECORD_FAILED')
    record['merge_attempt'] = claim
    record['review_exception'] = review_exception
    return {
        'step': 'MERGED',
        'codes': ['MERGE_RECONCILED'],
        'result': {
            'pr': number,
            'head': head,
            'review_exception': review_exception,
            'reconciled': True,
        },
    }


def _merge_success(record, number, head, review_version, gh_runner, root, warning_codes,
                   *, owner_acceptance=None, acceptance_carry=None, review_exception=None,
                   github_get=None, same_family=None):
    # #3830 T3: same_family is the field of an accepted same-family PASS; when
    # it is None the comment and the result are byte for byte as on main.
    same_family_verdict = None
    if same_family is not None:
        from . import same_family_verdict
    # #4139: a merge without a formal review names no version, never a made-up one.
    review_text = ('formal_review=not_required'
                   if review_version is None and review_exception is None
                   else f'review_version={review_version}')
    body = (f'llmtool task advance merge provenance: task={record["task_id"]} '
            f'head={head} {review_text} checks=exact-head-success-or-skipped')
    if owner_acceptance is not None:
        body += f' owner_acceptance={owner_acceptance}'
    if review_exception is not None:
        body += f' review_exception={review_exception["type"]}'
    if same_family is not None:
        body += (f' {same_family_verdict.FIELD}=author:{same_family["author"]},'
                 f'reviewer:{same_family["reviewer"]}')
    if acceptance_carry:
        acceptance_carry = dict(acceptance_carry, h1_review_version=review_version)
        files = ','.join(f"{item['path']}(+{item['additions']}/-{item['deletions']})"
                         for item in acceptance_carry['files'])
        checks = ','.join(f'{name}:{value}'
                          for name, value in acceptance_carry['checks'].items())
        body += (f" owner_acceptance_carry: original={acceptance_carry['original']} "
                 f"h0={acceptance_carry['h0']} h1={acceptance_carry['h1']} "
                 f'files={files} checks={checks} h1_review_version={review_version} '
                 f"h1_checks={','.join(acceptance_carry['h1_checks'])}")
    try:
        comment = gh_runner(root, ['pr', 'comment', str(number), '--body', body])
        if getattr(comment, 'returncode', 1) != 0:
            warning_codes.append('MERGE_PROVENANCE_COMMENT_FAILED')
    except Exception:
        warning_codes.append('MERGE_PROVENANCE_COMMENT_FAILED')
    # Owner #1485: no FULL request per merge; `llmtool ci full-mac-due` decides.
    result = {'pr': number, 'head': head}
    if owner_acceptance is not None:
        result['owner_acceptance'] = owner_acceptance
    if acceptance_carry:
        result['owner_acceptance_carry'] = acceptance_carry
    if review_exception is not None:
        result['review_exception'] = review_exception
    if same_family is not None:
        same_family_verdict.add_field(result, dict(same_family))
    return {'step': 'MERGED', 'codes': warning_codes, 'result': result}


# #3280: a PR that already carries mac-ci is never labelled again, so a labeled
# event GitHub never delivered leaves WAITING_CI with no end. After the policy
# wait, with no Mac CI run at the head created at or after the latest labeled
# event, advance stops and names the label removal that makes it label again.
MAC_CI_LABEL_NO_RUN = 'MAC_CI_LABEL_NO_RUN'
MAC_CI_LABEL_NO_RUN_NEXT = ('remove the mac-ci label from the PR, then run advance '
                            'again so it labels the PR again')
_MAC_LABEL_EVENTS_PER_PAGE = 100
_MAC_LABEL_EVENTS_MAX_PAGES = 10
_MAC_LABEL_RUNS_PER_PAGE = 100
_MAC_LABEL_RUNS_MAX_PAGES = 5


def _utcnow():
    return datetime.now(timezone.utc)


def _mac_label_latest_event_time(number, github_get, mac_label):
    """The latest labeled event time of the profile's Mac label, or None when in doubt."""
    latest = None
    for page in range(1, _MAC_LABEL_EVENTS_MAX_PAGES + 1):
        path = f'issues/{number}/events?per_page={_MAC_LABEL_EVENTS_PER_PAGE}'
        if page > 1:
            path += f'&page={page}'
        try:
            batch = github_get(path)
        except Exception:
            return None
        if type(batch) is not list or len(batch) > _MAC_LABEL_EVENTS_PER_PAGE:
            return None
        for item in batch:
            if type(item) is not dict:
                return None
            label = item.get('label')
            if (item.get('event') == 'labeled' and type(label) is dict and
                    label.get('name') == mac_label):
                stamp = _utc_time(item.get('created_at'))
                if stamp is None:
                    return None
                if latest is None or stamp > latest:
                    latest = stamp
        if len(batch) < _MAC_LABEL_EVENTS_PER_PAGE:
            return latest
    return None


def _mac_run_exists_since(head, workflow_path, since, github_get):
    """True or False for a Mac CI workflow run at head created at or after since.

    None when the runs cannot be read completely: the caller never stops on doubt.
    """
    for page in range(1, _MAC_LABEL_RUNS_MAX_PAGES + 1):
        path = f'actions/runs?head_sha={head}&per_page={_MAC_LABEL_RUNS_PER_PAGE}'
        if page > 1:
            path += f'&page={page}'
        try:
            listing = github_get(path)
        except Exception:
            return None
        runs = listing.get('workflow_runs') if type(listing) is dict else None
        if type(runs) is not list or len(runs) > _MAC_LABEL_RUNS_PER_PAGE:
            return None
        for run in runs:
            if type(run) is not dict:
                return None
            run_path = run.get('path')
            # A run path may carry an '@ref' suffix; either way it is that workflow.
            if (run.get('head_sha') != head or type(run_path) is not str or
                    run_path.split('@', 1)[0] != workflow_path):
                continue
            created = _utc_time(run.get('created_at'))
            if created is None:
                return None
            if created >= since:
                return True
        if len(runs) < _MAC_LABEL_RUNS_PER_PAGE:
            return False
    return None


def _mac_label_no_run_stop(number, head, github_get, profile=_UNSET):
    """The MAC_CI_LABEL_NO_RUN stop dict, or None (keep WAITING_CI).

    #3280: stops only when the wait from policy.json has passed since the latest
    mac-ci labeled event and no Mac CI workflow run exists at the exact head with
    a creation time at or after it. Any read or parse failure returns None.
    """
    try:
        resolved = _resolve_ci_profile(profile)
        workflow_path = '.github/workflows/' + resolved.macos_workflow_file
        wait = repair_policy.mac_ci_label_no_run_wait_seconds()
        if type(wait) is not int or wait < 1:
            return None
        labeled_at = _mac_label_latest_event_time(number, github_get, resolved.mac_label)
        if labeled_at is None:
            return None
        if _utcnow() - labeled_at < timedelta(seconds=wait):
            return None
        if _mac_run_exists_since(head, workflow_path, labeled_at, github_get) is not False:
            return None
    except Exception:
        return None
    return {'step': 'STOPPED', 'codes': [MAC_CI_LABEL_NO_RUN],
            'next': MAC_CI_LABEL_NO_RUN_NEXT,
            'result': {'pr': number, 'head': head,
                       'label_event_at': labeled_at.strftime('%Y-%m-%dT%H:%M:%SZ'),
                       'wait_seconds': wait}}


def label_mac_ci_for_skipped_check(*, task_id, store=None, pr_number=None,
                                   github_get=None, merge_gh_runner=None, cwd=None,
                                   profile=_UNSET, stop_only=False):
    """Label an exact-head skipped macOS check without entering the merge path.

    Return None when the available evidence is not specifically a skipped
    macOS check. A successful label returns WAITING_CI. An already-present label
    returns WAITING_CI too, except that #3280 returns the MAC_CI_LABEL_NO_RUN
    STOPPED step when the wait has passed with no Mac CI run since the label.
    stop_only (the advance plan) never labels: it returns that stop or None.
    """
    store = TaskStore() if store is None else store
    try:
        record = store.get(task_id)
    except Exception:
        return None
    if type(record) is not dict:
        return None
    executor_task = (record.get('completion') or {}).get('executor_task_id')
    d6 = _d6_snapshot(record, executor_task) if type(executor_task) is str else None
    if (type(d6) is not dict or type(d6.get('result_head')) is not str or
            d6.get('recorded_result_head') != d6.get('result_head') or
            d6.get('dirty') is True or d6.get('state') == 'DIRTY'):
        return None
    number = _pr_number(record, pr_number)
    if number is None:
        return None
    get = task_completion._github_get if github_get is None else github_get
    head = d6['result_head']
    try:
        pr = _pr_snapshot(number, get)
    except Exception:
        return None
    if (type(pr) is not dict or pr.get('number', number) != number or
            type(pr.get('head')) is not dict or pr['head'].get('sha') != head or
            pr.get('state') not in (None, 'open') or pr.get('merged') is True or
            pr.get('mergeable') is not True):
        return None
    # #1576: Owner acceptance gates the merge only, never the Mac run that precedes it.
    code = _merge_checks(record, number, head, pr, get, allow_missing_macos=True,
                         skip_owner_acceptance=True, profile=profile)
    if code != 'MERGE_MACOS_CHECK_SKIPPED':
        return None
    try:
        # _merge_checks already accepted this profile; any doubt keeps None.
        mac_label = _resolve_ci_profile(profile).mac_label
    except Exception:
        return None
    try:
        current_pr = get(f'pulls/{number}')
    except Exception:
        return None
    if (type(current_pr) is not dict or current_pr.get('number', number) != number or
            type(current_pr.get('head')) is not dict or
            current_pr['head'].get('sha') != head or
            current_pr.get('state') not in (None, 'open') or
            current_pr.get('merged') is True or current_pr.get('mergeable') is not True):
        return None
    has_mac_ci = _has_pr_label(current_pr, mac_label)
    if has_mac_ci is None:
        return None
    if has_mac_ci:
        stop = _mac_label_no_run_stop(number, head, get, profile)
        if stop is not None:
            return stop
    if stop_only:
        return None
    if not has_mac_ci:
        runner = _publish_run_gh if merge_gh_runner is None else merge_gh_runner
        try:
            # #1781 (I4): `task drive` calls this outside advance; re-check here too.
            _external_action_guard(store, task_id)()
        except _ExternalActionRefused as refused:
            return _merge_refusal(refused.code)
        try:
            labeled = runner(d6.get('root') or cwd or os.getcwd(),
                             ['pr', 'edit', str(number), '--add-label', mac_label])
        except Exception:
            labeled = None
        if labeled is None or getattr(labeled, 'returncode', 1) != 0:
            return _merge_refusal('MERGE_MAC_CI_LABEL_FAILED')
    return {'step': 'WAITING_CI', 'codes': [], 'result': {'pr': number, 'head': head}}


# #2960: the lifecycle tool reports a coded refusal. Publish keeps that code
# as bounded metadata; the exception message, path and process output never are.
_LIFECYCLE_CODE = re.compile(r'[A-Z0-9_]{1,64}(?::[A-Z0-9_]{1,64})?\Z')


def _lifecycle_error_code(exc):
    """Return exc's bounded upper-case code (with optional sub-code), or None."""
    code = getattr(exc, 'code', None)
    if type(code) is not str or _LIFECYCLE_CODE.fullmatch(code) is None:
        return None
    return code


def _record_d6_result(*, task_id, canonical_root, root, write_paths=None, project=None):
    # #2793: the script lies beside the package in a checkout and inside it in an
    # installed copy; a missing script or two differing copies is a failed record.
    try:
        lifecycle_path = locate_resource(
            'd6_worktree_lifecycle.py', script_candidate_dirs(Path(__file__).resolve()),
            'PUBLISH_RESULT_RECORD_FAILED')
    except ResourceLocatorError:
        raise _PublishRefusal('PUBLISH_RESULT_RECORD_FAILED') from None
    spec = importlib.util.spec_from_file_location('_llmtool_d6_worktree_lifecycle', lifecycle_path)
    if spec is None or spec.loader is None:
        raise _PublishRefusal('PUBLISH_RESULT_RECORD_FAILED')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # #2793 piece 3b: a project result is recorded on the project's own record;
    # an llmtool result is asked with exactly the arguments it was before.
    project_kwargs = {} if project is None else {'project': project}
    return module.record_result(task_id=task_id, canonical_root=canonical_root, root=root,
                                 write_paths=write_paths, **project_kwargs)


# #2793 piece 3b: project mode of `task advance`, up to and including the local
# part of publish (design note docs/design/project-publish-git-2793.md, status
# note project-publish-git-status-2793.md). Project mode is decided once from
# three facts that must agree: the selected project (LLMTOOL_PROJECT), the
# project recorded on the Task, and the project recorded on the worktree's
# registration, whose worktree must belong to that project's canonical
# repository. None of the three: own mode, exactly as before. Any other mix
# refuses PROJECT_MODE_MISMATCH before any Git command runs in the worktree.
# In project mode every Git command in the worktree goes through the protected
# runner or the network leg (project_publish). A recorded project PR
# goes to the project merge decision, including formal review and one repair.
# Stated limit (piece 1):
# a writer acting between a settings check and its command is not defended
# against; it rests on one writer per worktree.
PROJECT_MODE_MISMATCH = 'PROJECT_MODE_MISMATCH'
PROJECT_SELECTION_UNAVAILABLE = 'PROJECT_SELECTION_UNAVAILABLE'
PROJECT_ACCOUNT_MISMATCH_MESSAGE = (
    'The project is registered for another GitHub account.')
PROJECT_DECLARED_CHECKS_REFUSED = 'PROJECT_DECLARED_CHECKS_REFUSED'
PROJECT_STEP_UNSUPPORTED = 'PROJECT_STEP_UNSUPPORTED'
PROJECT_REPAIR_CHAIN_UNSUPPORTED = 'PROJECT_REPAIR_CHAIN_UNSUPPORTED'
PROJECT_CHECK_FAILED = 'PROJECT_CHECK_FAILED'
# The merge gate's code for a required GitHub check that failed at the head.
REQUIRED_CHECK_FAILED = 'REQUIRED_CHECK_FAILED'
# The step that hands a failed check of a project's Task back to its Developer
# once: a declared local check before anything is pushed (#5112), or a required
# GitHub check of its pull request (#5187).
REPAIR_PROJECT_CHECK = 'REPAIR_PROJECT_CHECK'
PROJECT_GUIDANCE_UNSUPPORTED = 'PROJECT_GUIDANCE_UNSUPPORTED'
PROJECT_GITHUB_CLI_UNSUPPORTED = 'PROJECT_GITHUB_CLI_UNSUPPORTED'
# The merge gate's refusal for a project that declares no checks.
NOT_TESTED_AUTO_MERGE_FORBIDDEN = 'NOT_TESTED_AUTO_MERGE_FORBIDDEN'
# The step, and the operation log outcome, of a merge read on GitHub and not made here.
PROJECT_MERGE_FOUND = 'PROJECT_MERGE_FOUND'
# The fixed identity of llmtool's own internal commits
# (task_completion_part3._private_git_repository); never a setting or account.
PROJECT_COMMIT_NAME = 'llmtool'
PROJECT_COMMIT_EMAIL = 'llmtool@invalid'


class ProjectMode:
    """The selected project's registered values that project mode uses."""

    __slots__ = ('key', 'slug', 'allowed_origins', 'canonical_root', 'target_branch',
                 'permissions', 'declared_checks', 'checks_refusal', 'trust_digest', 'ci_trust')

    def __init__(self, key, slug, allowed_origins, canonical_root, target_branch,
                 permissions, *, declared_checks=None, trust_digest=None, ci_trust=None):
        self.key = key
        self.slug = slug
        self.allowed_origins = tuple(allowed_origins)
        self.canonical_root = canonical_root
        self.target_branch = target_branch
        # #2793: the Owner-declared permissions from the same registered trust
        # bytes; anything that is not a mapping is kept as None (refused).
        self.permissions = dict(permissions) if type(permissions) is dict else None
        self.declared_checks = declared_checks
        self.trust_digest = trust_digest
        self.ci_trust = ci_trust
        self.checks_refusal = (PROJECT_DECLARED_CHECKS_REFUSED
                               if declared_checks is None else None)


def _declared_checks(document):
    """Keep the valid empty list (NOT_TESTED) distinct from a refusal (None)."""
    from .project_checks import ProjectChecksError, validate_project_checks
    try:
        result = validate_project_checks(document.get('checks'), document.get('ci_trust'))
    except ProjectChecksError:
        return None
    return result


class _ProjectModeRefused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _load_project(key):
    """Return the selected project's ProjectMode, read from its registered trust.

    The trust is the one llmtool already selected for this process; the
    target branch, permissions and checks come from the same trust file bytes
    (same digest), never from the worktree, the Task or the environment.
    """
    import pwd
    from . import project_files_read, trust
    config = trust.load_trust()
    if getattr(config, 'project_id', None) != key:
        raise _ProjectModeRefused(PROJECT_MODE_MISMATCH)
    home = pwd.getpwuid(os.geteuid()).pw_dir
    source = project_files_read.read_project_trust(home, key)
    if source is None or source.sha256 != config.sha256:
        raise _ProjectModeRefused(PROJECT_SELECTION_UNAVAILABLE)
    document = trust._parse_document(source.raw)
    if type(document) is not dict:
        document = {}
    identity = document.get('github_identity')
    login = identity.get('login') if type(identity) is dict else None
    try:
        ai_login = github_identity.ai_login()
    except Exception:
        ai_login = None
    if (type(login) is not str or not login
            or type(ai_login) is not str or not ai_login):
        raise _ProjectModeRefused(PROJECT_IDENTITY_UNVERIFIED)
    if login.lower() != ai_login.lower():
        raise _ProjectModeRefused(PROJECT_GITHUB_IDENTITY_MISMATCH)
    repository = config.repository
    return ProjectMode(key, repository['slug'], repository['allowed_origins'],
                       os.path.realpath(config.canonical_root),
                       document.get('target_branch'), document.get('permissions'),
                       declared_checks=_declared_checks(document), trust_digest=source.sha256,
                       ci_trust=document.get('ci_trust'))


def _require_project_checks(project, task_id, head, d6):
    from . import project_check_step, project_check_store, project_checks, project_publish
    details = {'head': head}
    # Filled only for a check that exited with a failure (#5112).
    output = {}
    declared = project.declared_checks
    if declared is None:
        raise _PublishRefusal(PROJECT_DECLARED_CHECKS_REFUSED, details=details)
    if declared.status == project_checks.NOT_TESTED and not declared.checks:
        # Nothing to run or record; the merge gate refuses the automatic merge.
        return
    try:
        target = _project_target(project, d6['root'], d6['common_dir'], d6['branch'])
        decision, name = project_check_step.publish_checks(
            project.key, task_id, head, project.trust_digest, declared.checks,
            project_publish.project_export_runner(target), report=output)
    except Exception:
        raise _PublishRefusal(PROJECT_DECLARED_CHECKS_REFUSED, details=details) from None
    if decision != project_check_store.DECISION_PASSED:
        if name is not None:
            details['check'] = name
        details.update(output)
        code = {project_check_store.DECISION_FAILED: PROJECT_CHECK_FAILED,
                project_check_store.DECISION_NOT_FINISHED: 'PROJECT_CHECK_NOT_FINISHED'}
        raise _PublishRefusal(code.get(decision, PROJECT_DECLARED_CHECKS_REFUSED),
                              details=details)


def _require_project_trust(project, head):
    try:
        if _load_project(project.key).trust_digest == project.trust_digest:
            return
    except Exception:
        pass
    raise _PublishRefusal(PROJECT_DECLARED_CHECKS_REFUSED, details={'head': head})


def _project_mode(record):
    """None (own mode) or the selected ProjectMode; else raise _ProjectModeRefused.

    Reads two of the three facts, before any worktree read: the selection and
    the Task's project. The worktree registration's project is checked in
    _d6_snapshot, after its file is read and before any Git command.
    """
    from .trust import PROJECT_ENV
    selected = os.environ.get(PROJECT_ENV)
    recorded = record.get('project_id') if type(record) is dict else None
    if selected is None and recorded is None:
        return None
    if type(selected) is not str or not selected or selected != recorded:
        raise _ProjectModeRefused(PROJECT_MODE_MISMATCH)
    try:
        project = _load_project(selected)
    except _ProjectModeRefused:
        raise
    except Exception:
        raise _ProjectModeRefused(PROJECT_SELECTION_UNAVAILABLE) from None
    if type(project) is not ProjectMode or project.key != selected:
        raise _ProjectModeRefused(PROJECT_MODE_MISMATCH)
    return project


def _project_registration_refusal(registration, project):
    """The code refusing this worktree record for the mode, or None.

    Own mode refuses a record that names a project. Project mode needs the
    record to name the selected project, to pass the project record rule, and
    its worktree to belong to the project's canonical repository.
    """
    recorded = task_submission_cli._record_project_value(registration, 'project_id')
    if project is None:
        return None if recorded is None else PROJECT_MODE_MISMATCH
    if (recorded != project.key or type(registration.common_dir) is not str or
            os.path.dirname(registration.common_dir) != project.canonical_root):
        return PROJECT_MODE_MISMATCH
    try:
        task_completion._check_worktree_env(
            registration, expected_root=registration.root, current_head=None,
            write_paths=None)
    except Exception:
        return PROJECT_MODE_MISMATCH
    return None


def _project_target(project, root, common_dir, branch):
    from . import project_publish
    return project_publish.ProjectTarget(root, common_dir, project.slug,
                                         project.allowed_origins, project.key, branch)


def _project_review_permission(project):
    from . import project_policy_gate, trust
    try:
        project_policy_gate.require_operation_permission(project.permissions, 'pull_request_write')
    except trust.TrustError:
        review_dispatch._refuse('PROJECT_PERMISSION_DENIED')


class _ProjectReview:
    """Repository-explicit access to the published PR, including its conversation."""

    def __init__(self, project, record, number, head):
        published = record.get('published_pr')
        if (record.get('project_id') != project.key or type(published) is not dict or
                type(number) is not int or not 1 <= number <= 9999999 or
                published.get('pr') != number or published.get('head_sha') != head):
            review_dispatch._refuse('PROJECT_REVIEW_PR_MISMATCH')
        self.project = project
        self.number = number
        self.head = head

    def _api(self, path, body=None):
        from . import project_publish
        args = ['api', f'repos/{self.project.slug}/{path}', '--method']
        try:
            if body is None:
                response = project_publish.project_publish_gh(None, args + ['GET'])
            else:
                response = project_publish.project_publish_gh(
                    None, args + ['POST', '--input', '-'],
                    payload=json.dumps({'body': body}).encode('utf-8'))
            if response.returncode == 0:
                return json.loads(response.stdout)
        except Exception:
            pass
        review_dispatch._refuse('PROJECT_REVIEW_GITHUB_FAILED')

    def get(self, path):
        if not (path == f'pulls/{self.number}' or
                path.startswith(f'pulls/{self.number}/files?') or
                path.startswith(f'issues/{self.number}/comments?')):
            review_dispatch._refuse('PROJECT_REVIEW_PR_MISMATCH')
        return self._api(path)

    def comments(self, number):
        comments, code = _issue_comments(number, self.get)
        if code:
            review_dispatch._refuse(code)
        return comments

    def post(self, _root, number, body):
        if number != self.number or type(body) is not str:
            review_dispatch._refuse('PROJECT_REVIEW_PR_MISMATCH')
        _project_review_permission(self.project)
        # GitHub's PR conversation uses the issue-comments REST endpoint.
        return self._api(f'issues/{self.number}/comments', body)


def _invoke_review_repair(invoke, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()) as captured:
        value = invoke(**kwargs)
    emitted = captured.getvalue().strip()
    try:
        return json.loads(emitted) if emitted else value
    except (TypeError, ValueError):
        return value


def _head_security_claim(record, number, head):
    """The highest-version security claim for one PR and head, or None.

    A claim of this PR whose kind or version is not recognised is doubt: None.
    """
    newest = None
    for claim in _claims(record):
        if type(claim) is not dict:
            return None
        if claim.get('pr') != number:
            continue
        kind = review_classify.classify_item_kind(claim)
        version = review_classify.classify_item_version(claim)
        if review_classify.UNKNOWN in (kind, version):
            return None
        if kind != review_classify.KIND_SECURITY or claim.get('head_sha') != head:
            continue
        if not review_classify.version_fits_kind(version, kind):
            return None
        if newest is None or version > review_classify.classify_item_version(newest):
            newest = claim
    return newest


def _failed_security_claim(record, number, head, executor, store):
    """The newest security claim at the head when it is a completed, bound FAIL.

    A running, withheld or BLOCKED review, a claim of another Developer
    worktree and a stored result that does not fit its claim give None: no
    repair starts and the security gate answers as before.
    """
    claim = _head_security_claim(record, number, head)
    if (claim is None or claim.get('state') != 'COMPLETED' or
            type(executor) is not str or claim.get('executor_task') != executor or
            review_classify.classify_stored_verdict(claim) not in _SECURITY_FIX_WORDS):
        return None
    try:
        latest, _ = review_result._completed_claim_result(
            record, claim, version=review_classify.classify_item_version(claim), store=store)
    except Exception:
        return None
    return (claim if review_classify.classify_event_outcome(latest[2]) ==
            review_classify.WORD_FAIL else None)


def _project_repair_end_refusal(project, record, ended):
    """The repair chain refusal with what ended and the way on in a new Task.

    Only for a known end of the one repair of a pull request. ``ended`` holds
    fixed words, the pull request number and the review version, nothing else.
    """
    return dict(
        _advance_refused(record['task_id'], PROJECT_REPAIR_CHAIN_UNSUPPORTED),
        message=(
            f'{ended} Go on in a new Task: make it from the present target branch '
            f'{project.target_branch} and take the findings into its goal. After that this '
            'pull request can be closed.'))


def _project_repair_stopped_refusal(record, member, executor):
    """The repair chain refusal with the command that starts a stopped repair again.

    Only for a repair that derive_advance_repair_state reads as START_FAILED:
    the run did no work, so ``task retry-start`` may run the same repair again.
    Nothing is started here. Fixed words, the pull request number and the two
    ids of the command, nothing else.
    """
    developer = member['developer']
    first = ''
    if start_failure.is_auth_refusal_record(member):
        first = 'The sign-in of its AI program was refused, so sign in there again first. '
    elif (developer.get('error_code') ==
            start_failure.QUOTA_STOP_CODES.get(developer.get('provider_profile'), '')):
        first = 'The quota of its AI program is used up, so wait for the quota first. '
    return dict(
        _advance_refused(record['task_id'], PROJECT_REPAIR_CHAIN_UNSUPPORTED),
        message=(
            f'The one repair of pull request #{record["published_pr"]["pr"]} was stopped '
            f'before it did any work. Nothing was published or merged. {first}Start the same '
            f'repair again with: llmtool task retry-start {member["task_id"]} '
            f'--executor-task {executor}. After that llmtool task advance goes on.'))


def _second_review_failure_refusal(project, record, current):
    """Refuse a FAIL after the one repair of the pull request was used.

    The caller has checked the repair chain. A stored result that does not
    belong to this Task and commit gets the code without a message. Nothing is
    read here, so the place of a security finding on GitHub is not claimed.
    """
    result = current.get('review_result')
    binding = record.get('task_binding')
    if (type(result) is not dict or type(binding) is not dict or
            (result.get('task_id'), result.get('run_id'), result.get('contract_digest'),
             result.get('head')) !=
            (record['task_id'], record.get('run_id'), binding.get('contract_digest'),
             current['head_sha'])):
        return _advance_refused(record['task_id'], PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    if review_classify.classify_item_kind(current) == review_classify.KIND_SECURITY:
        name, place = 'security review', 'stored result of that review'
    else:
        name, place = 'formal review', 'review of the pull request'
    return _project_repair_end_refusal(project, record, (
        f'The review of pull request #{current["pr"]} failed again ({name} version '
        f'{review_classify.recorded_version(current)}). The one repair of this pull request '
        f'is used and nothing was merged. The findings are in the {place}.'))


def _advance_project_repair(project, record, store, plan, current, repair):
    """Start the one repair of the formal or security FAIL that ``current`` holds.

    A security FAIL with no blocking finding left leaves a Developer nothing to
    repair: the security gate answers and names the next security review. Its
    result is recorded by the repair itself (``review_repair.repair_review``).
    """
    task_id = record['task_id']
    if record.get('review_repair_claims'):
        return _second_review_failure_refusal(project, record, current)
    if record.get('merge_attempt'):
        return _advance_refused(task_id, PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    number, head = current['pr'], current['head_sha']
    executor = current['executor_task']
    kind = review_classify.classify_item_kind(current)
    version = review_classify.recorded_version(current)
    access = _ProjectReview(project, record, number, head)
    try:
        latest, _ = review_result._completed_claim_result(
            record, current, version=version, store=store)
        if kind == review_classify.KIND_SECURITY:
            text = current['review_result']['review_text']
            if (not latest[3] or review_result.blocking_findings(text) == [] or
                    _security_findings_withdrawn(record, number, head, version, text)):
                return (_project_security_refusal(project, record, number, head) or
                        _advance_refused(task_id, formal_review_setting.SECURITY_REVIEW_REQUIRED))
            if review_repair.dispute_open_on(record, number, head):
                return _advance_refused(task_id, 'REPAIR_DISPUTE_OPEN')
        else:
            if not latest[3]:
                return _advance_refused(task_id, 'PROJECT_FORMAL_REVIEW_FAILED')
            comment = _verified_posted_verdict_id(record, current, access.get)
            if comment is None:
                return _advance_refused(task_id, 'PROJECT_REVIEW_POST_UNVERIFIED')
        if plan:
            return _plan_action(record, 'REPAIR_REVIEW', [])
        if kind != review_classify.KIND_SECURITY:
            _record_completed_codex_result(store=store, task=record, claim=current,
                                           comment_id=comment)
        result = _invoke_review_repair(
            repair, store=store, task_id=task_id, executor_task=executor,
            pr_number=number, auto=True, auto_review=False, github_get=access.get,
            kind=kind)
    except _ExternalActionRefused:
        raise
    except Exception as exc:
        return _advance_refused(task_id, _refusal(exc, 'review_repair_code'))
    return dict(task_id=task_id, step='REPAIR_REVIEW', next='ADVANCE',
                codes=[], result=result, acked=[])


def _project_review_pending(task_id, record, number, head, executor, current, versions):
    """The PROJECT_REVIEW_PENDING refusal with a wait and the next review command.

    Every unfinished state, including CLAIMED and DISPATCHED, tells the user to
    wait while the review program still runs and, if it is known not to run,
    names the next formal review dispatch. The user judges whether it ended;
    the message does not assert that an unfinished claim has ended. Nothing
    starts and no claim changes. The next formal version follows the dispatch
    rule of _advance_project_review; no command is named when no formal version
    is free.
    """
    refused = _advance_refused(task_id, 'PROJECT_REVIEW_PENDING')
    version = review_classify.recorded_version(current)
    next_version = _next_version(versions, True)
    if not review_classify.version_fits_kind(
            next_version, review_classify.KIND_FORMAL):
        refused['message'] = (
            f'Review version {version} for PR #{number} at {head} is unfinished. '
            'Please wait while the review program still runs. No formal review version '
            'is free, so no further review of this pull request can be started; '
            'continue the work in a new Task.')
        return refused
    command = (f'llmtool task review-dispatch {task_id} --executor-task {executor} '
               f'--pr {number} --version {next_version}')
    refused['message'] = (
        f'Review version {version} for PR #{number} at {head} is unfinished. '
        'Please wait while the review program still runs. If it no longer runs, for '
        'example because the terminal was closed, start the next formal review '
        f'with: {command}. Then run llmtool task advance {task_id} again.')
    return refused


def _with_check_causes(refused, causes):
    """Name the unknown GitHub checks of a REQUIRED_CHECK_UNKNOWN refusal.

    ``causes`` are the (check name, fixed code or None) pairs of
    project_merge_decision. They are only shown; step and code stay as they
    are. An unreadable stored record has no check name.
    """
    from . import github_run_binding
    if refused['codes'] != ['REQUIRED_CHECK_UNKNOWN'] or not causes:
        return refused
    refused['check_causes'] = [
        {'cause': code} if name is None else {'check': name, 'cause': code}
        for name, code in causes]
    if any(code == github_run_binding.GITHUB_RUN_BINDING_EVENT_NOT_PUSH
           for _name, code in causes):
        refused['message'] = (
            'Only a run that a push event started at the published commit counts for a '
            'GitHub check. The guide a13-github-checks.md has the way out.')
    return refused


def _advance_project_review(project, record, store, plan, dispatch, repair):
    """Return a step to stop here, or an exact-head FormalPass for the decision."""
    from .merge_gate_decision import FormalPass
    task_id = record['task_id']
    published = record['published_pr']
    number, head = published['pr'], published['head_sha']
    executor = (record.get('completion') or {}).get('executor_task_id')
    if type(executor) is not str:
        return _advance_refused(task_id, 'D6_BINDING_UNAVAILABLE'), None
    versions, security_asked = [], False
    for claim in _claims(record):
        if type(claim) is not dict:
            return _advance_refused(task_id, 'PROJECT_REVIEW_INVALID'), None
        if claim.get('pr') != number:
            continue
        version = review_classify.classify_item_version(claim)
        kind = review_classify.classify_item_kind(claim)
        if type(version) is not int or kind == review_classify.UNKNOWN:
            return _advance_refused(task_id, 'PROJECT_REVIEW_INVALID'), None
        versions.append(version)
        security_asked = security_asked or kind == review_classify.KIND_SECURITY
        if kind != review_classify.KIND_FORMAL or claim.get('head_sha') != head:
            continue
        if (claim.get('executor_task') != executor or
                not review_classify.version_fits_kind(version, kind)):
            return _advance_refused(task_id, 'PROJECT_REVIEW_INVALID'), None
    failed = _failed_security_claim(record, number, head, executor, store)
    if failed is not None:
        return _advance_project_repair(project, record, store, plan, failed, repair), None
    current = _head_review_claim(record, number, head)
    # Once a security review was asked for, no formal review starts and no
    # formal PASS counts before the security PASS at this exact head.
    if security_asked and (current is None or review_classify.eligible_to_pass(
            review_classify.classify_stored_verdict(current))):
        refused = _project_security_refusal(project, record, number, head)
        if refused is not None:
            return refused, None
    if current is not None:
        if current.get('state') != 'COMPLETED':
            return _project_review_pending(
                task_id, record, number, head, executor, current, versions), None
        verdict = review_classify.classify_stored_verdict(current)
        if verdict == review_classify.WORD_FAIL:
            return _advance_project_repair(project, record, store, plan, current, repair), None
        if not review_classify.eligible_to_pass(verdict):
            return _advance_refused(task_id, 'PROJECT_FORMAL_REVIEW_FAILED'), None
        version = review_classify.recorded_version(current)
        try:
            review_result._completed_claim_result(record, current, version=version, store=store)
        except LLMToolError:
            return _advance_refused(task_id, 'PROJECT_REVIEW_INVALID'), None
        code, _ = _same_family_merge_gate(record, number, head, version)
        if code:
            return _advance_refused(task_id, code), None
        access = _ProjectReview(project, record, number, head)
        if _verified_posted_verdict_id(record, current, access.get) is None:
            return _advance_refused(task_id, 'PROJECT_REVIEW_POST_UNVERIFIED'), None
        return None, FormalPass(passed=True, head=head)

    version = _next_version(versions, True)
    if not review_classify.version_fits_kind(version, review_classify.KIND_FORMAL):
        return _advance_refused(task_id, REVIEW_VERSION_RANGE_EXHAUSTED), None
    step = dict(task_id=task_id, step='DISPATCH_REVIEW', next='ADVANCE',
                codes=[], result=None, acked=[])
    try:
        _project_review_permission(project)
        if project.declared_checks is not None:
            from . import project_merge_decision
            judged = project_merge_decision.decide_project_review_checks(
                project=project.key, task=task_id, head=head,
                trust_digest=project.trust_digest, repository=project.slug,
                checks_result=project.declared_checks, ci_trust=project.ci_trust)
            if judged is not None and not judged.allowed:
                code = ('REQUIRED_CHECK_UNKNOWN' if judged.unreadable
                        else judged.code or 'PROJECT_REVIEW_INVALID')
                return _with_check_causes(
                    _advance_refused(task_id, code), judged.causes), None
        if not plan:
            output = dispatch(store=store, task_id=task_id, executor_task=executor,
                              pr_number=number, version=version)
            step['result'] = dict(pr=number, head=head, version=version,
                                  state=output.get('state'))
    except LLMToolError as exc:
        return _advance_refused(task_id, getattr(exc, 'review_dispatch_code',
                                                'PROJECT_REVIEW_DISPATCH_FAILED')), None
    return step, None


def _project_repair_step(project, record, store, guard, plan, record_result_call):
    """Return None only when review of the published head may proceed."""
    task_id = record['task_id']
    executor = (record.get('completion') or {}).get('executor_task_id')
    try:
        member = task_submission_cli._project_repair_member(record, store, executor)
    except Exception:
        return _advance_refused(task_id, PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    if member is None:
        return None
    failed = record['review_repair_claims'][0]['head_sha']
    published = record['published_pr']['head_sha']
    developer = member.get('developer')
    if not _repair_has_result(developer):
        if published == failed and (developer is None or developer.get('state') in (
                'DEVELOPER_PENDING', 'DEVELOPER_RUNNING')):
            return dict(task_id=task_id, step='WAITING_REPAIR', next='ADVANCE',
                        result=None, codes=[], acked=[])
        if published == failed and not record.get('merge_attempt'):
            try:
                reading = derive_advance_repair_state(
                    member, d6=_d6_snapshot(record, executor, project=project))
            except Exception:
                reading = None
            if reading == 'START_FAILED':
                return _project_repair_stopped_refusal(record, member, executor)
            # DEVELOPER_RESPONDED is here only with an empty recorded diff. Any other
            # reading or state is still running or has an end that is not known: no message.
            if reading == 'BLOCKED' or developer.get('state') in (
                    'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_RESPONDED'):
                return _project_repair_end_refusal(project, record, (
                    f'The one repair of pull request #{record["published_pr"]["pr"]} ended '
                    'without a usable change. The repair published nothing and nothing was '
                    'merged. The findings are those of the review that failed before it.'))
        return _advance_refused(task_id, PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    d6 = _d6_snapshot(record, executor, project=project)
    if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
        return _advance_refused(task_id, d6['code'])
    if published != failed:
        if (d6['dirty'] or d6['result_head'] != published or
                d6['recorded_result_head'] != published):
            return _advance_refused(task_id, PROJECT_REPAIR_CHAIN_UNSUPPORTED)
        code = _repair_chain_refusal(record, store, executor, d6, project=project,
                                     project_member=member)
        return _advance_refused(task_id, code) if code else None
    if record.get('merge_attempt') or (not d6['dirty'] and d6['result_head'] == failed):
        return _advance_refused(task_id, PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    if plan:
        return _plan_action(record, 'PUBLISH', [])
    try:
        result = _publish_task(
            record, d6, executor, project=project, repair_developer=developer,
            git_runner=_guarded_runner(guard, _project_git_runner(project, d6), gh=False),
            gh_runner=_guarded_runner(guard, _project_publish_gh, gh=True),
            record_result_call=record_result_call)
    except _PublishRefusal as exc:
        return _publish_refusal_result(store, task_id, exc)
    except _ExternalActionRefused:
        raise
    except Exception:
        return _advance_refused(task_id, 'PUBLISH_FAILED')
    try:
        store.record_published_pr(task_id, result['pr'], result['head'])
    except Exception:
        return _advance_refused(task_id, 'PUBLISH_PR_RECORD_FAILED')
    return dict(result, task_id=task_id, step='PUBLISH', next='ADVANCE', codes=[], acked=[])


def _check_repair_refusal(record, message):
    """PROJECT_REPAIR_CHAIN_UNSUPPORTED for a check repair (#5112), with fixed words."""
    return dict(_advance_refused(record['task_id'], PROJECT_REPAIR_CHAIN_UNSUPPORTED),
                message=message)


def _check_repair_words(record):
    """(what failed, what is true of the push), before and after there is a pull request."""
    published = record.get('published_pr')
    if published is None:
        return 'A declared check of the project failed', 'Nothing was pushed.'
    number = published['pr']
    return (f'A required GitHub check of pull request #{number} failed',
            f'Pull request #{number} is open and unchanged.')


def _check_repair_used(record, failed=None):
    """The stop at a failed check when the one check repair of the Task is used."""
    named, kept = _check_repair_words(record)
    return f'{failed or named}. The one automatic repair of this Task is used. {kept}'


def _repaired_check_failed(record):
    """What a failed declared check on the repaired commit is called."""
    return ('A declared check of the project failed again' if record.get('published_pr') is None
            else 'A declared check of the project failed on the repaired commit')


def _check_repair_ended(record):
    """The stop at the same failed check after a check repair that changed nothing."""
    failed, kept = _check_repair_words(record)
    kept = ('Nothing was pushed, and the first commit is as it was.'
            if record.get('published_pr') is None else kept)
    return (f'{failed}, and the one automatic repair of this Task ended without a usable '
            f'change. That repair is used. {kept}')


def _check_repair_waiting(record, repair_task_id):
    failed, kept = _check_repair_words(record)
    kept = ('Nothing is pushed until the checks pass.' if record.get('published_pr') is None
            else 'The pull request stays as it is until the declared checks pass on the '
                 'repaired commit.')
    message = (f'{failed}. Its one automatic repair is running, '
               f'and this Task waits for it. {kept}')
    return dict(task_id=record['task_id'], step='WAITING_REPAIR', next='ADVANCE', codes=[],
                acked=[], message=message,
                result={'repair_task_id': repair_task_id, 'message': message})


def _check_repair_stopped(record, entry, member, executor):
    """The stop for a check repair whose Developer never started, with its restart command."""
    developer = member['developer']
    first = ''
    if start_failure.is_auth_refusal_record(member):
        first = 'The sign-in of its AI program was refused, so sign in there again first. '
    elif (developer.get('error_code') ==
            start_failure.QUOTA_STOP_CODES.get(developer.get('provider_profile'), '')):
        first = 'The quota of its AI program is used up, so wait for the quota first. '
    command = (f'llmtool task retry-start {member["task_id"]} --executor-task {executor}')
    failed, kept = _check_repair_words(record)
    code = PROJECT_CHECK_FAILED if record.get('published_pr') is None else REQUIRED_CHECK_FAILED
    return dict(
        _advance_refused(record['task_id'], code),
        codes=[code, 'DEVELOPER_START_FAILED'], next=command,
        result={'repair_task_id': member['task_id'], 'next_command': command},
        check=entry['check'], head=entry['head_sha'],
        message=(f'{failed}, and its one automatic repair was '
                 f'stopped before it did any work. {kept} {first}Start the same '
                 f'repair again with: {command}. After that llmtool task advance goes on.'))


def _project_check_repair_step(project, record, store, guard, plan, d6, executor,
                               git_runner, record_result_call):
    """What the recorded check repair (#5112, #5187) of the failed head asks for.

    None lets the ordinary step go on at the failed head: the repair was never
    started, or it ended without a usable change and left the worktree clean.
    A usable result is committed over the failed head and published from here; a
    Task that has a pull request already gets it on that same pull request.
    """
    published = record.get('published_pr')
    kept = _check_repair_words(record)[1]
    try:
        entry, member = task_submission_cli._project_check_repair_member(
            record, store, executor)
    except Exception:
        return _check_repair_refusal(record, (
            'The record of the automatic repair of this Task, or its repair Task, cannot be '
            f'read or does not belong to this worktree. {kept}'))
    failed, developer = entry['head_sha'], member.get('developer')
    clean = (not d6['dirty'] and d6['result_head'] == failed and
             d6['recorded_result_head'] == failed)
    if not _repair_has_result(developer):
        reading = None
        if developer is not None:
            try:
                reading = derive_advance_repair_state(member, d6=d6)
            except Exception:
                reading = 'UNKNOWN'
            if reading in ('PENDING', 'RUNNING'):
                return _check_repair_waiting(record, member['task_id'])
        if not clean:
            return _check_repair_refusal(record, (
                'The automatic repair of the failed check gave no result, but the worktree is '
                'not as the failed commit left it. Nothing was committed or pushed. Look at '
                f'the worktree of this Task and at: llmtool task brief {member["task_id"]}'))
        if reading == 'START_FAILED':
            return _check_repair_stopped(record, entry, member, executor)
        if reading in ('UNKNOWN', 'RECOVERABLE_DIRECT') and unknown_repair_reason(
                member, entry, d6, None) is not None:
            return _check_repair_refusal(record, (
                'It is not known how the automatic repair of the failed check ended, so '
                'nothing was pushed. Look at it with: llmtool task brief '
                f'{member["task_id"]}'))
        return None
    if clean:
        return _check_repair_refusal(record, (
            'The automatic repair of the failed check gave a result, but its change is not in '
            'the worktree. Nothing was committed or pushed.'))
    if plan:
        return (_planned_project_check(project, record, store, d6, executor) or
                _plan_action(record, 'PUBLISH', []))
    # On a pull request the same rules hold as for its review repair: one commit over
    # the failed head, pushed only while the pull request stands at one of the two.
    repaired = (dict(check_repair=(failed, developer)) if published is None else
                dict(repair_developer=developer))
    try:
        result = _publish_task(
            record, d6, executor, project=project, **repaired,
            git_runner=git_runner,
            gh_runner=_guarded_runner(guard, _project_publish_gh, gh=True),
            record_result_call=record_result_call)
    except _PublishRefusal as exc:
        refused = _publish_refusal_result(store, record['task_id'], exc)
        if exc.code == PROJECT_CHECK_FAILED:
            refused['message'] = _check_repair_used(record, _repaired_check_failed(record))
        elif published is not None and exc.code in (
                PROJECT_REPAIR_CHAIN_UNSUPPORTED, 'PUBLISH_NON_FAST_FORWARD'):
            refused['message'] = (
                'Nothing was pushed. The repair is pushed only as one commit over the failed '
                f'commit, and only while the branch of pull request #{published["pr"]} stands '
                'at the failed commit or at the repair commit.')
        elif exc.code == PROJECT_REPAIR_CHAIN_UNSUPPORTED:
            refused['message'] = (
                'The worktree does not hold the first result plus exactly the one recorded '
                'repair, so nothing was pushed.')
        return refused
    except _ExternalActionRefused:
        raise
    except Exception:
        return _advance_refused(record['task_id'], 'PUBLISH_FAILED')
    try:
        store.record_published_pr(record['task_id'], result['pr'], result['head'])
    except Exception:
        return dict(_advance_refused(record['task_id'], 'PUBLISH_PR_RECORD_FAILED'), **result)
    return dict(result, task_id=record['task_id'], step='PUBLISH', next='ADVANCE', codes=[],
                acked=[])


_CHECK_REPAIR_STARTED = (
    'A declared check of the project failed. Its result went back once to the same Developer '
    'for an automatic repair. The checks run again on the repaired commit before anything is '
    'pushed.')


def _project_check_failed(project, store, guard, task_id, executor, refusal):
    """Answer the failed local check of a publish at the first result (#5112).

    The first such failure starts the one repair. A used repair, and a refusal
    before its start, stop with PROJECT_CHECK_FAILED.
    """
    refused = _publish_refusal_result(store, task_id, refusal)
    head = refused.get('head')
    try:
        record = store.get(task_id)
        entry, member = task_submission_cli._project_check_repair_member(
            record, store, executor)
    except Exception:
        return dict(refused, codes=[*refused['codes'], PROJECT_REPAIR_CHAIN_UNSUPPORTED],
                    message=('The record of the automatic repair of this Task cannot be read, '
                             'so no repair was started. Nothing was pushed.'))
    if entry is not None:
        if entry['head_sha'] != head:
            return dict(refused, message=_check_repair_used(record, _repaired_check_failed(record)))
        if member.get('developer') is not None or member.get('abandonment') is not None:
            return dict(refused, message=_check_repair_ended(record))
    guard()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            started = review_repair.repair_project_check(
                store=store, project=project, task_id=task_id, executor_task=executor,
                head=head)
    except Exception as exc:
        code = _refusal(exc, 'review_repair_code')
        if code == review_repair.PROJECT_CHECK_REPAIR_NOT_DUE:
            return refused
        if code == review_repair.PROJECT_CHECK_REPAIR_BUSY:
            # Another call holds or has just made the start.
            try:
                repair_id = task_submission_cli._project_check_repair_id(store.get(task_id))
            except Exception:
                repair_id = None
            return _check_repair_waiting(record, repair_id)
        resume = getattr(exc, 'route_pause_resume_step', None)
        return dict(refused, codes=[*refused['codes'], code], message=(
            f'A declared check of the project failed. Its automatic repair did not start '
            f'({code}), so it is not used and nothing was pushed. '
            + (f'{resume} ' if type(resume) is str and resume else '') +
            f'Run llmtool task advance {task_id} again when it can start.'))
    return dict(task_id=task_id, step=REPAIR_PROJECT_CHECK, next='ADVANCE', codes=[], acked=[],
                message=_CHECK_REPAIR_STARTED,
                result=dict(started, message=_CHECK_REPAIR_STARTED))


def _planned_project_check(project, record, store, d6, executor):
    """What a plan shows for a stored failed local check at the committed head, or None.

    Reads the stored decision only: no check runs and nothing is written.
    """
    if d6['dirty'] or d6['recorded_result_head'] != d6['result_head']:
        return None
    task_id, head = record['task_id'], d6['result_head']
    name = review_repair.failed_project_check(project, task_id, head)
    if name is None:
        return None
    stop = {'step': 'REFUSED', 'codes': [PROJECT_CHECK_FAILED], 'check': name, 'head': head}
    try:
        entry, member = task_submission_cli._project_check_repair_member(
            record, store, executor)
    except Exception:
        return dict(stop, codes=[PROJECT_CHECK_FAILED, PROJECT_REPAIR_CHAIN_UNSUPPORTED])
    if entry is not None and entry['head_sha'] != head:
        return dict(stop, message=_check_repair_used(record, _repaired_check_failed(record)))
    if entry is not None and (member.get('developer') is not None or
                              member.get('abandonment') is not None):
        return dict(stop, message=_check_repair_ended(record))
    refusal = external_action_refusal(record)
    if refusal is not None:
        return {'step': 'REFUSED', 'codes': [refusal]}
    return {'step': REPAIR_PROJECT_CHECK, 'codes': [], 'check': name, 'head': head, 'message': (
        'A declared check of the project failed. The next advance gives it back once to the '
        'same Developer for an automatic repair.')}


def _published_check_repair_step(project, record, store, guard, plan, record_result_call):
    """What a check repair of the published head (#5187) asks for, or None to go on.

    None also when the entry belongs to an earlier head, or when the review
    repair of the pull request, which starts only after a check repair ended,
    works on this head. A damaged entry is refused.
    """
    from .task_store import project_check_repair
    if 'project_check_repair' not in record:
        return None
    try:
        entry = project_check_repair(record)
    except Exception:
        return _check_repair_refusal(record, (
            'The record of the automatic repair of this Task cannot be read. '
            f'{_check_repair_words(record)[1]}'))
    if (entry['head_sha'] != record['published_pr']['head_sha'] or
            record.get('review_repair_claims')):
        return None
    executor = (record.get('completion') or {}).get('executor_task_id')
    if type(executor) is not str:
        return _advance_refused(record['task_id'], 'D6_BINDING_UNAVAILABLE')
    d6 = _d6_snapshot(record, executor, project=project)
    if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
        return _advance_refused(record['task_id'], d6['code'])
    return _project_check_repair_step(
        project, record, store, guard, plan, d6, executor,
        _guarded_runner(guard, _project_git_runner(project, d6), gh=False),
        record_result_call)


def _review_running_at(record, head):
    """True when a review of ``head`` may still be running; doubt counts as running.

    The newest formal and the newest security review decide: a later version is
    the documented way on after a review whose program is gone. Any other claim
    at this head counts for itself.
    """
    newest = {}
    for claim in _claims(record):
        if type(claim) is not dict:
            return True
        if claim.get('head_sha') != head:
            continue
        kind = review_classify.classify_item_kind(claim)
        version = review_classify.classify_item_version(claim)
        if (kind not in (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY) or
                version == review_classify.UNKNOWN):
            if _reviewer_process_live(claim):
                return True
        elif kind not in newest or version > newest[kind][0]:
            newest[kind] = version, claim
    return any(_reviewer_process_live(claim) for _version, claim in newest.values())


def _project_required_check_failed(project, record, store, guard, plan, refused):
    """Answer REQUIRED_CHECK_FAILED at the published head (#5187).

    ``refused`` is the answer without a repair. The first GitHub check that
    really failed starts the one check repair of the Task. Everything else gives
    ``refused`` back: a used repair, a used review repair and a refusal before
    the start with plain words, a failure without a cause unchanged.
    """
    from . import project_merge_decision, project_publish
    task_id, published = record['task_id'], record['published_pr']
    number, head = published['pr'], published['head_sha']
    failed, kept = _check_repair_words(record)
    if record.get('review_repair_claims'):
        return dict(refused, message=(
            f'{failed}. The one repair of this pull request after a review is used, so no '
            f'automatic repair of the check starts. {kept}'))
    if record.get('merge_attempt'):
        return refused
    executor = (record.get('completion') or {}).get('executor_task_id')
    try:
        entry, member = task_submission_cli._project_check_repair_member(
            record, store, executor)
    except Exception:
        return dict(refused, codes=[*refused['codes'], PROJECT_REPAIR_CHAIN_UNSUPPORTED],
                    message=('The record of the automatic repair of this Task cannot be read, '
                             f'so no repair was started. {kept}'))
    if entry is not None:
        if entry['head_sha'] != head:
            return dict(refused, message=_check_repair_used(record))
        if member.get('developer') is not None or member.get('abandonment') is not None:
            return dict(refused, message=_check_repair_ended(record))
    if _review_running_at(record, head):
        return dict(refused, message=(
            f'{failed}. A review of this commit is not finished, so no automatic repair '
            f'starts. {kept}'))
    found = project_merge_decision.read_failed_github_check(
        repository=project.slug, head=head, checks_result=project.declared_checks,
        ci_trust=project.ci_trust)
    if found is None:
        return refused

    def not_started(code, resume=None):
        return dict(refused, codes=[*refused['codes'], code], message=(
            f'{failed}. Its automatic repair did not start ({code}), so it is not used. {kept} '
            + (f'{resume} ' if type(resume) is str and resume else '') +
            f'Run llmtool task advance {task_id} again when it can start.'))

    d6 = _d6_snapshot(record, executor, project=project)
    if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
        return not_started(d6['code'])
    if d6['dirty'] or d6['result_head'] != head or d6['recorded_result_head'] != head:
        return not_started('REPAIR_HEAD_MOVED')
    try:
        # A repair of a pull request that has moved on could never be pushed.
        project_publish.require_open_pull_request(
            _project_target(project, d6['root'], d6['common_dir'], d6['branch']),
            number=number, repository=project.slug, target_branch=project.target_branch,
            head=head)
    except project_publish.ProjectGitError as exc:
        return dict(refused, codes=[*refused['codes'], exc.code], message=(
            f'{failed}. Its automatic repair did not start ({exc.code}), so it is not used. '
            f'Pull request #{number} could not be read as open at the failed commit.'))
    if plan:
        refusal = external_action_refusal(record)
        if refusal is not None:
            return {'step': 'REFUSED', 'codes': [refusal]}
        return {'step': REPAIR_PROJECT_CHECK, 'codes': [], 'check': found[0], 'head': head,
                'message': (f'{failed}. The next advance gives it back once to the same '
                            f'Developer for an automatic repair. {kept}')}
    guard()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            started = review_repair.repair_project_check(
                store=store, project=project, task_id=task_id, executor_task=executor,
                head=head, github_failure=found)
    except Exception as exc:
        code = _refusal(exc, 'review_repair_code')
        if code == review_repair.PROJECT_CHECK_REPAIR_NOT_DUE:
            return refused
        if code == review_repair.PROJECT_CHECK_REPAIR_BUSY:
            # Another call holds or has just made the start.
            try:
                repair_id = task_submission_cli._project_check_repair_id(store.get(task_id))
            except Exception:
                repair_id = None
            return _check_repair_waiting(record, repair_id)
        return not_started(code, getattr(exc, 'route_pause_resume_step', None))
    message = (f'{failed}. Its result went back once to the same Developer for an automatic '
               f'repair. {kept} The repaired commit goes to the same pull request after the '
               'declared checks passed on it.')
    return dict(task_id=task_id, step=REPAIR_PROJECT_CHECK, next='ADVANCE', codes=[], acked=[],
                message=message, result=dict(started, message=message))


def _project_check_repair_refusal(project, record, store):
    """The code refusing a published head that is not the first result plus the one
    recorded check repair (#5112), or None."""
    if 'project_check_repair' not in record:
        return None
    executor = (record.get('completion') or {}).get('executor_task_id')
    if type(executor) is not str:
        return 'D6_BINDING_UNAVAILABLE'
    d6 = _d6_snapshot(record, executor, project=project)
    if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
        return d6['code']
    return (None if task_submission_cli._project_check_repair_admitted(
        record, store, executor, record['published_pr']['head_sha'], project=project, d6=d6)
        else PROJECT_REPAIR_CHAIN_UNSUPPORTED)


def _close_project_check_repair(result, store, record, plan):
    """Close the check repair Task (#5112) of a Task whose pull request is merged.

    The merge closure of llmtool's own Tasks (#3308) does it: idempotent, and a
    failure is only named in the answer. Also for a Task that replaced
    (continues) one with a check repair. Nothing happens without a check repair.
    """
    if plan or result.get('step') not in ('PROJECT_MERGED', PROJECT_MERGE_FOUND,
                                          'PROJECT_MERGE_DONE'):
        return result
    if 'project_check_repair' not in record:
        if 'continues' not in record:
            return result
        try:
            related, doubt = task_submission_cli._merge_closure_related(
                store, record, record['published_pr']['pr'])
        except Exception:
            related, doubt = (), True  # the closure itself names the failure
        if not doubt and not any('project_check_repair' in item for item in related):
            return result
    return _merge_closure_after_merge(result, store, record['task_id'], record,
                                      merged_pr=record['published_pr']['pr'])


def _project_merge_operation(project, task_id, branch, answer, outcome):
    """The operation log entry that keeps the merge commit of a finished project PR."""
    return dict(task_id=task_id, repository=project.slug, branch=branch,
                pr=answer.number, creation_url=None, expected_head=answer.head,
                observed_head=answer.commit, recheck=None, close_attempted=False,
                record_comment=False, outcome=outcome, next_action=None)


def _record_found_project_merge(project, record, store, guard, plan, pull):
    """Finish a Task whose published PR GitHub already shows as merged.

    No merge permission is needed: nothing is merged, published or posted. The
    operation log entry names the merge as found. No check and no review is
    read, so the answer claims neither.
    """
    from . import project_publish
    from .task_store import MAX_PUBLISH_OPERATIONS

    task_id = record['task_id']
    published = record['published_pr']
    number, head = published['pr'], published['head_sha']
    executor = (record.get('completion') or {}).get('executor_task_id')
    if type(executor) is not str:
        return _advance_refused(task_id, 'D6_BINDING_UNAVAILABLE')
    d6 = _d6_snapshot(record, executor, project=project)
    if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
        return _advance_refused(task_id, d6['code'])
    try:
        current = _load_project(project.key)
    except Exception:
        return _advance_refused(task_id, project_publish.MERGE_TRUST_CHANGED)
    if current.trust_digest != project.trust_digest:
        return _advance_refused(task_id, project_publish.MERGE_TRUST_CHANGED)
    try:
        answer = project_publish.require_found_merge(
            _project_target(project, d6['root'], d6['common_dir'], d6['branch']), pull,
            number=number, target_branch=current.target_branch, head=head)
    except project_publish.ProjectGitError as exc:
        return _advance_refused(task_id, exc.code)
    if plan:
        return {'step': PROJECT_MERGE_FOUND, 'codes': [], 'result': None}

    guard()
    # The store reaches MERGED only from CLAIMED. A CLAIMED attempt is one whose
    # result was lost, here or in a merge: it is completed as it stands.
    prior = record.get('merge_attempt')
    claim = prior
    try:
        if prior is None or prior['state'] != 'CLAIMED':
            claim = dict(pr=number, head_sha=head, state='CLAIMED',
                         claimed_at=datetime.now(timezone.utc).isoformat(
                             timespec='microseconds'))
            store.compare_and_update(
                task_id, expected={'record_sha256': record['record_sha256']},
                merge_attempt=claim)
    except Exception as exc:
        return _advance_refused(task_id, getattr(exc, 'task_store_error_code',
                                                'PROJECT_MERGE_CLAIM_FAILED'))
    operations = [*record.get('publish_operations', []), _project_merge_operation(
        project, task_id, d6['branch'], answer, PROJECT_MERGE_FOUND)]
    result = {'pr': number, 'head': head, 'merge_sha': answer.commit,
              'merge_found_on_github': True}
    expected = {'merge_attempt': claim, 'published_pr': published,
                'publish_operations': record.get('publish_operations')}
    try:
        store.compare_and_update(task_id, expected=expected,
                                 merge_attempt=dict(claim, state='MERGED'),
                                 publish_operations=operations[-MAX_PUBLISH_OPERATIONS:])
    except Exception:
        return dict(_advance_refused(task_id, 'PROJECT_MERGE_RECORD_FAILED'), result=result)
    return dict(task_id=task_id, step=PROJECT_MERGE_FOUND, next='PROJECT_MERGE_DONE',
                result=result, codes=[], acked=[], message=(
                    f'Pull request #{number} is already merged on GitHub. This command '
                    'found the merge and did not make it. It confirms no check and no '
                    'review.'))


def _project_security_refusal(project, record, number, head):
    """The refusal of the security gate at the published head, else None.

    GitHub is read only through the access of the project's review. A review
    that is needed and has no PASS at ``head`` also gets the user's next steps.
    """
    task_id = record['task_id']
    code = formal_review_setting.security_gate_code(
        record, number, head, github_get=_ProjectReview(project, record, number, head).get)
    if code is None:
        return None
    refused = _advance_refused(task_id, code)
    if code == formal_review_setting.SECURITY_REVIEW_REQUIRED:
        executor = (record.get('completion') or {}).get('executor_task_id')
        refused['message'] = (
            f'Pull request #{number} needs a security review before the merge: a rule file '
            'is changed (AGENTS.md, CLAUDE.md or a file under .claude/skills/), or this '
            "review was asked for earlier, or a file that the project's settings name is "
            'changed. Start the security review with a version from '
            f'{FORMAL_REVIEW_MAX_VERSION + 1} on: llmtool task review-dispatch {task_id} '
            f'--executor-task {executor} --pr {number} '
            f'--version {_security_dispatch_version(record)}. '
            f'Then run llmtool task advance {task_id} again.')
    return refused


def _advance_project_merge(project, record, store, guard, plan, dispatch, repair,
                           record_result_call):
    """Record a merge found on GitHub, else decide locally and merge.

    A pull request that is not merged is claimed and merged only at the
    published project head. One that conflicts with the target branch at that
    head stops first: no check, review, repair or merge is started and nothing
    is recorded. With the formal review off, the security gate is
    asked first; with it on, the start of that review asks the same gate. With
    both, a security FAIL at the published head starts the one repair of the
    pull request, whatever its checks on GitHub say. A required GitHub check
    that failed there starts the one check repair of the Task (#5187), with
    either setting and only when no review of that head failed or is running.
    """
    from . import project_merge_decision, project_publish
    from .task_store import MAX_PUBLISH_OPERATIONS

    task_id = record['task_id']
    published = record['published_pr']
    number, head = published['pr'], published['head_sha']
    prior = record.get('merge_attempt')
    if prior is not None and (prior['pr'] != number or prior['head_sha'] != head):
        return _advance_refused(task_id, 'MERGE_CONFLICTING_PR')
    try:
        pull = project_publish.read_merged_pull_request(project.slug, number, head=head)
    except project_publish.ProjectGitError as exc:
        refused = _advance_refused(task_id, exc.code)
        if exc.code != project_publish.PULL_REQUEST_CLOSED:
            # A plan of the step only reads: it says whether a repair is running.
            step = _published_check_repair_step(
                project, record, store, guard, True, record_result_call)
            if step is not None and step.get('step') == 'WAITING_REPAIR':
                return step
        if exc.code == project_publish.PULL_REQUEST_CONFLICT:
            refused['message'] = (
                f"Pull request #{number} conflicts with the project's target branch "
                f'{project.target_branch}. llmtool does not resolve a conflict. Make a new '
                'Task from the present target branch; after that this pull request can be '
                'closed.')
        return refused
    if pull is not None:
        return _record_found_project_merge(project, record, store, guard, plan, pull)
    if prior is not None and prior['state'] != 'UNKNOWN':
        return _advance_refused(task_id, 'MERGE_ALREADY_CLAIMED')
    step = _published_check_repair_step(
        project, record, store, guard, plan, record_result_call)
    if step is not None:
        return step
    code = _project_check_repair_refusal(project, record, store)
    if code is not None:
        return _advance_refused(task_id, code)
    if project.declared_checks is None:
        return _advance_refused(task_id, PROJECT_DECLARED_CHECKS_REFUSED)
    if not plan and any(check.mode == 'remote' for check in project.declared_checks.checks):
        from . import project_check_store, project_remote_checks, remote_check_runner
        guard()
        executor = (record.get('completion') or {}).get('executor_task_id')
        if type(executor) is not str:
            return _advance_refused(task_id, 'D6_BINDING_UNAVAILABLE')
        d6 = _d6_snapshot(record, executor, project=project)
        if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
            return _advance_refused(task_id, d6['code'])
        try:
            project_publish.require_open_pull_request(
                _project_target(project, d6['root'], d6['common_dir'], d6['branch']),
                number=number, repository=project.slug,
                target_branch=project.target_branch, head=head)
        except project_publish.ProjectGitError as exc:
            return _advance_refused(task_id, exc.code)

        def guarded_remote_run(**kwargs):
            guard()
            return remote_check_runner.run_remote_check(**kwargs)

        try:
            remote = project_remote_checks.run_project_remote_checks(
                project.key, task_id, head, project.trust_digest,
                project.declared_checks.checks, run=guarded_remote_run)
        except Exception:
            remote = None
        if remote is None or remote.decision is None:
            code = PROJECT_DECLARED_CHECKS_REFUSED
            name = None if remote is None else remote.stopped
            refused = _advance_refused(task_id, code)
            if type(name) is str and name:
                refused['check'] = name
            refused['head'] = head
            return refused
        if remote.decision != project_check_store.DECISION_PASSED:
            if remote.decision == project_check_store.DECISION_FAILED:
                code = 'PROJECT_CHECK_FAILED'
            elif remote.decision == project_check_store.DECISION_NOT_FINISHED:
                code = 'PROJECT_CHECK_NOT_FINISHED'
            else:
                code = (remote.refusal_code
                        if type(remote.refusal_code) is str and remote.refusal_code
                        else PROJECT_DECLARED_CHECKS_REFUSED)
            refused = _advance_refused(task_id, code)
            if type(remote.stopped) is str and remote.stopped:
                refused['check'] = remote.stopped
            refused['head'] = head
            return refused
    inputs = dict(
        project=project.key, task=task_id, head=head, trust_digest=project.trust_digest,
        repository=project.slug, checks_result=project.declared_checks,
        ci_trust=project.ci_trust)
    decision = project_merge_decision.decide_project_task_merge(**inputs)
    if decision.formal_review_required:
        if decision.code != 'FORMAL_PASS_MISSING':
            return _advance_refused(task_id, decision.code or 'PROJECT_REVIEW_INVALID')
        step = _project_repair_step(project, record, store, guard, plan, record_result_call)
        if step is not None:
            return step
        step, passed = _advance_project_review(project, record, store, plan, dispatch, repair)
        if step is not None:
            if step.get('codes') == [REQUIRED_CHECK_FAILED]:
                return _project_required_check_failed(
                    project, record, store, guard, plan, step)
            return step
        decision = project_merge_decision.decide_project_task_merge(**inputs, formal_pass=passed)
    elif (decision.allowed or decision.code == NOT_TESTED_AUTO_MERGE_FORBIDDEN or
            decision.code.startswith('REQUIRED_CHECK_')):
        # The states in which the decision with a formal review asks for that review.
        failed = _failed_security_claim(
            record, number, head, (record.get('completion') or {}).get('executor_task_id'), store)
        if failed is not None or record.get('review_repair_claims'):
            step = _project_repair_step(project, record, store, guard, plan, record_result_call)
            if step is not None:
                return step
        if failed is not None:
            return _advance_project_repair(project, record, store, plan, failed, repair)
    if not decision.allowed:
        refused = _advance_refused(task_id, decision.code)
        if decision.code == REQUIRED_CHECK_FAILED:
            return _project_required_check_failed(
                project, record, store, guard, plan, refused)
        if decision.code == NOT_TESTED_AUTO_MERGE_FORBIDDEN:
            refused['message'] = (
                f'This project has no checks, so llmtool does not merge pull request '
                f'#{number}. You can merge it on GitHub.')
        return _with_check_causes(refused, decision.causes)
    if not decision.formal_review_required:
        refused = _project_security_refusal(project, record, number, head)
        if refused is not None:
            return refused

    executor = (record.get('completion') or {}).get('executor_task_id')
    if type(executor) is not str:
        return _advance_refused(task_id, 'D6_BINDING_UNAVAILABLE')
    d6 = _d6_snapshot(record, executor, project=project)
    if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
        return _advance_refused(task_id, d6['code'])
    target = _project_target(project, d6['root'], d6['common_dir'], d6['branch'])
    try:
        current = _load_project(project.key)
    except Exception:
        return _advance_refused(task_id, project_publish.MERGE_TRUST_CHANGED)
    if current.trust_digest != project.trust_digest:
        return _advance_refused(task_id, project_publish.MERGE_TRUST_CHANGED)
    if plan:
        return {'step': 'PROJECT_MERGED', 'codes': [], 'result': None}

    guard()
    claim = dict(pr=number, head_sha=head, state='CLAIMED',
                 claimed_at=datetime.now(timezone.utc).isoformat(timespec='microseconds'))
    try:
        store.compare_and_update(task_id, expected={'record_sha256': record['record_sha256']},
                                 merge_attempt=claim)
    except Exception as exc:
        return _advance_refused(task_id, getattr(exc, 'task_store_error_code',
                                                'PROJECT_MERGE_CLAIM_FAILED'))
    try:
        answer = project_publish.merge_project_pull_request(
            target, number=number, task_number=published['pr'], repository=project.slug,
            base=project.target_branch, target_branch=current.target_branch,
            permissions=current.permissions, trust_digest=current.trust_digest,
            decided_trust_digest=project.trust_digest, head=head)
    except project_publish.ProjectGitError as exc:
        # Release the claim for a later advance, which rechecks the open PR.
        with contextlib.suppress(Exception):
            store.compare_and_update(task_id, expected={'merge_attempt': claim},
                                     merge_attempt=dict(claim, state='UNKNOWN'))
        return _advance_refused(task_id, exc.code)

    # The fixed merge_attempt schema binds the PR and its original head.
    # Keep the squash commit in the same atomic write using the operation log.
    operation = _project_merge_operation(project, task_id, d6['branch'], answer,
                                         'PROJECT_MERGED')
    operations = [*record.get('publish_operations', []), operation]
    result = {'pr': answer.number, 'head': answer.head, 'merge_sha': answer.commit}
    expected = {'merge_attempt': claim, 'published_pr': published,
                'publish_operations': record.get('publish_operations')}
    try:
        store.compare_and_update(task_id, expected=expected,
                                 merge_attempt=dict(claim, state='MERGED'),
                                 publish_operations=operations[-MAX_PUBLISH_OPERATIONS:])
    except Exception:
        return dict(_advance_refused(task_id, 'PROJECT_MERGE_RECORD_FAILED'), result=result)
    return dict(task_id=task_id, step='PROJECT_MERGED', next='PROJECT_MERGE_DONE',
                result=result, codes=[], acked=[])


def _project_status(registration, project):
    """A project worktree's status (head, clean), read only through the protected runner."""
    from . import project_publish
    return project_publish.read_worktree_status(_project_target(
        project, registration.root, registration.common_dir, registration.branch))


def _project_git_runner(project, d6):
    """The publish-shaped protected runner for this project worktree."""
    from . import project_git_runner, project_publish
    identity = project_git_runner.CommitIdentity(PROJECT_COMMIT_NAME, PROJECT_COMMIT_EMAIL)
    return project_publish.project_publish_runner(
        _project_target(project, d6['root'], d6['common_dir'], d6['branch']),
        identity=identity)


def _project_gh_refused(*_args, **_kwargs):
    """Refuse project GitHub calls outside the publish API."""
    raise LLMToolError(PROJECT_GITHUB_CLI_UNSUPPORTED)


def _project_publish_gh(root, args):
    from . import project_publish
    return project_publish.project_publish_gh(root, args)


def _project_publish_pr(runner, project, branch, head, title, body, *, bound_pr=None):
    """Find or open one same-repository PR. Never modify an existing PR."""
    slug = project.slug
    path = f'repos/{slug}/pulls'
    failure = 'PUBLISH_GITHUB_FAILED'

    def api(endpoint, method, **fields):
        args = ['api', endpoint, '--method', method]
        for key, value in fields.items():
            args.extend(['-f', f'{key}={value}'])
        output = _publish_command(runner, None, args, code=failure)
        try:
            return json.loads(output)
        except (ValueError, TypeError):
            raise _PublishRefusal(failure) from None

    def matches(ref, name):
        repo = ref.get('repo') if type(ref) is dict else None
        return (type(repo) is dict and repo.get('full_name') == slug and
                ref.get('ref') == name)

    if bound_pr is not None:
        pull = api(f'{path}/{bound_pr}', 'GET')
    else:
        owner = slug.split('/', 1)[0]
        pulls = api(path, 'GET', state='open', head=f'{owner}:{branch}')
        if type(pulls) is not list or len(pulls) > 1:
            raise _PublishRefusal(failure)
        pull = (pulls[0] if pulls else
                api(path, 'POST', head=branch, base=project.target_branch, title=title, body=body))
    number = pull.get('number') if type(pull) is dict else None
    if (type(number) is not int or not 1 <= number <= 9999999 or
            (bound_pr is not None and number != bound_pr) or pull.get('state') != 'open' or
            not matches(pull.get('base'), project.target_branch) or
            not matches(pull.get('head'), branch) or pull['head'].get('sha') != head):
        raise _PublishRefusal(failure)
    return number


def _publish_recorded_main_pin(record):
    """Return the Task's recorded authenticated main sha, or None (#2367 F1).

    Task completion stores this pin in the Task record (outside the D6): the
    main tip read from the trusted GitHub ref, bound to this Task, run,
    contract and Developer source. Main is published history, so that commit
    stays a published base after main moves on. A pin that does not validate
    is not used.
    """
    completion = record.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    pin = evidence.get('trusted_main_pin') if type(evidence) is dict else None
    developer = record.get('developer')
    source_sha = developer.get('source_sha') if type(developer) is dict else None
    binding = record.get('task_binding')
    if (type(pin) is not dict or type(source_sha) is not str or
            type(record.get('task_id')) is not str or type(record.get('run_id')) is not str or
            type(binding) is not dict or type(binding.get('contract_digest')) is not str):
        return None
    try:
        pin = task_submission_cli._validate_trusted_main_pin(pin, record, source_sha)
    except Exception:
        return None
    return pin['sha']


def _publish_base_commits(git_runner, root, remote_head, recorded_main=None, *,
                          materialize=None, main_out=None, fetch_main=None):
    """Return the published commits that bound what HEAD adds (#2367 A-sec).

    Only published commits count: this branch's head and the main tip from
    the remote's own ls-remote answer, and the Task's recorded authenticated
    main pin (#2367 F1: a new branch whose main moved to a tip this D6 does
    not hold), each when that commit is present locally. Local refs are
    never a base, because a D6 writer that can commit can also move them.
    ``materialize`` may make the recorded pin's commit local (a direct-route
    result verifies its pin before its first publish); it is never used for
    the unauthenticated remote tip. ``fetch_main`` is given for a project only
    (#2793): with no base at all it fetches the one main commit that this
    call's ls-remote answer named, through the project's network leg. With
    still no base the added commits are unknown, so publish fails closed.
    main_out, when a list, gets the published main tips, so publish can tell
    a branch with no new commit (#2602 D2).
    """
    bases = []

    def present(sha):
        try:
            result = git_runner(root, ['cat-file', '-e', f'{sha}^{{commit}}'])
        except Exception:
            raise _PublishRefusal('PUBLISH_COMMAND_FAILED') from None
        return getattr(result, 'returncode', 1) == 0

    def add_if_present(sha, *, fetch_ok=False):
        if sha in bases:
            return
        is_present = present(sha)
        if not is_present and fetch_ok and materialize is not None:
            try:
                materialize(sha)
            except Exception:
                pass
            is_present = present(sha)
        if is_present:
            bases.append(sha)

    if remote_head:
        add_if_present(remote_head)

    main_tip = None
    listed = _publish_command(git_runner, root,
        ['ls-remote', '--heads', 'origin', 'refs/heads/main'])
    for line in listed.splitlines():
        parts = line.split()
        if len(parts) != 2 or _HEX40.fullmatch(parts[0]) is None:
            raise _PublishRefusal('PUBLISH_REMOTE_UNAVAILABLE')
        if parts[1] != 'refs/heads/main':
            continue
        if type(main_out) is list and parts[0] not in main_out:
            main_out.append(parts[0])
        main_tip = parts[0]
        add_if_present(main_tip)
    if type(recorded_main) is str and _HEX40.fullmatch(recorded_main) is not None:
        if type(main_out) is list and recorded_main not in main_out:
            main_out.append(recorded_main)
        add_if_present(recorded_main, fetch_ok=True)
    if not bases and main_tip is not None and fetch_main is not None:
        try:
            fetch_main(main_tip)
        except Exception:
            # A failed fetch may leave an incomplete history: never a base.
            raise _PublishRefusal('PUBLISH_BINDING_UNAVAILABLE') from None
        add_if_present(main_tip)
    if not bases:
        raise _PublishRefusal('PUBLISH_BINDING_UNAVAILABLE')
    return bases


def _publish_task_scope_bases(git_runner, root, d6, bases, write_paths):
    """#2534: bases for the per-commit scope walk, or None to keep the full walk.

    The D6's registered base_sha (written by the integrator lifecycle, never
    by the Developer) may start the walk only when it is an ancestor of HEAD,
    the remote main tip is local, and the net change base_sha still makes
    against its merge-base with that tip touches no path outside write_paths.
    Any doubt returns None, so every commit is judged one by one as before.
    """
    base = d6.get('base_sha') if type(d6) is dict else None
    if type(base) is not str or _HEX40.fullmatch(base) is None or base in bases:
        return None
    try:
        listed = _publish_command(git_runner, root,
            ['ls-remote', '--heads', 'origin', 'refs/heads/main'])
        tips = [line.split()[0] for line in listed.splitlines()
                if len(line.split()) == 2 and line.split()[1] == 'refs/heads/main' and
                _HEX40.fullmatch(line.split()[0]) is not None]
        if len(tips) != 1 or tips[0] not in bases:
            return None
        main_tip = tips[0]
        for args in (['cat-file', '-e', f'{base}^{{commit}}'],
                     ['merge-base', '--is-ancestor', base, 'HEAD']):
            if getattr(git_runner(root, args), 'returncode', 1) != 0:
                return None
        fork = _publish_command(git_runner, root,
            ['--no-replace-objects', 'merge-base', base, main_tip]).strip()
        if _HEX40.fullmatch(fork) is None:
            return None
        net = _publish_command(git_runner, root,
            ['--no-replace-objects', 'diff', '--no-renames', '--name-only', '-z',
             fork, base])
    except Exception:
        return None
    if any(path not in write_paths for path in net.split('\0') if path):
        return None
    return list(bases) + [base]


def _publish_added_commits(git_runner, root, bases, *, check_grafts=True):
    """Return (commit, parents) for every commit HEAD adds over bases.

    Grafts are refused and replace refs ignored, so the walk sees what push
    sends. check_grafts=False only with a project's protected runner, which
    refuses a grafts file itself before each command (#2793 piece 3b).
    """
    try:
        # A graft file could rewrite the parents the walk reads.
        if check_grafts:
            task_completion._reject_legacy_grafts(root)
    except Exception:
        raise _PublishRefusal('PUBLISH_COMMAND_FAILED') from None
    listed = _publish_command(git_runner, root,
        ['--no-replace-objects', 'rev-list', '--parents', 'HEAD', '--not', *bases])
    commits = []
    for line in listed.splitlines():
        shas = line.split()
        if not shas or any(_HEX40.fullmatch(sha) is None for sha in shas):
            raise _PublishRefusal('PUBLISH_COMMAND_FAILED')
        commits.append((shas[0], shas[1:]))
    return commits


def _publish_commit_paths(git_runner, root, commit, parents):
    """Return the paths one commit introduces.

    Each commit is read on its own, so a path added and later removed still
    counts. A one-parent commit introduces each path it changes. A merge
    introduces the paths that differ from every parent; any other path holds
    one parent's version, and that parent is either another added commit or
    already published. A parentless commit introduces its whole tree.
    """
    if not parents:
        raw = _publish_command(git_runner, root,
            ['--no-replace-objects', 'ls-tree', '-r', '--name-only', '-z', commit])
        return {path for path in raw.split('\0') if path}
    introduced = None
    for parent in parents:
        raw = _publish_command(git_runner, root,
            ['--no-replace-objects', 'diff', '--no-renames', '--name-only', '-z',
             parent, commit])
        changed = {path for path in raw.split('\0') if path}
        introduced = changed if introduced is None else introduced & changed
    return introduced


# Fixed diff options, so local diff config (external drivers, textconv,
# prefixes, colour) cannot change or hide what the screen reads. --text
# shows binary content as text; output that is not UTF-8 refuses.
_PUBLISH_SCREEN_DIFF = ('--no-renames', '--no-ext-diff', '--no-textconv', '--no-color',
                        '--text', '--src-prefix=a/', '--dst-prefix=b/')


def _publish_blob_reader(git_runner, root, revision):
    """Pre-image reader for the diff screen, like task_submission_cli._revision_sources."""
    def read(path):
        if revision is None:
            raise LLMToolError('PUBLISH_SOURCE_UNAVAILABLE')
        try:
            return _publish_command(git_runner, root,
                ['--no-replace-objects', 'cat-file', 'blob', f'{revision}:{path}'])
        except _PublishRefusal:
            raise LLMToolError('PUBLISH_SOURCE_UNAVAILABLE') from None
    return read


def _publish_commit_diff(git_runner, root, commit, parents):
    """Return (unified diff of what one commit introduces, its pre-image revision)."""
    if not parents:
        return _publish_command(git_runner, root,
            ['--no-replace-objects', 'diff-tree', '-r', '-p', '--root', '--no-commit-id',
             *_PUBLISH_SCREEN_DIFF, commit]), None
    if len(parents) == 1:
        return _publish_command(git_runner, root,
            ['--no-replace-objects', 'diff', *_PUBLISH_SCREEN_DIFF, parents[0], commit]), parents[0]
    # A merge: only the paths it introduces, so a file taken unchanged from
    # one parent (for example published main) is not screened as the Task's
    # own. An introduced path is diffed against the first parent, so lines it
    # takes from the other parent are screened too (conservative).
    introduced = sorted(_publish_commit_paths(git_runner, root, commit, parents))
    if not introduced:
        return '', parents[0]
    return _publish_command(git_runner, root,
        ['--literal-pathspecs', '--no-replace-objects', 'diff', *_PUBLISH_SCREEN_DIFF,
         parents[0], commit, '--', *introduced]), parents[0]


def _publish_screen_commits(git_runner, root, commits):
    """#2367 A-rca: screen the added content of each commit before record or push.

    This is the Developer-output sensitive screen task_submission_cli applies
    to a Developer's uncommitted Task diff (developer_diff_sensitive over the
    added diff lines). A hit refuses with its code, DEVELOPER_OUTPUT_SENSITIVE;
    a screen that cannot run refuses too. Only the code is reported, never
    the matched text.
    """
    for commit, parents in commits:
        diff, revision = _publish_commit_diff(git_runner, root, commit, parents)
        if not diff:
            continue
        try:
            hit = task_submission_cli.developer_diff_sensitive(
                diff, task_submission_cli._added_diff_content(diff),
                task_submission_cli._patch_paths,
                _publish_blob_reader(git_runner, root, revision))
        except Exception:
            raise _PublishRefusal('PUBLISH_COMMAND_FAILED') from None
        if hit:
            raise _PublishRefusal('DEVELOPER_OUTPUT_SENSITIVE')


_OUT_OF_SCOPE_PATHS_MAX = 20


def _out_of_scope_details(paths):
    """A bounded sorted path list and the total count of out-of-scope paths."""
    ordered = sorted({path for path in paths if type(path) is str and path})
    return {'out_of_scope_paths': ordered[:_OUT_OF_SCOPE_PATHS_MAX],
            'out_of_scope_count': len(ordered)}


def _out_of_scope_refusal(paths):
    details = _out_of_scope_details(paths)
    shown = ', '.join(details['out_of_scope_paths'][:5])
    count = details['out_of_scope_count']
    more = '' if count <= 5 else f' (+{count - 5} more)'
    return _PublishRefusal(
        'PUBLISH_OUT_OF_SCOPE',
        message=(f'PUBLISH_OUT_OF_SCOPE: {count} path(s) outside write_paths: '
                 f'{shown}{more}. Next step: add them to developer.write_paths or '
                 f'remove them, then run task advance again.'),
        details=details)


def _no_new_commit_refusal():
    return _PublishRefusal(
        'PUBLISH_NO_NEW_COMMIT',
        message=('PUBLISH_NO_NEW_COMMIT: the Developer result adds no commit over its '
                 'base (the branch may equal main). Next step: ask the Developer for a '
                 'changed commit, then run llmtool task advance again.'))


def _adopt_remote_main_merge(git_runner, root, d6, changed, local_head, remote_head):
    """#3284: adopt a clean trusted-main merge on the remote PR head by fast-forward.

    Returns True only when the D6 is clean, remote_head is fetched by its exact
    SHA, local_head is an ancestor of remote_head, and task_completion's
    _developer_tip from local_head to remote_head anchored on
    read_authenticated_main_sha gives local_head, and the D6 fast-forwards to
    remote_head. Every other case or failure returns False so publish keeps
    PUBLISH_NON_FAST_FORWARD.
    """
    if changed or (type(d6) is dict and (d6.get('dirty') is True or d6.get('state') == 'DIRTY')):
        return False
    if (type(local_head) is not str or _HEX40.fullmatch(local_head) is None or
            type(remote_head) is not str or _HEX40.fullmatch(remote_head) is None):
        return False
    try:
        fetched = git_runner(root, ['fetch', '--no-auto-gc', '--no-tags', 'origin', remote_head])
        if getattr(fetched, 'returncode', 1) != 0:
            return False
        present = git_runner(root, ['cat-file', '-e', f'{remote_head}^{{commit}}'])
        if getattr(present, 'returncode', 1) != 0:
            return False
        ancestor = git_runner(root, ['merge-base', '--is-ancestor', local_head, remote_head])
        if getattr(ancestor, 'returncode', 1) != 0:
            return False
        main_sha = task_completion.read_authenticated_main_sha()
        if not task_completion.ensure_main_commit(root, main_sha):
            return False
        task_completion._reject_legacy_grafts(root)
        if task_completion._developer_tip(root, local_head, remote_head, main_sha) != local_head:
            return False
        merged = git_runner(root, ['merge', '--ff-only', remote_head])
        if getattr(merged, 'returncode', 1) != 0:
            return False
        new_head = _publish_command(git_runner, root, ['rev-parse', '--verify', 'HEAD']).strip()
    except Exception:
        return False
    return new_head == remote_head


def _publish_task(record, d6, executor_task, *, git_runner=None,
                  gh_runner=None, record_result_call=None, project=None, repair_developer=None,
                  check_repair=None):
    """Commit scoped D6 changes, record the result, push and open or reuse a PR.

    #2793 piece 3b: with ``project`` (a ProjectMode) ``git_runner`` is the
    project's protected runner. Before any Git command a target branch other
    than main refuses; a head behind the remote branch refuses
    PUBLISH_NON_FAST_FORWARD (no adoption of a remote main merge); paths that
    would trigger the guidance refresh refuse before staging; the result is
    recorded for the project. Only branch_push permits remote reads and
    the push. Pull request access also requires pull_request_write.

    #2793: in project mode publish refuses, with the policy gate's own code,
    before any Git command here (so before any add or commit and before the
    result is recorded) unless the registered ``worktree_write`` permission
    is exactly true.

    #5112: ``check_repair`` is the (failed head, repair Developer) of a project's
    check repair. HEAD must then be the failed head plus exactly that repair's
    captured change, committed here or by an interrupted earlier call; the
    declared checks run on the new head and both commits are published. With
    ``repair_developer`` the repair, after a review or a failed GitHub check
    (#5187), goes over the published head to the pull request that has it.
    """
    push_denial = None
    if project is not None:
        from . import project_policy_gate
        from . import project_target_branch_guard as branch_guard
        from .trust import TrustError
        try:
            branch_guard.require_supported_target_branch(project.target_branch, False)
        except Exception:
            # An invalid or missing branch is refused the same way.
            raise _PublishRefusal(
                branch_guard.ProjectTargetBranchUnsupportedError.code) from None
        try:
            project_policy_gate.require_operation_permission(
                project.permissions, 'worktree_write')
        except TrustError as exc:
            raise _PublishRefusal(exc.code) from None
        try:
            project_policy_gate.require_operation_permission(
                project.permissions, 'branch_push')
        except TrustError as exc:
            push_denial = exc.code
        if git_runner is None:
            raise _PublishRefusal('PUBLISH_BINDING_UNAVAILABLE')
    git_runner = _publish_run_git if git_runner is None else git_runner
    if gh_runner is None:
        gh_runner = _publish_run_gh if project is None else _project_publish_gh
    task_id = record.get('task_id')
    root = d6.get('root') if type(d6) is dict else None
    branch = d6.get('branch') if type(d6) is dict else None
    common_dir = d6.get('common_dir') if type(d6) is dict else None
    developer = record.get('developer')
    write_paths = developer.get('write_paths') if type(developer) is dict else None
    if (type(task_id) is not str or type(root) is not str or type(branch) is not str or
            type(common_dir) is not str or type(executor_task) is not str or
            d6.get('task_id') != executor_task or
            type(write_paths) is not list or not write_paths or
            any(type(path) is not str or not path or path.startswith('/') or
                '\\' in path or any(part in ('', '.', '..') for part in path.split('/'))
                for path in write_paths)):
        raise _PublishRefusal('PUBLISH_BINDING_UNAVAILABLE')
    canonical_root = str(Path(common_dir).parent)
    actual_root = _publish_command(git_runner, root, ['rev-parse', '--show-toplevel'])
    actual_branch = _publish_command(git_runner, root, ['branch', '--show-current'])
    if os.path.realpath(actual_root.strip()) != os.path.realpath(root) or actual_branch.strip() != branch:
        raise _PublishRefusal('PUBLISH_D6_MISMATCH')
    if branch in ('main', 'master', 'default') or (
            project is not None and branch == project.target_branch):
        raise _PublishRefusal('PUBLISH_PROTECTED_BRANCH')

    ignored = _publish_command(git_runner, root,
        ['ls-files', '--others', '--ignored', '--exclude-standard', '-z'])
    ignored_paths = [path for path in ignored.split('\0') if path]
    if any((path == '__pycache__' or '/__pycache__/' in '/' + path + '/' or
            path.endswith('.pyc')) and
           not path.startswith('tools/llmtool/.venv/')
           for path in ignored_paths):
        raise _PublishRefusal('PUBLISH_IGNORED_STRAY')

    tracked = _publish_command(git_runner, root,
        ['diff', '--no-renames', '--name-only', '-z', 'HEAD'])
    untracked = _publish_command(git_runner, root,
        ['ls-files', '--others', '--exclude-standard', '-z'])
    changed = sorted({path for raw in (tracked, untracked)
                      for path in raw.split('\0') if path})
    if any(path not in write_paths for path in changed):
        raise _out_of_scope_refusal(
            [path for path in changed if path not in write_paths])

    remote_sha = ''
    if push_denial is None:
        remote_sha = _publish_command(git_runner, root,
            ['ls-remote', '--heads', 'origin', f'refs/heads/{branch}']).strip()
    local_head = _publish_command(git_runner, root, ['rev-parse', '--verify', 'HEAD']).strip()
    remote_head = None
    if remote_sha:
        remote_parts = remote_sha.split()
        if len(remote_parts) != 2 or not re.fullmatch(r'[0-9a-f]{40}', remote_parts[0]):
            raise _PublishRefusal('PUBLISH_REMOTE_UNAVAILABLE')
        remote_head = remote_parts[0]
        try:
            ancestor = git_runner(root, ['merge-base', '--is-ancestor', remote_head, 'HEAD'])
        except Exception:
            raise _PublishRefusal('PUBLISH_COMMAND_FAILED') from None
        if getattr(ancestor, 'returncode', 1) != 0:
            # #2793 piece 3b: no adoption in project mode; it reads llmtool's
            # own trusted main and fetches with no protection.
            if project is not None or not _adopt_remote_main_merge(
                    git_runner, root, d6, changed, local_head, remote_head):
                raise _PublishRefusal('PUBLISH_NON_FAST_FORWARD')
            local_head = remote_head

    # #2367 A-sec/A-rca: commits already on HEAD (an earlier publish or the
    # D6 writer) pass the same write-scope check and Developer-output
    # sensitive screen as uncommitted changes, before this publish commits,
    # records or pushes anything.
    bound_pr = None
    if repair_developer is not None:
        bound_pr = record['published_pr']['pr']
        failed = record['published_pr']['head_sha']
        if (project is None or remote_head not in (failed, local_head) or
                (changed and local_head != failed) or
                d6['recorded_result_head'] not in (failed, local_head)):
            raise _PublishRefusal(PROJECT_REPAIR_CHAIN_UNSUPPORTED)
        _project_publish_pr(gh_runner, project, branch, remote_head, None, None,
                            bound_pr=bound_pr)
    if check_repair is not None and (
            project is None or bool(changed) != (local_head == check_repair[0]) or
            d6['recorded_result_head'] not in (check_repair[0], local_head)):
        raise _PublishRefusal(PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    recorded_main = None if bound_pr is not None else _publish_recorded_main_pin(record)

    # A direct-route result records its authenticated pin before this publish.
    # If that pin's commit was not materialized then (the capture is best
    # effort), fetch only this validated pin now. In own mode other records and
    # the unauthenticated remote tip keep the local-presence rule. A project's
    # record may hold no pin, so there the main commit the remote named is
    # fetched when nothing else bounds what HEAD adds (#2793).
    def materialize_main(sha):
        if project is not None:
            # The network leg's exact-commit fetch, never the unprotected one.
            _publish_command(git_runner, root, ['fetch', '--no-auto-gc', '--no-tags', 'origin', sha])
            return True
        return task_completion.ensure_main_commit(root, sha)

    materialize = None
    if (recorded_main is not None and
            type(developer.get('direct_result_callback')) is dict):
        materialize = materialize_main
    main_bases = []
    if bound_pr is not None:
        bases = [failed]
    elif push_denial is None:
        bases = _publish_base_commits(git_runner, root, remote_head, recorded_main,
                                      materialize=materialize, main_out=main_bases,
                                      fetch_main=None if project is None else materialize_main)
    else:
        # Local recording only. Walk every commit since the registered D6
        # start. Never treat that start as published history on a later push.
        base = d6.get('base_sha')
        if type(base) is not str or _HEX40.fullmatch(base) is None:
            raise _PublishRefusal('PUBLISH_BINDING_UNAVAILABLE')
        _publish_command(git_runner, root, ['merge-base', '--is-ancestor', base, 'HEAD'],
                         code='PUBLISH_BINDING_UNAVAILABLE')
        bases = [base]
    # The protected runner refuses a grafts file before each of its commands.
    grafts = {} if project is None else {'check_grafts': False}
    committed = _publish_added_commits(git_runner, root, bases, **grafts)
    # #2534: commits the D6 already held when the integrator registered it
    # (base_sha) are branch history, not this Task's work. Judge them by the
    # net content they still differ from main by; judge every later commit
    # one by one as before. Without a usable registered base, all commits are
    # judged one by one (fail closed).
    task_bases = (None if push_denial is not None else
                  _publish_task_scope_bases(git_runner, root, d6, bases, write_paths))
    scoped = (committed if task_bases is None else
              _publish_added_commits(git_runner, root, task_bases, **grafts))
    task_paths = set(changed)
    out_of_scope = set()
    scan_error = None
    for commit, parents in scoped:
        try:
            commit_paths = _publish_commit_paths(git_runner, root, commit, parents)
        except _PublishRefusal as exc:
            # Keep an out-of-scope refusal found in an earlier commit first.
            scan_error = exc
            break
        out_of_scope.update(path for path in commit_paths if path not in write_paths)
        task_paths.update(commit_paths)
    if out_of_scope:
        raise _out_of_scope_refusal(out_of_scope)
    if scan_error is not None:
        raise scan_error
    _publish_screen_commits(git_runner, root, committed)
    if project is not None and any(
            path in guidance_refresh.GUIDANCE_FILES for path in task_paths):
        # The guidance refresh is llmtool's own; refused before staging.
        raise _PublishRefusal(PROJECT_GUIDANCE_UNSUPPORTED)

    task_commits = list(scoped)
    if changed:
        _publish_command(git_runner, root, ['add', '--', *changed])
        staged = _publish_command(git_runner, root,
            ['diff', '--cached', '--no-renames', '--name-only', '-z', 'HEAD'])
        staged_paths = [path for path in staged.split('\0') if path]
        if not staged_paths or any(path not in write_paths for path in staged_paths):
            raise _out_of_scope_refusal(
                [path for path in staged_paths if path not in write_paths])
        title, _ = _publication_text(record, executor_task, branch)
        previous_head = local_head
        _publish_command(git_runner, root,
            ['commit', '-m', title, '-m', f'llmtool Task {task_id}'])
        local_head = _publish_command(git_runner, root,
            ['rev-parse', '--verify', 'HEAD']).strip()
        # The commit this publish just made gets the same screen before it is
        # recorded or pushed: it must be the one commit over the old head.
        own = _publish_added_commits(git_runner, root, [previous_head], **grafts)
        if len(own) != 1 or own[0][0] != local_head or own[0][1] != [previous_head]:
            raise _PublishRefusal('PUBLISH_COMMAND_FAILED')
        _publish_screen_commits(git_runner, root, own)
        task_commits = own + task_commits

    # #2602 D2: a Developer result with no commit over its base (for example a
    # branch equal to main) cannot become a PR. Stop here with a definite code
    # and next step instead of failing later as PUBLISH_GITHUB_FAILED. Only a
    # published main tip is the boundary; any other unpushed path is unchanged.
    if not changed and not committed and local_head in main_bases:
        raise _no_new_commit_refusal()

    if project is None and any(path in guidance_refresh.GUIDANCE_FILES for path in task_paths):
        title, _ = _publication_text(record, executor_task, branch)
        try:
            refreshed = guidance_refresh.refresh_guidance_hashes(
                root=root,
                head=local_head,
                write_paths=write_paths,
                task_commits=task_commits,
                git_runner=git_runner,
                commit_message=(f'{title} (refresh guidance hash)',
                                f'llmtool Task {task_id}'),
            )
        except guidance_refresh.GuidanceRefreshError as exc:
            raise _PublishRefusal(exc.code) from None
        if refreshed['refreshed']:
            local_head = refreshed['head']
    # #2367 (M1, #1317): record the Developer result head as committed and push
    # it as it is. PUBLISH never merges main into the head; a head behind main
    # or conflicting with it is handled at the merge gate (BEHIND/dirty path).
    # A head committed by an earlier interrupted publish is recorded here too.
    if bound_pr is not None and not task_submission_cli._project_repair_diff_matches(
            project, d6, failed, local_head, repair_developer):
        raise _PublishRefusal(PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    if check_repair is not None and not task_submission_cli._project_repair_diff_matches(
            project, d6, check_repair[0], local_head, check_repair[1]):
        raise _PublishRefusal(PROJECT_REPAIR_CHAIN_UNSUPPORTED)
    if changed or d6.get('recorded_result_head') != local_head:
        try:
            record_result_call = _record_d6_result if record_result_call is None else record_result_call
            project_kwargs = {} if project is None else {'project': project.key}
            recorded = record_result_call(task_id=executor_task, canonical_root=canonical_root,
                                          root=root, write_paths=write_paths, **project_kwargs)
        except Exception as exc:
            code = _lifecycle_error_code(exc)
            raise _PublishRefusal(
                'PUBLISH_RESULT_RECORD_FAILED',
                details=None if code is None else {'lifecycle_code': code}) from None
        if recorded != local_head and (project is not None or recorded is not None):
            raise _PublishRefusal('PUBLISH_RESULT_RECORD_FAILED')

    if push_denial is not None:
        raise _PublishRefusal(push_denial, details={'head': local_head})
    if project is not None:
        _require_project_checks(project, task_id, local_head, d6)
        current = _publish_command(git_runner, root, ['rev-parse', '--verify', 'HEAD'])
        if current.strip() != local_head:
            raise _PublishRefusal('PUBLISH_HEAD_MOVED', details={'head': local_head})
    if remote_head != local_head:
        if project is not None:
            _require_project_trust(project, local_head)
        _publish_command(git_runner, root,
            ['push', 'origin', f'HEAD:refs/heads/{branch}'],
            code='PUBLISH_PUSH_FAILED', cause=True,
            tested_head=local_head if project is not None else None)
    _require_published_head(git_runner, root, branch, local_head)
    if project is not None:
        try:
            project_policy_gate.require_operation_permission(
                project.permissions, 'pull_request_write')
        except TrustError as exc:
            raise _PublishRefusal(exc.code, details={'head': local_head}) from None
        title, body = _publication_text(record, executor_task, branch)
        _require_project_trust(project, local_head)
        number = _project_publish_pr(gh_runner, project, branch, local_head, title, body,
                                     bound_pr=bound_pr)
        return {'pr': number, 'head': local_head}
    title, body = _publication_text(record, executor_task, branch)
    number = _publish_pr(gh_runner, root, branch, task_id, local_head, title, body,
                         bound_pr=_pr_number(record, None))
    return {'pr': number, 'head': local_head}


def _publish_refusal_result(store, task_id, refusal):
    """Return a publish refusal; one after this call's create keeps its record."""
    result = {'task_id': task_id, 'codes': [refusal.code]}
    if type(refusal.message) is str and refusal.message:
        result['message'] = refusal.message
    if type(refusal.details) is dict and refusal.details:
        result.update(refusal.details)
    operation = refusal.operation
    if type(operation) is not dict:
        return result
    operation = dict(operation)
    result['publish_operation'] = operation
    number = operation.get('pr')
    if refusal.code == 'PUBLISH_MOVED_PR_OPEN' and type(number) is int:
        result['open_pr'] = {'number': number, 'error': (
            f'PUBLISH_MOVED_PR_OPEN: PR #{number} is still open; this publish did not '
            'close it and a later publish treats it as existing.')}
    try:
        store.record_publish_operation(task_id, operation)
    except Exception:
        result['codes'].append('PUBLISH_OPERATION_RECORD_FAILED')
    return result


def _claims(record):
    value = record.get('review_dispatch_claim')
    if type(value) is dict:
        return [value]
    return value if type(value) is list else []


def _is_ruling_claim(claim):
    """#2087, #2680: True when claim is a ruling or unknown kind per review_classify.

    Only claims classified as 'formal' or 'security' are non-ruling claims
    that a step may choose from; 'ruling' and 'unknown' stay excluded
    (fail-closed).
    """
    return review_classify.classify_item_kind(claim) not in (
        review_classify.KIND_FORMAL, review_classify.KIND_SECURITY)


def _non_ruling_claims(record):
    """#2087 A2-L2: the review claims a step may choose from, ruling claims left out.

    Used wherever a PR head's review claim picks the next step or the version
    passed on (decide, advance steps, _head_review_claim). The merge-side readers
    keep _claims on purpose: they veto on any newer claim.
    """
    return [claim for claim in _claims(record) if not _is_ruling_claim(claim)]


def _events(related):
    if type(related) is dict:
        value = related.get('events', [])
    else:
        value = related
    return value if type(value) is list else []


def _failure_reason(value):
    """Return a fixed unusable-review reason; any other value names nothing."""
    if type(value) is str and value in review_dispatch.REVIEW_FAILURE_REASONS:
        return value
    return None


def _well_formed_review_refusal(refusal):
    """Return refusal when it has failure_reason str, exactly one of excerpt or
    label str, and optional receipt path str or None; any other value returns None."""
    if type(refusal) is not dict:
        return None
    failure = refusal.get('failure_reason')
    if type(failure) is not str or not failure:
        return None
    excerpt = refusal.get('excerpt')
    label = refusal.get('label')
    has_excerpt = type(excerpt) is str
    has_label = type(label) is str
    if has_excerpt == has_label:
        return None
    if 'excerpt' in refusal and excerpt is not None and not has_excerpt:
        return None
    if 'label' in refusal and label is not None and not has_label:
        return None
    if 'receipt_path' in refusal:
        receipt_path = refusal['receipt_path']
        if receipt_path is not None and type(receipt_path) is not str:
            return None
    if 'receipt' in refusal:
        receipt = refusal['receipt']
        if receipt is not None and type(receipt) is not str:
            return None
    allowed = {'failure_reason', 'excerpt', 'label', 'receipt_path', 'receipt'}
    if any(key not in allowed for key in refusal):
        return None
    return refusal


def _is_security_claim(claim):
    """#3801: True for a bound security review claim (version 91 and up).

    A security claim follows its own path: its REVIEWER event carries no
    version, ``task review-result --version 9N`` records it, review_repair
    reads its FAIL, and the merge gate reads it through _claims. The formal
    dispatch gate refuses until security passes. So a step that picks the
    head's review claim never picks it; otherwise its higher version hides
    every formal claim and the step re-records the security verdict forever.
    """
    return review_classify.classify_item_kind(claim) == review_classify.KIND_SECURITY


def _head_review_claim(record, number, head):
    """Return the highest-version formal claim for one PR and head, if any."""
    matching = [claim for claim in _non_ruling_claims(record) if type(claim) is dict and
                not _is_security_claim(claim) and
                claim.get('pr') == number and claim.get('head_sha') == head]
    return max(matching, key=lambda item: review_classify.recorded_version(item, 0), default=None)


# #2486: fixed codes for a refused review whose one bounded re-run is not allowed.
REVIEW_RERUN_RECEIPT_INVALID = 'REVIEW_RERUN_RECEIPT_INVALID'
REVIEW_RERUN_ALREADY_DONE = 'REVIEW_RERUN_ALREADY_DONE'
REVIEW_RERUN_HEAD_CHANGED = 'REVIEW_RERUN_HEAD_CHANGED'
REVIEW_RERUN_CONTRACT_CHANGED = 'REVIEW_RERUN_CONTRACT_CHANGED'
REVIEW_RERUN_REVIEWER_LIVE = 'REVIEW_RERUN_REVIEWER_LIVE'
REVIEW_RERUN_RECORD_FAILED = 'REVIEW_RERUN_RECORD_FAILED'


def _reviewer_process_live(claim):
    """True when a reviewer attempt may still be running; doubt refuses.

    A COMPLETED claim has ended. A stored fixed-word refusal (UNKNOWN with a
    failure_reason) ended with nothing posted, so it is only a doubt when it
    also carries a bound native session id. Every other state, including
    CLAIMED, DISPATCHED and UNKNOWN without a refusal, may still be running.
    """
    if type(claim) is not dict:
        return True
    state = claim.get('state')
    if state == 'COMPLETED':
        return False
    if (state == 'UNKNOWN' and
            _failure_reason(claim.get('failure_reason')) is not None):
        return claim.get('native_session_id') is not None
    return True


def _review_refusal_rerun(record, claim, d6, pr, store, github_get):
    """Check one bounded automatic re-run of a stored refusal.

    Return (next_version, None) when it is allowed, (None, code) for a fixed
    refusal, or (None, None) when the claim is not a stored refusal.
    """
    if (type(claim) is not dict or claim.get('state') != 'UNKNOWN' or
            _failure_reason(claim.get('failure_reason')) is None):
        return None, None
    receipt = review_dispatch.read_refusal_receipt(
        store=store, task_id=record.get('task_id'), claim=claim)
    if receipt is None:
        return None, REVIEW_RERUN_RECEIPT_INVALID
    if 'rerun' in receipt or receipt.get('automatic_rerun') is True:
        return None, REVIEW_RERUN_ALREADY_DONE
    head = claim.get('head_sha')
    result_head = d6.get('result_head') if type(d6) is dict else None
    pr_head = pr.get('head') if type(pr) is dict else None
    if (type(head) is not str or head != result_head or
            type(pr_head) is not dict or pr_head.get('sha') != head):
        return None, REVIEW_RERUN_HEAD_CHANGED
    binding = record.get('task_binding')
    contract_digest = binding.get('contract_digest') if type(binding) is dict else None
    if (type(contract_digest) is not str or
            receipt.get('contract_digest') != contract_digest):
        return None, REVIEW_RERUN_CONTRACT_CHANGED
    # #2486 security v91: any attempt for this PR and head may still be running,
    # not only the newest refused claim. One live attempt is doubt; doubt refuses.
    # #2087: ruling claims count too (fail closed); a live arbiter process is doubt.
    live_attempts = [item for item in _claims(record)
                     if type(item) is dict and item.get('pr') == claim.get('pr') and
                     item.get('head_sha') == head]
    if any(_reviewer_process_live(item) for item in live_attempts):
        return None, REVIEW_RERUN_REVIEWER_LIVE
    if not _review_verdict_absent(claim, github_get):
        return None, None
    versions = [review_classify.recorded_version(item) for item in _claims(record)
                if type(item) is dict and type(review_classify.recorded_version(item)) is int and
                not isinstance(review_classify.recorded_version(item), bool)]
    return _next_version(versions, _security_pass_at_head(record, head)), None


# #3253: a formal review version runs 1 to 90; 91 and up belong to security and ruling claims.
FORMAL_REVIEW_MAX_VERSION = 90


def _security_pass_at_head(record, head):
    """#3795: True when a security review claim at this head is COMPLETED with PASS.

    An unsettled security claim (UNKNOWN after a quota stop, say) does not
    count: the head still needs its security review, so the next dispatch
    stays in the security range.
    """
    return any(type(item) is dict and item.get('head_sha') == head and
               _is_security_claim(item) and item.get('state') == 'COMPLETED' and
               review_classify.eligible_to_pass(review_classify.classify_stored_verdict(item))
               for item in _claims(record))


_SECURITY_FIX_WORDS = (review_classify.WORD_FIX, review_classify.WORD_FAIL)
# #3842 (security v92 F1): the steps decide() picks once the formal PASS is
# recorded; a security FIX completed after that PASS is recorded from them too.
_SECURITY_FIX_LATE_STEPS = frozenset(('RUN_TASK_COMPLETE', 'READY_FOR_INTEGRATION'))


def _unrecorded_security_fix_claim(record, number, head, events, store, executor_task):
    """#3842: the newest bound security claim at the head when its FIX is unrecorded.

    Returns the claim only when the newest security claim for this PR and head
    (by version) is COMPLETED with a stored FIX (or FAIL) verdict, belongs to
    this executor, and no completion event carries the event id that
    ``task review-result`` would record for it. The event id comes from the
    same pure stored-result check recording uses
    (review_result._completed_claim_result), so a claim recording would refuse
    returns None and keeps its existing refusal. Any doubt returns None.
    """
    try:
        if type(record) is not dict or type(events) is not list:
            return None
        security = [claim for claim in _claims(record)
                    if type(claim) is dict and _is_security_claim(claim) and
                    claim.get('pr') == number and claim.get('head_sha') == head and
                    review_classify.classify_item_version(claim) != review_classify.UNKNOWN]
        if not security:
            return None
        claim = max(security, key=review_classify.classify_item_version)
        if (claim.get('state') != 'COMPLETED' or
                claim.get('executor_task') != executor_task or
                review_classify.classify_stored_verdict(claim) not in _SECURITY_FIX_WORDS):
            return None
        version = review_classify.classify_item_version(claim)
        latest, event_id = review_result._completed_claim_result(
            record, claim, version=version, store=store)
        if (review_classify.classify_event_outcome(latest[2]) != review_classify.WORD_FAIL):
            return None
        if any(type(event) is dict and event.get('event_id') == event_id
               for event in events):
            return None
        return claim
    except Exception:
        return None


def _security_fail_action(record, number, head, store, task_id, executor_task):
    """The next command and refusal detail for a recorded security FAIL, else None.

    The FAIL is the one `task repair` itself would take (the same
    review_repair._failed_security_event lookup), bound to this PR and head.
    Advance never starts that repair; the PM does. Any doubt returns None, so
    the refusal keeps its previous next step.
    """
    try:
        if (type(record) is not dict or type(number) is not int or
                type(head) is not str or type(task_id) is not str or
                type(executor_task) is not str):
            return None
        body = []
        packet, _event = review_repair._failed_security_event(
            record, executor_task=executor_task, pr_number=number, store=store,
            body_holder=body)
        if type(packet) is not dict or packet.get('failed_head') != head:
            return None
        if body and _security_findings_withdrawn(
                record, number, head, review_classify.classify_repair_packet_version(packet), body[0]):
            detail = _security_merge_refusal(
                'MERGE_SECURITY_REVIEW_NOT_PASS', number=number, head=head,
                task_id=task_id)['result']
            if any(type(item) is dict and item.get('pr') == number and
                   item.get('head_sha') == head and
                   review_classify.classify_item_kind(item) == review_classify.KIND_FORMAL
                   for item in _claims(record)):
                # dispatch_review refuses SECURITY_REVIEW_AFTER_FORMAL here.
                action = 'Publish a new head for security review before formal review.'
                return action, dict(detail, next_step=action, message=(
                    f'All blocking findings were withdrawn. Formal review already '
                    f'started at {head}. {action}'))
            command = (f'llmtool task review-dispatch {task_id} --executor-task {executor_task} '
                       f'--pr {number} --version {_security_dispatch_version(record)}')
            return command, dict(detail, next_step=command, message=(
                f'All blocking findings were withdrawn. A new security PASS is '
                f'required at {head}. Run {command}'))
    except Exception:
        return None
    command = f'llmtool task repair {task_id} --executor-task {executor_task} --pr {number}'
    return command, _security_fail_repair_refusal(number, head, task_id, command)


def _security_fail_repair_refusal(number, head, task_id, repair_command):
    """#4045: the REVIEW_SECURITY_NOT_PASS result that names the PM's repair command."""
    result = _security_merge_refusal(
        'MERGE_SECURITY_REVIEW_NOT_PASS', number=number, head=head,
        task_id=task_id)['result']
    next_step = (f'Judge the security findings, then start the repair: '
                 f'{repair_command} (optionally with --guidance TEXT).')
    return dict(result, next_step=next_step, repair_command=repair_command,
                message=(f'PR #{number} head {head} has a recorded security FAIL. '
                         f'Next step: {next_step}'))


def _security_dispatch_needed(record, number, head, github_get):
    """#3880: True only when the formal dispatch gate (#3628) would refuse SECURITY_REVIEW_REQUIRED.

    The same two checks dispatch_review makes before a formal claim: the head
    needs a security review (review_result.security_required is True) and has
    no security PASS (review_dispatch._head_has_security_pass). The PASS check
    runs first, so a head with a PASS reads nothing more. A head that already
    has a formal claim is left alone (dispatch_review refuses a security review
    after a formal one), and any doubt returns False: the formal dispatch and
    its own refusal are then unchanged.
    """
    try:
        claims = _claims(record)
        if any(type(item) is dict and item.get('pr') == number and
               item.get('head_sha') == head and
               review_classify.classify_item_kind(item) == review_classify.KIND_FORMAL
               for item in claims):
            return False
        if review_dispatch._head_has_security_pass(record, claims, number, head):
            return False
        return review_result.security_required(
            record, number, head, github_get=github_get) is True
    except Exception:
        return False


def _security_dispatch_version(record):
    """#3880: the next free version in the security space (91 and up).

    One above every stored claim version (ruling claims included, as
    _next_version counts them), and never below the first security version,
    so dispatch_review derives the security kind from it.
    """
    versions = [_claim_version(item) for item in _claims(record)]
    return max([FORMAL_REVIEW_MAX_VERSION] + [v for v in versions if v is not None]) + 1


def _next_version(versions, security_pass_at_head):
    """The version of the next review dispatch at a head.

    #3795: dispatch_review derives the review kind from the version. Once the
    head has a security PASS, its security review is settled,
    so the next dispatch is the formal review: one above the highest formal
    version (1..90), never above a security version. Without a security claim
    at the head the rule is unchanged (one above every version).
    """
    if security_pass_at_head:
        # The same version-space rule dispatch_review uses to derive the kind.
        versions = [v for v in versions
                    if review_classify.classify_version_space(
                        {'review_kind': review_classify.KIND_FORMAL, 'version': v})
                    == review_classify.KIND_FORMAL]
    return max(versions, default=0) + 1
REVIEW_VERSION_RANGE_EXHAUSTED = 'REVIEW_VERSION_RANGE_EXHAUSTED'


def _older_attempt_may_be_live(item):
    """#3253 F1: True when another claim on the head may still have a running reviewer.

    COMPLETED has ended. An UNKNOWN claim has ended only when it carries neither
    a native session id nor a bind failure (the session may live on after a bind
    failure). Any other state, or a non-dict claim, is doubt and counts as live.
    """
    if type(item) is not dict:
        return True
    state = item.get('state')
    if state == 'COMPLETED':
        return False
    if state == 'UNKNOWN':
        return (item.get('native_session_id') is not None or
                'bind_failure_reason' in item)
    return True


def _unknown_claim_next_dispatch(record, claim):
    """#3253: name the next review dispatch for an UNKNOWN claim without a failure reason.

    Return None when the claim does not qualify, so advance keeps its plain stop.
    Otherwise return {'version': N} for the next free version on the same head, or
    {'range_stop': True, 'version': N} when N is above the formal maximum. Nothing
    is dispatched here.

    A claim qualifies only when no reviewer attempt for the head may still be
    running: it has no failure_reason, no bind failure (the session may live on),
    no native session id, and no other claim on the head (ruling claims included)
    may still be running: CLAIMED, DISPATCHED, or UNKNOWN with a native session id
    or a bind failure.
    """
    if (type(claim) is not dict or claim.get('state') != 'UNKNOWN' or
            'failure_reason' in claim or 'bind_failure_reason' in claim or
            claim.get('native_session_id') is not None or
            review_classify.names_security(claim) or
            type(claim.get('pr')) is not int or
            type(claim.get('head_sha')) is not str):
        return None
    return _named_next_review_dispatch(record, claim)


def _named_next_review_dispatch(record, claim):
    """#3253, #3270: the next free review version on claim's head, or None on a live hold.

    Shared by the UNKNOWN-claim naming and the unrecordable COMPLETED-claim stop.
    The caller has already qualified claim (pr int, head_sha str). Returns None when
    any other claim on the head may still have a running reviewer, or when a claim
    is not a dict; {'range_stop': True, 'version': N} when N is above the formal
    maximum; otherwise {'version': N}. Nothing is dispatched here.
    """
    pr, head = claim['pr'], claim['head_sha']
    versions = []
    for item in _claims(record):
        if type(item) is not dict:
            return None
        if item.get('pr') != pr:
            continue
        version = review_classify.recorded_version(item)
        if type(version) is int and not isinstance(version, bool):
            versions.append(version)
        if (item is not claim and item.get('head_sha') == head and
                _older_attempt_may_be_live(item)):
            return None
    next_version = _next_version(versions, _security_pass_at_head(record, head))
    if review_classify.is_security_version(next_version):
        return {'range_stop': True, 'version': next_version}
    return {'version': next_version}


# #3270: a COMPLETED formal claim whose own stored result can never be recorded.
COMPLETED_REVIEW_RESULT_UNRECORDABLE = 'COMPLETED_REVIEW_RESULT_UNRECORDABLE'
# The step drive already returns on (its codes rule); see _stop_for_unrecordable.
_UNRECORDABLE_STOP_STEP = 'REVIEW_UNUSABLE_STOPPED'


def _completed_result_unrecordable(record, claim, executor_task):
    """#3270: True when claim is a COMPLETED formal claim whose own stored result is refused.

    Uses the same pure stored-result check recording uses (review_result's
    _completed_claim_result: wrong task, run, contract or head, text that is not a
    verdict for its head and version, or a PASS/FAIL that disagrees with the
    text). It reads only the Task record and the claim, never GitHub. Anything
    else returns False, so every other refusal keeps its existing handling: the
    Task or claim lookup failing, a claim stamp that is not a string (the check
    would then fail on the claim stamp, not the stored result), or any refusal
    code other than REVIEW_RESULT_INVALID.
    """
    if (type(record) is not dict or type(claim) is not dict or
            claim.get('state') != 'COMPLETED' or review_classify.has_purpose(claim) or
            type(claim.get('pr')) is not int or
            type(claim.get('head_sha')) is not str):
        return False
    version = review_classify.recorded_version(claim)
    if type(version) is not int or isinstance(version, bool):
        return False
    binding = record.get('task_binding')
    run_id = record.get('run_id')
    if (record.get('schema_version') != 2 or type(run_id) is not str or
            review_result._HEX32.fullmatch(run_id) is None or
            type(record.get('pm_session_id')) is not str or
            type(binding) is not dict or
            type(binding.get('contract_digest')) is not str):
        return False
    stamp = claim.get('updated_at')
    if type(stamp) is not str or not stamp:
        return False
    try:
        matched, _ = review_result._claim_for(
            record, executor_task=executor_task, pr_number=claim['pr'],
            version=version)
    except Exception:
        return False
    if matched is not claim and matched != claim:
        return False
    try:
        review_result._completed_claim_result(record, claim, version=version)
    except Exception as exc:
        return getattr(exc, 'review_dispatch_code', None) == 'REVIEW_RESULT_INVALID'
    return False


def _verdict_post_not_refused_first(record, claim):
    """#3270 plan only: False when a Codex/AGY claim's verdict post would refuse first.

    The real advance posts a stored Codex/AGY verdict before it records it, and the
    post refuses a text whose binding does not match the Task. That refusal keeps
    its existing handling, so a plan must not name the unrecordable stop for it.
    Any other claim is recorded without a post, so it is never held back here.
    """
    if not _completed_codex_claim(claim):
        return True
    try:
        review_dispatch._verdict_binding_line(
            record, record.get('task_id'), claim, claim['review_result']['review_text'])
    except Exception:
        return False
    return True


def _stop_for_unrecordable(record, claim):
    """#3270: (codes, result, next_action) for an unrecordable COMPLETED claim.

    The next action names the next-version review dispatch with the #3253 rule:
    the next free version on the same head, the range stop above version 90, or
    no naming while another attempt on the head may still be live. Nothing is
    dispatched and no claim is written.
    """
    codes = [COMPLETED_REVIEW_RESULT_UNRECORDABLE]
    named = _named_next_review_dispatch(record, claim)
    if named is None:
        return codes, None, _UNRECORDABLE_STOP_STEP
    result = {'pr': claim.get('pr'), 'head_sha': claim.get('head_sha'),
              'after_version': review_classify.recorded_version(claim), 'version': review_classify.recorded_version(named)}
    if named.get('range_stop'):
        codes.append(REVIEW_VERSION_RANGE_EXHAUSTED)
        return codes, result, REVIEW_VERSION_RANGE_EXHAUSTED
    return codes, result, f"DISPATCH_REVIEW version={review_classify.recorded_version(named)}"


def _may_be_review_verdict(body, head, version):
    """Treat anything shaped like a verdict for this head and version as posted."""
    if head not in body or not any(mark in body for mark in (
            'Verdict:', 'type=review_verdict', 'LLMTOOL-REVIEW-BINDING')):
        return False
    versions = re.findall(r'Version: v(\d+)', body)
    return not versions or str(version) in versions


def _review_verdict_absent(claim, github_get):
    """Return True only when a complete comment read shows no verdict for the claim."""
    try:
        comments = github_get(f"issues/{claim.get('pr')}/comments?per_page=100")
    except Exception:
        return False
    # A full page may hide later comments, so it cannot prove absence.
    if type(comments) is not list or len(comments) >= 100:
        return False
    for comment in comments:
        body = comment.get('body') if type(comment) is dict else None
        if type(body) is not str or _may_be_review_verdict(
                body, claim.get('head_sha'), review_classify.recorded_version(claim)):
            return False
    return True


def _remote_test_status(record, d6, extra_modules=()):
    """Return exact-head remote-test state, bounded excerpt, and validated receipt.

    extra_modules are the exact-head test modules the PR adds or changes; with
    the Task's declared modules they form the set a PASS receipt must cover.
    """
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    if type(head) is not str or type(executor_task) is not str:
        return None, None, None
    receipts = record.get('remote_test_receipts', [])
    if type(receipts) is not list:
        receipts = []
    required_modules = remote_test.remote_required_modules(record, extra_modules)
    for receipt in reversed(receipts):
        if (type(receipt) is not dict or
                receipt.get('task_id') != record.get('task_id') or
                receipt.get('run_id') != record.get('run_id') or
                receipt.get('executor_task') != executor_task or
                receipt.get('source_sha') != head or
                receipt.get('result') not in ('PASS', 'FAIL', 'TIMEOUT', 'SHA_MISMATCH') or
                type(receipt.get('modules')) is not list or not receipt['modules']):
            continue
        digest_input = dict(receipt)
        claimed = digest_input.pop('receipt_digest', None)
        digest = hashlib.sha256(_json_bytes(digest_input)).hexdigest()
        if type(claimed) is not str or claimed != digest:
            continue
        if receipt['result'] == 'PASS':
            # None: unusable TestProfile, so no receipt covers the head.
            if (required_modules is not None and
                    remote_test.pass_receipt_covers(receipt, required_modules)):
                # #3920: a later exact-head host outcome (or one whose order
                # against this PASS cannot be established from local stamps)
                # replaces the PASS as the head's latest result.
                later = remote_test.later_host_outcome(
                    record, receipt, executor_task=executor_task, sha=head)
                if later is None:
                    return 'PASS', None, receipt
                if later.get('result') == 'TIMEOUT':
                    return 'TIMEOUT', None, None
                if (later.get('result') == 'UNAVAILABLE' and
                        later.get('code') in _UNREACHABLE_OUTCOME_CODES):
                    return 'UNREACHABLE', None, None
                return None, None, None
            break
        if receipt['result'] in ('TIMEOUT', 'SHA_MISMATCH'):
            return receipt['result'], None, receipt
        if receipt['result'] == 'FAIL':
            if _receipt_not_executed(receipt):
                return 'NOT_EXECUTED', None, receipt
            excerpt = receipt.get('failure_excerpt')
            try:
                valid_excerpt = (type(excerpt) is str and
                    len(excerpt.encode('utf-8')) <= 4096 and
                    len(excerpt.splitlines()) <= 40)
            except UnicodeError:
                valid_excerpt = False
            if valid_excerpt:
                return 'FAIL', excerpt, receipt
            return 'FAIL', '', receipt
    outcomes = record.get('remote_test_outcomes', [])
    if type(outcomes) is not list:
        outcomes = []
    for outcome in reversed(outcomes):
        if (type(outcome) is not dict or outcome.get('executor_task') != executor_task or
                outcome.get('sha') != head):
            continue
        if outcome.get('result') == 'TIMEOUT':
            return 'TIMEOUT', None, None
        if (outcome.get('result') == 'UNAVAILABLE' and
                outcome.get('code') in _UNREACHABLE_OUTCOME_CODES):
            return 'UNREACHABLE', None, None
        if (outcome.get('result') == 'ADMISSION_DENIED' and
                outcome.get('code') == 'MODULE_NOT_ADMITTED' and
                outcome.get('modules') == [] and required_modules == ()):
            return 'ADMISSION_DENIED', None, None
    return None, None, None


# #2602 item k: an EC2 run that could not reach the runner is retried once on
# the same commit, then waited on with an Owner notice, never counted as a repair.
_UNREACHABLE_OUTCOME_CODES = frozenset(('SSH_UNAVAILABLE', 'SSH_FAILED'))
# #3657: an EC2 REMOTE_BUSY outcome never stops a head. Since #3657 package 1 an
# EC2 test that finds EC2 busy waits its turn, so a head whose latest outcomes
# are busy is handled like a head with no exact-head result: the next advance
# runs the test again.


# #3560 slice S1 (R3): the GitHub-hosted run could not be confirmed as started or
# stayed pending; the wait names the explicit switch back to EC2.
_HOSTED_UNAVAILABLE_STATUS = 'HOSTED_UNAVAILABLE'
REMOTE_TEST_HOSTED_UNAVAILABLE = 'REMOTE_TEST_HOSTED_UNAVAILABLE'
_HOSTED_WORKFLOW_DISABLED_STATUS = 'HOSTED_WORKFLOW_DISABLED'
HOSTED_WORKFLOW_DISABLED = remote_test.HOSTED_WORKFLOW_DISABLED
HOSTED_WORKFLOW_NOT_FOUND = remote_test.HOSTED_WORKFLOW_NOT_FOUND
HOSTED_INPUT_REFUSED = remote_test.HOSTED_INPUT_REFUSED
HOSTED_RATE_LIMITED = remote_test.HOSTED_RATE_LIMITED
HOSTED_START_REFUSED = remote_test.HOSTED_START_REFUSED
_HOSTED_REFUSAL_CODES = frozenset((
    HOSTED_WORKFLOW_DISABLED, HOSTED_WORKFLOW_NOT_FOUND, HOSTED_INPUT_REFUSED,
))
_HOSTED_UNAVAILABLE_START_MESSAGES = {
    HOSTED_RATE_LIMITED: (
        'The GitHub-hosted test start request was refused by GitHub because of a '
        'rate limit; no run was started and the next advance will send a new request.'
    ),
    HOSTED_START_REFUSED: (
        'The GitHub-hosted test start request was refused by GitHub; no run was '
        'started and the next advance will send a new request.'
    ),
}


def _hosted_refusal_message(code):
    """Return the fixed Owner-facing message for a named hosted start refusal."""
    if code == HOSTED_WORKFLOW_DISABLED:
        return _hosted_workflow_disabled_message()
    if code == HOSTED_WORKFLOW_NOT_FOUND:
        return (
            f'The GitHub-hosted test workflow ({remote_test._HOSTED_WORKFLOW_PATH}) '
            'or ref was not found or is not accessible to this account on GitHub, '
            'so hosted remote tests cannot start and the Owner must check the '
            'workflow and ref before they can run.'
        )
    if code == HOSTED_INPUT_REFUSED:
        return (
            f'The GitHub-hosted test workflow ({remote_test._HOSTED_WORKFLOW_PATH}) '
            'refused an input of the test start request on GitHub, so hosted '
            'remote tests cannot start and the Owner must check the workflow '
            'inputs before they can run.'
        )
    return None


def _hosted_workflow_disabled_message():
    """Return the fixed Owner-facing message for a disabled hosted workflow."""
    choice = test_place_selection.read()
    if choice and selfdev_test_backend.is_hosted_backend(choice.kind):
        return (f'The GitHub-hosted test workflow for {choice.names[0]} is disabled '
                'on GitHub and must be enabled by the Owner before hosted remote tests can run.')
    return (
        f'The GitHub-hosted test workflow ({remote_test._HOSTED_WORKFLOW_PATH}) is '
        f'disabled on GitHub and must be enabled by the Owner before hosted '
        f'remote tests can run.'
    )


def _latest_hosted_workflow_disabled_outcome(record, d6):
    """Return the latest exact-head outcome if it is HOSTED_WORKFLOW_DISABLED, else None."""
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    if type(head) is not str or type(executor_task) is not str:
        return None
    outcomes = record.get('remote_test_outcomes', [])
    if type(outcomes) is not list:
        return None
    for outcome in reversed(outcomes):
        if (type(outcome) is not dict or
                outcome.get('executor_task') != executor_task or
                outcome.get('sha') != head):
            continue
        if (outcome.get('result') == 'UNAVAILABLE' and
                outcome.get('code') == HOSTED_WORKFLOW_DISABLED):
            return outcome
        return None
    return None


def _hosted_workflow_disabled_wait(record, d6, backend, remote_status, status_receipt):
    """True when the latest hosted attempt on this head failed because the workflow is disabled."""
    if not selfdev_test_backend.is_hosted_backend(backend):
        return False
    outcome = _latest_hosted_workflow_disabled_outcome(record, d6)
    if outcome is None:
        return False
    if status_receipt is not None:
        ended = _parse_stamp(status_receipt.get('ended_at') if type(status_receipt) is dict else None)
        at = _parse_stamp(outcome.get('at'))
        return ended is not None and at is not None and at > ended
    return True


def _latest_hosted_refusal_outcome(record, d6):
    """Return the latest exact-head outcome if it is a named hosted start refusal."""
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    if type(head) is not str or type(executor_task) is not str:
        return None
    outcomes = record.get('remote_test_outcomes', [])
    if type(outcomes) is not list:
        return None
    for outcome in reversed(outcomes):
        if (type(outcome) is not dict or
                outcome.get('executor_task') != executor_task or
                outcome.get('sha') != head):
            continue
        if (outcome.get('result') == 'UNAVAILABLE' and
                outcome.get('code') in _HOSTED_REFUSAL_CODES):
            return outcome
        return None
    return None


def _hosted_refusal_wait(record, d6, backend, remote_status, status_receipt):
    """True when the latest hosted attempt on this head was a named start refusal."""
    if not selfdev_test_backend.is_hosted_backend(backend):
        return False
    outcome = _latest_hosted_refusal_outcome(record, d6)
    if outcome is None:
        return False
    if status_receipt is not None:
        ended = _parse_stamp(status_receipt.get('ended_at') if type(status_receipt) is dict else None)
        at = _parse_stamp(outcome.get('at'))
        return ended is not None and at is not None and at > ended
    return True


def _remote_test_hosted_unavailable_count(record, d6):
    """Count trailing consecutive exact-head hosted could-not-start/pending outcomes.

    Only the latest attempts count: an unknown, untrusted, timed-out or any
    other outcome on the head ends the run, so it never leads to the wait.
    """
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    if type(head) is not str or type(executor_task) is not str:
        return 0
    outcomes = record.get('remote_test_outcomes', [])
    if type(outcomes) is not list:
        return 0
    count = 0
    for outcome in reversed(outcomes):
        if (type(outcome) is not dict or
                outcome.get('executor_task') != executor_task or
                outcome.get('sha') != head):
            continue
        if (outcome.get('result') == 'UNAVAILABLE' and
                outcome.get('code') in selfdev_test_backend.HOSTED_UNAVAILABLE_CODES):
            count += 1
            continue
        break
    return count


def _parse_stamp(value):
    """Parse an ISO 8601 stamp to an aware datetime, or None."""
    if type(value) is not str or not value:
        return None
    try:
        parsed = datetime.fromisoformat(
            value[:-1] + '+00:00' if value.endswith('Z') else value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _hosted_outcomes_after_receipt(record, d6, receipt):
    """True when the trailing hosted unavailable outcomes all ended after receipt.

    Outcomes and receipts are stored in separate lists, so their order is
    known only from their stamps. An unparsable stamp keeps the receipt as the
    latest attempt, so the existing receipt handling applies.
    """
    ended = _parse_stamp(receipt.get('ended_at') if type(receipt) is dict else None)
    if ended is None:
        return False
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    outcomes = record.get('remote_test_outcomes', []) if type(record) is dict else []
    if type(outcomes) is not list:
        return False
    needed = selfdev_test_backend.HOSTED_UNAVAILABLE_LIMIT
    seen = 0
    for outcome in reversed(outcomes):
        if seen >= needed:
            break
        if (type(outcome) is not dict or
                outcome.get('executor_task') != executor_task or
                outcome.get('sha') != head):
            continue
        at = _parse_stamp(outcome.get('at'))
        if at is None or at <= ended:
            return False
        seen += 1
    return seen >= needed


def _hosted_unavailable_wait(record, d6, backend, remote_status, status_receipt):
    """True when the hosted backend's latest attempts reached the unavailable limit.

    #3560 slice S1 (R3): the trailing exact-head hosted could-not-start or
    pending outcomes decide the wait even when an older TIMEOUT or unreachable
    attempt on the same head is still found by _remote_test_status, so an older
    attempt can never keep advance rerunning without bound. A receipt-backed
    status counts as older only when every one of those outcomes is stamped
    after it.
    """
    if not selfdev_test_backend.is_hosted_backend(backend):
        return False
    if remote_status not in (None, 'TIMEOUT', 'UNREACHABLE'):
        return False
    if (_remote_test_hosted_unavailable_count(record, d6) <
            selfdev_test_backend.HOSTED_UNAVAILABLE_LIMIT):
        return False
    if status_receipt is not None:
        return _hosted_outcomes_after_receipt(record, d6, status_receipt)
    return True


def _names_attempt_backend(selected_backend, attempt_backend):
    """True when a reported attempt result names its backend.

    #3560 slice S1 (R3): on the default EC2 path the result keeps the keys it
    had, so the backend is named when the GitHub-hosted backend is selected or
    the attempt itself ran on it. Slice S2 (R5): the same holds for the local
    backend.
    """
    return (selfdev_test_backend.is_hosted_backend(selected_backend) or
            selfdev_test_backend.is_hosted_backend(attempt_backend) or
            selfdev_test_backend.is_local_backend(selected_backend) or
            selfdev_test_backend.is_local_backend(attempt_backend))


def _with_hosted_failure_backend(result, failure_receipt):
    """Name a non-EC2 backend on a FAIL stop result; EC2 results keep their keys.

    #3560 slice S1 (R3): every failure stop on a hosted FAIL receipt names the
    backend that ran the attempt, whether or not a result was already built.
    Slice S2 (R5): a local FAIL receipt names the local backend the same way.
    """
    backend = selfdev_test_backend.attempt_backend(failure_receipt)
    if not (selfdev_test_backend.is_hosted_backend(backend) or
            selfdev_test_backend.is_local_backend(backend)):
        return result
    if result is None:
        return {'backend': backend}
    if type(result) is dict:
        return dict(result, backend=backend)
    return result


def _waiting_attempt_backend(record, d6, remote_status, status_receipt):
    """Name the backend of the attempt a TIMEOUT or UNREACHABLE wait is about."""
    if status_receipt is not None:
        return selfdev_test_backend.attempt_backend(status_receipt)
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    outcomes = record.get('remote_test_outcomes', []) if type(record) is dict else []
    if type(outcomes) is not list:
        outcomes = []
    for outcome in reversed(outcomes):
        if (type(outcome) is not dict or type(head) is not str or
                outcome.get('executor_task') != executor_task or
                outcome.get('sha') != head):
            continue
        if remote_status == 'TIMEOUT' and outcome.get('result') == 'TIMEOUT':
            return selfdev_test_backend.attempt_backend(outcome)
        if (remote_status == 'UNREACHABLE' and outcome.get('result') == 'UNAVAILABLE' and
                outcome.get('code') in _UNREACHABLE_OUTCOME_CODES):
            return selfdev_test_backend.attempt_backend(outcome)
    return selfdev_test_backend.BACKEND_SSH


def _remote_test_unreachable_count(record, d6):
    """Count exact-head EC2 outcomes where the runner could not be reached."""
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    if type(head) is not str or type(executor_task) is not str:
        return 0
    outcomes = record.get('remote_test_outcomes', [])
    if type(outcomes) is not list:
        return 0
    return sum(1 for outcome in outcomes
               if type(outcome) is dict and
               outcome.get('executor_task') == executor_task and
               outcome.get('sha') == head and
               outcome.get('result') == 'UNAVAILABLE' and
               outcome.get('code') in _UNREACHABLE_OUTCOME_CODES)


def _remote_test_timeout_receipts(record, d6):
    """Yield digest-checked exact-head TIMEOUT receipts in recording order."""
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    if type(head) is not str or type(executor_task) is not str:
        return
    receipts = record.get('remote_test_receipts', [])
    if type(receipts) is list:
        for receipt in receipts:
            if (type(receipt) is not dict or
                    receipt.get('task_id') != record.get('task_id') or
                    receipt.get('run_id') != record.get('run_id') or
                    receipt.get('executor_task') != executor_task or
                    receipt.get('source_sha') != head or
                    receipt.get('result') != 'TIMEOUT' or
                    type(receipt.get('modules')) is not list or not receipt['modules']):
                continue
            digest_input = dict(receipt)
            claimed = digest_input.pop('receipt_digest', None)
            try:
                digest = hashlib.sha256(_json_bytes(digest_input)).hexdigest()
            except Exception:
                continue
            if type(claimed) is not str or claimed != digest:
                continue
            yield receipt


def _remote_test_timeout_count(record, d6):
    """Count both receipts and outcome-only timeouts for the rerun rule."""
    head = d6.get('result_head') if type(d6) is dict else None
    completion = record.get('completion') if type(record) is dict else None
    executor_task = completion.get('executor_task_id') if type(completion) is dict else None
    if type(head) is not str or type(executor_task) is not str:
        return 0
    count = sum(1 for _ in _remote_test_timeout_receipts(record, d6))
    outcomes = record.get('remote_test_outcomes', [])
    if type(outcomes) is list:
        for outcome in outcomes:
            if (type(outcome) is not dict or
                    outcome.get('executor_task') != executor_task or
                    outcome.get('sha') != head or
                    outcome.get('result') != 'TIMEOUT'):
                continue
            count += 1
    return count


def _unfinished_timeout_modules(receipt):
    """Only NO_FINAL identifies a started module that did not end.

    The EC2 runner stops at timeout. Later scheduled modules have no result
    and may never have started. Require a completed peer in this same run.
    """
    modules, finals = receipt['modules'], receipt.get('final')
    if (selfdev_test_backend.attempt_backend(receipt) != selfdev_test_backend.BACKEND_SSH or
            type(finals) is not list or len(finals) > len(modules) or
            any(type(name) is not str or not remote_test._MODULE.fullmatch(name)
                for name in modules) or len(set(modules)) != len(modules) or
            any(type(line) is not str or not line for line in finals) or
            not remote_test.valid_module_results(receipt)):
        return ()
    unfinished = tuple(sorted(name for name, line in zip(modules, finals)
                              if line == 'NO_FINAL'))
    return unfinished if len(unfinished) < len(finals) else ()


def _timeout_repair_receipt(record, d6, latest):
    """Build an in-memory FAIL input for repair only. Keep both TIMEOUTs intact."""
    if latest is None:
        return None
    receipts = list(_remote_test_timeout_receipts(record, d6))
    if len(receipts) < 2 or receipts[-1] is not latest:
        return None
    previous = receipts[-2]
    modules = _unfinished_timeout_modules(latest)
    if not modules or modules != _unfinished_timeout_modules(previous):
        return None
    sources = [previous['receipt_digest'], latest['receipt_digest']]
    excerpt = (f"TIMEOUT twice. These modules did not end: {', '.join(modules)}. "
               f"Source receipts: {sources[0][:8]}, {sources[1][:8]}.")
    failure = dict(latest, result='FAIL', failures=list(modules),
                   failure_excerpt=excerpt, timeout_receipt_digests=sources)
    del failure['receipt_digest']
    failure['receipt_digest'] = hashlib.sha256(_json_bytes(failure)).hexdigest()
    return failure


def _remote_repair_status(record, d6):
    """Use the same repair input for dispatch and prior-claim comparison."""
    status, excerpt, receipt = _remote_test_status(record, d6)
    if status == 'TIMEOUT':
        failure = _timeout_repair_receipt(record, d6, receipt)
        if failure is not None:
            return 'FAIL', failure['failure_excerpt'], failure
    return status, excerpt, receipt


def _run_remote_test(store, task_id, executor_task, head, ref, pr, *, hosted=False,
                     local=False, host=None):
    """Run one remote test through the CLI adapter and return its emitted result.

    #3560 slice S2 (R5): a local attempt has no CLI option; it calls
    remote_test.run_remote_test with local=True, which admits it exactly as
    the CLI path does and runs it through selfdev_local_check only.

    #3920: ``host`` is the PM's explicit EC2 host name, passed as the CLI
    ``--host`` value; None uses the configured default host.
    """
    if local:
        value = remote_test.run_remote_test(
            task_id, executor_task=executor_task, sha=head, ref=ref, modules=[],
            pr=pr, store=store, local=True,
            **({} if host is None else {'host': host}))
        return value if type(value) is dict else {}
    args_kwargs =dict(task_id=task_id, executor_task=executor_task, sha=head,
                       ref=ref, module=[], pr=pr)
    if hosted:
        args_kwargs['hosted'] = True
    if host is not None:
        args_kwargs['host'] = host
    args = Namespace(**args_kwargs)
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        value = task_submission_cli.run_task_remote_test(args, store=store)
    try:
        return json.loads(captured.getvalue().strip())
    except (TypeError, ValueError):
        return value if type(value) is dict else {}


TEST_REPAIR_NO_CHANGE_STOP = 'TEST_REPAIR_NO_CHANGE_STOP'


def _remote_fail_action(related, result_head):
    """Return the repair action for an exact-head test failure.

    #3268: a test repair (an '-ec2' or legacy EC2 claim) whose run ended
    BLOCKED with no change is not retried automatically. A review-family
    BLOCKED claim keeps the existing REPAIR_RETRY rule; the review repair path
    is decided in decide().
    """
    repairs = related.get('repair_claims', []) if type(related) is dict else []
    current_repair = next((item for item in reversed(repairs)
                           if type(item) is dict and item.get('head_sha') == result_head), None)
    if current_repair is not None and current_repair.get('state') == 'DISPATCHED':
        state = current_repair.get('repair_state')
        if state == 'START_FAILED':
            return 'DEVELOPER_START_FAILED'
        if state == 'BLOCKED':
            # A review repair claim carries a verdict comment id; a test claim
            # (new or legacy) carries none.
            if (review_repair.ec2_claim_kind(current_repair) is None and
                    current_repair.get('comment_id') is not None):
                return 'REPAIR_RETRY'
            return TEST_REPAIR_NO_CHANGE_STOP
        if state in ('UNAVAILABLE', 'OUTPUT_REJECTED'):
            return 'REPAIR_RETRY'
        if state == 'RECOVERABLE_DIRECT':
            return 'REPAIR_REVIEW'
        if state in ('RUNNING', 'PENDING'):
            return 'WAITING_REPAIR'
        if state == 'UNKNOWN':
            # #2325: a launched run that provably ended with no change is retried.
            return ('REPAIR_RETRY' if _unknown_retry_allowed(current_repair)
                    else 'REPAIR_OUTCOME_UNKNOWN')
        if state == 'RECORD_UNAVAILABLE':
            return 'DEVELOPER_ATTENTION'
        if state == 'RESPONDED':
            return 'PUBLISH'
    return 'REPAIR_REVIEW'


def _start_failed_repair(related, head):
    """Name the repair Task of the DISPATCHED start-failed claim at head, or None.

    #2188 step DEVELOPER_START_FAILED: the PM runs `task retry-start` on this
    Task or chooses another route. Nothing here retries or writes.
    """
    repairs = related.get('repair_claims', []) if type(related) is dict else []
    if type(repairs) is not list:
        return None
    current = next((item for item in reversed(repairs)
                    if type(item) is dict and item.get('head_sha') == head), None)
    if (type(current) is not dict or current.get('state') != 'DISPATCHED' or
            current.get('repair_state') != 'START_FAILED'):
        return None
    repair_task = current.get('repair_task_id')
    if type(repair_task) is not str or re.fullmatch(r'[0-9a-f]{32}', repair_task) is None:
        return None
    return {'repair_task_id': repair_task}


def _start_failed_next(result):
    """#3495 B3: name the next PM command for a DEVELOPER_START_FAILED stop."""
    repair_task = result.get('repair_task_id') if type(result) is dict else None
    if type(repair_task) is str and re.fullmatch(r'[0-9a-f]{32}', repair_task):
        return f'llmtool task retry-start {repair_task}'
    return 'llmtool task retry-start'


def _agy_blocked_run_ended(developer):
    """#3190: True only for an AGY BLOCKED answer whose run ended and cleaned up.

    task_submission_cli's AGY direct run records state BLOCKED with error code
    AGY_BLOCKED only after the run returned with no change and a final reply
    that starts with BLOCKED. The run is known to have ended only when its
    recorded execution cleanup is CONFIRMED; a missing or unconfirmed cleanup
    stays an unknown outcome. Such an answer counts as a no-change result like
    Claude's CLAUDE_NO_CHANGES.
    """
    if (type(developer) is not dict or developer.get('state') != 'BLOCKED' or
            developer.get('error_code') != 'AGY_BLOCKED'):
        return False
    execution = developer.get('execution')
    return type(execution) is dict and execution.get('cleanup_status') == 'CONFIRMED'


_D6_UNSET = object()


def _d6_clean_at_head(head, d6, record):
    """True when d6 (or the live D6 read from record) is clean at head."""
    if d6 is _D6_UNSET:
        # The record-only read must still check the live D6, never trust the
        # record's own fields alone.
        completion = record.get('completion') if type(record) is dict else None
        executor_task = (completion.get('executor_task_id')
                         if type(completion) is dict else None)
        if type(executor_task) is not str:
            return False
        try:
            d6 = _d6_snapshot(record, executor_task)
        except Exception:
            return False
    if type(d6) is not dict:
        return False
    return (d6.get('dirty') is False and d6.get('state') != 'DIRTY' and
            d6.get('result_head') == head and d6.get('recorded_result_head') == head)


def _agy_exit_nonzero_run_ended(developer, d6=_D6_UNSET, record=None):
    """#3794: True only for an AGY non-zero exit whose run ended and left nothing.

    task_submission_cli records state BLOCKED with error code AGY_EXIT_NONZERO
    when the AGY route refuses after its process exited non-zero. With a
    recorded non-zero process exit code, a confirmed cleanup, no committed
    artifact and no recorded partial work, the run is a no-change result like
    AGY_BLOCKED (#3190), so it may be retried. The working tree must also be
    clean at the run's claim head (the recorded source head), with both the
    observed and recorded result heads on that head; otherwise the outcome
    stays unknown. When the caller supplies no snapshot, the record's own
    completion evidence is read for the live D6. A missing snapshot, a missing,
    zero or unconfirmed exit code or cleanup, another route, a committed result
    or any recorded leftover edit is never this outcome.
    """
    if (type(developer) is not dict or developer.get('provider_profile') != 'agy' or
            developer.get('state') != 'BLOCKED' or
            developer.get('error_code') != 'AGY_EXIT_NONZERO'):
        return False
    execution = developer.get('execution')
    if (type(execution) is not dict or
            execution.get('cleanup_status') != 'CONFIRMED'):
        return False
    exit_code = execution.get('process_exit_code')
    if type(exit_code) is not int or exit_code == 0:
        # The rule is for a recorded non-zero exit; a missing or zero code is a
        # different outcome and keeps its former UNKNOWN state.
        return False
    if developer.get('artifact') is not None or developer.get('artifact_sha256') is not None:
        return False
    if (developer.get('changed_files') not in (None, []) or
            developer.get('progress') is not None or
            developer.get('partial_work') is not None):
        return False
    head = developer.get('source_sha')
    if type(head) is not str or re.fullmatch(r'[0-9a-f]{40}', head) is None:
        return False
    return _d6_clean_at_head(head, d6, record)


# Only recorded refusals known to precede application to D6 qualify for
# retry. New remote failure codes need an explicit decision here (#4164).
_CLAUDE_COLLECTION_REFUSALS = frozenset({
    'COLLECT_FAILED', 'ENTRY_LIMIT', 'FILE_LIMIT', 'TOTAL_LIMIT',
    'REMOTE_RESULT_INVALID',
    'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS',
    'REMOTE_RESULT_PATH_ABSOLUTE',
    'REMOTE_RESULT_PATH_PARENT_STEP',
    'REMOTE_RESULT_PATH_MALFORMED',
    'REMOTE_RESULT_PATH_GIT_METADATA',
    'REMOTE_RESULT_KIND_REFUSED',
    'REMOTE_RESULT_FILE_TOO_LARGE',
    'REMOTE_RESULT_TOTAL_TOO_LARGE',
    'REMOTE_RESULT_TOO_MANY_ENTRIES',
    'REMOTE_RESULT_DUPLICATE_PATH',
})


def _claude_collection_refused(developer, d6, record):
    """A refusal before applying the remote files can leave a retryable clean D6."""
    if (type(developer) is not dict or developer.get('provider_profile') != 'claude' or
            developer.get('state') != 'BLOCKED'):
        return False
    code = developer.get('error_code')
    if type(code) is not str or code not in _CLAUDE_COLLECTION_REFUSALS:
        return False
    execution = developer.get('execution')
    head = developer.get('source_sha')
    return (type(execution) is dict and execution.get('status') == 'BLOCKED' and
            execution.get('cleanup_status') == 'CONFIRMED' and
            developer.get('artifact') is None and developer.get('artifact_sha256') is None and
            developer.get('changed_files') in (None, []) and
            developer.get('progress') is None and developer.get('partial_work') is None and
            type(head) is str and re.fullmatch(r'[0-9a-f]{40}', head) is not None and
            _d6_clean_at_head(head, d6, record))


def _claude_quota_partial_run_ended(developer, d6=_D6_UNSET, record=None):
    """#3828: True only for a Claude quota stop after partial work with a clean D6.

    When a Claude Developer run hits CLAUDE_QUOTA_EXHAUSTED after changing
    files, it records state BLOCKED with error_code CLAUDE_QUOTA_EXHAUSTED,
    no artifact, execution status BLOCKED with cleanup CONFIRMED, and
    progress with state QUOTA_EXHAUSTED and non-empty changed_files. Unlike
    a no-change quota stop (which passes start_failure.retry_checks), this
    run did work and cannot use task retry-start. Once the live D6 is clean
    at the run's claim head (source_sha, with both observed and recorded
    result heads on that head), it derives BLOCKED so advance offers
    REPAIR_RETRY and the manual review repair retry admits it. A dirty or
    moved D6, missing or unconfirmed cleanup, a committed result, a no-change
    quota stop, or another route keeps its former outcome.
    """
    if (type(developer) is not dict or developer.get('provider_profile') != 'claude' or
            developer.get('state') != 'BLOCKED' or
            developer.get('error_code') != 'CLAUDE_QUOTA_EXHAUSTED'):
        return False
    if developer.get('artifact') is not None or developer.get('artifact_sha256') is not None:
        return False
    execution = developer.get('execution')
    if (type(execution) is not dict or
            execution.get('status') != 'BLOCKED' or
            execution.get('cleanup_status') != 'CONFIRMED'):
        return False
    head = developer.get('source_sha')
    if type(head) is not str or re.fullmatch(r'[0-9a-f]{40}', head) is None:
        return False
    progress = developer.get('progress')
    if (type(progress) is not dict or
            progress.get('state') != 'QUOTA_EXHAUSTED' or
            progress.get('head_sha') != head):
        return False
    changed = progress.get('changed_files')
    if (type(changed) is not list or not changed or
            any(type(path) is not str or not path for path in changed)):
        return False
    return _d6_clean_at_head(head, d6, record)


def _agy_quota_retry_pending(record, developer):
    """#3887: True for an AGY no-change quota retry still waiting for its run.

    A retry of the AGY no-change quota stop builds a fresh DEVELOPER_PENDING
    assignment under the same PM_RESPONDED repair Task. That pending shape would
    otherwise derive RECOVERABLE_DIRECT (an AGY pending record is a direct
    reassignment candidate), so advance would start another repair instead of
    waiting for the retried run. The failed stop is named by the pending
    record's own unchanged quota evidence, by the start_failures entry the
    retry wrote, or, when that archive is full, by the durable ALLOWED
    account-side START_RETRY audit entry naming this assignment (#3887 F2).
    Nothing else is a retry pending.
    """
    if not (type(record) is dict and record.get('state') == 'PM_RESPONDED' and
            type(developer) is dict and
            developer.get('provider_profile') == 'agy' and
            developer.get('state') == 'DEVELOPER_PENDING'):
        return False
    # A pending record that still holds the stopped run's quota evidence is
    # judged as the BLOCKED run it records; a committed result or an
    # unconfirmed cleanup is not that stop.
    execution = developer.get('execution')
    if (developer.get('error_code') == start_failure.QUOTA_STOP_CODES['agy'] and
            developer.get('artifact') is None and
            developer.get('artifact_sha256') is None and
            type(execution) is dict and
            execution.get('cleanup_status') == 'CONFIRMED' and
            start_failure.quota_stop_no_change(dict(developer, state='BLOCKED'))):
        return True
    assignment = developer.get('assignment_id')
    entries = record.get('start_failures')
    if type(entries) is list and any(
            type(entry) is dict and
            (assignment is None or entry.get('retry_assignment_id') == assignment) and
            start_failure.quota_stop_no_change(entry.get('failed_developer'))
            for entry in entries):
        return True
    # #3887 F2: once start_failures is full the retry appends no entry, so the
    # rebuilt pending assignment carries neither quota evidence nor an archive
    # entry. Its durable ALLOWED account-side START_RETRY audit entry names the
    # new assignment, so that is the same proof and advance still waits for it.
    if type(assignment) is not str:
        return False
    source_sha = developer.get('source_sha')
    audit = record.get('dispatch_audit')
    return type(audit) is list and any(
        type(item) is dict and
        item.get('action') == 'START_RETRY' and
        item.get('decision') == 'ALLOWED' and
        item.get('reason_code') == start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE and
        item.get('worker_key') == 'agy' and
        item.get('assignment_id') == assignment and
        item.get('source_sha') == source_sha
        for item in audit)


def _agy_quota_no_change_run_ended(developer, d6=_D6_UNSET, record=None):
    """#3887: True only for an AGY quota stop before any change with a clean D6.

    An AGY repair stopped by quota exhaustion before it changed anything is the
    no-change quota stop start_failure.agy_retry_checks retries for task
    retry-start: BLOCKED with AGY_QUOTA_EXHAUSTED and the complete retry
    evidence that helper requires (the no-change quota progress, no result,
    usage or top-level changed_files, a confirmed cleanup, and Task check 5:
    still waiting for the executor, no result head and nothing later started),
    with no artifact. The live D6 must also be clean at the run's claim head
    (source_sha, with both observed and recorded result heads on that head). It
    then derives BLOCKED, so the shared repair readers see the retryable stop
    instead of UNKNOWN. The record must be readable and hold this Developer, so
    the Task-level evidence is judged on the same record. A missing or
    unconfirmed cleanup, a changed file, a non-null usage, a non-empty
    top-level changed_files, a later started run, a moved head, a dirty or
    moved D6, a committed result or another route keeps its former outcome.
    """
    if (type(developer) is not dict or developer.get('provider_profile') != 'agy' or
            developer.get('state') != 'BLOCKED' or
            developer.get('error_code') != 'AGY_QUOTA_EXHAUSTED'):
        return False
    # #3887 F1: the full task retry-start evidence, including Task check 5, on a
    # readable record holding this Developer. A record retry-start refuses must
    # not derive BLOCKED (or START_FAILED in advance), so a later started run
    # keeps both readers' former UNKNOWN outcome.
    if (type(record) is not dict or record.get('developer') != developer or
            not start_failure.agy_retry_checks(record).start_failure):
        return False
    head = developer.get('source_sha')
    if type(head) is not str or re.fullmatch(r'[0-9a-f]{40}', head) is None:
        return False
    return _d6_clean_at_head(head, d6, record)


def _empty_direct_diff(developer):
    """#2974: True when a Developer's recorded diff is empty (the one definition).

    Used by derive_repair_state (a repair answer), _repair_has_result and the
    continuation result refusal (#3490), so no second definition of an empty
    change exists.
    """
    return (type(developer) is dict and
            developer.get('artifact_format') == 'unified_diff' and
            developer.get('artifact') == '')


_START_FAILURE_ROUTE_CHECKS = {
    'claude': ('BLOCKED', start_failure.record_checks),
    'agy': ('BLOCKED', start_failure.agy_record_checks),
    'gw-agent': ('DEVELOPER_UNAVAILABLE', start_failure.gw_agent_record_checks),
}


def derive_repair_state(repair_record, *, d6=_D6_UNSET):
    """Normalize a repair Task record into the state used by the advance loop.

    START_FAILED (#2188 section 2 checks 1-5, record only; #3495 B3): the
    Claude, AGY or gw-agent delegate stopped before its provider process
    started under that route's own classification. The PM decides whether to
    run `task retry-start`; advance never retries it and never spends a repair
    on it.

    #3794: an AGY non-zero exit with a confirmed cleanup and no committed
    result is a no-change answer only when the live D6 is clean at its claim
    head, so it derives BLOCKED and the existing manual retry admits it. #3887:
    an AGY quota stop before any change, with a confirmed cleanup and the
    complete retry evidence (no-change quota progress, no result, usage or
    top-level changed_files), derives BLOCKED the same way while its repair
    Task is still PM_RESPONDED, so task retry-start may retry it after the quota
    recovers. A retried AGY no-change quota stop then derives PENDING, so
    advance waits for the retried run instead of opening another repair. When
    d6 is not given, the record's own completion evidence is read for that live
    snapshot; without a readable clean snapshot the outcome stays UNKNOWN. Any
    other outcome keeps its former state.

    #4378: an abandoned repair Task (``abandonment`` is not None) whose
    record would otherwise read PENDING or RUNNING (including an AGY quota
    retry pending) derives UNAVAILABLE, so advance takes its retry step
    instead of waiting forever. Any outcome the record already shows (BLOCKED,
    START_FAILED, RECOVERABLE_DIRECT, RESPONDED, OUTPUT_REJECTED, UNAVAILABLE,
    UNKNOWN) keeps its present reading even when abandoned.
    """
    if type(repair_record) is not dict:
        return 'UNKNOWN'
    abandoned = repair_record.get('abandonment') is not None
    developer = repair_record.get('developer')
    state = developer.get('state') if type(developer) is dict else None
    # #3887: a retried AGY no-change quota stop waits for its new run; it is
    # not a direct reassignment candidate (both are a pending AGY record).
    if _agy_quota_retry_pending(repair_record, developer):
        return 'UNAVAILABLE' if abandoned else 'PENDING'
    # This failure updates only the developer field, so check it before the
    # top-level state, which may still read PM_PENDING.
    if state == 'BLOCKED' and developer.get('error_code') == 'CLAUDE_NO_CHANGES':
        return 'BLOCKED'
    if _claude_collection_refused(developer, d6, repair_record):
        return 'BLOCKED'
    if _agy_blocked_run_ended(developer):
        return 'BLOCKED'
    if _agy_exit_nonzero_run_ended(developer, d6, repair_record):
        return 'BLOCKED'
    if (repair_record.get('state') == 'PM_RESPONDED' and
            _agy_quota_no_change_run_ended(developer, d6, repair_record)):
        return 'BLOCKED'
    if _claude_quota_partial_run_ended(developer, d6, repair_record):
        return 'BLOCKED'
    profile = developer.get('provider_profile') if type(developer) is dict else None
    route_check = _START_FAILURE_ROUTE_CHECKS.get(profile)
    if route_check is not None:
        expected_state, checks_fn = route_check
        if state == expected_state and checks_fn(repair_record).start_failure:
            return 'START_FAILED'
    from . import direct_reassignment
    if direct_reassignment.replacement_candidate(developer):
        return 'RECOVERABLE_DIRECT'
    if state == 'DEVELOPER_PENDING' or repair_record.get('state') == 'PM_PENDING':
        return 'UNAVAILABLE' if abandoned else 'PENDING'
    if state == 'DEVELOPER_DISPATCHING':
        return 'UNAVAILABLE' if abandoned else 'RUNNING'
    if state == 'DEVELOPER_UNAVAILABLE':
        return 'UNAVAILABLE'
    if state == 'DEVELOPER_OUTPUT_REJECTED':
        return 'OUTPUT_REJECTED'
    if state == 'DEVELOPER_RESPONDED':
        # #2974: a direct-route answer whose recorded diff is empty changed
        # nothing (for example a SPEC_MISMATCH answer). Publishing it re-reviews
        # the same head forever, so it is a no-change answer like Claude's.
        if _empty_direct_diff(developer):
            return 'BLOCKED'
        return 'RESPONDED'
    if state == 'DEVELOPER_OUTCOME_UNKNOWN':
        execution = developer.get('execution') if type(developer) is dict else None
        if (developer.get('error_code') == 'CODEX_BLOCKED' or
                (type(execution) is dict and execution.get('status') == 'BLOCKED')):
            return 'BLOCKED'
        return 'UNKNOWN'
    return 'UNKNOWN'


def derive_advance_repair_state(repair_record, *, d6=_D6_UNSET):
    """Advance's reading of a repair Task: retry-start runs stop like a start failure.

    #3258: `task retry-start` also admits a no-change quota stop and a status
    failure that proves the run did no work (start_failure.retry_checks). Such
    a repair is retryable by the same command as a start failure, so advance
    stops at DEVELOPER_START_FAILED for it too. Every other caller keeps the
    narrower derive_repair_state reading, which still admits only a start
    failure (start_failure.record_checks).

    #3794: d6 is advance's live D6 snapshot, so the AGY non-zero exit retry
    needs a clean working tree at the claim head. #3887: an AGY no-change
    quota stop is retryable by the same command as a start failure, so advance
    reads it the same way, but only when its live D6 is clean at the claim head
    (retry-start check 6). A dirty or moved D6 keeps the former UNKNOWN reading.
    """
    if type(repair_record) is dict:
        developer = repair_record.get('developer')
        if type(developer) is dict and developer.get('provider_profile') == 'agy':
            retryable = start_failure.agy_retry_checks(repair_record).start_failure
            if developer.get('error_code') == start_failure.QUOTA_STOP_CODES['agy']:
                # #3887 F1: only the complete no-change quota stop with a clean
                # D6 at its claim head is retry-start's stop. Without that clean
                # snapshot the record keeps its prior outcome.
                if retryable and _agy_quota_no_change_run_ended(
                        developer, d6, repair_record):
                    return 'START_FAILED'
            elif retryable:
                return 'START_FAILED'
        elif start_failure.retry_checks(repair_record).start_failure:
            return 'START_FAILED'
    return derive_repair_state(repair_record, d6=d6)


def unknown_repair_reason(repair_record, claim, d6, pr):
    """#2325: why a launched repair with an unknown outcome may not be retried.

    Returns None only when every fact shows the run ended and left nothing
    behind: the repair Developer state is DEVELOPER_OUTCOME_UNKNOWN, its
    execution cleanup is CONFIRMED, the D6 is clean and both its observed and
    recorded result heads are the claim head, and the PR head (when known) is
    the claim head. Anything else returns the fixed reason code, and the claim
    stays REPAIR_OUTCOME_UNKNOWN. A repair Task that never reached a Developer
    is never retried here (#2492 item 1 = B; its recovery is separate).
    """
    developer = repair_record.get('developer') if type(repair_record) is dict else None
    if type(developer) is not dict or developer.get('state') != 'DEVELOPER_OUTCOME_UNKNOWN':
        return 'REPAIR_NOT_LAUNCHED_OR_STATE_CHANGED'
    execution = developer.get('execution')
    if type(execution) is not dict or execution.get('cleanup_status') != 'CONFIRMED':
        return 'REPAIR_CLEANUP_NOT_CONFIRMED'
    head = claim.get('head_sha') if type(claim) is dict else None
    if (type(head) is not str or type(d6) is not dict or d6.get('dirty') is not False or
            d6.get('result_head') != head or d6.get('recorded_result_head') != head):
        return 'REPAIR_D6_DIRTY_OR_MOVED'
    if pr is not None:
        pr_head = pr.get('head') if type(pr) is dict else None
        if type(pr_head) is not dict or pr_head.get('sha') != head:
            return 'REPAIR_PR_HEAD_MOVED'
    return None


def _unknown_retry_allowed(claim):
    """True only when the related claim carries a checked None unknown_reason."""
    return (type(claim) is dict and 'unknown_reason' in claim and
            claim['unknown_reason'] is None)


def _unknown_repair_detail(related, head):
    """#2325: the reason and the next PM command for a REPAIR_OUTCOME_UNKNOWN stop."""
    repairs = related.get('repair_claims', []) if type(related) is dict else []
    current = next((item for item in reversed(repairs if type(repairs) is list else [])
                    if type(item) is dict and item.get('head_sha') == head), None)
    if (type(current) is not dict or current.get('state') != 'DISPATCHED' or
            current.get('repair_state') != 'UNKNOWN'):
        return None
    reason = current.get('unknown_reason') or 'REPAIR_OUTCOME_CHECK_FAILED'
    repair_task = current.get('repair_task_id')
    if type(repair_task) is not str or re.fullmatch(r'[0-9a-f]{32}', repair_task) is None:
        return {'reason': reason}
    return {'reason': reason, 'repair_task_id': repair_task,
            'next_command': f'llmtool task brief {repair_task}'}


def _pr_open_for_head(pr, number, head):
    """Return True only when pr is an open, unmerged PR for number at head."""
    pr_head = pr.get('head') if type(pr) is dict else None
    return (type(pr_head) is dict and pr_head.get('sha') == head and
            pr.get('number') == number and
            pr.get('state') == 'open' and pr.get('merged') is False)


# GitHub's pull request files statuses; a rename or copy must also name its old
# path, or the file list cannot prove every changed path is documentation.
_PR_FILE_STATUSES = frozenset(('added', 'removed', 'modified', 'renamed',
                               'copied', 'changed', 'unchanged'))
_PR_RENAME_STATUSES = frozenset(('renamed', 'copied'))


# #2491: an exact-head PR file list that cannot be read cannot show which test
# modules the PR adds or changes. The pre-review EC2 gate fails closed with this
# code; remote-test admission instead falls back to the declared modules.
PR_CHANGED_TESTS_UNAVAILABLE = 'PR_CHANGED_TESTS_UNAVAILABLE'
# #2793: admission now derives changed test modules from the project
# TestProfile. The existing lowercase module-stem constraint stays on top.
_PR_TEST_MODULE_STEM = re.compile(r'test_[a-z0-9_]{1,80}\Z')
# Retained for existing importers that still need the historical extractor.
_PR_TEST_MODULE_PATH = re.compile(
    r'tools/llmtool/tests/(test_[a-z0-9_]{1,80})\.py\Z')
_PROFILE_UNSET = object()


def _admission_test_profile(profile=_PROFILE_UNSET):
    """Return the validated TestProfile for admission, or None.

    An omitted profile resolves the live project provider
    ``test_profile.default_profile``, so a provider substitution is honoured.
    A missing provider, or any failure to resolve or validate its result,
    returns None, so the caller fails closed with
    PR_CHANGED_TESTS_UNAVAILABLE instead of using hard-coded paths.
    """
    try:
        resolved = (test_profile.default_profile()
                    if profile is _PROFILE_UNSET else profile)
    except Exception:
        return None
    if type(resolved) is not TestProfile:
        return None
    return resolved


def _admission_test_module_stem(profile, path):
    """Return the lowercase module stem of a path the profile calls unittest.

    The first matching entry decides (``TestProfile.kind_for``), as on the
    validation side, so a path owned by an earlier ``script`` entry is never
    admitted through a later ``unittest`` entry. The lowercase stem constraint
    is applied on top, as the remote side always required.
    """
    name = path.rsplit('/', 1)[-1]
    if not name.endswith('.py'):
        return None
    stem = name[:-3]
    if _PR_TEST_MODULE_STEM.fullmatch(stem) is None:
        return None
    return stem if profile.kind_for(path) == 'unittest' else None


# #3662: a pinned set that could not be computed completely.  Advance stops
# with this fixed code and neither runs a partial list nor dispatches review.
PINNED_TESTS_INCOMPLETE = pinned_tests.INCOMPLETE
# The whole pinned search for one head.  It reads local Git objects only, so
# the bound exists to end a hung process, not to judge a busy machine.  Measured
# on this repository (862 test modules, load 7): about 6 s after the batch read;
# the 15 s read-scope bound it used before was reached on every such Task.
PINNED_SEARCH_MAX_SECONDS = 300.0


def _pinned_test_modules_for_repo(root, base, head, *, profile=_PROFILE_UNSET):
    """Return (pinned test module stems, None) or (None, PINNED_TESTS_INCOMPLETE).

    The reader is the local repository at root.  It reads the changed paths and
    both revisions with read-only git commands under one deadline
    (PINNED_SEARCH_MAX_SECONDS).  A named revision whose commit is unavailable,
    a production module that cannot be parsed or an unfinished search is
    incomplete, never a shortened list.  No comparison is possible when the
    base is absent or equals the head, or when root names no repository content:
    that set is complete and empty.
    """
    if (type(base) is not str or _HEX40.fullmatch(base) is None or
            type(head) is not str or _HEX40.fullmatch(head) is None or base == head):
        return (), None
    if (type(root) is not str or not root or not os.path.isdir(root) or
            not os.path.exists(os.path.join(root, '.git'))):
        # No repository content is available, so there is no revision pair to
        # compare.  A real D6 always has its repository root; a stub without one
        # is the historical "nothing to compare" case.
        return (), None
    resolved = _admission_test_profile(profile)
    if resolved is None:
        return None, PINNED_TESTS_INCOMPLETE
    deadline = time.monotonic() + PINNED_SEARCH_MAX_SECONDS

    def commit_present(revision):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        result = subprocess.run(
            ['git', '-C', root, 'cat-file', '-e', f'{revision}^{{commit}}'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, check=False,
            timeout=min(remaining, read_scope_advice.PRECISE_CALL_TIMEOUT_SECONDS))
        return getattr(result, 'returncode', 1) == 0

    try:
        for revision in (base, head):
            if not commit_present(revision):
                # A named revision that is not readable here cannot be compared;
                # the pinned set is unknown, never a complete empty list.
                return None, PINNED_TESTS_INCOMPLETE
    except Exception:
        return None, PINNED_TESTS_INCOMPLETE

    def run(args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        result = subprocess.run(
            ['git', '-C', root, *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
            timeout=min(remaining, read_scope_advice.PRECISE_CALL_TIMEOUT_SECONDS))
        if getattr(result, 'returncode', 1) != 0:
            raise OSError('git read failed')
        return getattr(result, 'stdout', b'') or b''

    def is_ancestor(older, newer):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        result = subprocess.run(
            ['git', '-C', root, '--no-replace-objects', 'merge-base', '--is-ancestor',
             older, newer], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, check=False,
            timeout=min(remaining, read_scope_advice.PRECISE_CALL_TIMEOUT_SECONDS))
        return getattr(result, 'returncode', 1) == 0

    def merged_main():
        """The newest main commit merged into the head, else None.

        A PR brought up to date with main (``task update-branch``) gets a merge
        commit whose second parent is main.  Compared with the registered base,
        the head then also holds every main change since that base, so the
        search pinned the tests of other people's merged work: 833 modules for
        PR #3719, more than one exact-head run can hold.  The Task's own change
        is the head compared with the main it merged, as a pull request shows
        it: every commit the head holds that main does not is still compared,
        including work a split child carries from its parent.  That parent is
        used only when a local main ref already holds it; anything else keeps
        the registered base.
        """
        raw = run(['--no-replace-objects', 'rev-list', '--first-parent', '--merges',
                   f'{base}..{head}'])
        merges = raw.decode('ascii', 'replace').split()
        if not merges:
            return None
        parent = run(['--no-replace-objects', 'rev-parse', '--verify', '--quiet',
                      f'{merges[0]}^2^{{commit}}']).decode('ascii', 'replace').strip()
        if _HEX40.fullmatch(parent) is None or parent == base:
            return None
        for ref in ('refs/remotes/origin/main', 'refs/heads/main'):
            if is_ancestor(parent, ref):
                return parent
        return None

    try:
        compared = merged_main()
    except Exception:
        compared = None
    if compared is not None:
        base = compared

    def changed_paths():
        raw = run(['--no-replace-objects', 'diff', '--name-only', '-z',
                   '--no-renames', base, head])
        return [path for path in raw.decode('utf-8', 'surrogateescape').split('\0')
                if path]

    def list_files(revision):
        raw = run(['--no-replace-objects', 'ls-tree', '-r', '-z', '--name-only',
                   revision])
        return [path for path in raw.decode('utf-8', 'surrogateescape').split('\0')
                if path]

    head_tests = {}
    batch = {'tried': False}

    def load_head_tests():
        # One git process reads every Python file of the head.  One process per
        # file took longer than the whole deadline on a large repository, so
        # every Task that changed a production definition stopped here.  Any
        # doubt about the batch answer leaves the per-file read in charge.
        batch['tried'] = True
        paths = [path for path in list_files(head)
                 if '\n' not in path and path.endswith('.py')]
        remaining = deadline - time.monotonic()
        if not paths or remaining <= 0:
            return
        request = ''.join(f'{head}:{path}\n' for path in paths)
        result = subprocess.run(
            ['git', '-C', root, '--no-replace-objects', 'cat-file', '--batch'],
            input=request.encode('utf-8', 'surrogateescape'),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
            timeout=remaining)
        data = getattr(result, 'stdout', None)
        if getattr(result, 'returncode', 1) != 0 or type(data) is not bytes:
            return
        loaded, position = {}, 0
        for path in paths:
            end = data.find(b'\n', position)
            if end < 0:
                return
            header = data[position:end].split(b' ')
            if len(header) != 3 or header[1] != b'blob' or not header[2].isdigit():
                return
            start, size = end + 1, int(header[2])
            if data[start + size:start + size + 1] != b'\n':
                return
            loaded[path] = data[start:start + size]
            position = start + size + 1
        if position == len(data):
            head_tests.update(loaded)

    def read(revision, path):
        if revision == head and not batch['tried'] and path.endswith('.py'):
            try:
                load_head_tests()
            except Exception:
                pass
        if revision == head and path in head_tests:
            try:
                return head_tests[path].decode('utf-8')
            except UnicodeDecodeError:
                raise OSError('source is not UTF-8') from None
        spec = f'{revision}:{path}'
        try:
            raw = run(['--no-replace-objects', 'show', spec])
        except Exception:
            if time.monotonic() >= deadline:
                raise
            present = subprocess.run(
                ['git', '-C', root, 'cat-file', '-e', spec],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=False, timeout=10)
            if getattr(present, 'returncode', 1) != 0:
                return None
            raise
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            raise OSError('source is not UTF-8') from None

    def is_test_path(path):
        return resolved.kind_for(path) is not None

    def test_module(path):
        return _admission_test_module_stem(resolved, path)

    try:
        changed = changed_paths()
    except Exception:
        return None, PINNED_TESTS_INCOMPLETE
    return pinned_tests.pinned_test_modules(
        base=base, head=head, changed_paths=changed, list_files=list_files,
        read=read, test_module=test_module, is_test_path=is_test_path,
        deadline=deadline)


def _pinned_test_modules(d6, *, profile=_PROFILE_UNSET):
    """Return (pinned stems, None) or (None, PINNED_TESTS_INCOMPLETE) for a D6."""
    if type(d6) is not dict:
        return (), None
    base, head = d6.get('base_sha'), d6.get('result_head')
    if (type(base) is not str or _HEX40.fullmatch(base) is None or
            type(head) is not str or _HEX40.fullmatch(head) is None or base == head):
        # No revision pair to compare: the pinned set is complete and empty.
        return (), None
    return _pinned_test_modules_for_repo(d6.get('root'), base, head, profile=profile)


def _extra_test_modules(pr_changed, pinned):
    """#3662: the PR-changed and pinned test modules as one sorted extra set."""
    return tuple(sorted(set(pr_changed or ()) | set(pinned or ())))


def _pr_changed_test_modules(number, head, github_get, pr, profile=_PROFILE_UNSET):
    """Return (test module stems, None) the PR adds or changes at this exact head.

    The PR snapshot must name this open, unmerged PR at ``head``; its complete
    file list is read with the same fail-closed page reader as the #2473
    docs-only gate. A PR snapshot that omits ``changed_files`` still relies on
    that bounded reader. A removed module is not runnable at the head and is
    left out. Test paths come from the ``unittest`` entries of the project
    TestProfile (``profile`` may inject one), with the existing lowercase
    module-stem constraint applied on top. A profile that cannot be resolved
    or validated returns (None, PR_CHANGED_TESTS_UNAVAILABLE) and never falls
    back to hard-coded paths. Missing, unreadable or inconsistent PR data also
    returns (None, PR_CHANGED_TESTS_UNAVAILABLE), so the caller fails closed.
    """
    resolved = _admission_test_profile(profile)
    if resolved is None:
        return None, PR_CHANGED_TESTS_UNAVAILABLE
    if (type(pr) is not dict or type(number) is not int or pr.get('number') != number or
            type(pr.get('head')) is not dict or pr['head'].get('sha') != head or
            pr.get('state') not in (None, 'open') or pr.get('merged') is True):
        return None, PR_CHANGED_TESTS_UNAVAILABLE
    count = pr.get('changed_files')
    if count is not None and (type(count) is not int or isinstance(count, bool) or count < 0):
        return None, PR_CHANGED_TESTS_UNAVAILABLE
    try:
        files, files_code = _pr_files(number, github_get)
    except Exception:
        return None, PR_CHANGED_TESTS_UNAVAILABLE
    if (files_code is not None or type(files) is not list or
            (count is not None and count != len(files))):
        return None, PR_CHANGED_TESTS_UNAVAILABLE
    modules = set()
    for item in files:
        if type(item) is not dict:
            return None, PR_CHANGED_TESTS_UNAVAILABLE
        path, status = item.get('filename'), item.get('status')
        if type(path) is not str or not path:
            return None, PR_CHANGED_TESTS_UNAVAILABLE
        try:
            stem = _admission_test_module_stem(resolved, path)
        except Exception:
            return None, PR_CHANGED_TESTS_UNAVAILABLE
        if stem is None:
            continue
        if status == 'removed':
            continue
        if type(status) is not str or status not in _PR_FILE_STATUSES:
            return None, PR_CHANGED_TESTS_UNAVAILABLE
        modules.add(stem)
    return tuple(sorted(modules)), None


def _pr_docs_only(number, head, github_get):
    """#2473: True only when GitHub proves every changed path of the PR is documentation.

    The complete file list is read for this PR number, both paths of every
    rename are classified with the CI path classifier, the list must match the
    PR's own file count, and the PR must be open and unmerged at the exact head
    both before and after the read. Any doubt returns False, which keeps the EC2
    decision.
    """
    try:
        if type(number) is not int or type(head) is not str or _HEX40.fullmatch(head) is None:
            return False
        before = github_get(f'pulls/{number}')
        if not _pr_open_for_head(before, number, head):
            return False
        count = before.get('changed_files')
        files, files_code = _pr_files(number, github_get)
        if files_code is not None or type(files) is not list or not files:
            return False
        if type(count) is not int or isinstance(count, bool) or count != len(files):
            return False
        names, seen = [], set()
        for item in files:
            if type(item) is not dict:
                return False
            path, status = item.get('filename'), item.get('status')
            if (type(path) is not str or not path or path in seen or
                    type(status) is not str or status not in _PR_FILE_STATUSES):
                return False
            seen.add(path)
            names.append(path)
            previous = item.get('previous_filename')
            if status in _PR_RENAME_STATUSES and type(previous) is not str:
                return False
            if previous is not None:
                if (type(previous) is not str or not previous or previous in seen):
                    return False
                seen.add(previous)
                names.append(previous)
        if any('\0' in name for name in names):
            return False
        classify = _ci_path_classes().classify_path
        if any(classify(name) != 'docs' for name in names):
            return False
        after = github_get(f'pulls/{number}')
        if not _pr_open_for_head(after, number, head):
            return False
        after_count = after.get('changed_files')
        return (type(after_count) is int and not isinstance(after_count, bool) and
                after_count == len(files))
    except Exception:
        return False


# #2473: steps the pre-review EC2 record can produce; a docs-only PR re-decides them.
_EC2_DERIVED_STEPS = frozenset((
    'RUN_REMOTE_TEST', 'REPAIR_REVIEW', 'NEEDS_ATTENTION', 'WAITING_OWNER',
    'WAITING_REPAIR', 'REPAIR_RETRY', 'DEVELOPER_START_FAILED',
    'REPAIR_OUTCOME_UNKNOWN', TEST_REPAIR_NO_CHANGE_STOP))


def _remote_test_waiting_result(task_id, number, d6, remote_status, *, backend=None,
                                attempt_backend=None):
    """Codes and result for a repeated timeout, unreachable or hosted-unavailable wait.

    backend is the selected backend (EC2 when None). attempt_backend names the
    backend that ran the attempts the wait is about (EC2 when None); #3560
    slice S1 (R3) puts it in the owner notice and the result whenever
    _names_attempt_backend says so.
    """
    if remote_status == 'UNREACHABLE':
        reason = 'REMOTE_TEST_UNREACHABLE'
    elif remote_status == _HOSTED_UNAVAILABLE_STATUS:
        reason = REMOTE_TEST_HOSTED_UNAVAILABLE
    elif remote_status in _HOSTED_REFUSAL_CODES:
        reason = remote_status
    else:
        reason = 'REMOTE_TEST_TIMEOUT'
    selected = selfdev_test_backend.DEFAULT_BACKEND if backend is None else backend
    ran_on = (selfdev_test_backend.BACKEND_SSH if attempt_backend is None
              else attempt_backend)
    head = d6.get('result_head') if type(d6) is dict else None
    owner_notice = {'task_id': task_id, 'pr': number, 'head': head, 'reason': reason}
    result = {'owner_notice': owner_notice}
    if _names_attempt_backend(selected, ran_on):
        owner_notice['backend'] = ran_on
        result['backend'] = ran_on
    # #3560 slice S2 (R5): only the EC2 selection names a switch; a local
    # selection gets no instruction to switch backends.
    if (remote_status == 'UNREACHABLE' and
            selected == selfdev_test_backend.BACKEND_SSH):
        result['instruction'] = selfdev_test_backend.switch_to_hosted_instruction()
    elif (remote_status == _HOSTED_UNAVAILABLE_STATUS and
            selfdev_test_backend.is_hosted_backend(selected)):
        # No automatic failover: the wait only names the explicit setting change.
        result['instruction'] = selfdev_test_backend.switch_to_ssh_instruction()
    elif (remote_status in _HOSTED_REFUSAL_CODES and
            selfdev_test_backend.is_hosted_backend(selected)):
        result['message'] = _hosted_refusal_message(remote_status)
    return [reason, 'OWNER_NOTICE'], result


def _pre_review_action(record, d6, pr, related, result_head, docs_only=False,
                       extra_modules=()):
    """Return the gate action before a Reviewer may start on this head.

    docs_only (#2473) is set only after _pr_docs_only proved the PR changes
    documentation alone: no EC2 result is required, and the review path's
    exact-head check (docs) gate still runs before any Reviewer is dispatched.
    extra_modules (#2491) are the exact-head test modules the PR adds or
    changes, so a PASS for the declared modules alone cannot dispatch review.
    """
    remote_status, _, status_receipt = ((None, None, None) if docs_only else
                                        _remote_test_status(record, d6, extra_modules))
    if (not docs_only and
            _latest_hosted_refusal_outcome(record, d6) is not None and
            _hosted_refusal_wait(
                record, d6, selfdev_test_backend.read_setting()['backend'],
                remote_status, status_receipt)):
        return 'WAITING_OWNER'
    # #3560 slice S1 (R3): with the hosted backend selected, a run that could
    # not be confirmed as started or stayed pending is rerun once on this
    # commit, then waits like an unreachable EC2 runner. Nothing switches. The
    # latest hosted attempts decide this before an older timeout or unreachable
    # attempt on the same head can ask for another run.
    # The setting is read only once hosted outcomes reached the limit, so the
    # EC2 timeout and unreachable paths read exactly what they read before.
    if (not docs_only and remote_status in ('TIMEOUT', 'UNREACHABLE') and
            _remote_test_hosted_unavailable_count(record, d6) >=
            selfdev_test_backend.HOSTED_UNAVAILABLE_LIMIT and
            _hosted_unavailable_wait(record, d6,
                                     selfdev_test_backend.read_setting()['backend'],
                                     remote_status, status_receipt)):
        return 'WAITING_OWNER'
    # #4139: keep hosted waits ahead of the repeated EC2 module timeout rule.
    if remote_status == 'TIMEOUT':
        if _remote_test_timeout_count(record, d6) == 1:
            return 'RUN_REMOTE_TEST'
        if _timeout_repair_receipt(record, d6, status_receipt) is not None:
            return _remote_fail_action(related, result_head)
        return 'WAITING_OWNER'
    if remote_status == 'UNREACHABLE':
        if _remote_test_unreachable_count(record, d6) == 1:
            return 'RUN_REMOTE_TEST'
        return 'WAITING_OWNER'
    if remote_status == 'SHA_MISMATCH':
        return 'NEEDS_ATTENTION'
    if remote_status == 'NOT_EXECUTED':
        return 'NEEDS_ATTENTION'
    if remote_status == 'FAIL':
        return _remote_fail_action(related, result_head)
    if type(pr) is dict and pr.get('merged') is True:
        # The code is already merged; a Reviewer or EC2 run must never start for it.
        return 'PR_MERGED_NO_REVIEW'
    if not docs_only and remote_status is None:
        setting = selfdev_test_backend.read_setting()
        # #3657: trailing EC2 busy outcomes no longer stop the head; it is run
        # again below like a head with no exact-head result.
        # #3560 slice S1 (R3): the hosted wait with no older attempt on the head.
        if _hosted_unavailable_wait(record, d6, setting['backend'], remote_status,
                                    status_receipt):
            return 'WAITING_OWNER'
    if not docs_only and remote_status not in ('PASS', 'ADMISSION_DENIED'):
        return 'RUN_REMOTE_TEST'
    return 'DISPATCH_REVIEW'


def _claim_review_text(claim):
    """The bound formal review text a completed or comment-held claim stores, or None."""
    for field in ('review_result', 'comment_result'):
        value = claim.get(field) if type(claim) is dict else None
        text = value.get('review_text') if type(value) is dict else None
        if type(text) is str:
            return text
    return None


def _review_fail_step(record, claim, head, event=None):
    """The step a formal FAIL takes: wait on an open dispute, or stop when withdrawn.

    An OPEN dispute on this PR head is waited for, as review_repair refuses the
    repair with REPAIR_DISPUTE_OPEN. That question does not depend on the verdict
    text, so it is answered first and holds even before the text is held, but
    only for a formal FAIL that names its verdict: a stored claim result, a
    completed claim, or an event with a finding count. An event-only FAIL that
    names no finding count keeps REPAIR_REVIEW, so a dispute that cannot be tied
    to the decided verdict changes nothing. A FAIL whose every blocking finding
    a ruling withdrew has nothing to repair, so it takes the no-code-finding
    step, as review_repair refuses REPAIR_NO_BLOCKING_FINDING. Every other FAIL
    keeps REPAIR_REVIEW. Text that cannot be read keeps REPAIR_REVIEW, so the
    repair gate remains the fail-closed authority.
    """
    text = _claim_review_text(claim)
    if type(record) is not dict:
        return 'REPAIR_REVIEW'
    holds_verdict = (type(claim) is dict and
                     (claim.get('state') == 'COMPLETED' or
                      type(claim.get('review_result')) is dict or
                      type(claim.get('comment_result')) is dict or
                      (type(event) is dict and
                       type(event.get('findings_count')) is int)))
    if holds_verdict and review_repair.dispute_open_on(record, claim.get('pr'), head):
        return 'WAITING_DISPUTE'
    if type(text) is not str:
        # Without the verdict text, the FAIL's findings cannot be read, so no
        # withdrawal can be shown. Keep REPAIR_REVIEW so the repair gate remains
        # the fail-closed authority.
        return 'REPAIR_REVIEW'
    if review_result._every_blocking_finding_withdrawn(record, claim, head, text):
        return 'REVIEW_NO_CODE_FINDING'
    return 'REPAIR_REVIEW'


def _events_for_claim(events, claim, head, *, only_claim):
    """Return REVIEWER events that can belong to one claim at head.

    A versioned event belongs only to the claim with the same version. An event
    stored without a version is a legacy first verdict: it is used only for the
    sole version-1 claim at the head, so an older event never stands in for a
    newer claim (#2782).
    """
    version = review_classify.recorded_version(claim)
    selected = []
    for event in events:
        if (type(event) is not dict or event.get('source') != 'REVIEWER' or
                event.get('source_sha') != head):
            continue
        if not review_classify.has_version(event):
            # A versionless event is a legacy first verdict. It can belong only
            # to the sole version-1 claim at the head; for any newer claim it is
            # an older result and must not stand in for it (#2782).
            # A security REVIEWER event is also stored without a version. Since
            # #3801 a security claim no longer counts at the head, so a formal
            # v1 after a security review is the sole claim; the security
            # event is never its verdict.
            if (only_claim and type(version) is int and version == 1 and
                    review_classify.classify_item_kind(event) !=
                    review_classify.KIND_SECURITY):
                selected.append(event)
            continue
        event_version = review_classify.recorded_version(event)
        if (type(event_version) is int and not isinstance(event_version, bool) and
                event_version == version):
            selected.append(event)
    return selected


def decide(record, d6, pr, related, docs_only=False, extra_modules=()):
    """Return the next action name using only supplied snapshots."""
    if type(record) is not dict:
        return 'DEVELOPER_ATTENTION'
    developer = record.get('developer')
    if type(developer) is not dict or developer.get('state') in (
            'DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_UNAVAILABLE',
            'DEVELOPER_OUTPUT_REJECTED'):
        return 'DEVELOPER_ATTENTION'
    if developer.get('state') != 'DEVELOPER_RESPONDED':
        return 'DEVELOPER_ATTENTION'
    if type(d6) is not dict or d6.get('dirty') is True or d6.get('state') == 'DIRTY':
        return 'PUBLISH'
    result_head = d6.get('result_head')
    if (type(result_head) is not str or re.fullmatch(r'[0-9a-f]{40}', result_head) is None or
            d6.get('recorded_result_head') != result_head):
        return 'PUBLISH'
    claims = _non_ruling_claims(record)
    chosen_pr = pr.get('number') if type(pr) is dict else None
    pr_head = pr.get('head') if type(pr) is dict else None
    if (type(chosen_pr) is not int or not 1 <= chosen_pr <= 9999999 or
            type(pr_head) is not dict or pr_head.get('sha') != result_head or
            (pr.get('state') == 'closed' and pr.get('merged') is not True)):
        return 'PUBLISH'
    published = record.get('published_pr')
    if (type(published) is dict and published.get('pr') == chosen_pr and
            published.get('head_sha') != result_head):
        return 'PUBLISH'

    # #3801: a security claim never picks the step (see _is_security_claim).
    matching = [claim for claim in claims if type(claim) is dict and
                not _is_security_claim(claim) and
                claim.get('pr') == chosen_pr and claim.get('head_sha') == result_head]
    if not matching:
        return _pre_review_action(record, d6, pr, related, result_head, docs_only,
                                  extra_modules)
    claim = max(matching, key=lambda item: review_classify.recorded_version(item, 0))
    if claim.get('state') == 'UNKNOWN' and _failure_reason(claim.get('failure_reason')):
        # #2486: advance may re-run the newest stored refusal once even when
        # older claims exist on the head; decide() itself only names the stop.
        if sum(type(item) is dict and item.get('head_sha') == result_head
               for item in claims) > 1:
            return 'REVIEW_UNUSABLE_STOPPED'
        action = _pre_review_action(record, d6, pr, related, result_head, docs_only,
                                    extra_modules)
        return 'REVIEW_REDISPATCH' if action == 'DISPATCH_REVIEW' else action
    if claim.get('state') in ('CLAIMED', 'UNKNOWN'):
        return 'REVIEW_OUTCOME_UNKNOWN'
    events = _events_for_claim(_events(related), claim, result_head,
                               only_claim=len(matching) == 1)
    if claim.get('state') in ('DISPATCHED', 'COMPLETED') and not events:
        return 'RECORD_REVIEW_RESULT'
    if events:
        event = events[-1]
        outcome = event.get('outcome') or event.get('state')
        if review_classify.classify_event_outcome(outcome) == review_classify.WORD_BLOCKED:
            return 'REVIEWER_ATTENTION'
        if review_classify.classify_event_outcome(outcome) == review_classify.WORD_FAIL:
            repairs = (related.get('repair_claims', []) if type(related) is dict else [])
            current_repair = next((item for item in reversed(repairs)
                                   if type(item) is dict and item.get('head_sha') == result_head), None)
            if (current_repair is not None and current_repair.get('state') == 'DISPATCHED' and
                    current_repair.get('repair_state') == 'START_FAILED'):
                return 'DEVELOPER_START_FAILED'
            # A dispute that is OPEN is waited for, and a FAIL whose blocking
            # findings were all withdrawn has nothing to repair: neither may
            # name a retry or REPAIR_REVIEW. The repair gate still refuses them
            # at action.
            if (current_repair is not None and current_repair.get('state') == 'DISPATCHED' and
                    current_repair.get('repair_state') in (
                        'UNAVAILABLE', 'BLOCKED', 'OUTPUT_REJECTED')):
                fail_step = _review_fail_step(record, claim, result_head, event=event)
                return (fail_step if fail_step != 'REPAIR_REVIEW'
                        else 'REPAIR_RETRY')
            if (current_repair is not None and current_repair.get('state') == 'DISPATCHED' and
                    current_repair.get('repair_state') in ('RUNNING', 'PENDING')):
                return 'WAITING_REPAIR'
            if (current_repair is not None and current_repair.get('state') == 'DISPATCHED' and
                    current_repair.get('repair_state') == 'UNKNOWN'):
                # #2325: same rule as the EC2 path.
                fail_step = _review_fail_step(record, claim, result_head, event=event)
                if fail_step != 'REPAIR_REVIEW':
                    return fail_step
                return ('REPAIR_RETRY' if _unknown_retry_allowed(current_repair)
                        else 'REPAIR_OUTCOME_UNKNOWN')
            if (current_repair is not None and current_repair.get('state') == 'DISPATCHED' and
                    current_repair.get('repair_state') == 'RECORD_UNAVAILABLE'):
                return 'DEVELOPER_ATTENTION'
            if (current_repair is not None and current_repair.get('state') == 'DISPATCHED' and
                    current_repair.get('repair_state') == 'RESPONDED'):
                return 'PUBLISH'
            fail_step = _review_fail_step(record, claim, result_head, event=event)
            if fail_step != 'REPAIR_REVIEW':
                return fail_step
            # Only a COMPLETED claim's outcome carries a count. Without a code
            # finding a Developer has nothing to repair, so the PM decides.
            findings = event.get('findings_count')
            if claim.get('state') == 'COMPLETED' and type(findings) is int and findings == 0:
                return 'REVIEW_NO_CODE_FINDING'
            return 'REPAIR_REVIEW'
        if review_classify.classify_event_outcome(outcome) == review_classify.WORD_PASS:
            completion = record.get('completion')
            evidence = completion.get('evidence') if type(completion) is dict else None
            review_ci = evidence.get('review_pr_ci') if type(evidence) is dict else None
            result = evidence.get('result') if type(evidence) is dict else None
            if (type(completion) is dict and completion.get('state') == 'PM_EVIDENCE_READY' and
                    type(review_ci) is dict and type(result) is dict and
                    result.get('result_head') == result_head):
                return 'READY_FOR_INTEGRATION'
            return 'RUN_TASK_COMPLETE'
    return 'REVIEW_OUTCOME_UNKNOWN'


# #1831 P1: pre-launch refusals that mean the default Reviewer route is unavailable.
_REVIEWER_ROUTE_UNAVAILABLE = ('ROLE_MODEL_NOT_ALLOWED', 'REVIEWER_ACCOUNT_UNCONFIGURED',
                               'REVIEWER_NOT_ALLOWED')


def _reviewer_order():
    """#289: the optional formal Reviewer order, or None when it is absent.

    #289 review F1: an invalid policy refuses here. Treating it as absent would
    let a fallback dispatch an explicit Reviewer without the order's checks.
    The user's own choice (reviewer_setting) comes first.
    """
    return review_dispatch._formal_reviewer_order()


def _review_claim_reviewer(record, claim):
    """#289: the Reviewer key a formal claim actually used, when provable.

    The Reviewer D6 registration carries the Reviewer key as its agent id. A
    missing or unreadable record is not a proof, so the caller falls back to
    the implicit default of the order.
    """
    completion = record.get('completion') if type(record) is dict else None
    evidence = completion.get('evidence') if type(completion) is dict else None
    common_dir = evidence.get('common_dir') if type(evidence) is dict else None
    reviewer_task = claim.get('reviewer_task') if type(claim) is dict else None
    if type(common_dir) is not str or type(reviewer_task) is not str:
        return None
    try:
        registration = task_completion.read_d6_registration(
            reviewer_task, common_dir,
            allowed_states=task_completion._D6_EVIDENCE_STATES)
    except Exception:
        return None
    if type(registration) is dict:
        agent = registration.get('trusted_agent_id', registration.get('agent_id'))
    else:
        agent = getattr(registration, 'trusted_agent_id',
                        getattr(registration, 'agent_id', None))
    return agent if agent in review_dispatch._FORMAL_REVIEWERS else None


# #3572 part (ii): a formal review claim that ended UNKNOWN at the usage limit
# holds the head until the Reviewer availability record clears; then advance
# starts the next review version on the same head through the normal dispatch.
REVIEW_QUOTA_WAITING = 'REVIEW_QUOTA_WAITING'
REVIEW_QUOTA_WAITING_STEP = 'WAITING_REVIEW_QUOTA'
_FAILURE_REASON_USAGE_LIMIT = 'QUOTA_OR_USAGE_LIMIT'


def _head_quota_review_claim(record, number, head):
    """The newest formal claim on this PR head that ended at the usage limit, or None.

    The kind and version come from review_classify, so this reader is migrated
    and adds no baseline entry. A claim of any other state, UNKNOWN reason or
    head is not a quota claim.
    """
    found = None
    found_version = None
    for claim in _non_ruling_claims(record):
        if type(claim) is not dict:
            continue
        if claim.get('pr') != number or claim.get('head_sha') != head:
            continue
        version = review_classify.classify_item_version(claim)
        if version == review_classify.UNKNOWN:
            continue
        if found is None or version > found_version:
            found, found_version = claim, version
    if (found is None or
            review_classify.classify_item_kind(found) != review_classify.KIND_FORMAL or
            found.get('state') != 'UNKNOWN' or
            found.get('unknown_reason') != _FAILURE_REASON_USAGE_LIMIT):
        return None
    return found


def _review_quota_reset_at(store, reviewer):
    """The availability record's reset time for reviewer, or None."""
    try:
        observations = store.get_worker_observations()
        entry = observations.get(reviewer) if type(observations) is dict else None
        quota = entry.get('quota') if type(entry) is dict else None
        if type(quota) is not dict:
            return None
        for key in ('reset_at', 'fresh_until'):
            value = quota.get(key)
            if type(value) is str and value:
                return value
    except Exception:
        return None
    return None


def _reviewer_availability_blocks(store, reviewer):
    """Whether the same availability gate review dispatch reads blocks reviewer."""
    return review_dispatch.worker_availability.fresh_quota_fail(store, reviewer)


def _review_quota_wait(store, record, claim):
    """The blocking Reviewer and its reset time for a usage-limit claim, or None.

    The claim's Reviewer is proved from its Reviewer D6 registration. When that
    proof is unavailable, the Reviewer whose availability record blocks is named
    instead, because only a quota observation writes that record.
    """
    reviewer = _review_claim_reviewer(record, claim)
    candidates = ((reviewer,) if reviewer is not None
                  else review_dispatch._FORMAL_REVIEWERS)
    for key in candidates:
        try:
            blocked = _reviewer_availability_blocks(store, key)
        except Exception:
            blocked = False
        if blocked:
            return {'reviewer': key, 'reset_at': _review_quota_reset_at(store, key)}
    return None


def _review_quota_wait_next(wait):
    """The next action for a quota wait; names the reset time when known."""
    reset = wait.get('reset_at') if type(wait) is dict else None
    reviewer = wait.get('reviewer') if type(wait) is dict else None
    if type(reset) is str and reset:
        return (f"The {reviewer} Reviewer is blocked by the usage limit "
                f'(QUOTA_OR_USAGE_LIMIT) until {reset}; run task advance again then.')
    return ('The Reviewer is blocked by the usage limit (QUOTA_OR_USAGE_LIMIT); '
            'run task advance again after the availability record clears.')


def _legacy_reviewer_default(family):
    """The pre-#289 implicit default: the formal Reviewer of the other family."""
    return 'codex-reviewer' if family == 'claude' else 'claude-reviewer'


def _legacy_reviewer_alternate(family):
    """The pre-#289 alternate: the formal Reviewer of the other family."""
    return 'claude-reviewer' if family == 'claude' else 'codex-reviewer'


def _reviewer_fallback(record, exc, attempted=None):
    """#1831 P1/#289: return (alternate Reviewer or None, code) for a route refusal.

    None when the refusal is not a route-unavailable code. The alternate is the
    other cross-family key from formal_reviewer_order, never the Reviewer that
    was actually attempted (even when its route has since become PAUSED). When
    the order is present and the attempted Reviewer cannot be established, no
    fallback is offered. With no order the legacy alternate behaviour is
    unchanged. dispatch_review checks the alternate again.
    """
    code = getattr(exc, 'review_dispatch_code', None)
    if code not in _REVIEWER_ROUTE_UNAVAILABLE:
        return None
    family = task_completion._reviewer_author_family(record.get('developer'))
    if family is None:
        return None, code
    order = _reviewer_order()
    if order is not None and attempted is None:
        # #289 review F1: the Reviewer dispatch actually selects is passed in
        # explicitly. Without that proof no key is safe to offer, because a
        # guess could be the Reviewer that was actually attempted.
        return None, code
    if order is None:
        # The absent-key legacy path keeps its old alternate selection.
        if attempted is None:
            try:
                attempted = review_dispatch._select_reviewer(record)
            except Exception:
                attempted = None
        alternate = _legacy_reviewer_alternate(family)
        candidates = (alternate, _legacy_reviewer_default(family))
        if attempted is None:
            candidates = (alternate,)
    else:
        candidates = order
    for alternate in candidates:
        if alternate == attempted:
            continue
        try:
            review_dispatch._select_reviewer(record, alternate)
        except Exception:
            continue
        return alternate, code
    return None, code


def _blocked_fallback_reviewer(record, head):
    """#1831 P2/#289: the other eligible Reviewer while the head has one claim.

    The attempted Reviewer is proved from its Reviewer D6 registration. If that
    record is unavailable the attempted Reviewer is not provable, so no fallback
    is offered. The alternate is the other cross-family ALLOWED key from the
    order, never the attempted Reviewer.
    """
    claims = [item for item in _non_ruling_claims(record)
              if type(item) is dict and item.get('head_sha') == head]
    if len(claims) != 1:
        return None
    family = task_completion._reviewer_author_family(record.get('developer'))
    if family is None:
        return None
    attempted = _review_claim_reviewer(record, claims[0])
    order = _reviewer_order()
    if order is None:
        if attempted is None:
            attempted = _legacy_reviewer_default(family)
        candidates = (_legacy_reviewer_alternate(family),
                      _legacy_reviewer_default(family))
    else:
        if attempted is None:
            # #289 review F2: the Reviewer D6 registration is the only proof of
            # the attempted key. Without it no key is safe to offer, because a
            # guess could be the Reviewer that was actually attempted.
            return None
        candidates = order
    for alternate in candidates:
        if alternate == attempted:
            continue
        try:
            review_dispatch._select_reviewer(record, alternate)
        except Exception:
            continue
        return alternate
    return None


def _refusal(exc, attribute):
    # The caller's attribute first, then the exception's own code attribute:
    # E1 keeps a known error code whenever one is available.
    for key in (attribute, 'code'):
        code = getattr(exc, key, None)
        if type(code) is str and re.fullmatch(r'[A-Z0-9_]{1,64}', code):
            return code
    # #1019: many refusals only lead their message with the code. Keep that
    # token, only when a colon or the message end follows; never any other text.
    try:
        message = str(exc)
    except Exception:
        message = ''  # An unreadable message still gets the type name below.
    leading = re.match(r'([A-Z][A-Z0-9_]{2,63})(?::|\Z)', message)
    if leading is not None:
        return leading.group(1)
    # #2602 E1/E2: otherwise keep a reason (the exception type name), bounded
    # and code-shaped, instead of a bare TASK_ADVANCE_REFUSED.
    name = getattr(type(exc), '__name__', '')
    fixed = re.sub(r'[^A-Z0-9_]+', '_', str(name).upper()).strip('_')
    return fixed[:64] or 'TASK_ADVANCE_REFUSED'


def _pr_number(record, requested):
    if requested is not None:
        return requested
    published = record.get('published_pr')
    number = published.get('pr') if type(published) is dict else None
    if type(number) is int and 1 <= number <= 9999999:
        return number
    claims = _non_ruling_claims(record)
    return claims[-1].get('pr') if claims and type(claims[-1]) is dict else None


def _d6_snapshot(record, executor_task, allow_cwd_fallback=False, cwd=None, *, project=None):
    """The D6 binding and status, or D6_BINDING_UNAVAILABLE with a code.

    #2793 piece 3b: the worktree registration's project is checked against the
    mode (_project_registration_refusal) after its file is read and before any
    Git command. In project mode the status is read only through the
    protected runner, which judges the worktree's settings before each read.
    """
    completion = record.get('completion') or {}
    evidence = completion.get('evidence') or {}
    common_dir = evidence.get('common_dir')
    if type(common_dir) is not str and allow_cwd_fallback and project is None:
        try:
            cmd = ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir']
            proc = subprocess.run(
                cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, text=True, check=False, timeout=10)
            if proc.returncode == 0 and proc.stdout.strip():
                common_dir = proc.stdout.strip()
        except Exception:
            pass
    if type(common_dir) is not str:
        return {'state': 'D6_BINDING_UNAVAILABLE', 'code': 'D6_BINDING_UNAVAILABLE'}
    try:
        registration = task_completion.read_d6_registration(
            executor_task, common_dir,
            allowed_states=task_completion._D6_EVIDENCE_STATES)
        mode_code = _project_registration_refusal(registration, project)
        if mode_code is not None:
            return {'state': 'D6_BINDING_UNAVAILABLE', 'code': mode_code}
        snapshot = (task_completion.collect_git_snapshot(registration.root)
                    if project is None else _project_status(registration, project))
    except Exception as exc:
        return {'state': 'D6_BINDING_UNAVAILABLE',
                'code': _refusal(exc, 'completion_code')}
    clean = bool(getattr(snapshot, 'clean', False))
    recorded = registration.result_sha
    return {'root': registration.root, 'common_dir': registration.common_dir,
            'task_id': registration.task_id,
            'branch': registration.branch, 'result_head': snapshot.head,
            'recorded_result_head': recorded,
            'registered_result_head': registration.result_sha, 'dirty': not clean,
            # #2534: the integrator-registered D6 start (registry key base_sha,
            # D6Registration.source_sha); publish scope uses it.
            'base_sha': registration.source_sha,
            'state': 'CLEAN' if clean else 'DIRTY',
            'registration_state': getattr(registration, 'state', None),
            'trusted_agent_id': getattr(registration, 'trusted_agent_id', getattr(registration, 'agent_id', None))}


def _pr_snapshot(number, github_get):
    if type(number) is not int or not 1 <= number <= 9999999:
        return None
    value = github_get(f'pulls/{number}')
    return value if type(value) is dict else None


def _guidance_candidate(d6, pr, runner, *, plan):
    """Return the authenticated pin only for the one reproducible conflict."""
    from . import guidance_conflict
    try:
        root, head, branch = d6['root'], d6['result_head'], d6['branch']
        if (d6['dirty'] is not False or d6['recorded_result_head'] != head or
                not branch or branch in ('main', 'master', 'default') or
                pr['state'] != 'open' or pr['merged'] is not False or
                pr['head']['ref'] != branch or pr['base']['ref'] != 'main'):
            return None
        slug = task_completion._trusted_slug()
        if any(pr[side]['repo']['full_name'] != slug for side in ('head', 'base')):
            return None
        snapshot = task_completion.collect_git_snapshot(root)
        if (not snapshot.clean or snapshot.branch != branch or snapshot.head != head or
                snapshot.common_dir != d6['common_dir']):
            return None
        main = task_completion.read_authenticated_main_sha()
        if not task_completion._commit_present(root, main):
            if plan:
                return None
            _publish_command(runner, root, ['fetch', '--no-auto-gc', '--no-tags',
                                            '--no-write-fetch-head', 'origin', main])
        if guidance_conflict.can_resolve(root, head, main):
            return main
    except Exception:
        pass
    return None


def _resolve_guidance(record, store, d6, number, main, runner, guard, record_result, get):
    """Publish one fast-forward through the same lease and identity as PUBLISH."""
    from . import guidance_conflict, task_update_branch
    task_id, root = record['task_id'], d6['root']
    branch, old = d6['branch'], d6['result_head']
    try:
        live, related = task_update_branch.scan_pr_tasks(store, number)
        if task_update_branch.in_flight_claims(store, number, live):
            return _advance_refused(task_id, task_update_branch.REPAIR_IN_FLIGHT)
        refusal = task_update_branch.owner_refusal_code(related, record.get('pm_session_id'))
        if refusal:
            return _advance_refused(task_id, refusal)
        chain = _repair_chain_refusal(record, store, d6['task_id'], d6)
        if chain:
            return _advance_refused(task_id, chain)
        paths = record['developer']['write_paths']
        if (record['developer']['state'] != 'DEVELOPER_RESPONDED' or
                type(paths) is not list or not guidance_refresh.GUIDANCE_FILES.intersection(paths)):
            return _advance_refused(task_id, 'PUBLISH_BINDING_UNAVAILABLE')
        guard()
        _require_published_head(runner, root, branch, old)
        candidate = guidance_conflict.build(root, old, main)
        current = _pr_snapshot(number, get)
        if (not _pr_open_for_head(current, number, old) or
                current['head']['ref'] != branch or current['base']['ref'] != 'main' or
                current['head']['repo']['full_name'] != task_completion._trusted_slug()):
            return _advance_refused(task_id, 'PUBLISH_HEAD_MOVED')
        snapshot = task_completion.collect_git_snapshot(root)
        if (not snapshot.clean or snapshot.head != old or snapshot.branch != branch or
                snapshot.common_dir != d6['common_dir'] or
                task_completion.read_authenticated_main_sha() != main):
            return _advance_refused(task_id, 'PUBLISH_HEAD_MOVED')
        _require_published_head(runner, root, branch, old)
        # Push the verified object first. An interrupted local update can then
        # use normal publish's trusted-main adoption on the next advance.
        _publish_command(runner, root, ['push', 'origin', f'{candidate}:refs/heads/{branch}'],
                         code='PUBLISH_PUSH_FAILED', cause=True)
        _publish_command(runner, root, ['merge', '--ff-only', '--no-overwrite-ignore', candidate])
        _require_published_head(runner, root, branch, candidate)
        guard()
        recorded = (record_result or _record_d6_result)(
            task_id=d6['task_id'], canonical_root=str(Path(d6['common_dir']).parent),
            root=root, write_paths=paths)
        if recorded not in (None, candidate):
            return _advance_refused(task_id, 'PUBLISH_RESULT_RECORD_FAILED')
        store.record_published_pr(task_id, number, candidate)
    except _PublishRefusal as exc:
        return _publish_refusal_result(store, task_id, exc)
    except Exception:
        return _advance_refused(task_id, 'GUIDANCE_UPDATE_FAILED')
    return {'task_id': task_id, 'step': 'RESOLVE_GUIDANCE', 'codes': [],
            'pr': number, 'head': candidate, 'next': f'llmtool task advance {task_id}'}


def _conflict_reapply_message(task_id, pr_number):
    """Fixed guidance for a MERGE_PR_CONFLICT stop that is not digest-only."""
    pr_label = f'PR #{pr_number}' if type(pr_number) is int else 'This pull request'
    task_label = task_id if type(task_id) is str and task_id else 'this Task'
    return (
        f'{pr_label} conflicts with main in a file other than the guidance digest file. '
        f'A repair or a continuation on the same worktree cannot resolve this conflict. '
        f'The step is a reapply from current main in a new worktree, continuing Task {task_label}; '
        f'close {pr_label} as superseded once the new pull request exists.'
    )


_CONFLICT_PATHS_MAX = 10


def _conflict_report(d6):
    """Read-only file summary for a reapply conflict answer, or None.

    The worktree folder is checked first, so a missing folder reads nothing.
    No fetch runs here; a missing main commit or any read refusal omits it.
    """
    try:
        root = d6.get('root') if type(d6) is dict else None
        head = d6.get('result_head') if type(d6) is dict else None
        if (not isinstance(root, (str, os.PathLike)) or not os.fspath(root) or
                not os.path.isdir(root) or type(head) is not str):
            return None
        root = os.fspath(root)
        from . import pr_conflict
        main = task_completion.read_authenticated_main_sha()
        if not task_completion._commit_present(root, main):
            return None
        conflicts, merged, head_only = pr_conflict.classify(root, head, main)
    except Exception:
        return None

    def bounded(paths):
        return {'count': len(paths), 'paths': list(paths[:_CONFLICT_PATHS_MAX])}

    return {'conflicts': bounded(conflicts), 'merged': bounded(merged),
            'head_only': bounded(head_only)}


def _dirty_bound_pr(pr, number, d6, record):
    """True when the bound open PR snapshot at the result head is 'dirty' (#3213).

    Only a clean D6 is bound: a dirty D6 still has to publish first. The PR
    must name this number, be open and unmerged at the D6 result head, and its
    GitHub snapshot must say mergeable_state 'dirty'. It must also be this
    Task's current published binding at that head: a PR recovered before
    record_published_pr, or a published_pr naming an older head, still takes
    its normal PUBLISH step so the binding can be recorded or renewed (#3230
    F1). A PR before publish (no bound number or snapshot), a merged or closed
    PR, and every other mergeable_state keep their existing step.
    """
    head = d6.get('result_head') if type(d6) is dict else None
    pr_head = pr.get('head') if type(pr) is dict else None
    published = record.get('published_pr') if type(record) is dict else None
    return (type(number) is int and 1 <= number <= 9999999 and
            type(pr) is dict and pr.get('number', number) == number and
            type(pr_head) is dict and pr_head.get('sha') == head and
            type(head) is str and _HEX40.fullmatch(head) is not None and
            d6.get('dirty') is not True and d6.get('state') != 'DIRTY' and
            pr.get('state') in (None, 'open') and pr.get('merged') is not True and
            pr.get('mergeable_state') == 'dirty' and
            type(published) is dict and published.get('pr') == number and
            published.get('head_sha') == head)


# #4203: compare completion_source(event source), so an earlier stored name counts.
_REMOTE_TEST_EVENT_SOURCES = (SSH_REMOTE_TEST, 'GITHUB_REMOTE_TEST')
# #1019: steps that say this call refused or failed, so it handled no outcome.
_ADVANCE_REFUSAL_STEPS = frozenset((
    'REFUSED', 'MERGE_REFUSED', 'D6_BINDING_UNAVAILABLE', 'REVIEWER_UNAVAILABLE',
    'RUNTIME_NOT_ON_PATH', 'NEEDS_CWD', REVIEW_SECURITY_NOT_PASS,
    REVIEW_SECURITY_UNKNOWN, PR_CHANGED_TESTS_UNAVAILABLE))
# #1019: outcome results that name no tested commit; UNKNOWN only without one.
_NO_COMMIT_OUTCOMES = ('ADMISSION_DENIED', 'TIMEOUT', 'UNAVAILABLE')


def _event_payload_digest(value):
    """The payload digest active_pm_inbox gives a remote-test event, or None."""
    try:
        payload = json.dumps(value, ensure_ascii=True, sort_keys=True,
                             separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(payload).hexdigest()


def _outcome_digests(record):
    """Payload digests of the remote-test outcomes this Task read contains."""
    outcomes = record.get('remote_test_outcomes') if type(record) is dict else None
    if type(outcomes) is not list:
        return frozenset()
    return frozenset(_event_payload_digest(item) for item in outcomes
                     if type(item) is dict) - {None}


def _remote_event_entry(record, key, event):
    """The one stored receipt or outcome whose digest this event carries, or None."""
    items = record.get(key)
    digest = event.get('payload_sha256')
    if type(items) is not list or type(digest) is not str:
        return None
    matches = [item for item in items
               if type(item) is dict and _event_payload_digest(item) == digest]
    return matches[0] if len(matches) == 1 else None


def _formal_claim_on(record, head):
    """True when a formal review claim on exactly head is dispatched or completed."""
    return any(type(claim) is dict and review_result.review_kind(claim) == review_classify.KIND_FORMAL and
               claim.get('head_sha') == head and
               claim.get('state') in ('DISPATCHED', 'COMPLETED')
               for claim in _non_ruling_claims(record))


def _task_d6_evidence(record):
    """The Task's stored D6 evidence: the completion's, else the direct result's."""
    completion = record.get('completion')
    developer = record.get('developer')
    evidence = completion.get('evidence') if type(completion) is dict else None
    if type(evidence) is dict and evidence.get('common_dir'):
        return evidence
    callback = (developer.get('direct_result_callback')
                if type(developer) is dict else None)
    if type(callback) is dict and type(callback.get('evidence')) is dict:
        return callback['evidence']
    return evidence


def _failed_head_superseded(record, store, receipt):
    """True when this Task published its own newer result over the failed head.

    Needs a durably recorded published head, other than the failed one, that
    has the failed head in its history, adds more than clean merges of
    authenticated main to it (the no-commit merge check of the task submission
    code), and is this Task's recorded Developer result or the end of its
    verified repair chain. Any doubt is False.
    """
    failed = receipt['source_sha']
    published = record.get('published_pr')
    head = published.get('head_sha') if type(published) is dict else None
    completion = record.get('completion')
    developer = record.get('developer')
    if (type(head) is not str or _HEX40.fullmatch(head) is None or head == failed or
            type(completion) is not dict or type(developer) is not dict or
            completion.get('executor_task_id') != receipt['executor_task']):
        return False
    executor_task = receipt['executor_task']
    evidence = _task_d6_evidence(record)
    root = evidence.get('root') if type(evidence) is dict else None
    if type(root) is not str or not root:
        return False
    try:
        main_sha = task_completion.read_authenticated_main_sha()
        if not task_completion.ensure_main_commit(root, main_sha):
            return False
        # A graft file could rewrite the parents the checks below trust.
        task_completion._reject_legacy_grafts(root)
        if not task_completion._is_ancestor(root, failed, head):
            return False
        # The no-commit check answers False on a git error too, so a developer
        # commit is also read directly: there an error raises (not superseded).
        if (task_submission_cli._repair_made_no_commit(root, failed, head, main_sha) or
                task_completion._developer_tip(root, failed, head, main_sha) == failed):
            return False
        result = evidence.get('result')
        claude = developer.get('claude_result')
        recorded = [
            result.get('result_head') if type(result) is dict else None,
            claude.get('head_sha') if type(claude) is dict and
            claude.get('executor_task_id') == executor_task else None]
        recorded = [sha for sha in recorded
                    if type(sha) is str and _HEX40.fullmatch(sha)]
        if not recorded:
            return task_submission_cli._repair_head_admitted(
                record, store, evidence, executor_task=executor_task, head=head) is True
        return any(task_submission_cli.result_head_admitted(
            record, store, evidence, executor_task=executor_task, root=root,
            recorded_head=sha, head=head) is True for sha in recorded)
    except Exception:
        return False


def _remote_receipt_handled(event, record, store, receipt):
    """PASS: a formal claim on its head. Any other result: supersession only."""
    source = ('GITHUB_REMOTE_TEST' if type(receipt.get('actions')) is dict
              else SSH_REMOTE_TEST)
    head, executor_task = receipt.get('source_sha'), receipt.get('executor_task')
    unsigned = dict(receipt)
    claimed = unsigned.pop('receipt_digest', None)
    if (receipt.get('task_id') != record.get('task_id') or
            receipt.get('run_id') != record.get('run_id') or
            type(head) is not str or _HEX40.fullmatch(head) is None or
            event.get('source_sha') != head or completion_source(event.get('source')) != source or
            type(executor_task) is not str or
            event.get('session_id') != 'remote-test-' + executor_task or
            claimed != hashlib.sha256(_json_bytes(unsigned)).hexdigest()):
        return False
    if receipt.get('result') == 'PASS':
        return _formal_claim_on(record, head)
    if receipt.get('result') in ('FAIL', 'TIMEOUT', 'SHA_MISMATCH'):
        return _failed_head_superseded(record, store, receipt)
    return False


def _remote_outcome_handled(event, outcome, normal, read_outcomes):
    """An outcome that names no tested commit: a normal call that had read it."""
    result = outcome.get('result')
    if not (result in _NO_COMMIT_OUTCOMES or
            (result == 'UNKNOWN' and outcome.get('sha') is None)):
        return False
    return (normal and completion_source(event.get('source')) == SSH_REMOTE_TEST and
            event.get('session_id') ==
            'remote-test-' + (outcome.get('executor_task') or 'unknown') and
            event.get('payload_sha256') in read_outcomes)


def _ack_remote_test_events(result, store, task_id, context):
    """#1019: ACK this Task's remote-test events whose action is durably recorded.

    Receipt events are judged on the freshly read record alone. An outcome event
    needs this call to have read its outcome at the start and to have ended in a
    normal step result. Nothing depends on inbox position, list index or time.
    A call refused before its Task was admitted touches nothing.
    """
    if type(result) is not dict or 'read_outcomes' not in context:
        return result
    try:
        record = store.get(task_id)
    except Exception:
        return result
    if type(record) is not dict or record.get('task_id') != task_id:
        return result
    session_id = record.get('pm_session_id')
    events = record.get('completion_events')
    if type(session_id) is not str or type(events) is not list:
        return result
    step = result.get('step')
    normal = (not context.get('failed') and
              'LINEAGE_CLOSE_FAILED' not in result.get('codes', []) and
              (context.get('published') is True or
               (type(step) is str and step not in _ADVANCE_REFUSAL_STEPS)))
    acked = []
    skipped = False
    for event in events:
        if (type(event) is not dict or event.get('state') == 'ACKED' or
                completion_source(event.get('source')) not in _REMOTE_TEST_EVENT_SOURCES or
                event.get('pm_session_id') != session_id or
                event.get('task_id') != task_id or
                event.get('run_id') != record.get('run_id')):
            continue
        try:
            receipt = _remote_event_entry(record, 'remote_test_receipts', event)
            if receipt is not None:
                handled = _remote_receipt_handled(event, record, store, receipt)
            else:
                outcome = _remote_event_entry(record, 'remote_test_outcomes', event)
                handled = outcome is not None and _remote_outcome_handled(
                    event, outcome, normal, context['read_outcomes'])
        except Exception:
            handled = False
        if not handled:
            continue
        try:
            active_pm_inbox.ack(store, event.get('event_id'), session_id,
                                task_id=task_id)
            acked.append(event['event_id'])
        except Exception:
            skipped = True
    if acked:
        result['acked'] = list(result.get('acked', [])) + acked
    if skipped and 'ACK_SKIPPED' not in result.get('codes', []):
        result.setdefault('codes', []).append('ACK_SKIPPED')
    return result


_REVIEW_EVENT_OUTCOMES = ('REVIEW_PASS', 'REVIEW_FAIL', 'REVIEW_BLOCKED')


def _review_event_claim(event, record, comment_ids):
    """Map one REVIEWER event to its formal claim, outcome and comment ID, or None.

    The event ID hashes the Task, run, head, version, outcome and verdict
    comment ID, so only the identity that reproduces it is the event's own.
    comment_ids(pr) gives a PR's comment IDs, or None when unreadable; it is
    called only when no stored comment ID reproduces the event ID. Two claims
    of one version at the head, or a malformed claim there, are doubt.
    """
    event_id, head = event.get('event_id'), event.get('source_sha')
    if (type(event_id) is not str or event.get('session_id') != 'review-' + event_id or
            review_result.review_kind(event) != review_classify.KIND_FORMAL or
            type(head) is not str or _HEX40.fullmatch(head) is None):
        return None
    claims = [claim for claim in _non_ruling_claims(record)
              if type(claim) is dict and claim.get('head_sha') == head and
              review_result.review_kind(claim) == review_classify.KIND_FORMAL]
    if any(type(claim.get('pr')) is not int or type(review_classify.recorded_version(claim)) is not int
           for claim in claims):
        return None

    def matches(claim, ids):
        hits = []
        for outcome in _REVIEW_EVENT_OUTCOMES:
            # One hit per outcome, even when ids repeats a comment ID.
            for comment_id in ids:
                if review_result.verdict_event_id(
                        record.get('task_id'), record.get('run_id'), head,
                        review_classify.recorded_version(claim), outcome, comment_id) == event_id:
                    hits.append((claim, outcome, comment_id))
                    break
        return hits

    found = []
    for claim in claims:
        # No comment (a blocked session), the stored-verdict ID 0, or the ID of
        # the comment a stored Claude FAIL was bound from.
        held = claim.get('comment_result')
        stored = [None, 0] + ([held.get('comment_id')] if type(held) is dict else [])
        found.extend(matches(claim, stored))
    if not found:
        for claim in claims:
            ids = comment_ids(claim['pr'])
            if ids is None:
                return None
            found.extend(matches(claim, ids))
    if (len(found) != 1 or
            sum(review_classify.recorded_version(claim) == review_classify.recorded_version(found[0][0]) for claim in claims) != 1):
        return None
    return found[0]


def _review_pass_bound(record, claim):
    """PASS: the Task completion's bound formal PASS is this claim's own.

    The completion names its PR, head and Reviewer Task, not a version, so that
    Reviewer Task must name exactly this one formal claim on the PR and head.
    """
    completion = record.get('completion')
    if type(completion) is not dict or completion.get('state') != 'PM_EVIDENCE_READY':
        return False
    evidence = completion.get('evidence')
    review = evidence.get('review_pr_ci') if type(evidence) is dict else None
    reviewer = claim.get('reviewer_task')
    if (type(review) is not dict or type(reviewer) is not str or not reviewer or
            review.get('formal_review_state') != 'ACCEPTED' or
            review.get('pr_number') != claim['pr'] or
            review.get('head_sha') != claim['head_sha'] or
            review.get('reviewer_task_id') != reviewer or
            review.get('review_task_id') != record.get('task_id') or
            review.get('review_run_id') != record.get('run_id')):
        return False
    bound = [item for item in _non_ruling_claims(record)
             if type(item) is dict and review_result.review_kind(item) == review_classify.KIND_FORMAL and
             item.get('pr') == claim['pr'] and
             item.get('head_sha') == claim['head_sha'] and
             item.get('reviewer_task') == reviewer]
    return len(bound) == 1 and review_classify.recorded_version(bound[0]) == review_classify.recorded_version(claim)


def _review_blocked_replaced(record, claim):
    """BLOCKED: a higher formal claim on the PR and head is dispatched or completed."""
    return any(type(item) is dict and review_result.review_kind(item) == review_classify.KIND_FORMAL and
               item.get('pr') == claim['pr'] and
               item.get('head_sha') == claim['head_sha'] and
               type(review_classify.recorded_version(item)) is int and review_classify.recorded_version(item) > review_classify.recorded_version(claim) and
               item.get('state') in ('DISPATCHED', 'COMPLETED')
               for item in _non_ruling_claims(record))


def _review_fail_repaired(record, store, claim, comment_id):
    """FAIL: a review repair of this verdict produced a new published head.

    The repair claim names the verdict's PR, version, head and exactly the
    event's mapped comment ID. It is the last repair claim of the repair chain
    at that head, and its own result was published (_repair_published). Any
    doubt is False or raises.
    """
    failed, number = claim['head_sha'], claim['pr']
    completion = record.get('completion')
    repairs = record.get('review_repair_claims')
    if (type(completion) is not dict or type(repairs) is not list or
            claim.get('executor_task') != completion.get('executor_task_id')):
        return False
    at_failed = _chain_repairs_at(repairs, failed)
    if not at_failed:
        return False
    repair = at_failed[-1]
    # A test-failure repair carries no verdict comment ID.
    if (repair.get('pr') != number or
            review_classify.recorded_version(repair) != review_classify.recorded_version(claim) or
            type(repair.get('comment_id')) is not int or
            repair['comment_id'] != comment_id):
        return False
    return _repair_published(record, store, repair)


def _chain_repairs_at(repairs, head):
    """The repair claims at head that the repair chain walks, in stored order."""
    return [item for item in repairs
            if type(item) is dict and item.get('head_sha') == head and
            item.get('state') in ('DISPATCHED', 'UNKNOWN')]


def _repair_published(record, store, repair):
    """True when this Task published a new head holding this repair claim's result.

    The claim is dispatched, its Task holds a Developer result for the claim
    head, and it is the last repair claim of the repair chain at that head, the
    only one the chain can give a commit from there. The published head is
    another one, adds more than clean merges of authenticated main to the
    claim head, and ends the verified repair chain, in which this repair's own
    result is a segment starting at the claim head. Any doubt is False or
    raises.
    """
    failed, number = repair.get('head_sha'), repair.get('pr')
    published = record.get('published_pr')
    completion = record.get('completion')
    developer = record.get('developer')
    repairs = record.get('review_repair_claims')
    if (type(failed) is not str or _HEX40.fullmatch(failed) is None or
            type(number) is not int or
            type(published) is not dict or published.get('pr') != number or
            type(completion) is not dict or type(developer) is not dict or
            type(repairs) is not list):
        return False
    head = published.get('head_sha')
    executor_task = completion.get('executor_task_id')
    if (type(head) is not str or _HEX40.fullmatch(head) is None or head == failed or
            type(executor_task) is not str):
        return False
    # A chain segment names no repair Task, and two repairs can hold equal
    # artifacts. The chain skips each claim followed by another at the same head
    # as a no-commit attempt, so a segment from the failed head belongs to the
    # last chain claim there; no earlier claim can have produced it.
    at_failed = _chain_repairs_at(repairs, failed)
    if (not at_failed or at_failed[-1] != repair or
            repair.get('state') != 'DISPATCHED' or
            repair.get('executor_task') != executor_task or
            type(repair.get('repair_task_id')) is not str):
        return False
    repair_record = store.get(repair['repair_task_id'])
    if (type(repair_record) is not dict or
            repair_record.get('task_id') != repair['repair_task_id'] or
            derive_repair_state(repair_record) != 'RESPONDED'):
        return False
    result = repair_record.get('developer')
    evidence = _task_d6_evidence(record)
    root = evidence.get('root') if type(evidence) is dict else None
    if (type(result) is not dict or result.get('source_sha') != failed or
            type(root) is not str or not root):
        return False
    main_sha = task_completion.read_authenticated_main_sha()
    if not task_completion.ensure_main_commit(root, main_sha):
        return False
    # A graft file could rewrite the parents the checks below trust.
    task_completion._reject_legacy_grafts(root)
    if (not task_completion._is_ancestor(root, failed, head) or
            task_submission_cli._repair_made_no_commit(root, failed, head, main_sha) or
            task_completion._developer_tip(root, failed, head, main_sha) == failed):
        return False
    segments = task_submission_cli._completion_repair_artifact_segments(
        record, store, executor_task=executor_task,
        common_dir=evidence.get('common_dir'), root=root,
        branch=evidence.get('branch'), source_sha=developer.get('source_sha'),
        trusted_base_sha=main_sha)
    for segment in (segments or [])[1:]:
        # (artifact, digest, start, end), or for a Claude record-only repair
        # (None, None, start, end, recorded result head).
        start, end = segment[2], segment[3]
        if len(segment) == 5:
            recorded = result.get('claude_result')
            own = (type(recorded) is dict and
                   recorded.get('head_sha') == segment[4])
        else:
            own = (type(result.get('artifact')) is str and
                   segment[:2] == (result['artifact'], result.get('artifact_sha256')))
        if (own and start == failed and
                (end == head or task_completion._is_ancestor(root, end, head))):
            # The collector checks the segments against the D6 tree.
            return task_submission_cli._repair_head_admitted(
                record, store, evidence, executor_task=executor_task,
                head=head) is True
    return False


def _ack_reviewer_events(result, store, task_id, context):
    """#1019: ACK this Task's REVIEWER events whose verdict action is recorded.

    Each event is first mapped to its formal claim identity; an unmapped event
    stays pending. The action is then judged on the freshly read record. Only
    events the call found at its start are judged: one it recorded itself has no
    action yet. Nothing depends on inbox position, list index or time.
    """
    if type(result) is not dict or 'review_events' not in context:
        return result
    try:
        record = store.get(task_id)
    except Exception:
        return result
    if type(record) is not dict or record.get('task_id') != task_id:
        return result
    session_id = record.get('pm_session_id')
    events = record.get('completion_events')
    if type(session_id) is not str or type(events) is not list:
        return result
    read = {}

    def comment_ids(number):
        if number not in read:
            comments, code = _issue_comments(number, context['github_get'])
            read[number] = None if code is not None else [
                item['id'] for item in comments
                if type(item) is dict and type(item.get('id')) is int]
        return read[number]

    acked = []
    skipped = False
    for event in events:
        if (type(event) is not dict or event.get('state') == 'ACKED' or
                event.get('source') != 'REVIEWER' or
                event.get('event_id') not in context['review_events'] or
                event.get('pm_session_id') != session_id or
                event.get('task_id') != task_id or
                event.get('run_id') != record.get('run_id')):
            continue
        try:
            mapped = _review_event_claim(event, record, comment_ids)
            if mapped is None:
                continue
            claim, outcome, comment_id = mapped
            if review_classify.classify_event_outcome(outcome) == review_classify.WORD_PASS:
                handled = _review_pass_bound(record, claim)
            elif review_classify.classify_event_outcome(outcome) == review_classify.WORD_BLOCKED:
                handled = _review_blocked_replaced(record, claim)
            else:
                handled = _review_fail_repaired(record, store, claim, comment_id)
        except Exception:
            handled = False
        if not handled:
            continue
        try:
            active_pm_inbox.ack(store, event['event_id'], session_id, task_id=task_id)
            acked.append(event['event_id'])
        except Exception:
            skipped = True
    if acked:
        result['acked'] = list(result.get('acked', [])) + acked
    if skipped and 'ACK_SKIPPED' not in result.get('codes', []):
        result.setdefault('codes', []).append('ACK_SKIPPED')
    return result


def _review_event_ids(record):
    """The IDs of the REVIEWER events a Task holds now."""
    events = record.get('completion_events')
    return frozenset(
        event['event_id'] for event in (events if type(events) is list else [])
        if type(event) is dict and event.get('source') == 'REVIEWER' and
        type(event.get('event_id')) is str)


# #1019: the lineage of the advanced Task is that Task, the earlier Tasks its
# corrections continue, and the repair Tasks those Tasks claim, including the
# repair Tasks that those repair Tasks claim in turn.


def _repair_task_ids(record):
    """(repair Task ID, claim state) per repair claim, or None when in doubt."""
    claims = record.get('review_repair_claims', [])
    if type(claims) is not list or any(
            type(claim) is not dict or type(claim.get('repair_task_id')) is not str
            for claim in claims):
        return None
    return [(claim['repair_task_id'], claim.get('state')) for claim in claims]


def _earlier_tasks(records, task_id):
    """IDs of the Tasks task_id's correction continues, nearest first, or None in doubt.

    records is a lineage_counts.store_records snapshot. Every Task of the walk,
    task_id included, must pass the continuation chain check
    (lineage_counts.chain_in: no fork, cycle, broken link or over-long chain),
    whether or not it records continues. A continued repair Task records no
    continues of its own, so the walk goes on to the one Task whose repair claim
    names it.
    """
    parents = {}
    for other_id, other in records.items():
        claims = other.get('review_repair_claims')
        for claim in claims if type(claims) is list else ():
            if type(claim) is dict and type(claim.get('repair_task_id')) is str:
                parents.setdefault(claim['repair_task_id'], set()).add(other_id)
    earlier, current = [], task_id
    while True:
        record = records.get(current)
        if (type(record) is not dict or
                lineage_counts.chain_in(records, current) is None):
            return None
        if 'continues' in record:
            previous = record['continues']
        else:
            found = parents.get(current, set())
            if current == task_id or not found:
                return earlier
            if len(found) != 1:
                return None
            previous = next(iter(found))
        if (previous == task_id or previous in earlier or
                len(earlier) >= lineage_counts.MAX_DELEGATE_MEMBERS):
            return None
        earlier.append(previous)
        current = previous


def _dispatched_repairs(store, record, covered):
    """[(repair Task ID, parent ID, repair record)] reachable from covered.

    Dispatched repair claims are followed from the covered Tasks and then from
    each repair Task found, so a repair of a repair is included; every Task is
    read and walked once. A Task whose record is unreadable or carries another
    ID is not walked. A repair Task named by two parents is doubt, and so is
    every repair Task reached only through it, which covers a loop between
    repair Tasks. A repair Task that claims a covered Task closes a loop: then
    no repair Task is returned.
    """
    task_id = record.get('task_id')
    queue, parents, found = list(covered), {}, {}
    index = 0
    while index < len(queue):
        owner_id = queue[index]
        index += 1
        try:
            owner = record if owner_id == task_id else store.get(owner_id)
            if type(owner) is not dict or owner.get('task_id') != owner_id:
                continue
            repairs = _repair_task_ids(owner)
        except Exception:
            continue
        if owner_id not in covered:
            found[owner_id] = owner
        for repair_id, state in repairs or ():
            if state != 'DISPATCHED':
                continue
            if repair_id in covered:
                if owner_id not in covered:
                    return []
                continue
            if repair_id not in parents:
                queue.append(repair_id)
            parents.setdefault(repair_id, set()).add(owner_id)
    trusted, repairs = set(covered), []
    # Queue order puts a repair Task's only parent before the repair Task.
    for repair_id in queue[len(covered):]:
        owners = parents[repair_id]
        if len(owners) == 1 and owners <= trusted and repair_id in found:
            trusted.add(repair_id)
            repairs.append((repair_id, next(iter(owners)), found[repair_id]))
    return repairs


def _lineage_ack_start(store, record):
    """What this call read, at its start, of the other Tasks it may judge.

    One (Task ID, parent ID, context) per Task: parent ID is None for an earlier
    Task a correction continues, else the Task whose dispatched repair claim
    names this repair Task (_dispatched_repairs). Anything unreadable or
    ambiguous is left out, so its events stay pending. A Task with no continues
    and no dispatched repair claim reads nothing.
    """
    try:
        task_id = record.get('task_id')
        earlier = []
        if 'continues' in record:
            records = lineage_counts.store_records(store)
            found = None if records is None else _earlier_tasks(records, task_id)
            earlier = found or []
        members = [(member_id, None, None) for member_id in earlier]
        members.extend(_dispatched_repairs(store, record, [task_id, *earlier]))
    except Exception:
        return []
    start = []
    for member_id, parent_id, member in members:
        try:
            if member is None:
                member = store.get(member_id)
            if type(member) is not dict or member.get('task_id') != member_id:
                continue
            start.append((member_id, parent_id,
                          {'read_outcomes': _outcome_digests(member),
                           'review_events': _review_event_ids(member)}))
        except Exception:
            continue
    return start


def _own_unacked_events(record, session_id):
    """This PM session's unacknowledged events that carry this Task's identity."""
    events = record.get('completion_events')
    return [event for event in (events if type(events) is list else [])
            if type(event) is dict and event.get('state') != 'ACKED' and
            event.get('pm_session_id') == session_id and
            event.get('task_id') == record.get('task_id') and
            event.get('run_id') == record.get('run_id')]


def _sole_repair_owner(records, repair_id):
    """The one Task whose repair claim names repair_id over a whole snapshot, else None.

    Owning claims are counted one by one, in any claim state, over every stored
    Task, so an owner the lineage walk never reached counts too. A snapshot in
    doubt (None) or a second owning claim is None.
    """
    if records is None:
        return None
    owners = []
    for owner_id, owner in records.items():
        claims = owner.get('review_repair_claims')
        for claim in claims if type(claims) is list else ():
            if type(claim) is dict and claim.get('repair_task_id') == repair_id:
                owners.append(owner_id)
    return owners[0] if len(owners) == 1 else None


def _repair_consumed(store, parent_id, repair_id):
    """True when the parent published the result of its one claim on this repair Task."""
    parent = store.get(parent_id)
    if type(parent) is not dict or parent.get('task_id') != parent_id:
        return False
    claims = [claim for claim in parent.get('review_repair_claims', [])
              if type(claim) is dict and claim.get('repair_task_id') == repair_id]
    return len(claims) == 1 and _repair_published(parent, store, claims[0])


_DEVELOPER_RESULT_SOURCES = ('DIRECT_D6_DEVELOPER', 'HOST_WORKER')


def _developer_result_events(record, session_id):
    """This PM session's unacknowledged events of the Task's Developer result.

    A completion event of the result carries the Developer record's own session
    and source commit. Any other event of these sources, such as a terminal
    event or one of another run, is not selected.
    """
    developer = record.get('developer')
    if type(developer) is not dict:
        return []
    run_session, source_sha = developer.get('session_id'), developer.get('source_sha')
    if type(run_session) is not str or type(source_sha) is not str:
        return []
    return [event for event in _own_unacked_events(record, session_id)
            if event.get('source') in _DEVELOPER_RESULT_SOURCES and
            event.get('session_id') == run_session and
            event.get('source_sha') == source_sha]


def _ack_repair_result_events(result, store, repair, session_id):
    """#1019: ACK a consumed repair Task's Developer-result completion events.

    The caller has proven that the parent published this repair Task's result.
    repair is the record read before that proof, so an event recorded after the
    read stays pending.
    """
    acked = []
    skipped = False
    for event in _developer_result_events(repair, session_id):
        try:
            active_pm_inbox.ack(store, event.get('event_id'), session_id,
                                task_id=repair['task_id'])
            acked.append(event['event_id'])
        except Exception:
            skipped = True
    if acked:
        result['acked'] = list(result.get('acked', [])) + acked
    if skipped and 'ACK_SKIPPED' not in result.get('codes', []):
        result.setdefault('codes', []).append('ACK_SKIPPED')
    return result


def _ack_lineage_events(result, store, task_id, context):
    """#1019: ACK the events of the other Tasks of this Task's lineage.

    An earlier Task a correction continues, and a repair Task whose result its
    parent published, are judged by the remote-test and REVIEWER rules on their
    own records. Such a repair Task's Developer-result events are acknowledged
    too (_ack_repair_result_events). The event identity (PM session, Task, Run)
    is checked before any repair-head proof, and a repair Task must have exactly
    one owning claim over the whole store (_sole_repair_owner), its parent's.
    Then a merged and closed lineage is acknowledged
    (_ack_merged_lineage_events).
    """
    if type(result) is not dict or 'read_outcomes' not in context:
        return result
    try:
        record = store.get(task_id)
    except Exception:
        return result
    if type(record) is not dict or record.get('task_id') != task_id:
        return result
    session_id = record.get('pm_session_id')
    if type(session_id) is not str:
        return result
    records = _UNSET
    for member_id, parent_id, start in context.get('lineage', ()):
        try:
            member = store.get(member_id)
            if (type(member) is not dict or member.get('task_id') != member_id or
                    member.get('pm_session_id') != session_id or
                    not (any(completion_source(event.get('source')) in _REMOTE_TEST_EVENT_SOURCES or
                             (event.get('source') == 'REVIEWER' and
                              event.get('event_id') in start['review_events'])
                             for event in _own_unacked_events(member, session_id)) or
                         (parent_id is not None and
                          _developer_result_events(member, session_id)))):
                continue
            if parent_id is not None:
                # The walk saw one owner; the whole store must hold no other.
                if records is _UNSET:
                    records = lineage_counts.store_records(store)
                if (_sole_repair_owner(records, member_id) != parent_id or
                        not _repair_consumed(store, parent_id, member_id)):
                    continue
        except Exception:
            continue
        member_context = dict(context, **start)
        result = _ack_remote_test_events(result, store, member_id, member_context)
        result = _ack_reviewer_events(result, store, member_id, member_context)
        if parent_id is not None:
            result = _ack_repair_result_events(result, store, member, session_id)
    return _ack_merged_lineage_events(result, store, record, context)


def _merge_recorded(record, store, verified_merge):
    """True when the Task durably records its own merge.

    A merge marker alone is not proof: the record must be bound to this Task's
    PR and merge identity. That is a MERGED merge_attempt for the Task's
    recorded PR at a full head SHA; the merge event of the published PR
    (recorded_github_merge); the merge event of exactly the (PR, merge SHA) this
    call verified for the Task (verified_merge), which covers an integration PR;
    or a merge event a merge train record binds to this Task and its head
    (_closed_train_member_head). Anything else is doubt.
    """
    attempt = record.get('merge_attempt')
    if (type(attempt) is dict and attempt.get('state') == 'MERGED' and
            type(attempt.get('pr')) is int and
            attempt['pr'] == _pr_number(record, None) and
            type(attempt.get('head_sha')) is str and
            _HEX40.fullmatch(attempt['head_sha'])):
        return True
    if task_submission_cli.recorded_github_merge(record) is not None:
        return True
    events = record.get('completion_events')
    if verified_merge is not None and any(
            type(event) is dict and event.get('source') == 'GITHUB' and
            event.get('session_id') == 'github-task-advance' and
            event.get('marker_type') == 'merge' and
            event.get('marker_status') == 'MERGED' and
            (event.get('issue_number'), event.get('merge_sha')) == verified_merge
            for event in (events if type(events) is list else [])):
        return True
    return _closed_train_member_head(record, record.get('task_id'), store) is not None


def _repair_owners_sound(records, members):
    """True when no member has a second repair owner or lies on a repair loop.

    Owning claims are counted one by one, in any claim state, over the whole
    records snapshot: a claim one Task repeats and an owner the lineage walk
    never reached both count. members must hold every Task its members' repair
    claims name, so a loop through a member lies wholly inside members.
    """
    owners = {}
    for owner_id, owner in records.items():
        claims = owner.get('review_repair_claims')
        for claim in claims if type(claims) is list else ():
            if type(claim) is dict and type(claim.get('repair_task_id')) is str:
                owners.setdefault(claim['repair_task_id'], []).append(owner_id)
    sound = set()
    for member_id in members:
        # Up the owners of this member: path holds the Tasks of this walk only.
        path, current = set(), member_id
        while current in members and current not in sound:
            found = owners.get(current, [])
            if current in path or len(found) > 1:
                return False
            path.add(current)
            current = found[0] if found else None
        sound.update(path)
    return True


def _closed_lineage(store, task_id):
    """{ID: record} of a merged Task's whole lineage when all closed, else None.

    The Task, the earlier Tasks it continues and their repair Tasks are covered
    by the merge; each must have no lineage field or be closed (abandoned, or
    lineage CLOSED). Any other Task that continues a member is work the merge
    does not cover, so it must itself be closed. Every member's continuation
    chain must pass lineage_counts.chain_in, so a fork is never covered, closed
    or not. A repair loop or a member with two owning repair claims is doubt
    (_repair_owners_sound). Any read or link in doubt is None.
    """
    records = lineage_counts.store_records(store)
    if records is None or task_id not in records:
        return None
    earlier = _earlier_tasks(records, task_id)
    if earlier is None:
        return None
    successors = {}
    for other_id, other in records.items():
        if type(other.get('continues')) is str:
            successors.setdefault(other['continues'], []).append(other_id)
    covered = {task_id, *earlier}
    members, pending = {}, [(member_id, True) for member_id in covered]
    while pending:
        member_id, by_merge = pending.pop()
        if member_id in members:
            continue
        member = records.get(member_id)
        if (type(member) is not dict or member.get('task_id') != member_id or
                lineage_counts.chain_in(records, member_id) is None):
            return None
        if (('lineage' in member or not by_merge) and
                not active_pm_inbox._closed(member)):
            return None
        repairs = _repair_task_ids(member)
        if repairs is None:
            return None
        members[member_id] = member
        # A repair Task is covered as its parent is.
        pending.extend((repair_id, by_merge) for repair_id, _state in repairs)
        pending.extend((other_id, False) for other_id in successors.get(member_id, ())
                       if other_id not in covered)
    return members if _repair_owners_sound(records, members) else None


def _ack_merged_lineage_events(result, store, record, context):
    """#1019: once a lineage merged and closed, ACK every remaining event of it.

    Needs a call that ended CLOSED or MERGED without a failure, the Task's
    durably recorded merge and every Task of the lineage closed
    (_closed_lineage): the merge is the final recorded action. Only this PM
    session's events are touched; the ACKs this call created (acknowledged_now)
    are reported as lineage_events_acked.
    """
    codes = result.get('codes', [])
    if (result.get('step') not in ('CLOSED', 'MERGED') or context.get('failed') or
            'LINEAGE_CLOSE_FAILED' in codes):
        return result
    try:
        if not _merge_recorded(record, store, context.get('verified_merge')):
            return result
        members = _closed_lineage(store, record['task_id'])
    except Exception:
        return result
    if members is None:
        return result
    session_id = record['pm_session_id']
    acked = []
    skipped = False
    for member_id, member in sorted(members.items()):
        if member.get('pm_session_id') != session_id:
            continue
        for event in _own_unacked_events(member, session_id):
            try:
                done = active_pm_inbox.ack(store, event.get('event_id'), session_id,
                                           task_id=member_id)
            except Exception:
                skipped = True
                continue
            # Another call may have ACKed it after the snapshot: count only ours.
            if type(done) is dict and done.get('acknowledged_now') is True:
                acked.append(event['event_id'])
    if acked:
        result['acked'] = list(result.get('acked', [])) + acked
        result['lineage_events_acked'] = len(acked)
    if skipped and 'ACK_SKIPPED' not in result.get('codes', []):
        result.setdefault('codes', []).append('ACK_SKIPPED')
    return result


def _ci_route_refused(routed):
    """True when a routed CI failure carries the refusal of its repair dispatch."""
    return routed[0] == 'CI_FAILED' and bool(routed[1])


def _ack_consumed_events(result, record, store, result_head):
    """Best-effort ACK of completion events consumed by this advance decision.

    Remote-test and REVIEWER events have their own rules
    (_ack_remote_test_events, _ack_reviewer_events); the other Tasks of the
    lineage, and a merged lineage's remaining events, are _ack_lineage_events'.
    """
    acked = []
    skipped = False
    closed = result.get('step') == 'CLOSED'
    try:
        latest_record = store.get(record.get('task_id'))
        if type(latest_record) is not dict:
            latest_record = record
    except Exception:
        latest_record = record
    events = latest_record.get('completion_events', [])
    if type(events) is list:
        for event in events:
            if (type(event) is not dict or event.get('state') == 'ACKED' or
                    event.get('source') == 'REVIEWER' or
                    completion_source(event.get('source')) in _REMOTE_TEST_EVENT_SOURCES):
                continue
            source_sha = event.get('source_sha')
            eligible = closed or (
                type(source_sha) is str and
                re.fullmatch(r'[0-9a-f]{40}', source_sha) is not None and
                type(result_head) is str and source_sha != result_head)
            if not eligible:
                continue
            session_id = latest_record.get('pm_session_id')
            if type(session_id) is not str:
                skipped = True
                continue
            try:
                active_pm_inbox.ack(store, event.get('event_id'), session_id)
                acked.append(event['event_id'])
            except Exception:
                skipped = True
    result['acked'] = acked
    if skipped and 'ACK_SKIPPED' not in result.get('codes', []):
        result.setdefault('codes', []).append('ACK_SKIPPED')
    return result


def _review_outcomes(record, claims, github_get):
    """Read verdicts bound to claims; completion events intentionally hold hashes only."""
    from . import review_result as result_module
    outcomes = []
    task = record
    for claim in claims:
        if type(claim) is not dict or result_module.review_kind(claim) != review_classify.KIND_FORMAL:
            continue
        number, version, head = claim.get('pr'), review_classify.recorded_version(claim), claim.get('head_sha')
        events = [event for event in record.get('completion_events', [])
                  if type(event) is dict and event.get('source') == 'REVIEWER' and
                  event.get('source_sha') == head]
        if claim.get('state') == 'COMPLETED':
            try:
                latest, event_id = result_module._completed_claim_result(
                    task, claim, version=version)
            except Exception:
                continue
            recognised = any(event.get('event_id') == event_id for event in events)
            if not recognised and events:
                # #2769: a result recorded after the verdict was posted uses the
                # real comment id in its event identity. Only an exact posted
                # copy under the verified login reproduces that identity.
                comment_id = _verified_posted_verdict_id(task, claim, github_get)
                if comment_id is not None:
                    posted_event_id = _review_event_id(
                        task, claim, latest[2], comment_id)
                    recognised = any(event.get('event_id') == posted_event_id
                                     for event in events)
            if recognised:
                outcomes.append({'source': 'REVIEWER', 'source_sha': head,
                                 'version': version, 'outcome': latest[2],
                                 'findings_count': latest[3]})
            continue
        if claim.get('state') != 'DISPATCHED':
            continue
        if not events:
            continue
        comments = github_get(f'issues/{number}/comments?per_page=100')
        if type(comments) is not list or len(comments) >= 100:
            continue
        latest = None
        for comment in comments:
            try:
                value = result_module._comment_verdict(comment, head=head,
                    version=version, task=task)
            except Exception:
                value = None
            if value is not None and (latest is None or value[:2] > latest[:2]):
                latest = value
        if latest is not None:
            import hashlib
            import json
            identity = {'task': record['task_id'], 'run': record['run_id'],
                        'head': head, 'version': version,
                        'outcome': latest[2], 'comment_id': latest[1]}
            event_id = hashlib.sha256(json.dumps(
                identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:32]
            if any(event.get('event_id') == event_id for event in events):
                outcomes.append({'source': 'REVIEWER', 'source_sha': head,
                                 'version': version, 'outcome': latest[2]})
        else:
            import hashlib
            import json
            identity = {'task': record['task_id'], 'run': record['run_id'],
                        'head': head, 'version': version,
                        'outcome': 'REVIEW_BLOCKED', 'comment_id': None}
            event_id = hashlib.sha256(json.dumps(
                identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:32]
            if any(event.get('event_id') == event_id for event in events):
                outcomes.append({'source': 'REVIEWER', 'source_sha': head,
                                 'version': version, 'outcome': 'REVIEW_BLOCKED'})
    return outcomes


def _integration_delta_verified(root, reviewed_head, integration_head, merge_sha, number,
                                git_runner=None):
    """Return whether a merged integration head adds only clean merges of main.

    The trusted anchor is the first parent of the integration PR's merge
    commit: main as it stood before that PR merged. Main after the merge is
    never used, because it may contain the PR's own commits. A missing commit
    allows one fetch of main and the PR head; any failure is not verified.
    """
    if (type(reviewed_head) is str and integration_head == reviewed_head and
            _HEX40.fullmatch(reviewed_head)):
        return True
    run = _publish_run_git if git_runner is None else git_runner
    root = root or os.getcwd()
    try:
        if (any(type(sha) is not str or _HEX40.fullmatch(sha) is None
                for sha in (reviewed_head, integration_head, merge_sha)) or
                type(number) is not int or not 1 <= number <= 9999999):
            return False

        def present(sha):
            try:
                result = run(root, ['cat-file', '-e', f'{sha}^{{commit}}'])
            except Exception:
                return False
            return getattr(result, 'returncode', 1) == 0

        def anchor():
            if not all(present(sha) for sha in (reviewed_head, integration_head, merge_sha)):
                return None
            try:
                trusted = _publish_command(
                    run, root, ['rev-parse', '--verify', f'{merge_sha}^1']).strip()
            except _PublishRefusal:
                return None
            return trusted if _HEX40.fullmatch(trusted) and present(trusted) else None

        trusted = anchor()
        if trusted is None:
            _publish_command(run, root, ['fetch', '--no-auto-gc', 'origin', 'main',
                                         f'refs/pull/{number}/head'])
            trusted = anchor()
            if trusted is None:
                return False
        # A graft file could rewrite the parents that the walk trusts.
        task_completion._reject_legacy_grafts(root)
        return task_completion._developer_tip(
            root, reviewed_head, integration_head, trusted) == reviewed_head
    except Exception:
        return False


def _train_member_merged(train, task_id, number, head, integration, integration_pr,
                         root=None, git_runner=None):
    """Return whether a merged merge train proves this Task's reviewed head merged.

    Needs the record's member entry for this Task, PR and reviewed head, the
    integration PR merged at the record's train head and merge commit, a
    one-parent merge commit on the record's main with the train head's tree,
    and the train delta proof. A missing commit allows one fetch of main and
    the integration PR head; any doubt is not merged.
    """
    from . import merge_train
    try:
        if type(train) is not dict or train.get('state') not in ('MERGED', 'CLOSED'):
            return False
        if type(integration_pr) is not int or train.get('train_pr') != integration_pr:
            return False
        members = train.get('members')
        if type(members) is not list or any(type(item) is not dict for item in members):
            return False
        if type(task_id) is not str or type(number) is not int or not any(
                item.get('task_id') == task_id and item.get('pr') == number and
                item.get('head') == head for item in members):
            return False
        main_sha, train_head = train.get('main_sha'), train.get('train_head')
        merge_sha = train.get('merge_sha')
        heads = [item.get('head') for item in members]
        if any(type(sha) is not str or _HEX40.fullmatch(sha) is None
               for sha in (main_sha, train_head, merge_sha, head, *heads)):
            return False
        integration_head = integration.get('head') if type(integration) is dict else None
        if (type(integration) is not dict or integration.get('merged') is not True or
                integration.get('number', integration_pr) != integration_pr or
                type(integration_head) is not dict or
                integration_head.get('sha') != train_head or
                integration.get('merge_commit_sha') != merge_sha):
            return False
        run = _publish_run_git if git_runner is None else git_runner
        root = root or os.getcwd()

        def present():
            for sha in (merge_sha, main_sha, train_head, *heads):
                try:
                    result = run(root, ['cat-file', '-e', f'{sha}^{{commit}}'])
                except Exception:
                    return False
                if getattr(result, 'returncode', 1) != 0:
                    return False
            return True

        if not present():
            _publish_command(run, root, ['fetch', '--no-auto-gc', 'origin', 'main',
                                         f'refs/pull/{integration_pr}/head'])
            if not present():
                return False
        # A graft file could rewrite the parents read below.
        task_completion._reject_legacy_grafts(root)
        merge_tree, merge_parents = merge_train._commit_header(root, merge_sha)
        train_tree, _train_parents = merge_train._commit_header(root, train_head)
        if merge_parents != [main_sha] or merge_tree != train_tree:
            return False
        return merge_train.train_delta_verified(root, main_sha, heads, train_head) is True
    except Exception:
        return False


def _merged_review_target(record, claims, events, pr, integration_pr, github_get, *,
                          root=None, git_runner=None):
    """Return a verified merged PR tuple for a completed review, if present.

    When integration_pr is a recorded merge train, only the train proof
    decides; a store refusal closes nothing.
    """
    train = None
    if integration_pr is not None:
        from . import merge_train_store
        try:
            train = merge_train_store.find_by_pr(integration_pr)
        except Exception:
            return None
    completion = record.get('completion')
    evidence = completion.get('evidence') if type(completion) is dict else None
    result = evidence.get('result') if type(evidence) is dict else None
    review_ci = evidence.get('review_pr_ci') if type(evidence) is dict else None
    if (type(completion) is not dict or completion.get('state') != 'PM_EVIDENCE_READY' or
            type(result) is not dict or type(review_ci) is not dict):
        return None
    for claim in reversed(claims):
        if (type(claim) is not dict or claim.get('state') not in ('DISPATCHED', 'COMPLETED') or
                review_classify.classify_item_kind(claim) != review_classify.KIND_FORMAL):
            continue
        head = claim.get('head_sha')
        number = claim.get('pr')
        version = review_classify.recorded_version(claim)
        if (type(head) is not str or re.fullmatch(r'[0-9a-f]{40}', head) is None or
                result.get('result_head') != head or
                type(number) is not int or type(version) is not int):
            continue
        if not any(type(event) is dict and event.get('source') == 'REVIEWER' and
                   event.get('source_sha') == head and review_classify.recorded_version(event) == version and
                   review_classify.classify_event_outcome(event.get('outcome') or event.get('state')) == review_classify.WORD_PASS
                   for event in events):
            continue
        # #1132 item 1: as in decide(), only the newest formal claim at this PR
        # and head counts. A newer formal claim without a PASS (open, failed or
        # blocked) keeps an older PASS from closing the Task; a newer formal PASS
        # returned above. A security or ruling claim never stands in for the
        # general review (#3940).
        if any(type(other) is dict and
               review_classify.classify_item_kind(other) == review_classify.KIND_FORMAL and
               other.get('pr') == number and
               other.get('head_sha') == head and type(review_classify.recorded_version(other)) is int and
               review_classify.recorded_version(other) > version for other in claims):
            return None
        merged = _merged_target_at(record, number, head, pr, integration_pr, train,
                                   github_get, root=root, git_runner=git_runner)
        if merged is not None:
            return merged
    # #4139: a completion made with no formal review (formal_review_state
    # NOT_REQUIRED) is its own target: its PR and exact head, read from the
    # stored evidence, take the same merged checks as a formal PASS above.
    if (review_ci.get('formal_review_state') == formal_review_setting.NOT_REQUIRED and
            type(review_ci.get('pr_number')) is int and
            type(result.get('result_head')) is str and
            re.fullmatch(r'[0-9a-f]{40}', result['result_head']) is not None and
            review_ci.get('head_sha') == result['result_head']):
        return _merged_target_at(record, review_ci['pr_number'], result['result_head'], pr,
                                 integration_pr, train, github_get, root=root,
                                 git_runner=git_runner)
    return None


def _merged_target_at(record, number, head, pr, integration_pr, train, github_get, *,
                      root=None, git_runner=None):
    """The verified merged (PR, merge sha) for one reviewed PR head, or None."""
    if train is not None:
        try:
            integration = _pr_snapshot(integration_pr, github_get)
        except Exception:
            return None
        if _train_member_merged(train, record.get('task_id'), number, head, integration,
                                integration_pr, root, git_runner):
            return integration_pr, train['merge_sha']
        return None

    if type(pr) is dict and pr.get('number', number) == number and pr.get('merged') is True:
        pr_head = pr.get('head')
        merge_sha = pr.get('merge_commit_sha')
        if (type(pr_head) is dict and pr_head.get('sha') == head and
                type(merge_sha) is str and re.fullmatch(r'[0-9a-f]{40}', merge_sha)):
            return number, merge_sha

    if integration_pr is None:
        return None
    try:
        integration = _pr_snapshot(integration_pr, github_get)
        integration_head = integration.get('head') if type(integration) is dict else None
        merge_sha = integration.get('merge_commit_sha') if type(integration) is dict else None
        if (type(integration) is not dict or integration.get('merged') is not True or
                type(integration_head) is not dict or
                type(integration_head.get('sha')) is not str or
                type(merge_sha) is not str or
                re.fullmatch(r'[0-9a-f]{40}', merge_sha) is None):
            return None
        integration_sha = integration_head.get('sha')
        if type(integration_sha) is not str or re.fullmatch(r'[0-9a-f]{40}', integration_sha) is None:
            return None
        compare = github_get(f'compare/{head}...{integration_sha}')
        if (type(compare) is dict and compare.get('status') in ('ahead', 'identical') and
                _integration_delta_verified(root, head, integration_sha, merge_sha,
                                            integration_pr, git_runner)):
            return integration_pr, merge_sha
    except Exception:
        return None
    return None


def _closed_train_member_head(record, task_id, store):
    """Return matching member head if record has a verified train-closed merge event."""
    if type(record) is not dict or type(task_id) is not str:
        return None
    events = record.get('completion_events')
    if type(events) is not list or not events:
        return None
    task_head = None
    completion = record.get('completion')
    if type(completion) is dict:
        evidence = completion.get('evidence')
        if type(evidence) is dict:
            result = evidence.get('result')
            if type(result) is dict:
                candidate = result.get('result_head')
                if type(candidate) is str and _HEX40.fullmatch(candidate):
                    task_head = candidate
    if task_head is None:
        executor_task = (completion or {}).get('executor_task_id')
        if type(executor_task) is str:
            try:
                d6 = _d6_snapshot(record, executor_task)
                if type(d6) is dict:
                    candidate = d6.get('result_head')
                    if type(candidate) is str and _HEX40.fullmatch(candidate):
                        task_head = candidate
            except Exception:
                pass
    if task_head is None:
        return None
    from . import merge_train_store
    for event in reversed(events):
        if type(event) is not dict:
            continue
        if event.get('source') != 'GITHUB' or event.get('session_id') != 'github-task-advance':
            continue
        if event.get('marker_type') != 'merge' or event.get('marker_status') != 'MERGED':
            continue
        pr = event.get('issue_number')
        if type(pr) is not int or not 1 <= pr <= 9999999:
            continue
        merge_sha = event.get('merge_sha') or event.get('source_sha')
        if type(merge_sha) is not str or not _HEX40.fullmatch(merge_sha):
            continue
        try:
            train = merge_train_store.find_by_pr(
                pr, root=getattr(store, 'root', getattr(store, '_root', None)))
        except Exception:
            # A store read error never yields CLOSED.
            continue
        if type(train) is not dict or train.get('state') not in ('MERGED', 'CLOSED'):
            continue
        if train.get('train_pr') != pr:
            continue
        if train.get('merge_sha') != merge_sha:
            continue
        members = train.get('members')
        if type(members) is not list:
            continue
        if any(type(m) is dict and m.get('task_id') == task_id and m.get('head') == task_head
               for m in members):
            return task_head
    return None


def _stored_merge_replay(record, number, head, pr):
    """The replay result for an already merged Task, or None.

    Only when the stored merge_attempt is MERGED for exactly this PR and head
    and the PR snapshot GitHub returned is merged at that same head; anything
    else returns None and the normal merge gate decides (fail closed).
    """
    attempt = record.get('merge_attempt') if type(record) is dict else None
    if (type(attempt) is not dict or attempt.get('state') != 'MERGED' or
            type(number) is not int or attempt.get('pr') != number or
            type(head) is not str or attempt.get('head_sha') != head):
        return None
    pr_head = pr.get('head') if type(pr) is dict else None
    if (type(pr) is not dict or pr.get('number', number) != number or
            pr.get('merged') is not True or type(pr_head) is not dict or
            pr_head.get('sha') != head):
        return None
    return {'step': 'MERGED', 'codes': [],
            'result': {'pr': number, 'head': head, 'replay': True}}


def _record_own_merge_event(store, task_id, number, head, github_get, record_event):
    """#3989: record the merge event of the PR this call merged, if GitHub names it.

    The event is the one a later advance or poll records: same PR, squash
    commit and event ID. GitHub is read once, and only when the stored
    merge_attempt is MERGED for this PR and head. A failed or unclear read, or
    a store refusal, records nothing and never changes the merge result.
    """
    try:
        record = store.get(task_id)
        attempt = record.get('merge_attempt')
        if (type(attempt) is not dict or attempt.get('state') != 'MERGED' or
                attempt.get('pr') != number or attempt.get('head_sha') != head):
            return
        pr = _pr_snapshot(number, github_get)
        if _stored_merge_replay(record, number, head, pr) is None:
            return  # GitHub does not report this PR merged at this head
        merge_sha = pr.get('merge_commit_sha')
        if type(merge_sha) is not str or _HEX40.fullmatch(merge_sha) is None:
            return
        import hashlib
        event_id = hashlib.sha256(
            f'GITHUB\0merge\0{number}\0{merge_sha}'.encode()).hexdigest()[:32]
        record_event(store, record, 'github-task-advance', event_id,
                     number, None, 'merge', 'MERGED', merge_sha)
    except Exception:
        return


def _lineage_after_merge(result, store, task_id, record, *, merged_now=False,
                         merged_pr=None):
    """The post-merge path: the lineage close, then the #3308 merge closure.

    Both run only after the merge is recorded, never change the merge result,
    and report a failure as one fixed code in result['codes']. merged_pr is the
    PR number of a merge verified and recorded in this call, for a caller whose
    record was read before that merge event was stored.
    """
    result = _lineage_close_after_merge(result, store, task_id, record, merged_now=merged_now)
    return _merge_closure_after_merge(result, store, task_id, record, merged_now=merged_now,
                                      merged_pr=merged_pr)


def _merge_closure_after_merge(result, store, task_id, record, *, merged_now=False,
                               merged_pr=None):
    """#3308: mark the Tasks whose work went into the merged PR; the merge result never changes.

    The related Tasks are the merged Task's claimed review repair Tasks, its
    continues predecessors and the ROOT its lineage close ended
    (task_submission_cli.mark_merge_closure). Each gets a merged_into marker, so
    derive_state reads it COMPLETED. It is idempotent, so a replay (a stored
    MERGED attempt or merge event) finishes what an earlier call left undone.
    A Task with no related Task makes no store call. Any failure is reported as
    MERGE_CLOSURE_FAILED (result['codes'] and result['merge_closure']).
    """
    if type(result) is not dict or type(record) is not dict:
        return result
    try:
        if not task_submission_cli.merge_closure_due(record):
            return result
        pr = None
        if type(merged_pr) is int and 1 <= merged_pr <= 9999999:
            pr = merged_pr
        elif merged_now:
            merged = result.get('result')
            pr = merged.get('pr') if type(merged) is dict else None
            if type(pr) is not int or not 1 <= pr <= 9999999:
                pr = None
        if pr is None:
            pr = task_submission_cli.merged_pr_proof(record)
        if pr is None:
            return result
        outcome = task_submission_cli.mark_merge_closure(store, task_id, record, pr)
    except Exception:
        outcome = {'code': 'MERGE_CLOSURE_FAILED', 'cause': 'UNKNOWN'}
    if outcome.get('code') == 'MERGE_CLOSURE_FAILED':
        result['merge_closure'] = {'code': 'MERGE_CLOSURE_FAILED',
                                   'cause': outcome.get('cause', 'UNKNOWN')}
        codes = result.setdefault('codes', [])
        if 'MERGE_CLOSURE_FAILED' not in codes:
            codes.append('MERGE_CLOSURE_FAILED')
    return result


def _lineage_close_after_merge(result, store, task_id, record, *, merged_now=False):
    """#1502 WP-D D10f2: close a merged lineage Task once; the merge result never changes.

    Runs only after the merge_attempt is MERGED: a merge this call made
    (merged_now) or a stored MERGED attempt (replay). A Task without lineage
    makes no call. lineage_close_merged closes an OPEN member with no Owner
    notice and rolls up its PARKED ROOT; on a CLOSED member it only retries a
    failed roll-up, so a replay never closes twice. Its result, None or
    LINEAGE_CLOSE_FAILED, is reported under result['lineage'].
    """
    if type(record) is not dict or type(record.get('lineage')) is not dict:
        return result
    attempt = record.get('merge_attempt')
    if (not merged_now and (type(attempt) is not dict or attempt.get('state') != 'MERGED') and
            task_submission_cli.recorded_github_merge(record) is None):
        return result
    try:
        closed = task_submission_cli.lineage_close_merged(store, task_id)
    except Exception:
        closed = {'code': 'LINEAGE_CLOSE_FAILED', 'cause': 'UNKNOWN'}
    result['lineage'] = closed
    if type(closed) is dict and closed.get('code') == 'LINEAGE_CLOSE_FAILED':
        result.setdefault('codes', []).append('LINEAGE_CLOSE_FAILED')
    return result


INSTALLED_CHECKOUT_FAST_FORWARD_FAILED = 'INSTALLED_CHECKOUT_FAST_FORWARD_FAILED'
_FF_MAIN_REF = 'refs/heads/main'


class _FastForwardRefused(Exception):
    """A fast-forward step refused or failed; reason is a short internal label."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _ff_git(run, root, args, reason, *, allowed=(0,)):
    """Run one git command; any exception or unexpected exit code refuses.

    _ExternalActionRefused is a BaseException; it is caught here so a per-action
    re-check can never change the merge result (the merge is already done).
    """
    try:
        result = run(root, args)
    except (Exception, _ExternalActionRefused):
        raise _FastForwardRefused(reason) from None
    if getattr(result, 'returncode', None) not in allowed:
        raise _FastForwardRefused(reason)
    return result


def _ff_text(result, reason):
    out = getattr(result, 'stdout', None)
    if type(out) is bytes:
        try:
            return out.decode('utf-8')
        except UnicodeDecodeError:
            raise _FastForwardRefused(reason) from None
    if type(out) is str:
        return out
    raise _FastForwardRefused(reason)


def _ff_sha(run, root, args, reason):
    value = _ff_text(_ff_git(run, root, args, reason), reason).strip()
    if not _HEX40.fullmatch(value):
        raise _FastForwardRefused(reason)
    return value


def _ff_head_on_main(run, root):
    """True when HEAD is the symbolic ref refs/heads/main (never a detached HEAD)."""
    result = _ff_git(run, root, ['symbolic-ref', '-q', 'HEAD'], 'NOT_ON_MAIN',
                     allowed=(0, 1))
    return (getattr(result, 'returncode', None) == 0 and
            _ff_text(result, 'NOT_ON_MAIN').strip() == _FF_MAIN_REF)


def _ff_would_overwrite(root, added_paths):
    """True when a path the update adds, or a parent of it, is already on disk.

    An added path is not tracked at the verified commit, so anything there is a
    local file: untracked or ignored. The update must refuse rather than
    replace it, whatever git's own ignore rules would allow.
    """
    for path in added_paths:
        parts = path.split('/')
        if (not path or path.startswith('/') or any(p in ('', '.', '..') for p in parts)):
            return True
        if os.path.lexists(os.path.join(root, *parts)):
            return True
        for depth in range(1, len(parts)):
            parent = os.path.join(root, *parts[:depth])
            if os.path.lexists(parent) and (os.path.islink(parent) or
                                            not os.path.isdir(parent)):
                return True
    return False


def _ff_root_ok(root):
    return (type(root) is str and os.path.isabs(root) and
            os.path.isdir(os.path.join(root, '.git')))


def _ff_is_ancestor(run, root, older, newer):
    """True only when git confirms older is newer or an ancestor of it."""
    if type(older) is not str or type(newer) is not str:
        return False
    if older == newer:
        return True
    try:
        result = _ff_git(run, root, ['merge-base', '--is-ancestor', older, newer],
                         'UNKNOWN', allowed=(0, 1))
    except _FastForwardRefused:
        return False
    return getattr(result, 'returncode', None) == 0


def _ff_main_sha(run, root):
    try:
        return _ff_sha(run, root, ['rev-parse', '--verify', f'{_FF_MAIN_REF}^{{commit}}'],
                       'LOCAL_MAIN_UNKNOWN')
    except _FastForwardRefused:
        return None


def _ff_observe(run, root):
    """What the checkout shows now: (HEAD on main, main's SHA, status text).

    A part that cannot be read is None. It never raises and changes nothing.
    """
    try:
        on_main = _ff_head_on_main(run, root)
    except _FastForwardRefused:
        on_main = None
    main = _ff_main_sha(run, root)
    try:
        status = _ff_text(_ff_git(run, root, ['status', '--porcelain=v1', '-z',
                                              '--untracked-files=all'], 'DIRTY'), 'DIRTY')
    except _FastForwardRefused:
        status = None
    return on_main, main, status


def _ff_moved(run, root, before, after):
    """True when main moved forward, or the working tree changed, between two observations.

    Only a checkout still on main counts. A main that moved backwards or
    sideways is not another fast-forward and is never a reason to try again.
    """
    _on_before, main_before, status_before = before
    on_after, main_after, status_after = after
    if on_after is not True or main_before is None or main_after is None:
        return False
    if main_after != main_before:
        return _ff_is_ancestor(run, root, main_before, main_after)
    return (status_before is not None and status_after is not None and
            status_after != status_before)


_FF_PROGRESS_DIR = 'llmtool-ff-progress'
_FF_PROGRESS_MAX_BYTES = 256


def _ff_progress_dir(root):
    return os.path.join(root, '.git', _FF_PROGRESS_DIR)


def _ff_progress_begin(root, local, target):
    """Record that this fast-forward is about to update the tree from local to target.

    One file per writer under .git/llmtool-ff-progress, holding only the two
    SHAs. It is the evidence another fast-forward needs before it may take a
    tree that differs from main as this writer's partly completed update
    (_ff_in_progress_base); a tree without such a record stays DIRTY. Returns
    the file path, or None when it could not be written (the update still runs;
    another writer then only refuses DIRTY, which is safe). Never raises.
    """
    try:
        folder = _ff_progress_dir(root)
        if os.path.islink(folder):
            return None
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f'{os.getpid()}-{os.urandom(8).hex()}')
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
                     0o600)
        try:
            os.write(fd, f'{local} {target}\n'.encode('ascii'))
        finally:
            os.close(fd)
        return path
    except Exception:
        return None


def _ff_progress_end(path):
    if path is None:
        return
    try:
        os.unlink(path)
    except Exception:
        pass


def _ff_progress_targets(root, local):
    """Targets of recorded in-progress fast-forwards that start from local. Never raises."""
    found = []
    try:
        folder = _ff_progress_dir(root)
        if os.path.islink(folder) or not os.path.isdir(folder):
            return found
        names = sorted(os.listdir(folder))
    except Exception:
        return found
    for name in names:
        path = os.path.join(folder, name)
        try:
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            with open(path, 'rb') as handle:
                data = handle.read(_FF_PROGRESS_MAX_BYTES + 1)
        except Exception:
            continue
        if len(data) > _FF_PROGRESS_MAX_BYTES:
            continue
        try:
            parts = data.decode('ascii').split()
        except UnicodeDecodeError:
            continue
        if (len(parts) == 2 and parts[0] == local and _HEX40.fullmatch(parts[1]) and
                parts[1] not in found):
            found.append(parts[1])
    return found


def _ff_in_progress_base(run, root, local, target, status):
    """The commit whose tree the index and working tree hold, mid fast-forward; else None.

    Another fast-forward of this checkout updates the tree first and moves main
    second. Between the two, main is still at local while the index and the
    working tree hold the tree of that writer's target. That writer records the
    pair (local, its target) before its tree update (_ff_progress_begin). Only
    that exact, recorded state is returned: no record from local, any untracked
    file, any working-tree change against the index, a recorded target that is
    not on the way from local to this target, or an index that does not match
    the recorded target gives None and the caller refuses DIRTY as before. So
    local changes a user staged, even ones equal to a commit on origin's main,
    are never taken for another writer's update.
    """
    if local == target:
        return None
    candidates = _ff_progress_targets(root, local)
    if not candidates:
        return None
    for entry in status.split('\0'):
        if entry.startswith('??') or entry.startswith('!!'):
            return None
    clean = _ff_git(run, root, ['diff-files', '--quiet'], 'DIRTY', allowed=(0, 1))
    if getattr(clean, 'returncode', None) != 0:
        return None
    for sha in candidates:
        if sha == local:
            continue
        if not (_ff_is_ancestor(run, root, local, sha) and
                _ff_is_ancestor(run, root, sha, target)):
            continue
        same = _ff_git(run, root, ['diff-index', '--cached', '--quiet', sha], 'DIRTY',
                       allowed=(0, 1))
        if getattr(same, 'returncode', None) == 0:
            return sha
    return None


def _fast_forward_steps(root, run, seen=None):
    """Fast-forward main of the installed checkout; raise _FastForwardRefused.

    The only ref this changes is refs/heads/main, only by update-ref with the
    verified local SHA as the old value (one compare-and-swap) and the fetched
    SHA as the new value. Nothing here is relative to HEAD: no merge, reset,
    checkout or pull. The working tree is updated with read-tree between the two
    explicit commits. HEAD is re-read right before the tree update, after it and
    after the ref update, so a branch switch by another process can never make
    a branch other than main move; the run then fails. The write order is: tree
    update (refuses, all or nothing, on any local change), then the ref CAS.

    A tree another fast-forward already updated, with main not yet moved, is
    taken as the start of the tree update only when that writer recorded the
    update under .git/llmtool-ff-progress (_ff_in_progress_base); staged local
    changes without such a record refuse DIRTY. Each writer keeps its own
    record only while its tree and ref update run. Main still moves only from
    the verified local SHA. When the ref CAS loses to a writer
    that moved main to or past the target, the tree is not undone: it is that
    writer's. seen['merged'] records the first fetched target.
    """
    if not _ff_root_ok(root):
        raise _FastForwardRefused('ROOT_INVALID')
    # The fetched SHA is an exact value named by the remote, fetched, then
    # required to be a commit present locally.
    listed = _ff_text(_ff_git(run, root, ['ls-remote', '--heads', 'origin', _FF_MAIN_REF],
                              'FETCH_FAILED'), 'FETCH_FAILED').split()
    if len(listed) != 2 or listed[1] != _FF_MAIN_REF or not _HEX40.fullmatch(listed[0]):
        raise _FastForwardRefused('FETCH_FAILED')
    target = listed[0]
    try:
        _ff_git(run, root, ['fetch', '--no-auto-gc', '--no-tags', 'origin', _FF_MAIN_REF], 'FETCH_FAILED')
    except _FastForwardRefused:
        # Another process may fetch main at the same moment, so this fetch can
        # fail after the exact commit the remote named has already arrived.
        # That commit is all this fast-forward needs; the check below decides.
        pass
    _ff_git(run, root, ['cat-file', '-e', f'{target}^{{commit}}'], 'FETCH_FAILED')
    if type(seen) is dict:
        seen.setdefault('merged', target)

    if not _ff_head_on_main(run, root):
        raise _FastForwardRefused('NOT_ON_MAIN')
    local = _ff_sha(run, root, ['rev-parse', '--verify', f'{_FF_MAIN_REF}^{{commit}}'],
                    'LOCAL_MAIN_UNKNOWN')
    status = _ff_text(_ff_git(run, root, ['status', '--porcelain=v1', '-z',
                                          '--untracked-files=all'], 'DIRTY'), 'DIRTY')
    # base: the commit whose tree the index and working tree hold now.
    base = local
    if status:
        base = _ff_in_progress_base(run, root, local, target, status)
        if base is None:
            raise _FastForwardRefused('DIRTY')
    if local == target:
        return
    ancestor = _ff_git(run, root, ['merge-base', '--is-ancestor', local, target],
                       'NOT_FAST_FORWARD', allowed=(0, 1))
    if getattr(ancestor, 'returncode', None) != 0:
        raise _FastForwardRefused('NOT_FAST_FORWARD')
    added = _ff_text(_ff_git(run, root, ['diff', '--no-renames', '--name-only', '-z',
                                         '--diff-filter=A', base, target],
                             'WOULD_OVERWRITE'), 'WOULD_OVERWRITE')
    if _ff_would_overwrite(root, [p for p in added.split('\0') if p]):
        raise _FastForwardRefused('WOULD_OVERWRITE')

    def undo_tree():
        # Best effort, only with HEAD on main: the index is then main's. Any
        # failure is ignored; the run already reports FAILED.
        if base == target:
            return
        try:
            if _ff_head_on_main(run, root):
                _ff_git(run, root, ['read-tree', '-m', '-u', target, base], 'UNDO')
        except _FastForwardRefused:
            pass

    if not _ff_head_on_main(run, root):
        raise _FastForwardRefused('NOT_ON_MAIN')
    # The record that this writer's tree update from local to target is under
    # way lives from before the tree update until the ref update is settled.
    progress = _ff_progress_begin(root, local, target) if base != target else None
    try:
        _fast_forward_tree_and_ref(root, run, local, base, target, undo_tree)
    finally:
        _ff_progress_end(progress)


def _fast_forward_tree_and_ref(root, run, local, base, target, undo_tree):
    """The tree update then the ref compare-and-swap of _fast_forward_steps."""
    # Tree update between two explicit commits: independent of HEAD. It refuses
    # (changing nothing) when a local or ignored file is in the way.
    if base != target:
        _ff_git(run, root, ['read-tree', '-m', '-u', base, target], 'WORKTREE_UPDATE_REFUSED')
    try:
        still_main = _ff_head_on_main(run, root)
    except _FastForwardRefused:
        still_main = False
    if not still_main:
        undo_tree()
        raise _FastForwardRefused('NOT_ON_MAIN')
    try:
        _ff_git(run, root, ['update-ref', '-m', 'llmtool: fast-forward main to origin/main',
                            _FF_MAIN_REF, target, local], 'MAIN_MOVED')
    except _FastForwardRefused:
        # Lost to a writer that moved main to or past target: the tree is now
        # that writer's and is left alone. Otherwise undo as before.
        if not _ff_is_ancestor(run, root, target, _ff_main_sha(run, root)):
            undo_tree()
        raise
    # Final re-verification: HEAD is still main and main is at the expected SHA.
    try:
        on_main = _ff_head_on_main(run, root)
    except _FastForwardRefused:
        on_main = False
    try:
        tip = _ff_sha(run, root, ['rev-parse', '--verify', f'{_FF_MAIN_REF}^{{commit}}'],
                      'MAIN_UNVERIFIED')
    except _FastForwardRefused:
        tip = None
    if on_main and tip == target:
        return
    if tip == target and not on_main:
        # HEAD left main after the check: put main back, one compare-and-swap.
        try:
            _ff_git(run, root, ['update-ref', '-m', 'llmtool: undo fast-forward',
                                _FF_MAIN_REF, local, target], 'UNDO')
        except _FastForwardRefused:
            pass
    raise _FastForwardRefused('HEAD_OR_MAIN_CHANGED')


def _fast_forward_installed_checkout(root, git_runner):
    """Fast-forward main of the installed (canonical) checkout; None on success.

    Returns None when main is now at origin's main (or already was), else the
    short reason for the refusal or failure: ROOT_INVALID, FETCH_FAILED,
    NOT_ON_MAIN, DIRTY, NOT_FAST_FORWARD, WOULD_OVERWRITE,
    WORKTREE_UPDATE_REFUSED, MAIN_MOVED, HEAD_OR_MAIN_CHANGED, LOCAL_MAIN_UNKNOWN
    or UNKNOWN. It never raises.

    The outcome is judged by the state left behind, because another advance
    may fast-forward the same checkout at the same time. After a refusal the
    checkout is read again: when HEAD is on main and main holds the first
    fetched target (this merge's commit, or a later origin main that contains
    it), that is success. Otherwise a new attempt runs only when main moved
    forward or the working tree changed since the previous observation, and
    never after ROOT_INVALID, FETCH_FAILED or UNKNOWN. There is no timer and
    no fixed attempt count: with nothing moving, the first refusal stands.
    """
    try:
        return _fast_forward_until_settled(root, git_runner)
    except (Exception, _ExternalActionRefused):
        return 'UNKNOWN'


_FF_REASONS = frozenset((
    'ROOT_INVALID', 'FETCH_FAILED', 'NOT_ON_MAIN', 'DIRTY', 'NOT_FAST_FORWARD',
    'WOULD_OVERWRITE', 'WORKTREE_UPDATE_REFUSED', 'MAIN_MOVED', 'HEAD_OR_MAIN_CHANGED',
    'LOCAL_MAIN_UNKNOWN', 'UNKNOWN'))
_FF_FINAL_REASONS = frozenset(('ROOT_INVALID', 'FETCH_FAILED', 'UNKNOWN'))
INSTALLED_CHECKOUT_FAST_FORWARD_REASON = 'installed_checkout_fast_forward_reason'
_FF_LOCK_NAME = 'llmtool-ff-lock'
_FF_ACTIVE_LOCK = threading.Lock()
_FF_ACTIVE_RUNS = set()


@contextlib.contextmanager
def _ff_writer_lock(root):
    """Serialize concurrent fast-forward writers on the same checkout.

    Separate processes (and separate threads) block on an flock under
    .git/llmtool-ff-lock so one writer's in-progress read-tree cannot make
    another writer observe a transient DIRTY tree and give up early. Calls
    nested on the same thread (such as a synchronous overtaking test runner)
    re-enter without blocking.
    """
    key = (os.getpid(), threading.get_ident(), os.path.realpath(root))
    with _FF_ACTIVE_LOCK:
        nested = key in _FF_ACTIVE_RUNS
        if not nested:
            _FF_ACTIVE_RUNS.add(key)
    if nested:
        yield
        return
    fd = None
    try:
        lock_path = os.path.join(root, '.git', _FF_LOCK_NAME)
        if os.path.islink(lock_path):
            raise _FastForwardRefused('UNKNOWN')
        flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
        try:
            fd = os.open(lock_path, flags, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                fd = None
            raise _FastForwardRefused('UNKNOWN') from None
        yield
    finally:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        with _FF_ACTIVE_LOCK:
            _FF_ACTIVE_RUNS.discard(key)


def _fast_forward_until_settled(root, run):
    if not _ff_root_ok(root):
        return 'ROOT_INVALID'
    try:
        with _ff_writer_lock(root):
            seen = {}
            before = _ff_observe(run, root)
            while True:
                try:
                    _fast_forward_steps(root, run, seen)
                    return None
                except _FastForwardRefused as refused:
                    reason = refused.reason if refused.reason in _FF_REASONS else 'UNKNOWN'
                if reason == 'ROOT_INVALID':
                    return reason
                after = _ff_observe(run, root)
                on_main, main, _status = after
                if on_main is True and _ff_is_ancestor(run, root, seen.get('merged'), main):
                    return None
                if reason in _FF_FINAL_REASONS or not _ff_moved(run, root, before, after):
                    return reason
                before = after
    except _FastForwardRefused as refused:
        return refused.reason if refused.reason in _FF_REASONS else 'UNKNOWN'


def _fast_forward_after_merge(result, d6, git_runner):
    """#1019: fast-forward the installed checkout after a merge; the result never changes.

    The canonical checkout is the parent of the D6 common dir. A refused or
    failed fast-forward only appends INSTALLED_CHECKOUT_FAST_FORWARD_FAILED to
    result['codes'] and its short reason, one fixed upper-case word from
    _FF_REASONS, under result['installed_checkout_fast_forward_reason']; the
    step, result and Task state are left as they are. A success adds nothing.
    """
    common_dir = d6.get('common_dir') if type(d6) is dict else None
    root = None
    if (type(common_dir) is str and os.path.isabs(common_dir) and
            os.path.basename(common_dir.rstrip('/')) == '.git'):
        root = str(Path(common_dir.rstrip('/')).parent)
    reason = _fast_forward_installed_checkout(root, git_runner)
    if reason is not None:
        codes = result.get('codes')
        if type(codes) is not list:
            codes = list(codes) if type(codes) is tuple else []
            result['codes'] = codes
        if INSTALLED_CHECKOUT_FAST_FORWARD_FAILED not in codes:
            codes.append(INSTALLED_CHECKOUT_FAST_FORWARD_FAILED)
        result[INSTALLED_CHECKOUT_FAST_FORWARD_REASON] = (
            reason if reason in _FF_REASONS else 'UNKNOWN')
    return result


def _recorded_merge_lineage_close(record, store, task_id, pr_number, github_get, *,
                                  plan=False):
    """#2491: close an OPEN lineage member whose merge advance already recorded.

    A PR merged outside `advance --merge` gets its GITHUB merge event when
    advance verifies it at the reviewed PASS head, but no merge_attempt; its
    D6 may be retired afterwards. Such a member closes from the recorded merge
    once GitHub still shows that PR merged at the published head. Anything
    else returns None and the normal step decides (fail closed). No D6 read.
    """
    lineage = record.get('lineage') if type(record) is dict else None
    if type(lineage) is not dict or lineage.get('state') != 'OPEN':
        return None
    recorded = task_submission_cli.recorded_github_merge(record)
    published = record.get('published_pr')
    if recorded is None or type(published) is not dict:
        return None
    number, _merge_sha = recorded
    if pr_number is not None and pr_number != number:
        return None
    get = task_completion._github_get if github_get is None else github_get
    try:
        pr = _pr_snapshot(number, get)
    except Exception:
        return None
    head = pr.get('head') if type(pr) is dict else None
    if (type(pr) is not dict or pr.get('number', number) != number or
            pr.get('merged') is not True or type(head) is not dict or
            head.get('sha') != published.get('head_sha')):
        return None
    if plan:
        return {'step': 'CLOSED', 'codes': []}
    return _lineage_after_merge(
        {'task_id': task_id, 'step': 'CLOSED', 'result': {'pr': number, 'recorded_merge': True},
         'next': 'CLOSED', 'codes': [], 'acked': []}, store, task_id, record)


def _advance_refused(task_id, code):
    if code == test_place_selection.SettingsFilesRetired.code:
        return {'task_id': task_id, 'step': 'REFUSED', 'next': 'REFUSED',
                'result': {'message': test_place_selection.SettingsFilesRetired.message},
                'codes': [code], 'acked': []}
    if code == PROJECT_GITHUB_IDENTITY_MISMATCH:
        return {'task_id': task_id, 'step': 'REFUSED', 'next': 'REFUSED',
                'result': {'message': PROJECT_ACCOUNT_MISMATCH_MESSAGE},
                'codes': [code], 'acked': []}
    return {'task_id': task_id, 'step': 'REFUSED', 'result': None,
            'next': 'REFUSED', 'codes': [code], 'acked': []}


# #4295: PM guidance for the one test repair a single advance call opens or
# retries (`task advance --test-repair-guidance TEXT`). A test repair is a
# repair_review call with a remote_test_receipt, a ci_failure or a
# completion_test_failure. Any other step refuses with this code before any
# write, so a guidance text is never dropped silently.
ADVANCE_GUIDANCE_NOT_TEST_REPAIR = 'ADVANCE_GUIDANCE_NOT_TEST_REPAIR'
TEST_REPAIR_KIND_REMOTE = 'REMOTE_TEST'
TEST_REPAIR_KIND_CI = 'REQUIRED_CHECK'
TEST_REPAIR_KIND_COMPLETION = 'COMPLETION_TEST'
# The repair_review argument that makes a call a test repair, and its kind.
_TEST_FAILURE_KINDS = {'remote_test_receipt': TEST_REPAIR_KIND_REMOTE,
                       'ci_failure': TEST_REPAIR_KIND_CI,
                       'completion_test_failure': TEST_REPAIR_KIND_COMPLETION}
# Set only by a guidance plan pass; a plan without guidance never records anything.
_TEST_REPAIR_PROBE = contextvars.ContextVar('llmtool_test_repair_probe', default=None)
GUIDANCE_DEPENDS_NOTE = ('Whether the guidance is used depends on the completion step: '
                         'only a failed completion test or a failed required check that it '
                         'routes to a repair uses it.')
GUIDANCE_NOT_USED_NOTE = ('This advance opened or retried no test repair, so the guidance was '
                          'not used. Give --test-repair-guidance again only on an advance '
                          'that may open a test repair.')


def _probe_test_repair(kind, retry, *, depends=False):
    """Record, in a guidance plan pass, that the planned step is a test repair."""
    probe = _TEST_REPAIR_PROBE.get()
    if probe is not None:
        probe.update(kind=kind, retry=bool(retry), depends=bool(depends))


class _TestRepairReached(BaseException):
    """The planned completion route reached its repair call; nothing was called."""


def _probe_completion_route(**route_kwargs):
    """Follow the stored completion-failure route without calling the repair."""
    def reached(**kwargs):
        raise _TestRepairReached(kwargs.get('retry_claim_id') is not None)
    try:
        _route_completion_test_failure(repair_review_call=reached, **route_kwargs)
    except _TestRepairReached as hit:
        _probe_test_repair(TEST_REPAIR_KIND_COMPLETION, hit.args[0])


def _guidance_refusal(test_repair_guidance):
    """The repair function's own refusal code for this guidance text, or None."""
    try:
        review_repair._validate_pm_guidance(test_repair_guidance)
    except LLMToolError as exc:
        return _refusal(exc, 'review_repair_code')
    return None


def _planned_test_repair(result, probe):
    """The probe of a guidance plan pass when its step is a test repair, else None."""
    if not probe or result.get('step') in ('REFUSED', 'PLAN_UNKNOWN'):
        return None
    return {'kind': probe['kind'], 'retry': probe['retry'],
            'depends_on_completion_step': probe.get('depends') is True}


def _guided_claims(store, task_id, guidance):
    """The repair Task ids of the Task's claims that carry this guidance text, or None."""
    digest = hashlib.sha256(guidance.encode('utf-8')).hexdigest()
    try:
        claims = store.get(task_id).get('review_repair_claims') or []
        return {claim['repair_task_id'] for claim in claims
                if (claim.get('pm_guidance') or {}).get('sha256') == digest}
    except Exception:
        return None


def _with_test_repair_guidance(invoke, guidance, delivered, guided_claims=None):
    """Pass guidance to a test-repair call only; any other repair call refuses.

    delivered gets the kind of the test repair. With guided_claims (a reader of
    the claims that carry the text), a repair call that refuses and leaves no
    new such claim opened no repair, so its kind is taken out again.
    """
    def call(**kwargs):
        kind = next((kind for name, kind in _TEST_FAILURE_KINDS.items()
                     if kwargs.get(name) is not None), None)
        if kind is None:
            error = LLMToolError('Advance guidance refused; details omitted')
            error.review_repair_code = ADVANCE_GUIDANCE_NOT_TEST_REPAIR
            raise error
        before = None if guided_claims is None else guided_claims()
        delivered.append(kind)
        try:
            return invoke(**dict(kwargs, pm_guidance=guidance))
        except Exception:
            if guided_claims is not None and guided_claims() == before:
                delivered.pop()
            raise
    return call


# #4116: a Task that another live Task continues must not run a step itself.
TASK_ADVANCE_CONTINUED = 'TASK_ADVANCE_CONTINUED'
# #4116 follow-up: the continuation check could not be made (its lock was busy past the
# bounded wait, or a record could not be read). Nothing was done; it is never
# the continued answer, and the same advance can simply be run again.
TASK_ADVANCE_CONTINUATION_UNCHECKED = 'TASK_ADVANCE_CONTINUATION_UNCHECKED'


def _newest_live_continuation(store, task_id):
    """(newest live Task continuing task_id, continued).

    Follows ``continues`` links forward through the whole chain, an abandoned
    Task included: an abandoned Task is not live, but a live Task below it
    still continues task_id. The newest live Task is the deepest live Task
    reachable; a live Task above it was itself continued, so it is not named.
    A Task with no continuation, or whose continuations are all abandoned, is
    not continued (None, False). Two live branches (a fork, also one below an
    abandoned Task), a loop or an over-long chain is a continuation whose
    newest Task is in doubt (None, True), so the caller names no Task rather
    than guessing.

    #4116 follow-up: only each Task's continues link and abandonment mark are read
    (lineage_counts.continuation_links); a TaskStore reads only task_id and the
    Tasks that continue it, so the cost does not grow with unrelated Tasks.
    When they cannot be read (the store,
    a record, a malformed link) the check is not made: this raises
    lineage_counts.ContinuationCheckUnmade, never a continued answer.
    """
    unmade = lineage_counts.ContinuationCheckUnmade
    if type(task_id) is not str or not task_id:
        raise unmade('CONTINUATION_CHECK_RECORD_UNREADABLE')
    links = lineage_counts.continuation_links(store, task_id)
    if task_id not in links:
        raise unmade('CONTINUATION_CHECK_RECORD_UNREADABLE')
    children = {}
    for other_id, (link, _abandoned) in links.items():
        if type(link) is str:
            children.setdefault(link, []).append(other_id)
    if not children.get(task_id):
        return None, False
    seen = {task_id}

    def newest_live(node_id):
        """{newest live Task} below node_id, or None for a loop or over-long chain."""
        found = set()
        for child in children.get(node_id, []):
            if child in seen or len(seen) >= lineage_counts.MAX_CHAIN:
                return None
            seen.add(child)
            below = newest_live(child)
            if below is None:
                return None
            if links[child][1] or below:
                found.update(below)
            else:
                found.add(child)
        return found

    newest = newest_live(task_id)
    if newest is None or len(newest) > 1:
        return None, True
    if newest:
        return next(iter(newest)), True
    return None, False


def _continuation_unchecked_refusal(task_id, *, merge):
    """#4116 follow-up: the check was not made; nothing was done and the same advance may run again."""
    step = 'MERGE_REFUSED' if merge else 'REFUSED'
    return {'task_id': task_id, 'step': step, 'result': None, 'next': step,
            'codes': [TASK_ADVANCE_CONTINUATION_UNCHECKED], 'acked': []}


def _continued_refusal(task_id, newest, *, merge):
    """The TASK_ADVANCE_CONTINUED refusal, naming newest when it is known."""
    if newest is None:
        result = None
        next_action = 'MERGE_REFUSED' if merge else 'REFUSED'
    else:
        result = {'continued_task_id': newest}
        next_action = (f'llmtool task advance {newest} --merge' if merge
                       else f'llmtool task advance {newest}')
    if merge:
        return {'task_id': task_id, 'step': 'MERGE_REFUSED', 'result': result,
                'next': next_action, 'codes': [TASK_ADVANCE_CONTINUED], 'acked': []}
    return {'task_id': task_id, 'step': 'REFUSED', 'result': result,
            'next': next_action, 'codes': [TASK_ADVANCE_CONTINUED], 'acked': []}


def _repair_has_result(developer):
    """True when a repair Developer recorded a result that can carry a commit.

    An empty direct-route diff is a no-change answer (#2974), not a result.
    """
    return (type(developer) is dict and
            developer.get('state') == 'DEVELOPER_RESPONDED' and
            not _empty_direct_diff(developer))


CONTINUATION_RESULT_EMPTY = 'CONTINUATION_RESULT_EMPTY'
# #4344: the routes whose carried result a spec correction original may hold.
CARRIED_SPEC_CORRECTION_PROFILES = frozenset(('claude', 'agy', 'gw-agent', 'opencode', 'codex'))


def _is_carried_spec_correction_original(record, store):
    """True only when a continuation is an established PSC original with a route carry.

    Uses the existing #3277 PSC-original recogniser (task_submission_cli._is_psc_original).
    #4344: the carry may come from the Claude, AGY, gw-agent, OpenCode or Codex route
    (CARRIED_SPEC_CORRECTION_PROFILES) and from no other route.
    Fails closed (False) whenever the store cannot be scanned, claims are malformed,
    or the recogniser cannot tell.
    """
    if store is None or type(record) is not dict:
        return False
    task_id = record.get('task_id')
    if type(task_id) is not str or not task_id:
        return False
    developer = record.get('developer')
    if (type(developer) is not dict or
            developer.get('provider_profile') not in CARRIED_SPEC_CORRECTION_PROFILES):
        return False
    records = lineage_counts.store_records(store)
    if records is None:
        return False
    all_records = list(records.values())
    claimed_repair_ids = task_submission_cli._claimed_repair_task_ids(all_records)
    if claimed_repair_ids is None:
        return False
    new_ec2_ids, legacy_ec2_ids = set(), set()
    for item in all_records:
        task_submission_cli._collect_ec2_repair_task_ids(item, new_ec2_ids, legacy_ec2_ids)
    return task_submission_cli._is_psc_original(
        task_id, record, claimed_repair_ids, new_ec2_ids | legacy_ec2_ids)


def _continuation_result_empty(record, *, store=None):
    """#3490: True for a continuation Task whose responded result changed nothing.

    A continuation records ``continues``. Its result is empty when the recorded
    diff is empty by the #2974 classification (_empty_direct_diff), or when the
    run recorded that it carried the lineage's committed head and made
    no change of its own (carried_result mode NO_RUN_CHANGES), unless the
    continuation is an established PM_SPEC_CORRECTION original
    (_is_carried_spec_correction_original). A Task without ``continues`` is
    never judged here.
    """
    if type(record) is not dict or type(record.get('continues')) is not str:
        return False
    developer = record.get('developer')
    if type(developer) is not dict or developer.get('state') != 'DEVELOPER_RESPONDED':
        return False
    if _empty_direct_diff(developer):
        return True
    callback = developer.get('direct_result_callback')
    evidence = callback.get('evidence') if type(callback) is dict else None
    carried = evidence.get('carried_result') if type(evidence) is dict else None
    if not (type(carried) is dict and carried.get('mode') == 'NO_RUN_CHANGES'):
        return False
    return not _is_carried_spec_correction_original(record, store)


def _continuation_result_empty_for_store(record, store):
    """Call _continuation_result_empty, passing store when the callable accepts it.

    Test doubles from before #4344 may patch _continuation_result_empty with a
    one-argument function (record).
    """
    try:
        accepts_store = 'store' in inspect.signature(_continuation_result_empty).parameters
    except (TypeError, ValueError):
        accepts_store = False
    if accepts_store:
        return _continuation_result_empty(record, store=store)
    return _continuation_result_empty(record)


def _continuation_empty_refusal(task_id):
    """The refusal for an empty continuation result; it writes no Task record.

    The Task stays as it was, so the PM's legal next commands still work: a
    new continuation of this Task, or abandoning it.
    """
    return {'task_id': task_id, 'step': 'REFUSED',
            'result': {'reason': 'The continuation Developer changed nothing; no test, '
                                 'review or publish step is spent on it. The Task is '
                                 'unchanged: record a new continuation or abandon it.',
                       'next_commands': ['new continuation', 'abandon']},
            'next': 'REFUSED', 'codes': [CONTINUATION_RESULT_EMPTY], 'acked': []}


def _repair_chain_refusal(record, store, executor_task, d6, *, main_commit_call=None,
                          project=None, project_member=None):
    """#1019: completion's repair chain check, applied before advance dispatches.

    Return None, or the code to refuse with. A dirty D6 refuses when the latest
    repair (any claim state, or a later PM continuation repair) has no recorded
    result, so PUBLISH never commits that diff. Otherwise the check runs only
    when a review repair claim or PM continuation repair with no recorded result
    started on another head than the D6 now has. task_submission_cli judges the
    chain. Its chain ends at the recorded D6 result, so its no-commit rule is
    also asked for the last repair against the observed head, which PUBLISH
    would otherwise record first. A claimed (new or recovered) repair is not yet
    part of the chain and is never judged as having moved the head. Any doubt
    refuses. Writes no Task record. main_commit_call replaces
    task_completion.ensure_main_commit (#1019: a plan never fetches).

    The project repair path requires a published PR. _project_repair_step
    judges that chain separately through the protected runner. Never use
    the authenticated main walk below for project work.
    """
    if (project is not None and record.get('review_repair_claims') and
            (project_member is not None or formal_review_setting.required())):
        try:
            member = project_member or task_submission_cli._project_repair_member(
                record, store, executor_task)
            failed = record['review_repair_claims'][0]['head_sha']
            if d6['result_head'] == failed:
                if not d6.get('dirty') or _repair_has_result(member.get('developer')):
                    return None
            elif not d6.get('dirty') and task_submission_cli._project_repair_diff_matches(
                    project, d6, failed, d6['result_head'], member['developer']):
                return None
        except Exception:
            pass
        return PROJECT_REPAIR_CHAIN_UNSUPPORTED
    developer = record.get('developer')
    if (type(developer) is not dict or developer.get('state') != 'DEVELOPER_RESPONDED' or
            type(executor_task) is not str or type(d6) is not dict or
            type(d6.get('result_head')) is not str):
        return None
    root, head = d6.get('root'), d6['result_head']
    dirty = d6.get('dirty') is True or d6.get('state') == 'DIRTY'
    try:
        claims = record.get('review_repair_claims')
        # claim_entries are the claims the chain judges; stored_entries also
        # hold every other claim, read only to name a dirty D6's latest repair.
        claim_entries, stored_entries = [], []
        for claim in claims if type(claims) is list else ():
            if type(claim) is not dict:
                continue
            judged = claim.get('state') in ('DISPATCHED', 'UNKNOWN')
            if not judged and not dirty:
                continue
            try:
                repair = store.get(claim['repair_task_id']).get('developer')
            except Exception:
                repair = None   # unreadable: no result is proven
            entry = (claim.get('head_sha'),
                     repair if _repair_has_result(repair) else None)
            stored_entries.append(entry)
            if judged:
                claim_entries.append(entry)
        members = task_submission_cli._continuation_repair_members(
            record, store, executor_task)
        if project is not None and members:
            return PROJECT_REPAIR_CHAIN_UNSUPPORTED

        def chain_order(entries):
            if not members:
                return entries
            return task_submission_cli._merge_repair_entries(
                entries, task_submission_cli._continuation_repair_entries(
                    members, executor_task=executor_task), root)

        if dirty:
            latest = chain_order(stored_entries)
            if latest and not _repair_has_result(latest[-1][1]):
                return 'DEVELOPER_ARTIFACT_CHAIN_INVALID'
        moved = any(repair is None and start != head for start, repair in claim_entries)
        for member in members:
            repair = member.get('developer')
            if (repair is not None and not _repair_has_result(repair) and
                    (type(repair) is not dict or repair.get('source_sha') != head)):
                moved = True
        if not moved:
            return None
        if project is not None:
            return PROJECT_REPAIR_CHAIN_UNSUPPORTED
        main_sha = task_completion.read_authenticated_main_sha()
        if not (main_commit_call or task_completion.ensure_main_commit)(root, main_sha):
            return 'MAIN_PIN_COMMIT_MISSING'
        # A graft file could rewrite the parents the chain check trusts.
        task_completion._reject_legacy_grafts(root)
        # The completion check refuses any CLAIMED claim, which this step may be
        # about to delegate. Only its copy of the record shows that claim as
        # FAILED: left out of the chain, with the family attempt numbers whole.
        chain_record = record
        if type(claims) is list:
            chain_record = dict(record, review_repair_claims=[
                dict(claim, state='FAILED')
                if type(claim) is dict and claim.get('state') == 'CLAIMED' else claim
                for claim in claims])
        task_submission_cli._completion_repair_artifact_segments(
            chain_record, store, executor_task=executor_task,
            common_dir=d6.get('common_dir'), root=root, branch=d6.get('branch'),
            source_sha=developer.get('source_sha'), trusted_base_sha=main_sha)
        entries = chain_order(claim_entries)
        if entries:
            start, repair = entries[-1]
            if (not _repair_has_result(repair) and
                    not task_submission_cli._repair_made_no_commit(
                        root, start, head, main_sha)):
                return 'DEVELOPER_ARTIFACT_CHAIN_INVALID'
    except Exception as exc:
        code = getattr(exc, 'completion_code', None)
        return code if type(code) is str else 'DEVELOPER_ARTIFACT_CHAIN_INVALID'
    return None


# #1781 (security v91, I4): split vs advance. Every external action of one
# advance step re-reads the Task under its update lock right before it runs
# (TaskStore.check_external_action). PR #1794 v91 F1 (CWE-362): the check is an
# allowlist (task_store.external_action_refusal): only a Task with no lineage or
# with its own lineage OPEN passes; PENDING, PARKED, ended and unknown states are
# refused. A split's ROOT PARKED commit takes the ROOT's advance lease
# (task_store.commit_split_root), so no park lands while an advance of the ROOT
# runs, and an advance started after it refuses before any action. Reads, and the record comment of an action this call already took, are never
# refused, so a refusal never leaves a half-done action unrecorded. Every other
# GitHub mutation is re-checked, including the publish-recovery `pr close`
# (PR #1789 codex-reviewer v1 F1): a refused close leaves the PR open and returns
# the refusal (_publish_created_pr). A lineage end takes the advance lease
# exclusively (task_store.end_lineage), so no end lands while an advance
# holding that lease runs.
_EXTERNAL_GIT = frozenset(('add', 'commit', 'merge', 'push'))
_READ_OR_CLEANUP_GH = (['pr', 'list'], ['pr', 'view'], ['api', 'user'],
                       # The merge claim, a locked compare-and-set that the store
                       # refuses for a PENDING or ended Task, is the merge's
                       # lineage re-check. #4116: the merge has exactly one
                       # continuation check, placed before that claim; the merge
                       # command is never checked again, because a refusal after
                       # the claim was written would leave a claim.
                       ['pr', 'merge'])
_RECORD_COMMENT_PREFIXES = (_ACTIVITY_MARKER + '\n',
                            'llmtool task advance merge provenance: ')


class _ExternalActionRefused(BaseException):
    """The per-action re-check refused; it ends the advance step with its code.

    A BaseException, so no step's ``except Exception`` turns it into another
    code or goes on to the action it stopped.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _external_action_guard(store, task_id):
    """Return guard(): re-check the Task and its continuation chain, else raise."""
    check = getattr(store, 'check_external_action', None)
    read_chains = callable(getattr(store, 'task_ids', None))

    def guard(*, chain_only=False):
        if read_chains:
            # #4116: the second continuation check, immediately before an
            # action that changes something outside the Task store. #4116 follow-up: it
            # reads the continues links holding the store-wide continues lock
            # shared, so checks of other advances never wait on it, while
            # record-pm, which holds that lock exclusive across its check and
            # create, records no continuation during the read. A check that
            # cannot take the lock in its bounded wait, or cannot read a
            # record, is not made: TASK_ADVANCE_CONTINUATION_UNCHECKED, never
            # the continued code, and the action is not taken.
            #
            # The limit of this promise is deliberate and covers the merge too:
            # a continuation recorded after this check and before the action
            # (the merge included) finishes is not seen by that one action.
            # Every later advance on the Task refuses.
            try:
                with lineage_counts.continues_read_lock(store):
                    _newest, continued = _newest_live_continuation(store, task_id)
            except Exception:
                raise _ExternalActionRefused(
                    TASK_ADVANCE_CONTINUATION_UNCHECKED) from None
            if continued:
                raise _ExternalActionRefused(TASK_ADVANCE_CONTINUED)
        if chain_only:
            # The merge's own lineage re-check stays in its claim write; only
            # the continuation check above is added before it.
            return
        if not callable(check):
            return  # an injected test double; TaskStore always has the check
        try:
            check(task_id)
        except Exception as exc:
            code = getattr(exc, 'task_store_error_code', None)
            raise _ExternalActionRefused(
                code if type(code) is str and re.fullmatch(r'[A-Z0-9_]{1,64}', code)
                else 'TASK_RECORD_UNAVAILABLE') from None
    return guard


def _external_command(args, *, gh):
    """True for a git or gh command that starts an external action for the Task."""
    if type(args) not in (list, tuple) or not args or any(type(a) is not str for a in args):
        return True
    args = list(args)
    if not gh:
        return args[0] in _EXTERNAL_GIT and args != ['merge', '--abort']
    if args[:2] in _READ_OR_CLEANUP_GH:
        return False
    if args[:2] == ['pr', 'comment'] and '--body' in args[:-1]:
        body = args[args.index('--body') + 1]
        if body.startswith(_RECORD_COMMENT_PREFIXES):
            return False
    return True


def _guarded_runner(guard, runner, *, gh):
    def run(root, args, *rest, **kwargs):
        if _external_command(args, gh=gh):
            guard()
        return runner(root, args, *rest, **kwargs)
    return run


def _guarded_call(guard, call):
    def run(*args, **kwargs):
        guard()
        return call(*args, **kwargs)
    return run


def _own_merge_on_record(record):
    """#4025: True when the Task's stored record shows its own merge.

    The same test as the lineage close (_lineage_close_due): a MERGED
    merge_attempt, or a merge advance verified and recorded for the Task's
    published PR (task_submission_cli.recorded_github_merge). Nothing is read
    from GitHub, the D6 or a worktree.
    """
    if type(record) is not dict:
        return False
    attempt = record.get('merge_attempt')
    if type(attempt) is dict and attempt.get('state') == 'MERGED':
        return True
    try:
        return task_submission_cli.recorded_github_merge(record) is not None
    except Exception:
        return False


def _merged_successor(record, store):
    """#4025: the ID of the Task a replaced Task was merged into, or None.

    The Task's own valid merged_into mark names the successor; the successor's
    stored record is read and must show its own merge (_own_merge_on_record).
    A missing or malformed mark, an unreadable or mismatched successor record,
    or a successor without a merge on record gives None. Nothing is written.
    """
    if type(record) is not dict:
        return None
    mark = record.get('merged_into')
    if not valid_merged_into(mark, task_id=record.get('task_id')):
        return None
    successor_id = mark['task_id']
    try:
        successor = store.get(successor_id)
    except Exception:
        return None
    if type(successor) is not dict or successor.get('task_id') != successor_id:
        return None
    return successor_id if _own_merge_on_record(successor) else None


def _ended_task_worktrees(result, store, task_id):
    """Attach the worktree outcome to a closed or merged Task's result.

    Runs only after the Task end is decided, so a cleanup refusal changes no
    step, code or Task record.

    #4025: once the first cleanup removed the Developer worktree, a later
    advance stops with D6_BINDING_UNAVAILABLE before any CLOSED step, so a
    Reviewer worktree kept then would never be looked at again. That stop
    runs the same cleanup when the Task's own merge is on record; its step
    and codes stay as they are. A replaced Task never merges itself: when its
    merged_into mark names a successor whose own merge is on record, the
    cleanup runs for the replaced Task's worktrees with that successor as the
    Task that ended (_merged_successor).
    """
    if type(result) is not dict:
        return result
    step = result.get('step')
    if step not in ('CLOSED', 'MERGED', 'D6_BINDING_UNAVAILABLE'):
        return result
    try:
        record = store.get(task_id)
    except Exception:
        return result
    ended_task_id = None
    if step == 'D6_BINDING_UNAVAILABLE' and not _own_merge_on_record(record):
        ended_task_id = _merged_successor(record, store)
        if ended_task_id is None:
            return result
    try:
        if ended_task_id is None:
            summary = task_submission_cli.cleanup_task_worktrees(record, store)
        else:
            summary = task_submission_cli.cleanup_task_worktrees(
                record, store, ended_task_id=ended_task_id)
    except Exception:
        summary = None
    if summary is not None:
        result['worktrees'] = summary
    return result


def _executor_override_code():
    from .trust import PROJECT_ENV
    if os.environ.get(PROJECT_ENV):
        return PROJECT_STEP_UNSUPPORTED
    return 'OWNER_EXCEPTION_EXECUTOR_REQUIRES_EXCEPTION'


def advance(*, task_id, store=None, merge=False, owner_acceptance=None,
            owner_exception=None, executor_task=None, dispatch_review_call=None,
            repair_review_call=None, publish_git_runner=None, publish_gh_runner=None,
            merge_gh_runner=None, **options):
    """Perform one selected action and return a bounded JSON-ready summary.

    #1781 (security v91): the step runs holding the Task's advance lease, so no
    split reserves the Task while it runs, and every external action re-checks
    the Task under its update lock right before it runs.

    #4295: test_repair_guidance (a PM guidance text) is checked as the repair
    function checks it, then a read-only plan pass under the lease decides
    whether this call opens or retries a test repair. If it does, the text goes
    to that repair call as pm_guidance; otherwise the call refuses
    ADVANCE_GUIDANCE_NOT_TEST_REPAIR before any write and takes no step.
    When the step is a completion run with no repair claim on the head, whether
    it ends in a test repair is known only after it runs: it runs, records and
    routes a failure as without the option, and the repair of a failed
    completion test or a failed required check opened or retried in this call
    gets the text. When no repair is opened the answer also carries
    ADVANCE_GUIDANCE_NOT_TEST_REPAIR; test_repair_guidance in the answer says
    whether the text was used, for which kind, and that the completion step ran.
    """
    if owner_acceptance is not None and not merge:
        # An Owner acceptance is only for a merge; refuse before anything runs.
        return _advance_refused(task_id, 'OWNER_ACCEPTANCE_REQUIRES_MERGE')
    if executor_task is not None and (not merge or owner_exception is None):
        return _advance_refused(task_id, _executor_override_code())
    if owner_exception is not None and not merge:
        return _advance_refused(task_id, 'OWNER_EXCEPTION_REQUIRES_MERGE')
    guidance = options.pop('test_repair_guidance', None)
    if guidance is not None:
        code = _guidance_refusal(guidance)
        if code is not None:
            return _advance_refused(task_id, code)
    store = TaskStore() if store is None else store
    delivered, completion_ran, after_completion = [], [], False

    def say_guidance_use(result):
        # #4295: say whether the completion step ran and the text was used.
        codes = result['codes'] if type(result.get('codes')) is list else None
        if not delivered and codes is not None and ADVANCE_GUIDANCE_NOT_TEST_REPAIR not in codes:
            # The plan pass named a test repair but this step opened none; the
            # result says the guidance was not used.
            result = dict(result, codes=[*codes, ADVANCE_GUIDANCE_NOT_TEST_REPAIR])
        if after_completion:
            result = dict(result, test_repair_guidance={
                'kind': delivered[-1] if delivered else TEST_REPAIR_KIND_COMPLETION,
                'used': bool(delivered), 'completion_step_ran': bool(completion_ran),
                **({} if delivered else {'note': GUIDANCE_NOT_USED_NOTE})})
        return result

    with contextlib.ExitStack() as held:
        lease = getattr(store, 'advance_lease', None)
        if callable(lease):
            try:
                held.enter_context(lease(task_id))
            except Exception as exc:
                code = getattr(exc, 'task_store_error_code', None)
                return _advance_refused(task_id, 'TASK_ADVANCE_LEASE_BUSY'
                                        if code == 'TASK_ADVANCE_LEASE_BUSY'
                                        else 'TASK_RECORD_UNAVAILABLE')
        if guidance is not None:
            planned, probe = _guidance_plan_step(
                task_id=task_id, store=store, merge=merge,
                owner_acceptance=owner_acceptance, owner_exception=owner_exception,
                executor_task=executor_task, publish_git_runner=publish_git_runner,
                publish_gh_runner=publish_gh_runner, merge_gh_runner=merge_gh_runner,
                options=options)
            if test_place_selection.SettingsFilesRetired.code in planned.get('codes', ()):
                return planned
            test_repair = _planned_test_repair(planned, probe)
            if test_repair is None:
                return _advance_refused(task_id, ADVANCE_GUIDANCE_NOT_TEST_REPAIR)
            after_completion = test_repair['depends_on_completion_step']
            repair_review_call = _with_test_repair_guidance(
                repair_review_call or review_repair.repair_review, guidance, delivered,
                guided_claims=((lambda: _guided_claims(store, task_id, guidance))
                               if after_completion else None))
            if after_completion:
                complete_call = options.get('run_task_complete_call')

                def run_task_complete_call(args, *, store):
                    completion_ran.append(True)
                    invoke = complete_call or task_submission_cli.run_task_complete
                    return invoke(args, store=store)

                options['run_task_complete_call'] = run_task_complete_call
        guard = _external_action_guard(store, task_id)
        ack_context = {}
        try:
            result = _advance_step(
                task_id=task_id, store=store, merge=merge, guard=guard,
                ack_context=ack_context,
                owner_acceptance=owner_acceptance, owner_exception=owner_exception,
                executor_task=executor_task,
                dispatch_review_call=_guarded_call(
                    guard, dispatch_review_call or review_dispatch.dispatch_review),
                repair_review_call=_guarded_call(
                    guard, repair_review_call or review_repair.repair_review),
                publish_git_runner=_guarded_runner(
                    guard, publish_git_runner or _publish_run_git, gh=False),
                installed_git_runner=publish_git_runner or _publish_run_git,
                publish_gh_runner=_guarded_runner(
                    guard, publish_gh_runner or _publish_run_gh, gh=True),
                merge_gh_runner=_guarded_runner(
                    guard, merge_gh_runner or _publish_run_gh, gh=True),
                # The label helper keeps the caller's own runner: it re-checks the
                # Task itself (I4) right before its `pr edit --add-label mac-ci`.
                label_gh_runner=merge_gh_runner,
                **options)
        except test_place_selection.SettingsFilesRetired as exc:
            return _advance_refused(task_id, exc.code)
        except _ExternalActionRefused as refused:
            result = _advance_refused(task_id, refused.code)
            return say_guidance_use(result) if completion_ran else result
        if guidance is not None and type(result) is dict:
            result = say_guidance_use(result)
        if ack_context.get('project_merge'):
            return result
        # Still under the advance lease.
        result = _ack_remote_test_events(result, store, task_id, ack_context)
        result = _ack_reviewer_events(result, store, task_id, ack_context)
        result = _ack_lineage_events(result, store, task_id, ack_context)
        return _ended_task_worktrees(result, store, task_id)


# #1019: read-only plan mode (`task advance --plan`). The plan runs the same
# _advance_step decision with plan=True and stops before the first side effect.
PLAN_ACTION_BLOCKED = 'PLAN_ACTION_BLOCKED'
PLAN_REQUIRES_GIT_FETCH = 'PLAN_REQUIRES_GIT_FETCH'
# The only git and gh commands a plan may run; every other one stops it.
_PLAN_GIT_READS = frozenset(('cat-file', 'rev-parse'))
_PLAN_GH_READS = (['pr', 'list'], ['pr', 'view'])
# Steps whose real run starts with a side effect right after the decision.
# (A review repair has read-only checks first, so it stops later.)
_PLAN_ACTION_STEPS = frozenset((
    'RUN_REMOTE_TEST', 'DISPATCH_REVIEW', 'RECORD_REVIEW_RESULT', 'RUN_TASK_COMPLETE',
    'PUBLISH'))
# Steps the real advance re-checks the Task lineage for before it acts.
_PLAN_EXTERNAL_STEPS = frozenset((
    'RUN_REMOTE_TEST', 'DISPATCH_REVIEW', 'REPAIR_REVIEW', 'REPAIR_RETRY', 'PUBLISH'))


class _PlanStop(BaseException):
    """A plan cannot go on without a side effect; it ends the plan with its code.

    A BaseException, so no step's ``except Exception`` turns it into another
    decision.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _plan_blocked(*_args, **_kwargs):
    """Stands in for every action call and guard of a plan."""
    raise _PlanStop(PLAN_ACTION_BLOCKED)


def _plan_runner(runner, *, gh):
    """Wrap a git or gh runner so a plan can only read with it."""
    def run(root, args, *rest, **kwargs):
        if gh:
            allowed = list(args[:2]) in _PLAN_GH_READS
        else:
            allowed = bool(args) and args[0] in _PLAN_GIT_READS
        if not allowed:
            raise _PlanStop(PLAN_REQUIRES_GIT_FETCH
                            if not gh and list(args[:1]) == ['fetch'] else
                            PLAN_ACTION_BLOCKED)
        return runner(root, args, *rest, **kwargs)
    return run


def _plan_main_commit(git_runner):
    """The plan's ensure_main_commit: require the commit locally, never fetch it.

    A real advance may fetch a missing commit before its artifact-chain
    precheck; a plan cannot, so it reports that it does not know the step.
    """
    def require(root, sha):
        try:
            found = git_runner(root, ['cat-file', '-e', f'{sha}^{{commit}}'])
        except Exception:
            found = None
        if getattr(found, 'returncode', 1) != 0:
            raise _PlanStop(PLAN_REQUIRES_GIT_FETCH)
        return True
    return require


def _plan_action(record, step, codes):
    """The plan result for a step a real advance would now act on."""
    refusal = external_action_refusal(record) if step in _PLAN_EXTERNAL_STEPS else None
    if refusal is not None:
        return {'step': 'REFUSED', 'codes': [refusal]}
    return {'step': step, 'codes': list(codes)}


def _claim_version(claim):
    """The integer version of one review claim, or None when it names none."""
    version = review_classify.recorded_version(claim) if type(claim) is dict else None
    return version if type(version) is int and not isinstance(version, bool) else None


def _next_review_version(record, rerun_version, head=None):
    """The version the next review dispatch will use (the dispatch rule)."""
    if rerun_version is not None:
        return rerun_version
    versions = [_claim_version(c) for c in _claims(record)]
    return _next_version([v for v in versions if v is not None],
                         head is not None and _security_pass_at_head(record, head))


def _redispatch_attribution(from_version, reason, to_version, to_codes=None):
    """#3227: name the version whose refusal caused a re-dispatch.

    The flat codes keep their existing order (REVIEW_REDISPATCHED, reason, then
    the new version's own codes). This record ties the reason to the refused
    version and keeps the new version's own outcome codes apart, so an earlier
    version's reason is never read as the new version's outcome.
    """
    old = f'v{from_version}' if from_version is not None else 'the previous claim'
    new = f'v{to_version}' if to_version is not None else 'the new version'
    attribution = {
        'from_version': from_version,
        'reason': reason,
        'to_version': to_version,
        'note': f'{old} was refused: {reason}; {new} is dispatched as a new run. '
                f'The reason belongs to {old}, not to {new}.',
    }
    if to_codes is not None:
        attribution['to_version_codes'] = list(to_codes)
    return attribution


def _plan_unacked(result, _record, _store, _result_head):
    """The plan's _ack_consumed_events: acknowledge nothing."""
    return result


def plan_advance(*, task_id, store=None, merge=False, owner_acceptance=None,
                 owner_exception=None, executor_task=None, publish_git_runner=None,
                 publish_gh_runner=None, merge_gh_runner=None, **options):
    """Return the step the next real advance would take, without taking it.

    #1019: the same inputs, step decision and artifact-chain precheck as
    advance. No dispatch, publish, push, merge, claim, acknowledgement, event
    write or TaskStore write happens, and no advance lease is taken, so a plan
    never makes a real advance busy. The answer is advisory only: the real
    advance decides again under its own locks, and an action it starts may
    still refuse or end in another step. A decision that needs a git fetch is
    PLAN_UNKNOWN.

    #4295: with test_repair_guidance the plan names the test repair that would
    use the text (test_repair_guidance: kind and retry), or gives the refusal
    the real advance gives (the repair function's guidance code, or
    ADVANCE_GUIDANCE_NOT_TEST_REPAIR). For a completion run with no repair
    claim on the head it says the use depends on the completion step
    (depends_on_completion_step), since the plan runs nothing.
    """
    def answer(result):
        codes = result.get('codes')
        planned = {'task_id': task_id, 'plan': True, 'advisory': True,
                   'step': result.get('step'),
                   'codes': list(codes) if type(codes) is list else []}
        if test_place_selection.SettingsFilesRetired.code in planned['codes']:
            planned['result'] = result.get('result')
        if type(result.get('redispatch')) is dict:
            planned['redispatch'] = dict(result['redispatch'])
        if type(result.get('security_review_version')) is int:
            # #3880: the plan names the security review the real advance
            # dispatches. Only that step sets security_review_version (always
            # with the security kind), so the kind is written here from the
            # module constant, never read back from the result (#2680 guard).
            planned['review_kind'] = review_classify.KIND_SECURITY
            planned['security_review_version'] = result['security_review_version']
        if (('MERGE_PR_CONFLICT' in planned['codes'] or
                COMPLETED_REVIEW_RESULT_UNRECORDABLE in planned['codes'] or
                MAC_CI_LABEL_NO_RUN in planned['codes']) and
                type(result.get('next')) is str):
            # #3270, #3280: the stop names its next step, as the real advance does.
            planned['next'] = result['next']
        if (('MERGE_PR_CONFLICT' in planned['codes'] or
                'PROJECT_PULL_REQUEST_CONFLICT' in planned['codes'] or
                PROJECT_REPAIR_CHAIN_UNSUPPORTED in planned['codes'] or
                NOT_TESTED_AUTO_MERGE_FORBIDDEN in planned['codes'] or
                formal_review_setting.SECURITY_REVIEW_REQUIRED in planned['codes']) and
                type(result.get('message')) is str):
            planned['message'] = result['message']
        if (PROJECT_CHECK_FAILED in planned['codes'] or
                REQUIRED_CHECK_FAILED in planned['codes'] or
                planned['step'] in (REPAIR_PROJECT_CHECK, 'WAITING_REPAIR')):
            # #5112, #5187: the failed check and its repair, in the words of the real advance.
            planned.update({key: result[key] for key in ('check', 'head', 'message')
                            if type(result.get(key)) is str})
        if ('MERGE_PR_CONFLICT' in planned['codes'] and
                type(result.get('conflict')) is dict):
            planned['conflict'] = result['conflict']
        if type(result.get('check_causes')) is list:
            # #2793: the unknown GitHub checks, as the real advance names them.
            planned['check_causes'] = result['check_causes']
            if type(result.get('message')) is str:
                planned['message'] = result['message']
        if ((SAME_OUT_OF_WRITE_FAILURE in planned['codes'] or
                SAME_OUT_OF_READ_FAILURE in planned['codes']) and
                type(result.get('next')) is str):
            # #3319, #3610: the stop names its modules and next step, as the real
            # advance does.
            planned['next'] = result['next']
            planned['result'] = result.get('result')
        if TASK_ADVANCE_CONTINUED in planned['codes']:
            # #4116: the refusal names the Task to rerun, as the real advance does.
            if type(result.get('next')) is str:
                planned['next'] = result['next']
            planned['result'] = result.get('result')
        if (VERDICT_POST_IN_PROGRESS in planned['codes'] and
                type(result.get('next')) is str):
            # #3273: the wait names its detail and next step, as the real advance does.
            planned['next'] = result['next']
            planned['result'] = result.get('result')
        if (('REMOTE_TEST_UNREACHABLE' in planned['codes'] or
                REMOTE_TEST_HOSTED_UNAVAILABLE in planned['codes'] or
                any(code in planned['codes'] for code in _HOSTED_REFUSAL_CODES)) and
                type(result.get('next')) is str):
            # #3560 slice S1, #3662: the stop/wait names the explicit switch
            # instruction or named-refusal Owner message.
            planned['next'] = result['next']
            planned['result'] = result.get('result')
        if ('DEVELOPER_START_FAILED' in planned['codes'] and
                type(result.get('next')) is str):
            # #3495 B3: the stop names its repair Task and task retry-start command.
            planned['next'] = result['next']
            planned['result'] = result.get('result')
        return planned

    if owner_acceptance is not None and not merge:
        return answer(_advance_refused(task_id, 'OWNER_ACCEPTANCE_REQUIRES_MERGE'))
    if executor_task is not None and (not merge or owner_exception is None):
        return answer(_advance_refused(task_id, _executor_override_code()))
    if owner_exception is not None and not merge:
        return answer(_advance_refused(task_id, 'OWNER_EXCEPTION_REQUIRES_MERGE'))
    guidance = options.pop('test_repair_guidance', None)
    if guidance is not None:
        # #4295: the same refusals as the real advance, without a write.
        code = _guidance_refusal(guidance)
        if code is not None:
            return answer(_advance_refused(task_id, code))
    store = TaskStore() if store is None else store
    step_kwargs = dict(
        task_id=task_id, store=store, merge=merge, owner_acceptance=owner_acceptance,
        owner_exception=owner_exception, executor_task=executor_task,
        publish_git_runner=publish_git_runner, publish_gh_runner=publish_gh_runner,
        merge_gh_runner=merge_gh_runner, options=options)
    if guidance is None:
        return answer(_plan_step(**step_kwargs))
    result, probe = _guidance_plan_step(**step_kwargs)
    if test_place_selection.SettingsFilesRetired.code in result.get('codes', ()):
        return answer(result)
    test_repair = _planned_test_repair(result, probe)
    if test_repair is None:
        return answer(_advance_refused(task_id, ADVANCE_GUIDANCE_NOT_TEST_REPAIR))
    planned = answer(result)
    planned['test_repair_guidance'] = test_repair
    if test_repair['depends_on_completion_step']:
        planned['test_repair_guidance'] = dict(test_repair, note=GUIDANCE_DEPENDS_NOTE)
    return planned


def _plan_step(*, task_id, store, merge, owner_acceptance, owner_exception, executor_task,
               publish_git_runner, publish_gh_runner, merge_gh_runner, options):
    """The plan's _advance_step run: read-only runners, every action call blocked."""
    # Every action call is replaced, whatever the caller passed.
    options = dict(options)
    options.update(dict.fromkeys((
        'dispatch_review_call', 'repair_review_call', 'record_review_result_call',
        'relay_verdict_call', 'run_task_complete_call', 'record_github_event_call',
        'record_result_call', 'ci_rerun_call'), _plan_blocked))
    merge_runner = _plan_runner(merge_gh_runner or _publish_run_gh, gh=True)
    try:
        return _advance_step(
            task_id=task_id, store=store, merge=merge, guard=_plan_blocked, plan=True,
            ack_context={}, owner_acceptance=owner_acceptance,
            owner_exception=owner_exception, executor_task=executor_task,
            publish_git_runner=_plan_runner(publish_git_runner or _publish_run_git,
                                            gh=False),
            publish_gh_runner=_plan_runner(publish_gh_runner or _publish_run_gh, gh=True),
            merge_gh_runner=merge_runner, label_gh_runner=merge_runner, **options)
    except test_place_selection.SettingsFilesRetired as exc:
        return _advance_refused(task_id, exc.code)
    except _PlanStop as stopped:
        return {'step': 'PLAN_UNKNOWN', 'codes': [stopped.code]}


def _guidance_plan_step(**step_kwargs):
    """#4295: (plan result, probe) of a plan pass that records a planned test repair."""
    probe = {}
    token = _TEST_REPAIR_PROBE.set(probe)
    try:
        result = _plan_step(**step_kwargs)
    except Exception:
        # A plan pass that cannot decide never admits the guidance.
        result, probe = {'step': 'PLAN_UNKNOWN', 'codes': []}, {}
    finally:
        _TEST_REPAIR_PROBE.reset(token)
    return result, probe


def _advance_step(*, task_id, store, guard, pr_number=None, integration_pr=None,
                  merge=False, reviewer_session_done=False, dispatch_review_call,
                  record_review_result_call=None, repair_review_call, relay_verdict_call=None,
                  run_task_complete_call=None, record_github_event_call=None,
                  github_get=None, cwd=None, publish_git_runner, publish_gh_runner,
                  record_result_call=None, merge_gh_runner, label_gh_runner=None,
                  owner_acceptance=None, owner_exception=None, executor_task=None,
                  sleep_fn=None, sleep=None, ci_job_log_fetch=None, job_log_fetch=None,
                  profile=_UNSET, ack_context=None, plan=False, installed_git_runner=None,
                  remote_test_host=None, ci_rerun_call=None):
    """One advance step; the caller holds the advance lease and passes guarded runners.

    installed_git_runner is the unguarded git runner for the installed-checkout
    fast-forward after a merge (#1019): that update acts on the canonical
    checkout, not on the Task, and runs after the merge has closed a lineage
    member, so the Task's external-action guard (I4) would refuse its fetch.

    ack_context carries to _ack_remote_test_events, _ack_reviewer_events and
    _ack_lineage_events what this call read at its start, whether it published
    or failed, and the (PR, merge SHA) of a merge it verified and recorded.

    plan (#1019, only from plan_advance, which holds no lease and passes
    read-only runners) makes the same decision and returns before any side
    effect.
    """
    ack_context = {} if ack_context is None else ack_context
    plan_kwargs = {'plan': True} if plan else {}
    chain_kwargs = ({'main_commit_call': _plan_main_commit(publish_git_runner)}
                    if plan else {})
    consume = _plan_unacked if plan else _ack_consumed_events
    if ci_job_log_fetch is None:
        ci_job_log_fetch = job_log_fetch
    try:
        record = store.get(task_id)
    except Exception:
        return _advance_refused(task_id, 'TASK_RECORD_UNAVAILABLE')
    # A project merge is terminal even after lifecycle retire removes D6.
    if type(record) is dict and record.get('project_id'):
        from .trust import PROJECT_ENV
        if os.environ.get(PROJECT_ENV) == record['project_id']:
            if (merge or pr_number is not None or integration_pr is not None or
                    executor_task is not None):
                return _advance_refused(task_id, PROJECT_STEP_UNSUPPORTED)
            attempt = record.get('merge_attempt') or {}
            published = record.get('published_pr') or {}
            if (attempt.get('state') == 'MERGED' and attempt.get('pr') == published.get('pr')
                    and attempt.get('head_sha') == published.get('head_sha')):
                ack_context['project_merge'] = True
                return _close_project_check_repair(
                    dict(task_id=task_id, step='PROJECT_MERGE_DONE', result=None,
                         next='PROJECT_MERGE_DONE', codes=['PROJECT_MERGE_DONE'], acked=[]),
                    store, record, plan)
    # #4116: refuse before any step when another live Task continues this one.
    # The check runs under the caller's advance lease (plan mode reads only).
    # #4116 follow-up: a check that cannot read a record is not made; it refuses with
    # its own code and takes no step.
    # Security review v93 F1: a real advance tries the continues lock shared,
    # without waiting, so its check may keep the links summary current; busy,
    # it checks unlocked as before and writes nothing. A plan takes no lock
    # and writes nothing in the Task store.
    if callable(getattr(store, 'task_ids', None)):
        try:
            with (contextlib.nullcontext() if plan
                  else lineage_counts.continues_summary_hold(store)):
                newest, continued = _newest_live_continuation(store, task_id)
        except Exception:
            return _continuation_unchecked_refusal(task_id, merge=merge)
        if continued:
            return _continued_refusal(task_id, newest, merge=merge)
    # #1019: taken now, so an outcome stored during this call is not in it.
    read_outcomes = _outcome_digests(record)
    lineage = record.get('lineage') if isinstance(record, dict) else None
    lineage_refusal = external_action_refusal(record)
    if lineage_refusal == 'TASK_LINEAGE_PENDING':
        # #1781 (I4): a split reservation made before this advance took its lease;
        # refuse before any D6, PR, review, claim or GitHub read.
        if merge:
            return dict(_merge_refusal('TASK_LINEAGE_PENDING'), task_id=task_id,
                        next='MERGE_REFUSED', acked=[])
        return _advance_refused(task_id, 'TASK_LINEAGE_PENDING')
    if merge and lineage_refusal is not None:
        # #1502 WP-D D10: refuse before any D6, PR, review or claim read.
        code = _MERGE_LINEAGE_CODES.get(lineage_refusal, 'MERGE_LINEAGE_UNKNOWN')
        refused = dict(_merge_refusal(code), task_id=task_id, next='MERGE_REFUSED', acked=[])
        if not plan and type(lineage) is dict and lineage.get('state') == 'CLOSED':
            # D10f2 replay: an already merged, CLOSED member retries a failed roll-up.
            _lineage_after_merge(refused, store, task_id, record)
        return refused
    if lineage_refusal is not None and not (
            type(lineage) is dict and lineage.get('state') == 'CLOSED'):
        # PR #1789 v91 F1 (CWE-841): a DROPPED, STOPPED or FAILED_FINAL Task takes
        # no further step; PR #1794 v91 F1 (I4 allowlist): nor does a PARKED ROOT
        # (TASK_LINEAGE_PARKED) or a Task in any unknown lineage state
        # (TASK_LINEAGE_UNKNOWN). Refused before any D6, PR, review or GitHub
        # read. A CLOSED Task keeps its read-only record path; the per-action
        # guard refuses its every external action.
        return _advance_refused(task_id, lineage_refusal)
    # #2793 piece 3b: project mode is decided once, before any worktree read.
    try:
        project = _project_mode(record)
    except _ProjectModeRefused as refused:
        return _advance_refused(task_id, refused.code)
    if project is not None:
        if record.get('published_pr') is not None:
            ack_context['project_merge'] = True
            return _close_project_check_repair(
                _advance_project_merge(project, record, store, guard, plan, dispatch_review_call,
                                       repair_review_call, record_result_call),
                store, record, plan)
        if _pr_number(record, None) is not None:
            return _advance_refused(task_id, PROJECT_STEP_UNSUPPORTED)
    # #2793 A13.0 slice 6: resolve the CI profile once per step. None (invalid)
    # is passed down, so each CI site refuses with MERGE_CI_PROFILE_INVALID.
    try:
        ci = _resolve_ci_profile(profile)
    except mac_full_due.ProfileError:
        ci = None
    ack_context['read_outcomes'] = read_outcomes
    if project is not None:
        github_get = _project_gh_refused
    ack_context['github_get'] = (task_completion._github_get if github_get is None
                                 else github_get)
    ack_context['review_events'] = _review_event_ids(record)
    ack_context['lineage'] = _lineage_ack_start(store, record)
    recovered =_recorded_merge_lineage_close(record, store, task_id, pr_number, github_get,
                                             **plan_kwargs)
    if recovered is not None:
        return recovered
    if integration_pr is None:
        closed_head = _closed_train_member_head(record, task_id, store)
        if closed_head is not None:
            return consume(
                {'task_id': task_id, 'step': 'CLOSED', 'result': None,
                 'next': 'CLOSED', 'codes': []}, record, store, closed_head)
    completion_executor = (record.get('completion') or {}).get('executor_task_id')
    if executor_task is not None and type(completion_executor) is str and executor_task != completion_executor:
        return consume(_merge_refusal('OWNER_EXCEPTION_EXECUTOR_MISMATCH'),
                       record, store, None)
    active_executor = completion_executor or executor_task
    using_executor_task = bool(owner_exception is not None and type(executor_task) is str)
    # #1817 (Codex v995 on PR #1514, CWE-863): an owner-exception merge always
    # checks the executor identity, whether or not --executor-task was given.
    exception_merge = bool(merge and owner_exception is not None)
    executor_task = active_executor
    number = _pr_number(record, pr_number)
    get = task_completion._github_get if github_get is None else github_get
    if using_executor_task:
        d6 = _d6_snapshot(record, executor_task, allow_cwd_fallback=True, cwd=cwd)
    elif project is not None:
        d6 = (_d6_snapshot(record, executor_task, project=project)
              if type(executor_task) is str else
              {'state': 'D6_BINDING_UNAVAILABLE', 'code': 'D6_BINDING_UNAVAILABLE'})
        if d6.get('state') == 'D6_BINDING_UNAVAILABLE':
            code = d6.get('code') if type(d6.get('code')) is str else 'D6_BINDING_UNAVAILABLE'
            return _advance_refused(task_id, code)
        try:
            project_runner = _project_git_runner(project, d6)
        except Exception as exc:
            return _advance_refused(task_id, _refusal(exc, 'completion_code'))
        # Every Git command of this step in the worktree goes through the
        # protected runner. Keep the general GitHub runners disabled.
        publish_git_runner = (_plan_runner(project_runner, gh=False) if plan else
                              _guarded_runner(guard, project_runner, gh=False))
        installed_git_runner = publish_git_runner
        publish_gh_runner = merge_gh_runner = label_gh_runner = _project_gh_refused
        chain_kwargs = dict(chain_kwargs, project=project)
        if 'project_check_repair' in record:
            repaired = _project_check_repair_step(
                project, record, store, guard, plan, d6, executor_task, publish_git_runner,
                record_result_call)
            if repaired is not None:
                return repaired
    else:
        d6 = _d6_snapshot(record, executor_task) if type(executor_task) is str else None
    if type(d6) is dict and d6.get('code') == PROJECT_MODE_MISMATCH:
        # Own mode on a worktree record that names a project.
        return _advance_refused(task_id, PROJECT_MODE_MISMATCH)
    recovered_pr = False
    # #2793 piece 3b: the lookup of an already published PR is left out in
    # project mode (it calls the GitHub command line tool in the worktree).
    if (project is None and
            number is None and type(d6) is dict and d6.get('dirty') is False and
            type(d6.get('root')) is str and d6.get('root') and
            type(d6.get('branch')) is str and d6.get('branch') and
            type(d6.get('result_head')) is str and
            d6.get('recorded_result_head') == d6.get('result_head')):
        number = _find_published_pr(
            _publish_run_gh if publish_gh_runner is None else publish_gh_runner,
            d6['root'], d6['branch'], d6['result_head'])
        recovered_pr = number is not None
    try:
        pr = _pr_snapshot(number, get) if number is not None else None
        if type(pr) is dict and pr.get('number') != number:
            pr = None
    except Exception:
        pr = None
    published = record.get('published_pr')
    if (not merge and pr_number is not None and type(pr) is dict and
            pr.get('mergeable_state') == 'dirty' and type(published) is dict and
            published.get('pr') == number and type(pr.get('head')) is dict and
            (published.get('head_sha') == pr['head'].get('sha') or
             (type(d6) is dict and d6.get('result_head') != pr['head'].get('sha'))) and
            not _dirty_bound_pr(pr, number, d6, record)):
        # An explicit retry on a bound conflict must never publish local edits.
        return _advance_refused(task_id, 'PUBLISH_D6_MISMATCH')
    if not merge and _dirty_bound_pr(pr, number, d6, record):
        # #3213: GitHub starts no Mac CI run on a PR conflicting with main, so a
        # WAITING_CI wait would never end. Only an explicit bound PR may take
        # the digest recovery step before any label, review or EC2 action.
        # An explicit merge keeps its merge gate, which already reports
        # MERGE_PR_CONFLICT as a MERGE_REFUSED step.
        stop = {'task_id': task_id, 'step': 'STOPPED', 'result': None,
                'next': 'STOPPED', 'codes': ['MERGE_PR_CONFLICT']}
        main = _guidance_candidate(d6, pr, publish_git_runner, plan=plan)
        if main and integration_pr is None and d6.get('task_id') == executor_task:
            if pr_number is None:
                stop['next'] = f'llmtool task advance {task_id} --pr {number}'
            elif plan:
                return {'step': 'RESOLVE_GUIDANCE', 'codes': []}
            else:
                return _resolve_guidance(record, store, d6, number, main,
                                         publish_git_runner, guard, record_result_call, get)
        else:
            stop['message'] = _conflict_reapply_message(task_id, number)
            report = _conflict_report(d6)
            if report is not None:
                stop['conflict'] = report
        return stop
    if (not plan and ci is not None and type(number) is int and number >= 1 and
            type(d6) is dict and type(d6.get('result_head')) is str and
            _ci_rerun_pass_pending(
                record, task_id, d6['result_head'], ci.macos_check)):
        mac_passed_run = _newest_check_run(d6['result_head'], ci.macos_check, get)
        if (type(mac_passed_run) is dict and
                mac_passed_run.get('conclusion') == 'success'):
            _record_ci_rerun_passed(
                store, record, task_id, number, d6['result_head'], ci.macos_check)
    related = {'events': record.get('completion_events', []),
               'repair_claims': record.get('review_repair_claims', [])}
    repair_claims = []
    for claim in related['repair_claims']:
        if type(claim) is not dict:
            continue
        repair_record = None
        try:
            repair_record = store.get(claim['repair_task_id'])
            repair_state = (derive_advance_repair_state(repair_record, d6=d6)
                            if type(repair_record) is dict else 'RECORD_UNAVAILABLE')
        except Exception:
            repair_state = 'RECORD_UNAVAILABLE'
        extra = {}
        if repair_state == 'UNKNOWN' and claim.get('state') == 'DISPATCHED':
            try:
                extra['unknown_reason'] = unknown_repair_reason(repair_record, claim, d6, pr)
            except Exception:
                extra['unknown_reason'] = 'REPAIR_OUTCOME_CHECK_FAILED'
        repair_claims.append(dict(claim, repair_state=repair_state, **extra))
    related['repair_claims'] = repair_claims
    try:
        review_outcomes = _review_outcomes(record, _claims(record), get)
        related['events'] = list(related['events']) + review_outcomes
    except Exception:
        # Advance may proceed from persisted reviewer events when GitHub is unavailable.
        pass
    delta_root = (d6.get('root') if type(d6) is dict else None) or cwd or os.getcwd()
    merged = _merged_review_target(record, _claims(record), related['events'], pr,
                                    integration_pr, get, root=delta_root,
                                    git_runner=publish_git_runner)
    if merged is not None:
        merge_number, merge_sha = merged
        if plan:
            return {'step': 'CLOSED', 'codes': []}
        import hashlib
        event_id = hashlib.sha256(
            f'GITHUB\0merge\0{merge_number}\0{merge_sha}'.encode()).hexdigest()[:32]
        invoke = record_github_event_call or github_events._record
        try:
            invoke(store, record, 'github-task-advance', event_id,
                   merge_number, None, 'merge', 'MERGED', merge_sha)
            ack_context['verified_merge'] = (merge_number, merge_sha)
            # #2491: a lineage member merged outside `advance --merge` closes on
            # the next advance, from the merge event recorded here
            # (_recorded_merge_lineage_close).
            closed = _lineage_after_merge(
                {'task_id': task_id, 'step': 'CLOSED', 'result': None,
                 'next': 'CLOSED', 'codes': []}, store, task_id, record,
                merged_pr=merge_number)
            return _ack_consumed_events(
                closed, record, store,
                d6.get('result_head') if type(d6) is dict else None)
        except Exception as exc:
            return _ack_consumed_events(
                {'task_id': task_id, 'step': 'REFUSED', 'result': None,
                 'next': 'REFUSED', 'codes': [_refusal(exc, 'completion_code') if
                     getattr(exc, 'completion_code', None) else
                     _refusal(exc, 'task_store_error_code')]}, record, store,
                d6.get('result_head') if type(d6) is dict else None)
    if merge:
        if exception_merge:
            if type(executor_task) is not str or not executor_task:
                # #1817: no completion executor and no --executor-task; the
                # executor identity cannot be established, so nothing merges.
                return consume(
                    _merge_refusal('OWNER_EXCEPTION_EXECUTOR_UNKNOWN'),
                    record, store, None)
            if (type(d6) is not dict or d6.get('state') == 'D6_BINDING_UNAVAILABLE' or
                    d6.get('task_id') != executor_task or
                    d6.get('trusted_agent_id') != 'pm-deterministic' or
                    not (d6.get('registration_state') == 'ACTIVE' or d6.get('state') == 'ACTIVE') or
                    d6.get('dirty') is True or d6.get('state') == 'DIRTY' or
                    type(d6.get('result_head')) is not str or
                    d6.get('recorded_result_head') != d6.get('result_head')):
                return consume(
                    _merge_refusal('OWNER_EXCEPTION_EXECUTOR_INVALID'),
                    record, store,
                    d6.get('result_head') if type(d6) is dict and type(d6.get('result_head')) is str else None)
        if type(d6) is not dict or type(d6.get('result_head')) is not str:
            return consume(_merge_refusal('MERGE_D6_UNAVAILABLE'),
                           record, store, None)
        if d6.get('dirty') is True or d6.get('state') == 'DIRTY':
            return consume(_merge_refusal('MERGE_D6_NOT_CLEAN'),
                           record, store, d6['result_head'])
        if d6.get('recorded_result_head') != d6['result_head']:
            return consume(_merge_refusal('MERGE_STALE_HEAD'),
                           record, store, d6['result_head'])
        replay = _stored_merge_replay(record, number, d6['result_head'], pr)
        if replay is not None:
            # A stored MERGED attempt whose PR GitHub reports merged at that head:
            # nothing merges again; only the lineage close is replayed (D10f2), so
            # a close that failed after the merge (e.g. LINEAGE_LOCK_BUSY) can be
            # retried. lineage_close_merged is idempotent.
            replay.update(task_id=task_id, next=replay['step'])
            if not plan:
                _lineage_after_merge(replay, store, task_id, record)
                # #1019: a replay also fast-forwards the installed checkout.
                _fast_forward_after_merge(replay, d6, installed_git_runner or publish_git_runner)
            return consume(replay, record, store, d6['result_head'])
        merge_result = _merge_once(store=store, record=record, number=number,
            head=d6['result_head'], pr=pr, events=related['events'], github_get=get,
            gh_runner=_publish_run_gh if merge_gh_runner is None else merge_gh_runner,
            root=d6.get('root') or cwd or os.getcwd(), owner_acceptance=owner_acceptance,
            owner_exception=owner_exception,
            sleep_fn=sleep_fn, sleep=sleep, profile=ci, guard=guard, **plan_kwargs)
        if (owner_exception is None and type(number) is int and ci is not None and
                merge_result.get('step') == 'MERGE_REFUSED' and
                merge_result.get('codes') == ['MERGE_CHECKS_NOT_GREEN']):
            # #1502 WP-D D11: a failed exact-head Mac check after PASS goes to repair.
            mac_run = _newest_check_run(d6['result_head'], ci.macos_check, get)
            # #1019: an invalid repair chain dispatches no repair.
            chain_code = (None if mac_run is None else
                          _repair_chain_refusal(record, store, executor_task, d6,
                                                **chain_kwargs))
            if chain_code is not None:
                ack_context['failed'] = True
                merge_result = dict(merge_result,
                                    codes=[*merge_result['codes'], chain_code])
            routed = None
            if mac_run is not None and chain_code is None:
                routed = _route_ci_failure(
                    store=store, record=record, task_id=task_id,
                    executor_task=executor_task, number=number, d6=d6,
                    related=related, run=mac_run, fail_code='MAC_CI_FAILED',
                    github_get=get, repair_review_call=repair_review_call,
                    job_log_fetch=ci_job_log_fetch, profile=ci,
                    ci_rerun_call=ci_rerun_call,
                    publish_gh_runner=publish_gh_runner, **plan_kwargs)
            if routed is not None:
                if _ci_route_refused(routed):
                    ack_context['failed'] = True
                merge_result = {'step': routed[0], 'codes': list(routed[1]),
                                'result': routed[2]}
        merge_result.update(task_id=task_id, next=merge_result['step'])
        if 'MERGE_PR_CONFLICT' in merge_result.get('codes', []):
            if (_dirty_bound_pr(pr, number, d6, record) and
                    _guidance_candidate(d6, pr, publish_git_runner, plan=plan)):
                merge_result['next'] = f'llmtool task advance {task_id} --pr {number}'
            else:
                merge_result['message'] = _conflict_reapply_message(task_id, number)
                report = _conflict_report(d6)
                if report is not None:
                    merge_result['conflict'] = report
        merged_result = merge_result.get('result')
        if merge_result.get('step') == 'MERGED' and type(merged_result) is dict:
            # #3830 T3: an accepted same-family PASS is named in the final
            # result too; with none the result is as on main.
            from . import same_family_verdict
            same_family_verdict.add_field(
                merge_result, merged_result.get(same_family_verdict.FIELD))
        if not plan and merge_result.get('step') == 'MERGED':
            _lineage_after_merge(merge_result, store, task_id, record, merged_now=True)
            # #1019: the installed checkout must not run stale source; a refused
            # or failed fast-forward only appends its code (the merge stands).
            _fast_forward_after_merge(merge_result, d6, installed_git_runner or publish_git_runner)
            # #3989: the cleanup at the end of this call reads the squash commit
            # from the merge event.
            _record_own_merge_event(store, task_id, number, d6['result_head'], get,
                                    record_github_event_call or github_events._record)
        return consume(merge_result, record, store, d6['result_head'])
    if type(d6) is dict and d6.get('state') == 'D6_BINDING_UNAVAILABLE':
        code = d6.get('code') if type(d6.get('code')) is str else 'D6_BINDING_UNAVAILABLE'
        return consume(
            {'task_id': task_id, 'step': 'D6_BINDING_UNAVAILABLE', 'result': None,
             'next': 'D6_BINDING_UNAVAILABLE', 'codes': [code]}, record, store, None)
    if _continuation_result_empty_for_store(record, store):
        # #3490: an empty continuation result is refused here, before any publish,
        # test, review or repair step is spent on it. Nothing is written.
        ack_context['failed'] = True
        return _continuation_empty_refusal(task_id)
    # #1019: completion's chain refusal comes before any publish, EC2, review or
    # repair dispatch. No completion event is acknowledged: the PM keeps them.
    chain_code = _repair_chain_refusal(record, store, executor_task, d6, **chain_kwargs)
    if chain_code is not None:
        ack_context['failed'] = True
        return _advance_refused(task_id, chain_code)
    try:
        step = decide(record, d6, pr, related)
    except selfdev_test_backend.SelfdevTestBackendError as exc:
        ack_context['failed'] = True
        return _advance_refused(task_id, exc.code)
    if project is not None and step != 'PUBLISH':
        # Project merges already returned above. Only publish reaches this path.
        refused = _advance_refused(task_id, PROJECT_STEP_UNSUPPORTED)
        refused['decided_step'] = step
        return refused
    result, codes, refusal_dict = None, [], None
    redispatch_reason = None
    redispatch_from = None       # #3227: version of the claim whose refusal caused it
    redispatch_info = None
    ci_routed = False
    rerun_version = None
    rerun_claim = None
    rerun_contract = None
    rerun_refusal_code = None
    review_unknown_next = None
    unrecordable_stop = False    # #3270: step, codes, result and next are already set
    security_record_claim = None  # #3842: an unrecorded COMPLETED security FIX claim
    security_dispatch_version = None  # #3880: the security review this step dispatches
    if (step in ('REPAIR_REVIEW', 'REPAIR_RETRY', 'NEEDS_ATTENTION') and
            number is not None and
            _head_review_claim(record, number, d6['result_head']) is None):
        # #2602 item (p): a stale base sends the PM to update the branch, never
        # to a repair. The helper fails closed when presence is not established.
        remote_status, _, stale_receipt = _remote_repair_status(record, d6)
        if remote_status in ('FAIL', 'NOT_EXECUTED'):
            stale_base = _stale_base_remote_fail(
                stale_receipt, d6['result_head'], get)
            if stale_base is not None:
                step = REMOTE_TEST_MODULES_ABSENT_AT_HEAD
                codes = [REMOTE_TEST_MODULES_ABSENT_AT_HEAD]
                result = stale_base
    if step in _EC2_DERIVED_STEPS and _pr_docs_only(number, d6['result_head'], get):
        # #2473: a docs-only PR needs no EC2 result, whatever the EC2 record
        # says (none, FAIL, TIMEOUT, SHA_MISMATCH). The check (docs) gate below
        # still runs before any Reviewer is dispatched. A head with a Reviewer
        # claim decides identically with docs_only, so those steps are unchanged.
        try:
            step = decide(record, d6, pr, related, docs_only=True)
        except selfdev_test_backend.SelfdevTestBackendError as exc:
            ack_context['failed'] = True
            return _advance_refused(task_id, exc.code)
    # #3662: the pinned set of this head is needed before any test run or
    # review.  A real base and result head are compared; when there is nothing
    # to compare the set is complete and empty.  A partial result never runs.
    pinned_modules = ()
    if (not plan and ci is not None and
            step not in ('PUBLISH', 'DEVELOPER_ATTENTION') and type(d6) is dict):
        pinned_modules, pinned_code = _pinned_test_modules(d6)
        if pinned_code is not None:
            ack_context['failed'] = True
            return {'task_id': task_id, 'step': 'STOPPED', 'result': None,
                    'next': pinned_code, 'codes': [pinned_code]}
    if step == 'REVIEW_OUTCOME_UNKNOWN':
        # #3572 part (ii): a usage-limit UNKNOWN claim on this exact head either
        # waits for its Reviewer's availability record or, once clear, takes the
        # normal review dispatch of the next version. Any other UNKNOWN claim
        # keeps its existing step.
        quota_claim = _head_quota_review_claim(record, number, d6['result_head'])
        if quota_claim is not None:
            quota_wait = _review_quota_wait(store, record, quota_claim)
            if quota_wait is not None:
                step = REVIEW_QUOTA_WAITING_STEP
                codes = [REVIEW_QUOTA_WAITING, _FAILURE_REASON_USAGE_LIMIT]
                result = {'pr': number, 'head_sha': d6['result_head'],
                          'version': review_classify.classify_item_version(quota_claim),
                          'reviewer': quota_wait['reviewer']}
                if quota_wait.get('reset_at') is not None:
                    result['reset_at'] = quota_wait['reset_at']
                review_unknown_next = _review_quota_wait_next(quota_wait)
            else:
                step = 'DISPATCH_REVIEW'
    # A crash after GitHub creates the PR can leave the Task without its binding.
    # Only an exact-head open PR recovered from this D6 branch may fill it.
    if (not plan and recovered_pr and step not in ('PUBLISH', 'DEVELOPER_ATTENTION') and
            pr.get('state') == 'open'):
        try:
            store.record_published_pr(task_id, number, d6['result_head'])
        except Exception:
            return {'task_id': task_id, 'step': 'REFUSED', 'codes': ['PUBLISH_PR_RECORD_FAILED'],
                    'pr': number, 'head': d6['result_head']}
    if step in ('REVIEW_REDISPATCH', 'REVIEW_UNUSABLE_STOPPED'):
        # #2486: a stored refusal may be re-run exactly once even when older
        # claims exist on the head. The receipt proves the refusal and records
        # the re-run, so it can never repeat.
        candidate = _head_review_claim(record, number, d6['result_head'])
        rerun_version, rerun_refusal_code = _review_refusal_rerun(
            record, candidate, d6, pr, store, get)
        if rerun_version is not None:
            step = 'REVIEW_REDISPATCH'
            binding = record.get('task_binding')
            rerun_claim = candidate
            rerun_contract = (binding.get('contract_digest')
                              if type(binding) is dict else None)
            redispatch_reason = _failure_reason(candidate.get('failure_reason'))
            redispatch_from = _claim_version(candidate)
        elif rerun_refusal_code is not None:
            step = 'REVIEW_UNUSABLE_STOPPED'
    if step == 'REVIEW_REDISPATCH':
        unusable = _head_review_claim(record, number, d6['result_head'])
        if rerun_version is not None:
            step = 'DISPATCH_REVIEW'
        elif unusable is not None and _review_verdict_absent(unusable, get):
            step = 'DISPATCH_REVIEW'
            redispatch_reason = _failure_reason(unusable.get('failure_reason'))
            redispatch_from = _claim_version(unusable)
        else:
            step = 'REVIEW_OUTCOME_UNKNOWN'
    blocked_reviewer = None
    if step == 'REVIEWER_ATTENTION' and not reviewer_session_done:
        # #1831 P2: one redispatch of version N+1 with the other eligible Reviewer.
        blocked_reviewer = _blocked_fallback_reviewer(record, d6['result_head'])
        if blocked_reviewer is not None:
            step = 'DISPATCH_REVIEW'
            codes.extend(('REVIEW_BLOCKED', 'REVIEWER_FALLBACK'))
    gate_latest = {}
    ci_code = None
    gate_read = {}
    if step == 'DISPATCH_REVIEW':
        gate_step, ci_code = _review_ci_gate(
            number, d6['result_head'], get, latest_out=gate_latest,
            read_out=gate_read, profile=ci)
        if gate_step is not None:
            step = gate_step
            if ci_code is not None:
                codes.append(ci_code)
            if ci_code == 'NO_REQUIRED_CHECK_CAN_RUN':
                review_unknown_next = 'Resolve workflow path coverage before advancing this PR.'
                result = {'message': 'No required check can run for this pull request. '
                          'Its changed paths trigger no check workflow.',
                          'next_step': review_unknown_next}
        elif (not plan and ci is not None and
              _has_ci_rerun_marker(record, task_id, d6['result_head'],
                                   ci.linux_code_check, CI_RERUN_REQUESTED) and
              _has_ci_rerun_marker(record, task_id, d6['result_head'],
                                   ci.linux_code_check, CI_RERUN_ACCEPTED) and
              not _has_ci_rerun_marker(record, task_id, d6['result_head'],
                                       ci.linux_code_check, CI_RERUN_REFUSED) and
              not _has_ci_rerun_marker(record, task_id, d6['result_head'],
                                       ci.linux_code_check, CI_RERUN_PASSED) and
              not _has_ci_rerun_marker(record, task_id, d6['result_head'],
                                       ci.linux_code_check, CI_RERUN_FAILED)):
            # #4045: the re-run check passed; record the first failure as a chance failure.
            try:
                _record_ci_rerun_marker(
                    store, record, task_id, number, d6['result_head'],
                    ci.linux_code_check, CI_RERUN_PASSED)
                _update_ci_rerun_sidecar_outcome(
                    store, task_id, d6['result_head'], ci.linux_code_check,
                    CI_RERUN_PASSED)
            except Exception:
                pass
        failed_name = gate_latest.get('name')
        # CI_FAILED here implies a valid profile (#2793 A13.0 slice 6).
        if (step == 'CI_FAILED' and
                failed_name in (ci.linux_code_check, ci.docs_check,
                                ci.gateway_check, ci.ai_loop_check) and
                gate_latest.get('conclusion') in ('failure', 'timed_out', *_CI_ENV_CONCLUSIONS)):
            # #1502 WP-D D11, #2337: route the newest exact-head required check run before review.
            check_run = _read_check_run(d6['result_head'], failed_name,
                                        gate_latest.get('id'), get)
            if check_run is None:
                ack_context['failed'] = True
                codes.append('CI_CHECK_RUN_UNAVAILABLE')
            else:
                routed = _route_ci_failure(
                    store=store, record=record, task_id=task_id,
                    executor_task=executor_task, number=number, d6=d6, related=related,
                    run=check_run, fail_code='LINUX_CI_FAILED', github_get=get,
                    repair_review_call=repair_review_call, job_log_fetch=ci_job_log_fetch,
                    profile=ci, ci_rerun_call=ci_rerun_call,
                    publish_gh_runner=publish_gh_runner, **plan_kwargs)
                if routed is not None:
                    if _ci_route_refused(routed):
                        ack_context['failed'] = True
                    step, codes, result = routed[0], list(routed[1]), routed[2]
                    ci_routed = True
        # #2491: after the exact-head CI read, before any formal review, the EC2
        # gate also covers every test module the PR adds or changes. Unreadable
        # or inconsistent PR file data fails closed here; remote-test admission
        # never refuses for that reason and falls back to the declared modules.
        # A CI read that itself failed keeps its existing WAITING_CI outcome.
        # #4045: when _route_ci_failure requested a CI rerun (ci_routed=True,
        # step='WAITING_CI'), keep WAITING_CI instead of turning into RUN_REMOTE_TEST.
        if (not ci_routed and step in ('DISPATCH_REVIEW', 'WAITING_CI') and
                type(pr) is dict and gate_read.get('checks_readable') is True):
            pr_test_modules, pr_test_modules_code = _pr_changed_test_modules(
                number, d6['result_head'], get, pr)
            if pr_test_modules_code is not None:
                step = PR_CHANGED_TESTS_UNAVAILABLE
                if ci_code is not None and ci_code in codes:
                    codes.remove(ci_code)
                codes.append(pr_test_modules_code)
            elif pr_test_modules or pinned_modules:
                # #3662: the PR-changed test modules and the pinned modules are
                # one extra set, so the run request, the admission and the
                # receipt coverage all use it.
                extra_modules = _extra_test_modules(pr_test_modules, pinned_modules)
                try:
                    action = _pre_review_action(record, d6, pr, related, d6['result_head'],
                                                extra_modules=extra_modules)
                except selfdev_test_backend.SelfdevTestBackendError as exc:
                    ack_context['failed'] = True
                    return _advance_refused(task_id, exc.code)
                if action != 'DISPATCH_REVIEW' or step == 'DISPATCH_REVIEW':
                    if action == 'RUN_REMOTE_TEST' and ci_code in codes:
                        codes.remove(ci_code)
                    step = action
    if step == 'DISPATCH_REVIEW':
        # #2602 item n: the shared formal review dispatch step reuses the merge
        # gate's security verdict check (Task claims, REVIEWER completion events
        # and the PR's exact-head issue comments, with the same paging, ruling
        # and dispute exclusions). It runs after the step is chosen and before
        # anything is consumed or started: no re-run is recorded, no Reviewer is
        # invoked and no fallback Reviewer replaces a refused one.
        security_code = _merge_security_claim(
            record, number, d6['result_head'], related['events'], github_get=get)
        if security_code == 'MERGE_SECURITY_REVIEW_NOT_PASS':
            # #3842: a COMPLETED security FIX claim whose result is not yet
            # recorded is recorded by advance itself, with the same recording
            # step and call the formal path and `task review-result` use. The
            # call ends there (#4045); the PM starts the repair with `task repair`.
            # Nothing else about the refusal changes.
            security_record_claim = _unrecorded_security_fix_claim(
                record, number, d6['result_head'], related['events'], store,
                executor_task)
        if security_record_claim is not None:
            step = 'RECORD_REVIEW_RESULT'
            codes, result = [], None
            redispatch_reason = None
        elif security_code is not None:
            # #3880: this also covers a security review still running at the
            # head (a CLAIMED claim): nothing new is dispatched.
            step = (REVIEW_SECURITY_UNKNOWN
                    if security_code == 'MERGE_SECURITY_REVIEW_UNKNOWN'
                    else REVIEW_SECURITY_NOT_PASS)
            codes = [step]
            result = _security_merge_refusal(
                security_code, number=number, head=d6['result_head'],
                task_id=task_id)['result']
            security_action = (
                _security_fail_action(
                    record, number, d6['result_head'], store, task_id, executor_task)
                if security_code == 'MERGE_SECURITY_REVIEW_NOT_PASS' else None)
            if security_action is not None:
                review_unknown_next, result = security_action
        elif (rerun_version is None and blocked_reviewer is None and
                redispatch_reason is None and
                _security_dispatch_needed(record, number, d6['result_head'], get)):
            # #3880: the formal dispatch would be refused SECURITY_REVIEW_REQUIRED
            # (the #3628 gate, unchanged). This step dispatches the head's
            # security review instead, through the same dispatch_review entry
            # point `task review --version 9N` uses (its gates, quota, Reviewer
            # selection and claim rules). The formal review follows only after
            # a security PASS at this head.
            security_dispatch_version = _security_dispatch_version(record)
    formal_review_skipped = False
    if (step == 'DISPATCH_REVIEW' and security_dispatch_version is None and
            security_record_claim is None and not formal_review_setting.required()):
        # #4139 (Owner 2026-12-12): the tests, the exact-head CI gate and the
        # security checks above have passed; no formal review is dispatched or
        # waited for. A head that needs a security review still needs its
        # security PASS (#3628 codes); otherwise it goes on to completion, or to
        # integration once its completion is ready at this head.
        security_gate = formal_review_setting.security_gate_code(
            record, number, d6['result_head'], github_get=get)
        if security_gate is not None:
            ack_context['failed'] = True
            step, codes, result = 'REFUSED', [security_gate], None
        else:
            formal_review_skipped = True
            step = ('READY_FOR_INTEGRATION' if _completion_ready_at(record, d6['result_head'])
                    else 'RUN_TASK_COMPLETE')
            codes, result = [], None
            redispatch_reason = None
    if (step in _SECURITY_FIX_LATE_STEPS and security_record_claim is None and
            number is not None and integration_pr is None and type(pr) is dict and
            pr.get('state') == 'open' and pr.get('merged') is not True):
        # #3842 (security v92 F1): a security FIX completed after the formal PASS
        # was recorded. decide() then picks the completion or integration step,
        # never DISPATCH_REVIEW, so the check above is not reached. The same
        # record-only helper decides first (no read when it returns None, so
        # every other claim plans as before), and the same merge-gate check
        # must agree the head is NOT_PASS. A merged or integration PR is left alone.
        late_claim = _unrecorded_security_fix_claim(
            record, number, d6['result_head'], related['events'], store,
            executor_task)
        if (late_claim is not None and
                _merge_security_claim(record, number, d6['result_head'],
                                      related['events'], github_get=get) ==
                'MERGE_SECURITY_REVIEW_NOT_PASS'):
            security_record_claim = late_claim
            step = 'RECORD_REVIEW_RESULT'
            codes, result = [], None
        elif late_claim is None:
            # #4045 (security v91 F1): a security FAIL already recorded after the
            # formal PASS. The record-only lookup `task repair` itself uses
            # decides first (no read when it returns None), and the same
            # merge-gate check must agree the head is NOT_PASS. The plain
            # advance then refuses with the unchanged code and names the PM's
            # next action. It starts no repair and no completion step.
            late_action = _security_fail_action(
                record, number, d6['result_head'], store, task_id, executor_task)
            if (late_action is not None and
                    _merge_security_claim(record, number, d6['result_head'],
                                          related['events'], github_get=get) ==
                    'MERGE_SECURITY_REVIEW_NOT_PASS'):
                step = REVIEW_SECURITY_NOT_PASS
                codes = [step]
                review_unknown_next, result = late_action
    if (plan and step == 'RECORD_REVIEW_RESULT' and number is not None and
            security_record_claim is None):
        # #3270: the stored result of a COMPLETED claim is read from the Task
        # record alone, so a plan shows the stop the real advance would reach.
        stop_claim = _head_review_claim(record, number, d6['result_head'])
        # #3273: the real advance posts a Codex/AGY verdict first, so a fresh
        # caller receipt means it would wait; the plan shows that same wait.
        plan_wait = (_planned_verdict_post_wait(store, record, stop_claim)
                     if _completed_codex_claim(stop_claim) else None)
        if plan_wait is not None:
            step, unrecordable_stop = VERDICT_POST_WAIT_STEP, True
            codes = [VERDICT_POST_IN_PROGRESS]
            result = _verdict_post_wait_result(stop_claim, plan_wait)
        elif (_completed_result_unrecordable(record, stop_claim, executor_task) and
                _verdict_post_not_refused_first(record, stop_claim)):
            step, unrecordable_stop = _UNRECORDABLE_STOP_STEP, True
            codes, result, review_unknown_next = _stop_for_unrecordable(
                record, stop_claim)
    if (plan and step == 'RUN_TASK_COMPLETE' and number is not None and ci is not None and
            _has_pr_label(pr, ci.mac_label) is True):
        # #3280: a plan shows the MAC_CI_LABEL_NO_RUN stop the real advance reaches
        # at this step. stop_only never labels; any doubt keeps the plan unchanged.
        # Only a PR that already carries the label can stop, so no other plan reads more.
        try:
            mac_stop = label_mac_ci_for_skipped_check(
                task_id=task_id, store=store, pr_number=number, github_get=get,
                merge_gh_runner=label_gh_runner, cwd=cwd, stop_only=True,
                **({} if profile is _UNSET else {'profile': ci}))
        except Exception:
            mac_stop = None
        if (type(mac_stop) is dict and mac_stop.get('step') == 'STOPPED' and
                mac_stop.get('codes') == [MAC_CI_LABEL_NO_RUN]):
            return {'task_id': task_id, 'step': 'STOPPED', 'result': mac_stop.get('result'),
                    'next': MAC_CI_LABEL_NO_RUN_NEXT, 'codes': [MAC_CI_LABEL_NO_RUN]}
    if step in ('RUN_REMOTE_TEST', 'WAITING_OWNER'):
        # Retries can reach this point without reading the backend in decide().
        try:
            test_place_selection.check_unpaired()
        except test_place_selection.SettingsFilesRetired as exc:
            ack_context['failed'] = True
            return _advance_refused(task_id, exc.code)
    if plan and project is not None:
        planned_check = _planned_project_check(project, record, store, d6, executor_task)
        if planned_check is not None:
            return planned_check
    if plan and not ci_routed and step in _PLAN_ACTION_STEPS:
        # #1019: the decision is made; everything below here acts on it.
        if step == 'DISPATCH_REVIEW' and redispatch_reason is not None:
            codes.extend(('REVIEW_REDISPATCHED', redispatch_reason))
        planned = _plan_action(record, step, codes)
        if (step == 'DISPATCH_REVIEW' and security_dispatch_version is not None and
                planned.get('step') == 'DISPATCH_REVIEW'):
            # #3880: the plan names the security review the real advance dispatches.
            planned['review_kind'] = review_classify.KIND_SECURITY
            planned['security_review_version'] = security_dispatch_version
        if (step == 'DISPATCH_REVIEW' and redispatch_reason is not None and
                planned.get('step') == 'DISPATCH_REVIEW'):
            planned['redispatch'] = _redispatch_attribution(
                redispatch_from, redispatch_reason,
                _next_review_version(record, rerun_version, d6.get('result_head')))
        if (step == 'RUN_TASK_COMPLETE' and planned.get('step') == step and
                _TEST_REPAIR_PROBE.get() is not None and type(d6) is dict):
            if _completion_test_hold(record, d6, executor_task, related):
                # #4295: the stored completion failure already has a repair claim
                # on this head; the real step runs no test and routes the stored
                # failure, so the plan follows that route and calls nothing.
                _probe_completion_route(
                    store=store, record=record, fresh=record, task_id=task_id,
                    executor_task=executor_task, number=number, d6=d6,
                    related=related, github_get=get, job_log_fetch=ci_job_log_fetch,
                    profile=ci)
            else:
                # #4295: the real step runs the completion tests first; only then
                # is it known whether a failed test or check opens a repair.
                _probe_test_repair(TEST_REPAIR_KIND_COMPLETION, False, depends=True)
        return planned
    if step == 'RUN_REMOTE_TEST':
        guard()  # #1781: an EC2 run is an external action
        try:
            choice = test_place_selection.read()
            # #4203: without a deployment choice the old file never chooses
            # the place; a present old file refuses and nothing runs.
            setting = ({'backend': choice.kind} if choice else
                       selfdev_test_backend.read_unpaired_setting())
        except selfdev_test_backend.SelfdevTestBackendError as exc:
            ack_context['failed'] = True
            step = 'REFUSED'
            codes.append(exc.code)
            if isinstance(exc, test_place_selection.SettingsFilesRetired):
                return _advance_refused(task_id, exc.code)
            if isinstance(exc, selfdev_test_backend.SelfdevTestBackendFileRetired):
                result = {'message': exc.message}
        else:
            backend = setting['backend']
            hosted = selfdev_test_backend.is_hosted_backend(backend)
            # #3560 slice S2 (R5): selected only by the acknowledged setting.
            local = selfdev_test_backend.is_local_backend(backend)
            run_backend = {'local': True} if local else {'hosted': hosted}
            if remote_test_host is not None:
                # #3920: the PM's explicit host; run_remote_test refuses an
                # unknown name, or a name with a non-EC2 backend, before SSH.
                run_backend['host'] = remote_test_host
            elif choice and not (hosted or local):
                run_backend['host'] = choice.next_host(record, executor_task, d6['result_head'])
            try:
                with test_place_selection.pinned(choice):
                    remote_result = _run_remote_test(
                        store, task_id, executor_task, d6['result_head'],
                        f'refs/pull/{number}/head', number,
                        **run_backend)
                code = remote_result.get('code') if type(remote_result) is dict else None
                if code == test_place_selection.SettingsFilesRetired.code:
                    ack_context['failed'] = True
                    return _advance_refused(task_id, code)
                if type(code) is str and re.fullmatch(r'[A-Z0-9_]{1,64}', code):
                    codes.append(code)
                if (type(remote_result) is dict and
                        remote_result.get('result') in ('ADMISSION_DENIED', 'UNKNOWN')):
                    ack_context['failed'] = True
                result = {'task_id': task_id, 'executor_task': executor_task,
                          'head': d6['result_head']}
                if _names_attempt_backend(backend, backend):
                    # #3560 slice S1 (R3): the attempt just run names its backend.
                    result['backend'] = backend
                try:
                    fresh_record = store.get(task_id)
                except Exception:
                    fresh_record = None
                # #3560 slice S1 (R3): a hosted attempt that could not be confirmed
                # as started or stayed pending writes no receipt, so any receipt
                # on the head is older. This attempt's result reports its own
                # outcome, never that older receipt.
                hosted_unavailable = (hosted and code in
                                      selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)
                hosted_refused = hosted and code in _HOSTED_REFUSAL_CODES
                hosted_waiting = hosted and code == remote_test.HOSTED_RUN_NOT_LISTED
                # #3560 slice S2 (R5): likewise a local attempt that ended
                # without a receipt reports its own outcome, never an older
                # receipt on the head.
                local_no_receipt = local and not (
                    type(remote_result) is dict and
                    type(remote_result.get('receipt_digest')) is str)
                # #3920: an EC2 attempt names the host it ran on, and its result
                # is that host's result: an older receipt (from another host, or
                # from before an attempt that ended without a receipt) is never
                # reported as this attempt's result.
                run_host = _attempt_host(remote_result)
                if run_host is not None:
                    result['host'] = run_host
                summary = (None if (hosted_unavailable or hosted_refused or hosted_waiting or
                                    local_no_receipt) else
                           _remote_test_receipt_summary(fresh_record, d6['result_head']))
                if (summary is not None and run_host is not None and
                        (summary.get('host') != run_host or
                         type(remote_result.get('receipt_digest')) is not str or
                         summary.get('receipt_digest') != remote_result['receipt_digest'][:8])):
                    summary = None
                if summary is not None:
                    result['remote_test'] = summary
                    if number is not None:
                        try:
                            _post_remote_test_comment(
                                _publish_run_gh if publish_gh_runner is None else publish_gh_runner,
                                d6.get('root') or cwd or os.getcwd(), number, task_id,
                                d6, d6['result_head'], summary)
                        except Exception:
                            ack_context['failed'] = True
                            codes.append('REMOTE_TEST_COMMENT_FAILED')
                elif backend == selfdev_test_backend.BACKEND_SSH:
                    # A local outcome gets no instruction to switch backends.
                    if code in _UNREACHABLE_OUTCOME_CODES:
                        instruction = selfdev_test_backend.switch_to_hosted_instruction()
                        result['instruction'] = instruction
                        review_unknown_next = instruction
                    # #3657: a REMOTE_BUSY outcome is recorded and reported
                    # with no stop; the next advance runs the test again.
                elif hosted_unavailable:
                    if code in _HOSTED_UNAVAILABLE_START_MESSAGES:
                        message = _HOSTED_UNAVAILABLE_START_MESSAGES[code]
                        result['message'] = message
                        review_unknown_next = message
                    if (_remote_test_hosted_unavailable_count(fresh_record, d6) >=
                            selfdev_test_backend.HOSTED_UNAVAILABLE_LIMIT):
                        # #3560 slice S1 (R3): the second hosted could-not-start or
                        # pending attempt names the explicit switch back to EC2; the
                        # next advance waits. Nothing switches by itself.
                        instruction = selfdev_test_backend.switch_to_ssh_instruction()
                        result['instruction'] = instruction
                        review_unknown_next = instruction
                elif hosted_refused:
                    message = _hosted_refusal_message(code)
                    result['message'] = message
                    review_unknown_next = message
                elif hosted_waiting:
                    message = (
                        'The GitHub-hosted test start is waiting: its run is not listed yet. '
                        'To give up this start, run task remote-test with --abandon-start '
                        '(also --abandon-waiting-start, --abandon-hosted-start or '
                        '--give-up-start) for this Task, head and modules.'
                    )
                    result['instruction'] = message
                    result['message'] = message
                    review_unknown_next = message
            except Exception as exc:
                ack_context['failed'] = True
                codes.append(_refusal(exc, 'remote_test_code'))
    security_recorded = None     # #3842: the security result this call recorded
    if (step == 'RECORD_REVIEW_RESULT' and security_record_claim is not None and
            not ci_routed and not unrecordable_stop):
        # #3842: the same call `task review-result --version 9N` makes, so the
        # recorded REVIEWER event is the one the manual command records.
        invoke = record_review_result_call or review_result.record_review_result
        try:
            result = invoke(store=store, task_id=task_id, executor_task=executor_task,
                            pr_number=number, version=review_classify.recorded_version(security_record_claim),
                            reviewer_session_done=False, github_get=get)
        except Exception as exc:
            ack_context['failed'] = True
            codes.append(_refusal(exc, 'review_dispatch_code'))
        else:
            if type(result) is dict and review_classify.classify_event_outcome(result.get('state')) == review_classify.WORD_FAIL:
                # #4045: the call ends here, at RECORD_REVIEW_RESULT, as the
                # one that records a formal FAIL does. No repair starts: the PM
                # judges the findings first and starts the security repair with
                # `task repair` (with or without --guidance). The answer carries
                # what was recorded.
                security_recorded = result
    if ci_routed:
        pass   # _route_ci_failure already set the step, codes and result.
    elif unrecordable_stop:
        pass   # #3270: a plan already set the stop; nothing below acts on it.
    elif step == 'DISPATCH_REVIEW' and security_dispatch_version is not None:
        # #3880: the manual security dispatch's call (`task review --version 9N`):
        # dispatch_review with no explicit Reviewer, so it selects the security
        # Reviewer and applies every security gate, the quota check and the
        # claim rules itself. No formal Reviewer fallback replaces a refusal;
        # each refusal reaches the result under its own code.
        invoke = dispatch_review_call or review_dispatch.dispatch_review
        try:
            result = invoke(store=store, task_id=task_id, executor_task=executor_task,
                            pr_number=number, version=security_dispatch_version)
        except Exception as exc:
            ack_context['failed'] = True
            codes.append(_refusal(exc, 'review_dispatch_code'))
            failure = _failure_reason(getattr(exc, 'review_failure_reason', None))
            if failure is not None:
                codes.append(failure)
            refusal_dict = _well_formed_review_refusal(getattr(exc, 'review_refusal', None))
        if type(result) is dict:
            # The same verdict post the formal dispatch step makes below.
            review_text = result.get('review_text')
            if (result.get('state') == 'COMPLETED' and
                    type(review_text) is str and review_text and
                    _caller_posts_verdict(result)):
                try:
                    _post_review_verdict_comment(
                        _publish_run_gh if publish_gh_runner is None else publish_gh_runner,
                        d6.get('root') or cwd or os.getcwd(), number, review_text)
                except Exception:
                    ack_context['failed'] = True
                    codes.append('REVIEW_VERDICT_COMMENT_FAILED')
            if 'review_text' in result:
                result = dict(result)
                result.pop('review_text', None)
    elif step == 'DISPATCH_REVIEW':
        rerun_recorded = True
        if rerun_version is not None:
            # Record the one re-run before starting it. A crash after this point
            # cannot repeat it for the same refusal.
            rerun_recorded = review_dispatch.mark_refusal_rerun(
                store=store, task_id=task_id, claim=rerun_claim,
                contract_digest=rerun_contract, rerun_version=rerun_version)
        if not rerun_recorded:
            ack_context['failed'] = True
            step = 'REVIEW_UNUSABLE_STOPPED'
            codes.append(REVIEW_RERUN_RECORD_FAILED)
        else:
            claims = _claims(record)
            versions = [review_classify.recorded_version(c, 0) for c in claims if type(c) is dict and
                        type(review_classify.recorded_version(c)) is int]
            version = (rerun_version if rerun_version is not None
                       else _next_version(
                           versions, _security_pass_at_head(record, d6['result_head'])))
            invoke = dispatch_review_call or review_dispatch.dispatch_review
            redispatch_codes_start = None
            if redispatch_reason is not None:
                codes.extend(('REVIEW_REDISPATCHED', redispatch_reason))
                redispatch_codes_start = len(codes)
            rerun_kwargs = ({} if rerun_version is None else {'refusal_rerun': True})
            # #289: select the implicit Reviewer once and pass it explicitly, so
            # the Reviewer dispatch actually attempts is the one the fallback
            # excludes (review F1: a second selection could pick another key).
            attempted_reviewer = None
            reviewer_kwargs = ({} if blocked_reviewer is None else
                               {'reviewer': blocked_reviewer})
            if blocked_reviewer is None:
                try:
                    attempted_reviewer = review_dispatch._select_reviewer(record)
                except Exception:
                    attempted_reviewer = None
                else:
                    if attempted_reviewer is not None:
                        reviewer_kwargs = {'reviewer': attempted_reviewer}
            try:
                try:
                    result = invoke(store=store, task_id=task_id, executor_task=executor_task,
                                    pr_number=number, version=version,
                                    **reviewer_kwargs,
                                    **rerun_kwargs)
                except Exception as exc:
                    # A P2 redispatch already uses the alternate: no P1 fallback on top.
                    fallback = (None if blocked_reviewer else
                                _reviewer_fallback(record, exc, attempted_reviewer))
                    if fallback is None:
                        raise
                    # #1831 P1: one fallback per step, through dispatch_review only.
                    alternate, original = fallback
                    codes.append(original)
                    if alternate is not None:
                        codes.append('REVIEWER_FALLBACK')
                        try:
                            result = invoke(store=store, task_id=task_id,
                                            executor_task=executor_task, pr_number=number,
                                            version=version, reviewer=alternate,
                                            **rerun_kwargs)
                        except Exception as alt_exc:
                            if (getattr(alt_exc, 'review_dispatch_code', None) not in
                                    _REVIEWER_ROUTE_UNAVAILABLE):
                                # Security v91 F1: any other refusal of the alternate keeps
                                # the existing handling (failure reason, refusal receipt).
                                raise
                            codes.append(_refusal(alt_exc, 'review_dispatch_code'))
                            alternate = None
                    if alternate is None:
                        step = 'REVIEWER_UNAVAILABLE'
                        codes.append('REVIEWER_UNAVAILABLE')
            except Exception as exc:
                ack_context['failed'] = True
                codes.append(_refusal(exc, 'review_dispatch_code'))
                failure = _failure_reason(getattr(exc, 'review_failure_reason', None))
                if failure is not None:
                    codes.append(failure)
                refusal_dict = _well_formed_review_refusal(getattr(exc, 'review_refusal', None))
            if redispatch_codes_start is not None:
                # #3227: the codes after this index are the new version's own.
                redispatch_info = (redispatch_codes_start, version)
        if type(result) is dict:
            review_text = result.get('review_text')
            if (result.get('state') == 'COMPLETED' and
                    type(review_text) is str and review_text and
                    _caller_posts_verdict(result)):
                try:
                    _post_review_verdict_comment(
                        _publish_run_gh if publish_gh_runner is None else publish_gh_runner,
                        d6.get('root') or cwd or os.getcwd(), number, review_text)
                except Exception:
                    ack_context['failed'] = True
                    codes.append('REVIEW_VERDICT_COMMENT_FAILED')
            if 'review_text' in result:
                result = dict(result)
                result.pop('review_text', None)
    elif step == 'RECORD_REVIEW_RESULT' and security_record_claim is not None:
        pass   # #3842, #4045: recorded above; the call ends here and starts no repair.
    elif (step == 'RECORD_REVIEW_RESULT' and
          _completed_codex_claim(_head_record_claim(record, number, d6['result_head']))):
        # #2769 B1: post the stored Codex verdict before recording its result.
        # Without a positive comment id nothing is recorded.
        claim = _head_record_claim(record, number, d6['result_head'])
        root = (d6.get('root') if type(d6) is dict and type(d6.get('root')) is str
                else (cwd or os.getcwd()))
        comment_id, post_output = None, None
        try:
            comment_id, post_output = _post_completed_codex_reread(
                store=store, task=record, task_id=task_id, claim=claim,
                root=root, github_get=get)
        except Exception as exc:
            ack_context['failed'] = True
            codes.append(_refusal(exc, 'review_dispatch_code'))
        post_wait = _verdict_post_wait(post_output) if comment_id is None else None
        if post_wait is not None:
            # #3273: another poster holds the post. Wait; this is not a verdict
            # that failed to post, and nothing was posted here.
            step = VERDICT_POST_WAIT_STEP
            codes.append(VERDICT_POST_IN_PROGRESS)
            result = _verdict_post_wait_result(claim, post_wait)
        elif comment_id is None:
            step = 'REVIEW_NOT_POSTED'
            if 'REVIEW_VERDICT_NOT_POSTED' not in codes:
                codes.append('REVIEW_VERDICT_NOT_POSTED')
            result = {'reviewer_task': claim.get('reviewer_task'),
                      'reviewer_session_id': claim.get('native_session_id'),
                      'pr': claim.get('pr'), 'head_sha': claim.get('head_sha'),
                      'version': review_classify.recorded_version(claim)}
        else:
            try:
                result = _record_completed_codex_result(
                    store=store, task=record, claim=claim, comment_id=comment_id)
            except Exception as exc:
                ack_context['failed'] = True
                refusal = _refusal(exc, 'review_dispatch_code')
                if (refusal == 'REVIEW_RESULT_INVALID' and
                        _completed_result_unrecordable(record, claim, executor_task)):
                    # #3270: the verdict is posted; the claim's own stored result
                    # can never be recorded. Stop and name the next version.
                    step = _UNRECORDABLE_STOP_STEP
                    codes, result, review_unknown_next = _stop_for_unrecordable(
                        record, claim)
                else:
                    codes.append(refusal)
    elif step == 'RECORD_REVIEW_RESULT':
        claim = _head_review_claim(record, number, d6['result_head'])
        invoke = record_review_result_call or review_result.record_review_result
        try:
            # First check for a posted comment without creating a
            # REVIEW_BLOCKED event for a missing verdict.
            review_args = dict(store=store, task_id=task_id, executor_task=executor_task,
                               pr_number=number, version=review_classify.recorded_version(claim),
                               reviewer_session_done=False, github_get=get)
            result = invoke(**review_args)
            relay_codes, relayed = [], False
            if (type(result) is dict and result.get('state') == 'NOT_READY' and
                    claim.get('state') == 'DISPATCHED'):
                # #1568: a read-only Claude Reviewer cannot post its own verdict.
                # Post its one claim-bound transcript block unedited, then re-read.
                _, relay_code, block = (relay_verdict_call or
                                        review_transcript.unposted_verdict)(claim, record)
                if relay_code is not None:
                    relay_codes = ['REVIEWER_VERDICT_UNPOSTED', relay_code]
                elif block is not None:
                    try:
                        _post_review_verdict_comment(
                            _publish_run_gh if publish_gh_runner is None else publish_gh_runner,
                            d6.get('root') or cwd or os.getcwd(), number, block)
                    except _PublishRefusal:
                        ack_context['failed'] = True
                        relay_codes = ['REVIEWER_VERDICT_UNPOSTED',
                                       'REVIEW_VERDICT_COMMENT_FAILED']
                    else:
                        relayed, result = True, invoke(**review_args)
            if relay_codes:
                step = 'REVIEW_NOT_POSTED'
                codes.extend(relay_codes)
            elif relayed and (type(result) is not dict or result.get('state') == 'NOT_READY'):
                # Posted but not read back yet: stop instead of posting twice.
                step = 'REVIEW_OUTCOME_UNKNOWN'
                codes.append('REVIEWER_VERDICT_RELAY_UNCONFIRMED')
            elif type(result) is dict and review_classify.classify_event_outcome(result.get('state')) == review_classify.WORD_BLOCKED:
                step = 'REVIEWER_ATTENTION'
                codes.append('REVIEWER_ATTENTION')
            elif (type(result) is dict and result.get('state') == 'NOT_READY' and
                  reviewer_session_done):
                step = 'REVIEW_NOT_POSTED'
                codes.append('REVIEW_VERDICT_NOT_POSTED')
                result = {'reviewer_task': claim.get('reviewer_task'),
                          'reviewer_session_id': claim.get('native_session_id'),
                          'pr': claim.get('pr'), 'head_sha': claim.get('head_sha'),
                          'version': review_classify.recorded_version(claim)}
        except Exception as exc:
            ack_context['failed'] = True
            refusal = _refusal(exc, 'review_dispatch_code')
            if (refusal == 'REVIEW_RESULT_INVALID' and
                    _completed_result_unrecordable(record, claim, executor_task)):
                # #3270: the claim's own stored result can never be recorded, so
                # repeating this step cannot succeed. Stop and name the next version.
                step = _UNRECORDABLE_STOP_STEP
                codes, result, review_unknown_next = _stop_for_unrecordable(
                    record, claim)
            else:
                codes.append(refusal)
    elif step in ('REPAIR_REVIEW', 'REPAIR_RETRY'):
        # The repair dispatcher binds the provider cwd to the registered D6 root.
        # It also revalidates the registry and head before creating a repair claim.
        if type(d6) is not dict or type(d6.get('root')) is not str:
            step, codes = 'REFUSED', ['D6_BINDING_UNAVAILABLE']
        else:
            profile = (record.get('developer') or {}).get('provider_profile')
            if profile in ('codex', 'claude') and shutil.which(profile) is None:
                step, codes = 'RUNTIME_NOT_ON_PATH', ['RUNTIME_NOT_ON_PATH']
            else:
                if step == 'REPAIR_RETRY':
                    repair_claim = next((item for item in reversed(record.get('review_repair_claims', []))
                                         if type(item) is dict and item.get('head_sha') == d6['result_head'] and
                                         item.get('state') == 'DISPATCHED'), None)
                    if repair_claim is None:
                        step, codes = 'REFUSED', ['REPAIR_CLAIM_UNAVAILABLE']
                remote_status, _, failure_receipt = _remote_repair_status(record, d6)
                if step == 'REPAIR_REVIEW' and remote_status == 'FAIL':
                    # #3775 security v93 F1: a failing test module in neither
                    # read nor write stops first, before the same-failure and
                    # repair-limit shortcuts below; nothing is claimed or counted.
                    scope_stop = _test_repair_scope_precheck(
                        record, executor_task, d6, failure_receipt)
                    # #3319: the same failing set outside write as after the last
                    # counted repair; no further counted repair is opened. It is
                    # judged before the repair-count limit, so the last counted
                    # repair's repeat still names the module set and next step.
                    same_failure = (None if scope_stop is not None else
                                    _same_out_of_write_remote_failure(
                        record, related, number, executor_task, d6, failure_receipt,
                        profile=ci, github_get=get, job_log_fetch=ci_job_log_fetch))
                    # #3560 slice S1 (R3): a stop on a hosted FAIL receipt names
                    # its backend; the EC2 stop results keep their keys.
                    failure_backend = selfdev_test_backend.attempt_backend(failure_receipt)
                    if scope_stop is not None:
                        step, codes, result = scope_stop
                        if (selfdev_test_backend.is_hosted_backend(failure_backend) or
                                selfdev_test_backend.is_local_backend(failure_backend)):
                            result = dict(result, backend=failure_backend)
                    elif same_failure is not None:
                        # #3610: outside read gives its own code.
                        step, codes = 'STOPPED', [_same_failure_code(same_failure)]
                        result = same_failure
                        if (type(result) is dict and
                                (selfdev_test_backend.is_hosted_backend(failure_backend) or
                                 selfdev_test_backend.is_local_backend(failure_backend))):
                            # #3560 slice S2 (R5): a local FAIL stop names local.
                            result = dict(result, backend=failure_backend)
                    elif _test_family_used_up(record, number, d6['result_head'], store):
                        # #1502 WP-D D11: the shared EC2/CI count is used up.
                        step, codes = 'STOPPED', ['TEST_FAIL_LIMIT_REACHED']
                        result = _with_hosted_failure_backend(result, failure_receipt)
                if step in ('REPAIR_REVIEW', 'REPAIR_RETRY'):
                    if plan:
                        planned = _plan_action(record, step, codes)
                        if remote_status == 'FAIL' and planned['step'] != 'REFUSED':
                            # #4295: the real advance passes remote_test_receipt.
                            _probe_test_repair(TEST_REPAIR_KIND_REMOTE,
                                               step == 'REPAIR_RETRY')
                        return planned
                    invoke = repair_review_call or review_repair.repair_review
                    try:
                        repair_args = dict(store=store, task_id=task_id,
                            executor_task=executor_task, pr_number=number,
                            auto_review=False, github_get=get,
                            retry_claim_id=(repair_claim.get('repair_task_id')
                                            if step == 'REPAIR_RETRY' and
                                            type(repair_claim) is dict else None),
                            # Auto: review_repair applies the chain-wide auto
                            # limit under its chain lock; advance never pre-checks it.
                            auto=True)
                        if remote_status == 'FAIL':
                            repair_args['remote_test_receipt'] = failure_receipt
                            remote_details, extra_read = _remote_test_failure_details(
                                failure_receipt, executor_task, d6.get('root'))
                            repair_args['remote_test_details'] = remote_details
                            if extra_read:
                                repair_args['extra_read_paths'] = extra_read
                        result = _invoke_review_repair(invoke, **repair_args)
                    except Exception as exc:
                        ack_context['failed'] = True
                        code = getattr(exc, 'task_store_error_code', None)
                        if (type(code) is not str or
                                re.fullmatch(r'[A-Z0-9_]{1,64}', code) is None):
                            code = _refusal(exc, 'review_repair_code')
                        if code == 'DIRECT_DISPATCH_LEASE_BUSY':
                            step, codes = 'WAITING_REPAIR', [code]
                        elif code == 'REPAIR_LIMIT_REACHED' and remote_status == 'FAIL':
                            step, codes = 'STOPPED', ['TEST_FAIL_LIMIT_REACHED']
                            # #3560 slice S1 (R3): the repair-limit stop on a
                            # hosted FAIL receipt names its backend too.
                            result = _with_hosted_failure_backend(result, failure_receipt)
                        elif code == 'REVIEW_REPAIR_PM_REQUIRED':
                            step, codes = 'STOPPED', ['REVIEW_REPAIR_PM_REQUIRED']
                        elif code in ('REPAIR_READ_SCOPE_MISSING', 'REPAIR_NO_CODE_FINDING'):
                            # #3202: no repair can fix it; the PM corrects the spec
                            # or the review input. Nothing was claimed or counted.
                            step, codes = 'STOPPED', [code]
                        elif code == review_repair.TEST_REPAIR_SCOPE_MISSING:
                            # #3775: a failing test module in neither read nor
                            # write; nothing was claimed or counted.
                            step, codes, result = _test_repair_scope_stop(exc)
                        elif code == review_repair.TEST_FILE_ABSENT_AT_HEAD:
                            # #4106: the branch is behind; nothing was claimed.
                            step, codes, result = _test_file_absent_stop(exc)
                        else:
                            codes.append(code)
    elif step == 'RUN_TASK_COMPLETE':
        # #4139: a completion reached with no formal review names no Reviewer.
        claim = ({} if formal_review_skipped else
                 next(c for c in reversed(_non_ruling_claims(record)) if type(c) is dict and
                      c.get('pr') == number and c.get('head_sha') == d6['result_head']))
        invoke = run_task_complete_call or task_submission_cli.run_task_complete
        completion_missing = None
        if _completion_test_hold(record, d6, executor_task, related):
            # #3494: the stored LOCAL test failure of this head already has a repair
            # claim; its state decides the step below, so the same tests are not
            # run again on the Mac while that repair is open.
            invoke = lambda _args, *, store: 1
        try:
            args = Namespace(task_id=task_id, executor_task=executor_task,
                             reviewer_task=claim.get('reviewer_task'), pr=number)
            captured = io.StringIO()
            with contextlib.redirect_stdout(captured):
                return_code = invoke(args, store=store)
            emitted = captured.getvalue().strip()
            try:
                result = json.loads(emitted) if emitted else {'code': return_code}
            except (TypeError, ValueError):
                result = {'code': return_code}
            fresh = store.get(task_id)
            completion = fresh.get('completion') or {}
            missing = completion.get('missing_gates', [])
            completion_missing = list(missing) if type(missing) is list else None
            if 'CI' in ' '.join(missing) or any(str(item).startswith(('CI_', 'PR_', 'REQUIRED_CI')) for item in missing):
                codes.extend(item for item in missing if str(item).startswith(('CI_', 'PR_', 'REQUIRED_CI')))
                step = 'CI_FAILED' if 'REQUIRED_CI_FAILED' in missing else 'WAITING_CI'
            elif missing:
                codes.extend(missing)
                step = 'WAITING_EXECUTOR'
            if 'CI_WORKFLOW_JOBS_INVALID' in missing and ci is None:
                # #2793 A13.0 slice 6: no Mac label under an invalid profile.
                step = 'REFUSED'
                codes.append(MERGE_CI_PROFILE_INVALID)
            elif 'CI_WORKFLOW_JOBS_INVALID' in missing:
                # The resolved profile goes down only when the caller gave one,
                # so the legacy call keeps its exact arguments.
                label_profile = {} if profile is _UNSET else {'profile': ci}
                try:
                    label_result = label_mac_ci_for_skipped_check(
                        task_id=task_id, store=store, pr_number=number,
                        github_get=get, merge_gh_runner=label_gh_runner, cwd=cwd,
                        **label_profile)
                    if type(label_result) is dict:
                        if label_result.get('step') == 'WAITING_CI':
                            step = 'WAITING_CI'
                            codes.append('MAC_CI_LABEL_READY')
                        elif (label_result.get('step') == 'STOPPED' and
                              label_result.get('codes') == [MAC_CI_LABEL_NO_RUN]):
                            # #3280: the label is present and no Mac CI run came
                            # after it within the policy wait; polling cannot end.
                            step = 'STOPPED'
                            codes.append(MAC_CI_LABEL_NO_RUN)
                            result = label_result.get('result')
                            review_unknown_next = MAC_CI_LABEL_NO_RUN_NEXT
                        elif label_result.get('step') == 'MERGE_REFUSED':
                            ack_context['failed'] = True
                            step = 'WAITING_CI'
                            label_codes = label_result.get('codes', [])
                            if type(label_codes) is list:
                                codes.extend(label_codes)
                except Exception:
                    ack_context['failed'] = True
                    step = 'WAITING_CI'
                    codes.append('MAC_CI_LABEL_FAILED')
        except Exception as exc:
            ack_context['failed'] = True
            codes.append(_refusal(exc, 'completion_code'))
        if (step == 'WAITING_EXECUTOR' and completion_missing == ['TEST_FAILED'] and
                type(d6) is dict):
            # #3494: a LOCAL completion test failure that the binding admits goes
            # back to the original Developer; any other TEST_FAILED stays a stop.
            completion_routed = _route_completion_test_failure(
                store=store, record=record, fresh=fresh, task_id=task_id,
                executor_task=executor_task, number=number, d6=d6, related=related,
                github_get=get, repair_review_call=repair_review_call,
                job_log_fetch=ci_job_log_fetch, profile=ci)
            if completion_routed is not None:
                if _completion_route_refused(completion_routed):
                    ack_context['failed'] = True
                step, codes, result = (completion_routed[0], list(completion_routed[1]),
                                       completion_routed[2])
        if (step == 'WAITING_CI' and ci is not None and
                'REQUIRED_CI_MISSING' in codes):
            # #3782: completion reads the cancelled never-assigned job as a
            # cancelled outcome (REQUIRED_CI_MISSING). Route the cancelled Mac
            # check through the existing capacity classification so the PM can
            # rerun it or fall back to Intel instead of polling without end.
            mac_run = _newest_check_run(d6['result_head'], ci.macos_check, get)
            if type(mac_run) is dict and mac_run.get('conclusion') == 'cancelled':
                routed = _route_ci_failure(
                    store=store, record=record, task_id=task_id,
                    executor_task=executor_task, number=number, d6=d6, related=related,
                    run=mac_run, fail_code='MAC_CI_FAILED', github_get=get,
                    repair_review_call=repair_review_call,
                    job_log_fetch=ci_job_log_fetch, profile=ci)
                if (routed is not None and
                        routed[1] == ['CI_ENV_MAC_CAPACITY_CANCELLED']):
                    step, codes, result = routed[0], list(routed[1]), routed[2]
        if step == 'CI_FAILED' and ci is None:
            # #2793 A13.0 slice 6: never route under the default names.
            step = 'REFUSED'
            codes.append(MERGE_CI_PROFILE_INVALID)
        elif step == 'CI_FAILED':
            # #1502 WP-D D11: after PASS, route the newest exact-head Mac run.
            mac_run = _newest_check_run(d6['result_head'], ci.macos_check, get)
            routed = None if mac_run is None else _route_ci_failure(
                store=store, record=record, task_id=task_id,
                executor_task=executor_task, number=number, d6=d6, related=related,
                run=mac_run, fail_code='MAC_CI_FAILED', github_get=get,
                repair_review_call=repair_review_call, job_log_fetch=ci_job_log_fetch,
                profile=ci, ci_rerun_call=ci_rerun_call,
                publish_gh_runner=publish_gh_runner)
            if routed is not None:
                if _ci_route_refused(routed):
                    ack_context['failed'] = True
                step, codes, result = routed[0], list(routed[1]), routed[2]
    elif step == 'READY_FOR_INTEGRATION':
        try:
            integration = _pr_snapshot(integration_pr, get) if integration_pr is not None else pr
            merged = type(integration) is dict and integration.get('merged') is True
            merge_sha = integration.get('merge_commit_sha') if merged else None
            delta_unverified = False
            if merged:
                integration_head = integration.get('head')
                integration_sha = integration_head.get('sha') if type(integration_head) is dict else None
                if integration_pr is None:
                    merged = integration_sha == d6['result_head']
                else:
                    compare = (get(f'compare/{d6["result_head"]}...{integration_sha}')
                               if type(integration_sha) is str and
                               re.fullmatch(r'[0-9a-f]{40}', integration_sha) else None)
                    merged = type(compare) is dict and compare.get('status') in ('ahead', 'identical')
                    if merged and not _integration_delta_verified(
                            delta_root, d6['result_head'], integration_sha, merge_sha,
                            integration_pr, publish_git_runner):
                        merged, delta_unverified = False, True
            if delta_unverified:
                ack_context['failed'] = True
                codes.append('INTEGRATION_DELTA_UNVERIFIED')
            elif merged and type(merge_sha) is str and re.fullmatch(r'[0-9a-f]{40}', merge_sha):
                import hashlib
                event_id = hashlib.sha256(
                    f'GITHUB\0merge\0{integration_pr or number}\0{merge_sha}'.encode()).hexdigest()[:32]
                invoke = record_github_event_call or github_events._record
                if not plan:
                    invoke(store, record, 'github-task-advance', event_id,
                           integration_pr or number, None, 'merge', 'MERGED', merge_sha)
                    ack_context['verified_merge'] = (integration_pr or number, merge_sha)
                step = 'CLOSED'
            else:
                codes.append('WAITING_INTEGRATION')
        except Exception as exc:
            step, codes = 'REFUSED', [_refusal(exc, 'completion_code') if
                getattr(exc, 'completion_code', None) else
                _refusal(exc, 'task_store_error_code')]
    elif step == 'REVIEWER_ATTENTION':
        # A prior result check may already have persisted the synthetic
        # REVIEW_BLOCKED event for a completed session with no posted verdict.
        # Keep that recoverable state actionable on later advance calls.
        claim = next((c for c in reversed(_non_ruling_claims(record)) if type(c) is dict and
                      c.get('pr') == number and c.get('head_sha') == d6['result_head']), None)
        missing_verdict = (reviewer_session_done and claim is not None and any(
            type(event) is dict and event.get('source') == 'REVIEWER' and
            event.get('source_sha') == claim.get('head_sha') and
            review_classify.recorded_version(event) == review_classify.recorded_version(claim) and
            review_classify.classify_event_outcome(event.get('outcome') or event.get('state')) == review_classify.WORD_BLOCKED
            for event in related['events']))
        if missing_verdict:
            step = 'REVIEW_NOT_POSTED'
            codes.append('REVIEW_VERDICT_NOT_POSTED')
            result = {'reviewer_task': claim.get('reviewer_task'),
                      'reviewer_session_id': claim.get('native_session_id'),
                      'pr': claim.get('pr'), 'head_sha': claim.get('head_sha'),
                      'version': review_classify.recorded_version(claim)}
        else:
            codes.append('REVIEWER_ATTENTION')
    elif step == 'REVIEW_NOT_POSTED':
        pass
    elif step == 'PUBLISH':
        try:
            if project is not None:
                publish_gh_runner = _guarded_runner(guard, _project_publish_gh, gh=True)
            result = _publish_task(record, d6, executor_task,
                git_runner=publish_git_runner, gh_runner=publish_gh_runner,
                record_result_call=record_result_call,
                **({} if project is None else {'project': project}))
        except _PublishRefusal as exc:
            if project is not None and exc.code == PROJECT_CHECK_FAILED:
                return _project_check_failed(project, store, guard, task_id, executor_task, exc)
            return _publish_refusal_result(store, task_id, exc)
        except Exception:
            return {'task_id': task_id, 'codes': ['PUBLISH_FAILED']}
        try:
            store.record_published_pr(task_id, result['pr'], result['head'])
        except Exception:
            return dict(result, task_id=task_id, step='REFUSED',
                        codes=['PUBLISH_PR_RECORD_FAILED'])
        ack_context['published'] = True
        return dict(result, task_id=task_id, codes=codes)
    elif step == 'DEVELOPER_ATTENTION':
        active_repair = next((item for item in reversed(related['repair_claims'])
                              if type(item) is dict and item.get('head_sha') ==
                              (d6.get('result_head') if type(d6) is dict else None) and
                              item.get('state') == 'DISPATCHED'), None)
        if type(active_repair) is dict and active_repair.get('repair_state') == 'RECORD_UNAVAILABLE':
            ack_context['failed'] = True
            codes.append('REPAIR_TASK_RECORD_UNAVAILABLE')
        else:
            codes.append('DEVELOPER_ATTENTION')
    elif step in ('REPAIR_OUTCOME_UNKNOWN', 'REPAIR_RESULT_NOT_PUBLISHED'):
        codes.append(step)
        if step == 'REPAIR_OUTCOME_UNKNOWN':
            unknown = _unknown_repair_detail(
                related, d6.get('result_head') if type(d6) is dict else None)
            if unknown is not None:
                codes.append(unknown['reason'])
                result = unknown
    elif step == 'DEVELOPER_START_FAILED':
        # #2188 section 7 item 3: stop for the PM. No automatic retry, no new
        # repair claim; the PM decides on `task retry-start`.
        codes.append(step)
        result = _start_failed_repair(
            related, d6.get('result_head') if type(d6) is dict else None)
    elif step == TEST_REPAIR_NO_CHANGE_STOP:
        # #3268: stop for the PM. A no-change answer to a test repair is not
        # retried automatically, so no new counted claim is made.
        codes.append(step)
    elif step == 'WAITING_OWNER':
        try:
            backend = selfdev_test_backend.read_setting()['backend']
        except selfdev_test_backend.SelfdevTestBackendError as exc:
            ack_context['failed'] = True
            return _advance_refused(task_id, exc.code)
        remote_status, _, status_receipt = _remote_test_status(record, d6)
        refusal_outcome = _latest_hosted_refusal_outcome(record, d6)
        if (refusal_outcome is not None and
                _hosted_refusal_wait(record, d6, backend, remote_status, status_receipt)):
            remote_status = refusal_outcome.get('code')
            ran_on = selfdev_test_backend.BACKEND_CI
        elif _hosted_unavailable_wait(record, d6, backend, remote_status, status_receipt):
            # #3560 slice S1 (R3): the hosted run could not start or stayed pending,
            # also when an older timeout or unreachable attempt is on the head.
            remote_status = _HOSTED_UNAVAILABLE_STATUS
            ran_on = selfdev_test_backend.BACKEND_CI
        else:
            ran_on = _waiting_attempt_backend(record, d6, remote_status, status_receipt)
        waiting_codes, result = _remote_test_waiting_result(
            task_id, number, d6, remote_status, backend=backend, attempt_backend=ran_on)
        codes.extend(waiting_codes)
        if type(result) is dict:
            if type(result.get('instruction')) is str:
                review_unknown_next = result['instruction']
            elif type(result.get('message')) is str:
                review_unknown_next = result['message']
    elif step == 'NEEDS_ATTENTION':
        remote_status, _, _ = _remote_test_status(record, d6)
        if remote_status == 'NOT_EXECUTED':
            codes.append('TEST_REMOTE_MODULE_NOT_EXECUTED')
        elif remote_status in ('TIMEOUT', 'SHA_MISMATCH'):
            codes.append('REMOTE_TEST_' + remote_status)
        else:
            codes.append('NEEDS_ATTENTION')
    elif step == 'PR_MERGED_NO_REVIEW':
        codes.append('PR_MERGED_NO_REVIEW')
    elif step in ('REVIEW_OUTCOME_UNKNOWN', 'REVIEW_UNUSABLE_STOPPED'):
        codes.append(step)
        if rerun_refusal_code is not None:
            codes.append(rerun_refusal_code)
        claim = _head_review_claim(record, number, d6['result_head'])
        failure = _failure_reason(claim.get('failure_reason')) if claim else None
        if failure is not None:
            codes.append(failure)
        elif step == 'REVIEW_OUTCOME_UNKNOWN' and rerun_refusal_code is None:
            # #3253: an UNKNOWN claim with no failure reason ended without a
            # verdict; name the next free version. Naming runs nothing.
            named = _unknown_claim_next_dispatch(record, claim)
            if named is not None:
                result = {'pr': claim.get('pr'), 'head_sha': claim.get('head_sha'),
                          'after_version': review_classify.recorded_version(claim),
                          'version': review_classify.recorded_version(named)}
                if named.get('range_stop'):
                    codes.append(REVIEW_VERSION_RANGE_EXHAUSTED)
                    review_unknown_next = REVIEW_VERSION_RANGE_EXHAUSTED
                else:
                    review_unknown_next = (
                        f"DISPATCH_REVIEW version={review_classify.recorded_version(named)}")
    elif step in ('WAITING_REPAIR', 'WAITING_DISPUTE', 'NEEDS_CWD', 'RUNTIME_NOT_ON_PATH',
                  'REVIEW_NO_CODE_FINDING'):
        codes.append(step)
    if step == 'REVIEW_NOT_POSTED':
        stop_claim = (_head_record_claim(record, number, d6.get('result_head'))
                      if type(d6) is dict else None)
        # #3256: a COMPLETED Codex claim has no reviewer to resume; llmtool posts it.
        next_action = (VERDICT_NOT_POSTED_NEXT if _completed_codex_claim(stop_claim)
                       else 'resume the reviewer to post its verdict')
    elif step == VERDICT_POST_WAIT_STEP:
        next_action = _verdict_post_wait_next(result)
    elif step == 'DEVELOPER_START_FAILED':
        next_action = _start_failed_next(result)
    elif (step == 'STOPPED' and
            codes in ([SAME_OUT_OF_WRITE_FAILURE], [SAME_OUT_OF_READ_FAILURE]) and
            type(result) is dict and type(result.get('next_step')) is str):
        # #3319, #3610: the stop names its next step, on both the EC2 and the CI path.
        next_action = result['next_step']
    else:
        next_action = review_unknown_next if review_unknown_next is not None else step
    advance_result = {'task_id': task_id, 'step': step, 'result': result,
                      'next': next_action, 'codes': codes}
    if refusal_dict is not None:
        advance_result['review_refusal'] = refusal_dict
    if security_recorded is not None:
        # #3842, #4045: the security result this call recorded (no repair started).
        advance_result['security_review_result'] = security_recorded
    if step == 'DISPATCH_REVIEW' and security_dispatch_version is not None:
        # #3880: this step dispatched (or tried to dispatch) the security review.
        advance_result['review_kind'] = review_classify.KIND_SECURITY
        advance_result['security_review_version'] = security_dispatch_version
    if redispatch_info is not None and redispatch_reason is not None:
        advance_result['redispatch'] = _redispatch_attribution(
            redispatch_from, redispatch_reason, redispatch_info[1],
            to_codes=codes[redispatch_info[0]:])
    return consume(
        advance_result, record, store,
        d6.get('result_head') if type(d6) is dict else None)
