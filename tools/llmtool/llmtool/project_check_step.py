"""Run one declared local check of a registered project (#2793).

Runs the trusted argument list directly in an already-exported and verified
copy supplied by an export callback, through
``selfdev_local_check.run_exported_local_check`` with an empty caller
environment so only the fixed search path, private home and private temporary
directory reach the child process.

Every declared local check runs contained (#5117): through a
``project_check_containment.ContainedCheckRunner`` of its own, which gets the
tool folders and the choice about internet of that check.  There is no other
way: when a check cannot be contained, it does not run, and the fixed code of
the runner is stored as the refusal and reported with its plain words.

When a check exited with a failure, the end of its output is kept in a private
file beside the check record and reported to the caller (#5112).  That text is
for reading only: a problem with it never changes a decision.
"""

from __future__ import annotations

import shutil

from . import local_check_runner, project_check_containment
from . import project_check_store as store, selfdev_local_check
from .project_local_checks_run import ProjectLocalChecksError, run_project_local_checks

__all__ = [
    'run_project_local_check',
    'publish_checks',
]

_CONTAINED = (
    'Local checks run contained: files in the home folder are closed to them, and so are '
    'services that are reached through a socket file, such as Docker. If this check needs '
    'a tool or a file in the home folder, name its folder in the field tool_folders of the '
    'check with llmtool project update. For anything else that is closed, give the check '
    'the mode github or remote.')


def run_project_local_check(
    commit,
    argv,
    export,
    *,
    runner,
    timeout_seconds=local_check_runner.MAX_TIMEOUT_SECONDS,
    max_output_bytes=local_check_runner.MAX_OUTPUT_BYTES,
    temp_parent=None,
):
    """Run one declared local check in a fresh exported copy from ``export``.

    ``commit`` is a full lower-case hexadecimal commit id.  ``argv`` is the
    trusted command argument list.  ``export`` is a callable taking the empty
    target directory and populating it with the verified export.  Caller
    environment is always empty so only ``PATH``, ``HOME`` and ``TMPDIR``
    reach the process.  ``runner`` has no default and None is refused, because
    ``run_exported_local_check`` would then run the command without containment.

    Returns ``selfdev_local_check.SelfdevLocalCheckResult``.  Raises
    ``selfdev_local_check.SelfdevLocalCheckError`` on refusal.
    """
    if runner is None:
        raise selfdev_local_check.SelfdevLocalCheckError(
            selfdev_local_check.SELFDEV_LOCAL_INPUT_INVALID)
    return selfdev_local_check.run_exported_local_check(
        commit,
        argv,
        export,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
        env={},
        runner=runner,
        temp_parent=temp_parent,
    )


def _output_report(output, exit_code=None):
    """The answer fields for the kept output of a failed check, or for none."""
    if output is None:
        report = {'check_output': {
            'state': 'UNAVAILABLE',
            'note': 'No output of this check is available.'}}
        if type(exit_code) is int:
            report['exit_code'] = exit_code
        return report
    if output.withheld:
        shown = {'state': 'WITHHELD',
                 'note': 'The output was withheld and not stored: the check on emitted '
                         'test output refused it because it may hold sensitive content.'}
    else:
        shown = {'state': 'SHOWN', 'stdout': output.stdout, 'stderr': output.stderr,
                 'stdout_cut': output.stdout_cut, 'stderr_cut': output.stderr_cut}
        if output.stdout_cut or output.stderr_cut:
            shown['note'] = 'The output was cut at the front; only its end is shown.'
    return {'exit_code': output.exit_code, 'check_output': shown}


def _save_output(keys, name, exit_code, kept):
    """Store the end of a failed check's output; None when that is not possible."""
    try:
        if kept is None or kept.stdout is None or kept.stderr is None:
            return None
        return store.save_project_check_output(
            *keys, name, exit_code, kept.stdout, kept.stderr,
            stdout_cut=kept.stdout_cut, stderr_cut=kept.stderr_cut)
    except Exception:
        return None


def _load_output(keys, name):
    try:
        return store.load_project_check_output(*keys, name)
    except Exception:
        return None


def publish_checks(project, task, head, digest, checks, export, *, report=None):
    """Return the durable decision and, on a stop, the affected local name.

    Only ``local`` checks run and are recorded here, before the push.
    ``remote`` checks run later in the merge step at the published commit; a
    project with remote checks and no local ones gets no local record.  A
    project with only ``github`` checks runs nothing here and gets no stored
    record either; its checks are read later at the merge step.

    ``report`` is an optional dict.  For a failed check it receives
    ``check_output`` and, when known, ``exit_code``; also for a stored decision.
    When the runner says why a check has no result, it receives ``check_refusal``
    with the code and the plain words.  Whenever local checks stop the publish,
    it receives ``check_containment``: that they run contained and what to do.
    """
    decision, stopped = _publish_checks(project, task, head, digest, checks, export, report)
    if (report is not None and decision != store.DECISION_PASSED
            and any(check.mode == 'local' for check in checks)):
        report['check_containment'] = _CONTAINED
    return decision, stopped


def _publish_checks(project, task, head, digest, checks, export, report):
    keys = project, task, head, digest
    local = tuple(check for check in checks if check.mode == 'local')
    if any(check.mode not in ('local', 'remote', 'github') for check in checks):
        return store.DECISION_REFUSED, None
    if not local:
        if any(check.mode in ('remote', 'github') for check in checks):
            return store.DECISION_PASSED, None
        return store.DECISION_REFUSED, None
    names = tuple(check.name for check in local)
    with store.lock_project_check_record(*keys):
        claim = store.claim_project_check_record(*keys, names)
        if claim.action == store.CLAIM_REUSE:
            if claim.decision == store.DECISION_PASSED:
                return claim.decision, None
            record = store.load_project_check_record(*keys)
            stopped = record.entries[-1].check if record and record.entries else None
            if report is not None and claim.decision == store.DECISION_FAILED:
                report.update(_output_report(_load_output(keys, stopped)))
            return claim.decision, stopped
        if claim.action != store.CLAIM_RUN:
            return store.DECISION_REFUSED, None
        try:
            store.discard_project_check_output(*keys)
        except Exception:
            pass  # A left-over file never stops or changes the checks.
        kept = None

        def populate(directory):
            with export(head) as source:
                shutil.copytree(source, directory, symlinks=True, dirs_exist_ok=True)

        def run(_repository, commit, argv, **limits):
            nonlocal kept
            with local_check_runner.keep_failed_output(store.OUTPUT_JUDGED_BYTES) as kept:
                result = run_project_local_check(
                    commit, argv, populate, runner=runner, **limits)
            if result.commit != head:
                raise ValueError
            return result

        def save(_project, _head, name, outcome):
            store.save_project_check_result(*keys, name, outcome)

        decision = store.DECISION_PASSED
        stopped = None
        exit_code = None
        for check in local:
            runner = project_check_containment.ContainedCheckRunner(
                check.tool_folders, internet=check.internet)
            try:
                item, = run_project_local_checks(
                    project, (check,), None, head, run=run, save=save)
                refusal = item.refusal_code
            except ProjectLocalChecksError as exc:
                refusal = exc.code
            if refusal is not None:
                reason = runner.not_run
                if reason is not None:
                    refusal = reason.code
                    if report is not None:
                        report['check_refusal'] = {'code': reason.code, 'note': reason.words}
                store.save_project_check_refusal(*keys, check.name, refusal)
                decision = store.DECISION_REFUSED
            else:
                outcome = store.outcome_from_result(item.result)
                if outcome == store.OUTCOME_PASS:
                    continue
                decision = (store.DECISION_FAILED if outcome == store.OUTCOME_FAIL
                            else store.DECISION_NOT_FINISHED)
                exit_code = item.result.exit_code
            stopped = check.name
            break
        store.save_project_check_decision(*keys, decision)
        if decision == store.DECISION_FAILED:
            output = _save_output(keys, stopped, exit_code, kept)
            if report is not None:
                report.update(_output_report(output, exit_code))
        return decision, stopped
