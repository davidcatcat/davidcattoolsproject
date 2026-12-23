"""#2793 A13.2: run a project's declared remote checks and store the results.

One entry takes the project key, the Task id, the exact commit, the trust
digest and the project's validated checks.  When there is no check in mode
``remote`` it returns at once with no decision and reads no setting.  Otherwise
it holds the exclusive lock of the remote record, claims that record beside
the local record, reads the host and repository path from the user's setting,
and runs each remaining remote check in declaration order at the exact commit
through ``remote_check_runner.run_remote_check``.

A passing check is stored and the next one runs.  A failure or time limit is
stored and ends the row with that decision.  A setting that is not set or
refuses, an unreachable host or an unusable answer stores a refusal with the
refusing module's fixed code, counts nothing as passed, and ends the row; the
next call clears that refusal and may try again.  A stored final decision is
returned without running anything.  No host, user, path or check output is
stored or returned: only the decision, the stopped check name and a fixed code.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Optional

from . import project_check_store as store
from . import remote_check_runner, remote_check_setting
from .local_check_runner import MAX_OUTPUT_BYTES, MAX_TIMEOUT_SECONDS
from .merge_gate_decision import is_full_commit_head
from .project_checks import ProjectCheck
from .project_key import ProjectKeyError, check_key

__all__ = [
    'PROJECT_REMOTE_CHECKS_INVALID',
    'PROJECT_REMOTE_CHECKS_RUN_FAILED',
    'PROJECT_REMOTE_CHECKS_SETTING_REFUSED',
    'PROJECT_REMOTE_CHECKS_STORE_FAILED',
    'ProjectRemoteChecksError',
    'ProjectRemoteChecksResult',
    'run_project_remote_checks',
]

PROJECT_REMOTE_CHECKS_INVALID = 'PROJECT_REMOTE_CHECKS_INVALID'
PROJECT_REMOTE_CHECKS_SETTING_REFUSED = 'PROJECT_REMOTE_CHECKS_SETTING_REFUSED'
PROJECT_REMOTE_CHECKS_RUN_FAILED = 'PROJECT_REMOTE_CHECKS_RUN_FAILED'
PROJECT_REMOTE_CHECKS_STORE_FAILED = 'PROJECT_REMOTE_CHECKS_STORE_FAILED'

_FIXED_CODE = re.compile(r'[A-Z][A-Z0-9_]{0,95}\Z')
_TASK_FIRST = frozenset(
    'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'
)
_TASK_CHARS = _TASK_FIRST | frozenset('._-')
_HEX = frozenset('0123456789abcdef')
_EXECUTION_MODES = frozenset(('local', 'remote', 'github'))
_MAX_TASK_CHARS = 128


class ProjectRemoteChecksError(ValueError):
    """A refusal with one fixed code; it never carries a caller value."""

    def __init__(self, code):
        if type(code) is not str or _FIXED_CODE.fullmatch(code) is None:
            code = PROJECT_REMOTE_CHECKS_INVALID
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ProjectRemoteChecksResult:
    """The decision, the stopped check name and a fixed refusal code."""

    decision: Optional[str]
    stopped: Optional[str] = None
    refusal_code: Optional[str] = None

    @property
    def check(self):
        return self.stopped

    @property
    def name(self):
        return self.stopped

    @property
    def code(self):
        return self.refusal_code

    @property
    def refusal(self):
        return self.refusal_code

    @property
    def nothing_to_do(self):
        return self.decision is None and self.stopped is None

    def __iter__(self):
        yield self.decision
        yield self.stopped

    def __len__(self):
        return 2

    def __getitem__(self, index):
        return (self.decision, self.stopped)[index]

    def __eq__(self, other):
        if isinstance(other, ProjectRemoteChecksResult):
            return (
                self.decision,
                self.stopped,
                self.refusal_code,
            ) == (
                other.decision,
                other.stopped,
                other.refusal_code,
            )
        if type(other) is tuple and len(other) == 2:
            return (self.decision, self.stopped) == other
        if type(other) is tuple and len(other) == 3:
            return (
                self.decision,
                self.stopped,
                self.refusal_code,
            ) == other
        return NotImplemented

    def __hash__(self):
        return hash((self.decision, self.stopped))


def _is_text(value):
    return (
        type(value) is str
        and bool(value)
        and not value.isspace()
        and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    )


def _is_command(value):
    return (
        type(value) is tuple
        and bool(value)
        and all(_is_text(part) for part in value)
    )


def _is_valid_check(check):
    if type(check) is not ProjectCheck:
        return False
    if not _is_text(check.name):
        return False
    if type(check.mode) is not str or check.mode not in _EXECUTION_MODES:
        return False
    if check.required is not True:
        return False
    if check.mode in ('local', 'remote'):
        return _is_command(check.command) and check.github_check is None
    return _is_text(check.github_check) and check.command is None


def _validated_checks(checks):
    if type(checks) not in (list, tuple):
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID)
    if not all(_is_valid_check(check) for check in checks):
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID)
    names = [check.name for check in checks]
    if len(set(names)) != len(names):
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID)
    return tuple(checks)


def _validated_inputs(
    project,
    task,
    head,
    trust_digest,
    checks,
    read_setting,
    run,
):
    try:
        check_key(project)
    except ProjectKeyError:
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID) from None
    if (
        type(task) is not str
        or not 1 <= len(task) <= _MAX_TASK_CHARS
        or task[0] not in _TASK_FIRST
        or any(ch not in _TASK_CHARS for ch in task)
    ):
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID)
    if not is_full_commit_head(head):
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID)
    if (
        type(trust_digest) is not str
        or len(trust_digest) != 64
        or any(ch not in _HEX for ch in trust_digest)
    ):
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID)
    validated = _validated_checks(checks)
    if not callable(read_setting) or not callable(run):
        raise ProjectRemoteChecksError(PROJECT_REMOTE_CHECKS_INVALID)
    return validated


def _store_code(exc):
    code = getattr(exc, 'code', None)
    if type(code) is str and _FIXED_CODE.fullmatch(code) is not None:
        return code
    return PROJECT_REMOTE_CHECKS_STORE_FAILED


def _setting_target(answer):
    """Return ``((user, host, repo_path), None)`` or ``(None, code)``."""
    refused = None, PROJECT_REMOTE_CHECKS_SETTING_REFUSED
    if type(answer) is not dict:
        return refused
    ok = answer.get('ok')
    code = answer.get('code')
    known_refusals = remote_check_setting.REFUSAL_CODES | frozenset((
        remote_check_setting.REMOTE_CHECK_SETTING_NOT_SET,
    ))
    if ok is not True:
        if type(code) is str and code in known_refusals:
            return None, code
        return refused
    if type(code) is not str or _FIXED_CODE.fullmatch(code) is None:
        return refused
    if code in known_refusals:
        return None, code
    if code != remote_check_setting.REMOTE_CHECK_SETTING_FOUND:
        return refused
    place = answer.get('place')
    repo_path = answer.get('repo_path')
    if type(place) is not dict:
        return refused
    if not (
        _is_text(place.get('id'))
        and _is_text(place.get('user'))
        and _is_text(place.get('host'))
    ):
        return refused
    if (
        type(repo_path) is not str
        or not repo_path
        or '\x00' in repo_path
        or not repo_path.startswith('/')
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in repo_path)
    ):
        return refused
    return (place['user'], place['host'], repo_path), None


def _save_refusal(project, task, head, trust_digest, name, code, env, home):
    store.save_project_remote_check_refusal(
        project,
        task,
        head,
        trust_digest,
        name,
        code,
        env=env,
        home=home,
    )
    store.save_project_remote_check_decision(
        project,
        task,
        head,
        trust_digest,
        store.DECISION_REFUSED,
        env=env,
        home=home,
    )


def run_project_remote_checks(
    project,
    task,
    head,
    trust_digest,
    checks,
    *,
    read_setting=remote_check_setting.read_remote_check_setting,
    run=remote_check_runner.run_remote_check,
    env=None,
    home=None,
):
    """Run each declared remote check at ``head`` and return its decision."""
    validated = _validated_inputs(
        project, task, head, trust_digest, checks, read_setting, run
    )
    remote = tuple(check for check in validated if check.mode == 'remote')
    if not remote:
        return ProjectRemoteChecksResult(None, None)

    current = remote[0].name
    names = tuple(check.name for check in remote)
    try:
        with store.lock_project_remote_check_record(
            project, task, head, trust_digest, env=env, home=home
        ):
            claim = store.claim_project_remote_check_record(
                project, task, head, trust_digest, names, env=env, home=home
            )
            if claim.action == store.CLAIM_REUSE:
                stopped = None
                if claim.decision != store.DECISION_PASSED:
                    record = store.load_project_remote_check_record(
                        project,
                        task,
                        head,
                        trust_digest,
                        env=env,
                        home=home,
                    )
                    if record is not None and record.entries:
                        stopped = record.entries[-1].check
                return ProjectRemoteChecksResult(claim.decision, stopped)
            if claim.action != store.CLAIM_RUN:
                return ProjectRemoteChecksResult(
                    store.DECISION_REFUSED,
                    current,
                    PROJECT_REMOTE_CHECKS_STORE_FAILED,
                )

            record = store.load_project_remote_check_record(
                project, task, head, trust_digest, env=env, home=home
            )
            entries = record.entries if record is not None else ()
            remaining = remote[len(entries):]
            if not remaining:
                store.save_project_remote_check_decision(
                    project,
                    task,
                    head,
                    trust_digest,
                    store.DECISION_PASSED,
                    env=env,
                    home=home,
                )
                return ProjectRemoteChecksResult(store.DECISION_PASSED, None)

            current = remaining[0].name
            try:
                answer = read_setting(project)
            except Exception:
                answer = None
            target, refusal = _setting_target(answer)
            if refusal is not None:
                _save_refusal(
                    project, task, head, trust_digest, current, refusal, env, home
                )
                return ProjectRemoteChecksResult(
                    store.DECISION_REFUSED, current, refusal
                )
            user, host, repo_path = target

            for check in remaining:
                current = check.name
                try:
                    run_result = run(
                        user=user,
                        host=host,
                        repo_path=repo_path,
                        sha=head,
                        argv=list(check.command),
                        timeout_seconds=MAX_TIMEOUT_SECONDS,
                        max_output_bytes=MAX_OUTPUT_BYTES,
                    )
                except remote_check_runner.RemoteCheckError as exc:
                    code = getattr(exc, 'code', None)
                    if type(code) is not str or _FIXED_CODE.fullmatch(code) is None:
                        code = PROJECT_REMOTE_CHECKS_RUN_FAILED
                    _save_refusal(
                        project,
                        task,
                        head,
                        trust_digest,
                        check.name,
                        code,
                        env,
                        home,
                    )
                    return ProjectRemoteChecksResult(
                        store.DECISION_REFUSED, check.name, code
                    )
                except Exception:
                    code = PROJECT_REMOTE_CHECKS_RUN_FAILED
                    _save_refusal(
                        project,
                        task,
                        head,
                        trust_digest,
                        check.name,
                        code,
                        env,
                        home,
                    )
                    return ProjectRemoteChecksResult(
                        store.DECISION_REFUSED, check.name, code
                    )

                try:
                    outcome = store.remote_outcome_from_result(run_result)
                except store.ProjectCheckStoreError:
                    outcome = None
                if outcome is None:
                    code = PROJECT_REMOTE_CHECKS_RUN_FAILED
                    _save_refusal(
                        project,
                        task,
                        head,
                        trust_digest,
                        check.name,
                        code,
                        env,
                        home,
                    )
                    return ProjectRemoteChecksResult(
                        store.DECISION_REFUSED, check.name, code
                    )

                try:
                    store.save_project_remote_check_outcome(
                        project,
                        task,
                        head,
                        trust_digest,
                        check.name,
                        outcome,
                        env=env,
                        home=home,
                    )
                except store.ProjectCheckStoreError as exc:
                    return ProjectRemoteChecksResult(
                        store.DECISION_REFUSED, check.name, _store_code(exc)
                    )
                if outcome == store.OUTCOME_PASS:
                    continue
                decision = (
                    store.DECISION_FAILED
                    if outcome == store.OUTCOME_FAIL
                    else store.DECISION_NOT_FINISHED
                )
                try:
                    store.save_project_remote_check_decision(
                        project,
                        task,
                        head,
                        trust_digest,
                        decision,
                        env=env,
                        home=home,
                    )
                except store.ProjectCheckStoreError as exc:
                    return ProjectRemoteChecksResult(
                        store.DECISION_REFUSED, check.name, _store_code(exc)
                    )
                return ProjectRemoteChecksResult(decision, check.name)

            try:
                store.save_project_remote_check_decision(
                    project,
                    task,
                    head,
                    trust_digest,
                    store.DECISION_PASSED,
                    env=env,
                    home=home,
                )
            except store.ProjectCheckStoreError as exc:
                return ProjectRemoteChecksResult(
                    store.DECISION_REFUSED, current, _store_code(exc)
                )
            return ProjectRemoteChecksResult(store.DECISION_PASSED, None)
    except store.ProjectCheckStoreError as exc:
        return ProjectRemoteChecksResult(
            store.DECISION_REFUSED, current, _store_code(exc)
        )
    except Exception:
        return ProjectRemoteChecksResult(
            store.DECISION_REFUSED, current, PROJECT_REMOTE_CHECKS_STORE_FAILED
        )


publish_remote_checks = run_project_remote_checks
