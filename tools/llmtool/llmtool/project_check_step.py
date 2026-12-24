"""Run one declared local check of a registered project (#2793).

Runs the trusted argument list directly in an already-exported and verified
copy supplied by an export callback, through
``selfdev_local_check.run_exported_local_check`` with an empty caller
environment so only the fixed search path, private home and private temporary
directory reach the child process.  Network access is allowed per the Owner
decision on #2793.
"""

from __future__ import annotations

import shutil

from . import local_check_runner, project_check_store as store, selfdev_local_check
from .project_local_checks_run import ProjectLocalChecksError, run_project_local_checks

__all__ = [
    'run_project_local_check',
    'publish_checks',
]


def run_project_local_check(
    commit,
    argv,
    export,
    *,
    timeout_seconds=local_check_runner.MAX_TIMEOUT_SECONDS,
    max_output_bytes=local_check_runner.MAX_OUTPUT_BYTES,
    runner=None,
    temp_parent=None,
):
    """Run one declared local check in a fresh exported copy from ``export``.

    ``commit`` is a full lower-case hexadecimal commit id.  ``argv`` is the
    trusted command argument list.  ``export`` is a callable taking the empty
    target directory and populating it with the verified export.  Caller
    environment is always empty so only ``PATH``, ``HOME`` and ``TMPDIR``
    reach the process.

    Returns ``selfdev_local_check.SelfdevLocalCheckResult``.  Raises
    ``selfdev_local_check.SelfdevLocalCheckError`` on refusal.
    """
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


def publish_checks(project, task, head, digest, checks, export):
    """Return the durable decision and, on a stop, the affected local name.

    Only ``local`` checks run and are recorded here, before the push.
    ``remote`` checks run later in the merge step at the published commit; a
    project with remote checks and no local ones gets no local record.  A
    project with only ``github`` checks runs nothing here and gets no stored
    record either; its checks are read later at the merge step.
    """
    keys = project, task, head, digest
    local = tuple(check for check in checks if check.mode == 'local')
    if any(check.mode not in ('local', 'remote', 'github') for check in checks):
        return store.DECISION_REFUSED, None
    if not local:
        if any(check.mode in ('remote', 'github') for check in checks):
            return store.DECISION_PASSED, None
        return store.DECISION_REFUSED, None
    names = tuple(check.name for check in local)
    claim = store.claim_project_check_record(*keys, names)
    if claim.action == store.CLAIM_REUSE:
        if claim.decision == store.DECISION_PASSED:
            return claim.decision, None
        record = store.load_project_check_record(*keys)
        return claim.decision, record.entries[-1].check if record and record.entries else None
    if claim.action != store.CLAIM_RUN:
        return store.DECISION_REFUSED, None

    def populate(directory):
        with export(head) as source:
            shutil.copytree(source, directory, symlinks=True, dirs_exist_ok=True)

    def run(_repository, commit, argv, **limits):
        result = run_project_local_check(commit, argv, populate, **limits)
        if result.commit != head:
            raise ValueError
        return result

    def save(_project, _head, name, outcome):
        store.save_project_check_result(*keys, name, outcome)

    decision = store.DECISION_PASSED
    stopped = None
    for check in local:
        try:
            item, = run_project_local_checks(
                project, (check,), None, head, run=run, save=save)
            refusal = item.refusal_code
        except ProjectLocalChecksError as exc:
            refusal = exc.code
        if refusal is not None:
            store.save_project_check_refusal(*keys, check.name, refusal)
            decision = store.DECISION_REFUSED
        else:
            outcome = store.outcome_from_result(item.result)
            if outcome == store.OUTCOME_PASS:
                continue
            decision = (store.DECISION_FAILED if outcome == store.OUTCOME_FAIL
                        else store.DECISION_NOT_FINISHED)
        stopped = check.name
        break
    store.save_project_check_decision(*keys, decision)
    return decision, stopped
