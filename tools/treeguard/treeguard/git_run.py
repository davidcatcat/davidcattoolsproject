"""Run one allow-listed Git call for TreeGuard (issue #2787 G1).

This is the only place the engine starts Git.  The subcommand must be on the
allow-list (:mod:`treeguard.gitcmd`); the fixed executable, per-call options
and environment come from :mod:`treeguard.git_cmdline`; the finished call is
judged by :mod:`treeguard.git_result`.
"""

from __future__ import annotations

import os
import subprocess
from typing import Sequence

from treeguard.git_cmdline import git_cmdline
from treeguard.git_result import GitOutcome, classify_git_call
from treeguard.gitcmd import decide_git_command

TIMEOUT_SECONDS = 120.0
MAX_OUTPUT_BYTES = 64 * 1024 * 1024


class GitError(Exception):
    """A Git call that was refused or did not finish as expected."""

    def __init__(self, reason: str, subcommand: str = "", exit_status: int | None = None) -> None:
        self.reason = reason
        self.subcommand = subcommand
        self.exit_status = exit_status
        super().__init__(f"{reason}: git {subcommand}")


def run_git(cwd: str, args: Sequence[str], *, ok_statuses: Sequence[int] = (0,),
            timeout: float | None = None) -> tuple[int, str]:
    """Run ``git <args>`` in ``cwd``; return its exit status and output text.

    ``timeout`` is the wait in seconds for this call; without it the call
    waits ``TIMEOUT_SECONDS``.

    Raises :class:`GitError` for a refused request, a call that did not start
    or finish, and any exit status outside ``ok_statuses``.  Git's own error
    text is never put into the error.
    """
    args = list(args)
    subcommand = args[0] if args else ""
    decision = decide_git_command(subcommand, args[1:])
    if not decision.allowed:
        raise GitError("GIT_" + decision.reason)
    built = git_cmdline(args)
    if built is None:
        raise GitError("GIT_ARGUMENTS_REFUSED", subcommand)
    if timeout is None:
        timeout = TIMEOUT_SECONDS
    elif type(timeout) not in (int, float) or not timeout > 0:
        raise GitError("GIT_TIMEOUT_INVALID", subcommand)
    command, env = built
    started, timed_out, status, output = True, False, 0, b""
    try:
        done = subprocess.run(
            command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout, check=False,
        )
        status, output = done.returncode, done.stdout
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError:
        started = False
    outcome = classify_git_call(timed_out, started, status, len(output), MAX_OUTPUT_BYTES)
    if outcome is GitOutcome.OK or (
            outcome is GitOutcome.NON_ZERO_EXIT and status in ok_statuses):
        return status, os.fsdecode(output)
    raise GitError("GIT_" + outcome.value, subcommand, status)
