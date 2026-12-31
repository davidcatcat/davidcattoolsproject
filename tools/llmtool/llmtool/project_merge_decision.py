"""Automatic project Task merge decision from the private check records (#2793).

The local record must name exactly the project's local checks, and the remote
record exactly the project's remote checks, each in declaration order and for
the same project, Task, commit and trust digest; both must say that every
check passed.  A mode with no declared check needs no record of that kind.
The records store no mode: each stored pass goes to the merge gate with the
mode the project declares for that check.  GitHub-mode checks are read at the
exact head as before.

The publish step runs only the local checks before the push, and the advance
command runs the declared remote checks in the merge step after the pull
request has the published commit and before any review or merge decision.

A new review of a project with a GitHub-mode check starts only when
``decide_project_review_checks`` allows it, by command and by task advance.
It uses the same stored records, signed-in read and trusted workflows as the
merge decision.

A decision also carries the causes of its unknown GitHub checks, for display
only: no decision reads them and they take no part in a comparison.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
import re
import shutil
import subprocess

from . import ai_github_exec, formal_review_setting
from .github_check_fetch import GithubCheckFetchError, github_check_read
from .local_check_runner import STATUS_EXITED, LocalCheckResult, StreamDigest
from .merge_gate_decision import MERGE_KIND_AUTOMATIC, MergeGateDecision
from .project_check_store import (
    DECISION_PASSED,
    PROJECT_CHECK_MISMATCHED,
    ProjectCheckStoreError,
    load_project_check_record,
    load_project_remote_check_record,
)
from .project_checks import NOT_TESTED
from .project_git_runner import _base_env
# Use the existing A13.2 join binding without invoking the worktree runner.
from .project_head_decision import decide_project_merge

PROJECT_MERGE_RECORD_INVALID = 'PROJECT_MERGE_RECORD_INVALID'
# The cause shown when a stored check record, not a GitHub check, is unreadable.
STORED_CHECK_RECORD_UNREADABLE = 'STORED_CHECK_RECORD_UNREADABLE'
_RECORD_CAUSE = ((None, STORED_CHECK_RECORD_UNREADABLE),)
# The fixed statement the merge gate gets for a project with no checks.
NO_CHECKS_SCOPE = 'All automated checks of this project'
NO_CHECKS_REASON = 'The project is registered with an empty list of checks.'
# The modes whose results llmtool stores in the private check record.
_STORED_MODES = ('local', 'remote')
_SAFE_PROGRAM = re.compile(r'/[A-Za-z0-9._/+-]{1,1023}\Z')


@dataclass(frozen=True)
class ProjectMergeDecision(MergeGateDecision):
    """Keep the machine's review requirement with every decision.

    ``causes`` is as in ``ProjectGithubOnlyCheckDecision``.
    """

    formal_review_required: bool
    causes: tuple = field(default=(), compare=False)


@dataclass(frozen=True)
class ProjectGithubOnlyCheckDecision:
    """One project's check judgment with GitHub checks, at an exact head.

    ``unreadable`` marks a failed stored-record or GitHub read so a caller can
    distinguish a read failure from a check that did not pass.  ``causes``
    holds a ``(check name, fixed code or None)`` pair for each unknown GitHub
    check, or one pair without a name for an unreadable stored record.
    """

    allowed: bool
    code: str
    unreadable: bool = False
    causes: tuple = field(default=(), compare=False)


def _refuse_read(path, max_bytes=None):
    raise OSError


def _signed_in_gh():
    """Return (GH_CONFIG_DIR, verified gh path) or None when unavailable."""
    verified = ai_github_exec.verified_ai_env()
    if not isinstance(verified, Mapping):
        return None
    config_dir = verified.get('GH_CONFIG_DIR')
    search = verified.get('PATH')
    if (type(config_dir) is not str or not os.path.isabs(config_dir) or
            '\0' in config_dir or '\n' in config_dir):
        return None
    program = shutil.which('gh', path=search) if type(search) is str else None
    if program is None:
        return None
    program = os.path.realpath(program)
    if (_SAFE_PROGRAM.fullmatch(program) is None or not os.path.isfile(program) or
            not os.access(program, os.X_OK)):
        return None
    return config_dir, program


def _github_read():
    """Build the read function for GitHub checks with the closed AI environment."""
    try:
        signed_in = _signed_in_gh()
    except (ai_github_exec.AiIdentityError, OSError):
        return _refuse_read
    if signed_in is None:
        return _refuse_read
    config, program = signed_in
    gh_env = _base_env()
    gh_env.update(GH_CONFIG_DIR=config)

    def popen(argv, **kwargs):
        command = [program, *argv[1:]] if argv and argv[0] == 'gh' else list(argv)
        return subprocess.Popen(command, **kwargs)

    try:
        return github_check_read(gh_env, popen=popen)
    except GithubCheckFetchError:
        return _refuse_read


def _stored_pass(mode):
    """PASS means an exit of zero in ``mode``. No streams or timing are retained.

    Empty buffers and zero duration are adapter placeholders only. This
    result is consumed by evidence assembly and never written as a run.
    """
    empty = StreamDigest(sha256=sha256(b'').hexdigest(), bytes_seen=0,
                         bytes_read=0, bytes_truncated=0)
    return LocalCheckResult(status=STATUS_EXITED, exit_code=0,
                            duration_seconds=0.0, stdout=empty, stderr=empty,
                            execution_mode=mode)


def _stored_passes(project, task, head, trust_digest, checks, *, env, home):
    """Return the stored passes by check name, or None when a record refuses.

    The loader verifies all four bindings and a PASS entry for every name, in
    declaration order, before returning a PASSED decision.  A failed read
    raises.
    """
    local = tuple(check.name for check in checks if check.mode == 'local')
    remote = tuple(check.name for check in checks if check.mode == 'remote')
    record = load_project_check_record(
        project, task, head, trust_digest, env=env, home=home)
    if local:
        if (record is None or record.decision != DECISION_PASSED
                or record.checks != local):
            return None
    elif record is not None:
        return None
    passes = {name: _stored_pass('local') for name in local}
    if remote:
        remote_record = load_project_remote_check_record(
            project, task, head, trust_digest, env=env, home=home)
        if (remote_record is None or remote_record.decision != DECISION_PASSED
                or remote_record.checks != remote):
            return None
        passes.update((name, _stored_pass('remote')) for name in remote)
    return passes


def _record_cause(exc):
    """The cause of a failed record read.

    A record that names other keys was read, so it is not called unreadable.
    """
    return (() if getattr(exc, 'code', None) == PROJECT_CHECK_MISMATCHED
            else _RECORD_CAUSE)


def _judge_with_github(*, repository, head, checks_result, ci_trust,
                       formal_pass, formal_review_required, local_results):
    """Judge every check with a fresh GitHub read and note a failed read."""
    unreadable = False
    causes = []
    base_read = _github_read()

    def read(path, max_bytes):
        nonlocal unreadable
        try:
            answer = base_read(path, max_bytes)
        except Exception:
            unreadable = True
            raise
        if (not isinstance(answer, (bytes, bytearray))
                or len(answer) > max_bytes):
            unreadable = True
        else:
            try:
                parsed = json.loads(answer.decode('utf-8'))
            except Exception:
                unreadable = True
            else:
                if type(parsed) is not dict:
                    unreadable = True
        return answer

    decision = decide_project_merge(
        checks_result=checks_result, ci_trust=ci_trust, repository=repository,
        head=head, merge_kind=MERGE_KIND_AUTOMATIC, read=read,
        formal_review_required=formal_review_required,
        formal_pass=formal_pass if formal_review_required else None,
        local_results=local_results, unknown_causes=causes)
    return ProjectGithubOnlyCheckDecision(
        decision.allowed, decision.code, unreadable=unreadable,
        causes=tuple(causes))


def read_failed_github_check(*, repository, head, checks_result, ci_trust):
    """(declared name, untrusted text) of the first required GitHub check that really
    failed at ``head``, or None (#5187).

    Only the answer PROJECT_CHECK_FAILURE_FOUND of ``project_check_failure`` counts.
    A check that passed, is running, was stopped or could not be read gives nothing.
    The checks, their app and workflows are those of the user's trust file.
    """
    from . import github_check_flow, project_check_failure
    planned = github_check_flow.plan_github_checks(checks_result, ci_trust)
    if not planned.items:
        return None
    read = _github_read()
    for item in planned.items:
        failure = project_check_failure.read_check_failure(
            read, repository, head, item.github_check, item.app_id, item.workflow_path)
        if failure.found:
            return item.configured_check.name, failure.text
    return None


def decide_project_github_only_checks(*, project, task, head, trust_digest,
                                      repository, checks_result, ci_trust,
                                      formal_pass=None,
                                      formal_review_required=False,
                                      env=None, home=None):
    """Judge a non-empty all-GitHub project check list at one exact head.

    Return None when ``checks_result`` is not a non-empty all-GitHub list, so
    projects with local or remote checks, and projects with no checks, keep
    their existing path.  For a GitHub-only project no stored local or remote
    record belongs to it; any present record refuses as at the merge.  The
    GitHub checks are read through the same signed-in read and trusted
    workflows as the merge decision.
    """
    if not checks_result.checks or any(check.mode != 'github'
                                       for check in checks_result.checks):
        return None
    refused = ProjectGithubOnlyCheckDecision(False, PROJECT_MERGE_RECORD_INVALID)
    try:
        if load_project_check_record(
                project, task, head, trust_digest, env=env, home=home) is not None:
            return refused
        if load_project_remote_check_record(
                project, task, head, trust_digest, env=env, home=home) is not None:
            return refused
    except (ProjectCheckStoreError, OSError) as exc:
        return ProjectGithubOnlyCheckDecision(
            False, PROJECT_MERGE_RECORD_INVALID, unreadable=True,
            causes=_record_cause(exc))
    return _judge_with_github(
        repository=repository, head=head, checks_result=checks_result,
        ci_trust=ci_trust, formal_pass=formal_pass,
        formal_review_required=formal_review_required, local_results={})


def decide_project_review_checks(*, project, task, head, trust_digest,
                                 repository, checks_result, ci_trust,
                                 env=None, home=None):
    """Judge whether a new review may start for a project with GitHub checks.

    Return None when no check of mode github is declared; GitHub is not read
    then.  A project with GitHub checks alone gets the answer of
    ``decide_project_github_only_checks``.  Any other project needs its stored
    local and remote records first, as at the merge; when they refuse, GitHub
    is not read.
    """
    if not any(check.mode == 'github' for check in checks_result.checks):
        return None
    if all(check.mode == 'github' for check in checks_result.checks):
        return decide_project_github_only_checks(
            project=project, task=task, head=head, trust_digest=trust_digest,
            repository=repository, checks_result=checks_result,
            ci_trust=ci_trust, env=env, home=home)
    unreadable, causes = False, ()
    try:
        passes = _stored_passes(project, task, head, trust_digest,
                                checks_result.checks, env=env, home=home)
    except (ProjectCheckStoreError, OSError) as exc:
        # A record that names other keys was read; it only does not belong.
        unreadable = getattr(exc, 'code', None) != PROJECT_CHECK_MISMATCHED
        causes = _record_cause(exc)
        passes = None
    if passes is None:
        return ProjectGithubOnlyCheckDecision(
            False, PROJECT_MERGE_RECORD_INVALID, unreadable=unreadable,
            causes=causes)
    return _judge_with_github(
        repository=repository, head=head, checks_result=checks_result,
        ci_trust=ci_trust, formal_pass=None, formal_review_required=False,
        local_results=passes)


def decide_project_task_merge(*, project, task, head, trust_digest, repository,
                              checks_result, ci_trust, formal_pass=None,
                              env=None, home=None):
    """Use validated trust inputs and the record for exactly these four keys.

    The machine setting is read afresh. Project paths do not belong to
    llmtool's sensitive-path policy. A valid empty check list has no record;
    the merge gate itself refuses its automatic merge.
    """
    required = formal_review_setting.required()
    if checks_result.status == NOT_TESTED and not checks_result.checks:
        decision = decide_project_merge(
            checks_result=checks_result, ci_trust=ci_trust, repository=repository,
            head=head, merge_kind=MERGE_KIND_AUTOMATIC, read=_refuse_read,
            formal_review_required=required,
            formal_pass=formal_pass if required else None,
            scope=NO_CHECKS_SCOPE, reason=NO_CHECKS_REASON)
        return ProjectMergeDecision(decision.allowed, decision.code, required)
    refused = ProjectMergeDecision(False, PROJECT_MERGE_RECORD_INVALID, required)
    github_only = not any(check.mode in _STORED_MODES
                          for check in checks_result.checks)
    if github_only and not any(check.mode == 'github'
                               for check in checks_result.checks):
        return refused
    if github_only:
        judged = decide_project_github_only_checks(
            project=project, task=task, head=head, trust_digest=trust_digest,
            repository=repository, checks_result=checks_result,
            ci_trust=ci_trust, formal_pass=formal_pass,
            formal_review_required=required, env=env, home=home)
        if judged is None:
            return refused
        return ProjectMergeDecision(judged.allowed, judged.code, required,
                                    causes=judged.causes)
    try:
        passes = _stored_passes(project, task, head, trust_digest,
                                checks_result.checks, env=env, home=home)
    except (ProjectCheckStoreError, OSError):
        return refused
    if passes is None:
        return refused

    read = (_github_read()
            if any(check.mode == 'github' for check in checks_result.checks)
            else _refuse_read)
    causes = []
    decision = decide_project_merge(
        checks_result=checks_result, ci_trust=ci_trust, repository=repository,
        head=head, merge_kind=MERGE_KIND_AUTOMATIC, read=read,
        formal_review_required=required,
        formal_pass=formal_pass if required else None,
        local_results=passes, unknown_causes=causes)
    return ProjectMergeDecision(decision.allowed, decision.code, required,
                                causes=tuple(causes))
