"""Start TreeGuard once as a separate program (issue #3989).

llmtool runs TreeGuard under the very Python interpreter llmtool itself
runs on.  The module takes TreeGuard's folder, an argument list, a time
limit and, when there is one, a lease token; it starts TreeGuard once and
returns the text TreeGuard printed together with its exit status, or
``None`` when there is no result.  Reading the meaning of the printed
text is not this module's work.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Optional, Sequence

# The lease token reaches TreeGuard only through this environment variable;
# it is never added to the argument list and never appears in the result.
LEASE_ENV_VAR = 'TREEGUARD_LEASE'

# Printed output longer than this means there is no result (the same limit
# treeguard.git_run applies to Git output).
MAX_OUTPUT_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class TreeGuardResult:
    """What TreeGuard printed and its exit status, whatever it is."""

    output: str
    exit_status: int


def _run_once(command: Sequence[str], cwd: str, env, time_limit: float):
    """Start one TreeGuard process and wait for it up to ``time_limit``.

    Raises OSError when the process cannot start and
    subprocess.TimeoutExpired when it runs past the time limit.
    """
    return subprocess.run(
        command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=time_limit, check=False,
    )


def run_treeguard(folder, args: Sequence[str], time_limit: float,
                  lease_token=None) -> Optional[TreeGuardResult]:
    """Start TreeGuard once and return its printed text and exit status.

    ``folder`` is TreeGuard's folder, ``args`` its argument list and
    ``time_limit`` the limit in seconds.  When ``lease_token`` is given it
    reaches TreeGuard through the :data:`LEASE_ENV_VAR` environment
    variable.  ``None`` means there is no result: TreeGuard could not be
    started, it ran past the time limit, or it printed more than
    :data:`MAX_OUTPUT_BYTES` bytes.  In every case TreeGuard is started
    at most once.
    """
    # ``-m treeguard`` under llmtool's own interpreter with the current
    # directory set to TreeGuard's folder puts that folder on the
    # interpreter's path, so no extra path is added.
    command = [sys.executable, '-m', 'treeguard'] + list(args)
    env = os.environ.copy()
    if lease_token is not None:
        env[LEASE_ENV_VAR] = lease_token
    try:
        done = _run_once(command, str(folder), env, time_limit)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if len(done.stdout) > MAX_OUTPUT_BYTES:
        return None
    return TreeGuardResult(output=os.fsdecode(done.stdout),
                           exit_status=done.returncode)
