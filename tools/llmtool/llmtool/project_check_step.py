"""Run one declared local check of a registered project (#2793).

Runs the trusted argument list directly in an already-exported and verified
copy supplied by an export callback, through
``selfdev_local_check.run_exported_local_check`` with an empty caller
environment so only the fixed search path, private home and private temporary
directory reach the child process.  Network access is allowed per the Owner
decision on #2793.
"""

from __future__ import annotations

from . import local_check_runner, selfdev_local_check

__all__ = [
    'run_project_local_check',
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
