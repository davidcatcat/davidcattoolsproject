"""Issue #2787 G1/R0: map the facts of one finished Git call to one outcome.

G1 runs every allowed Git subcommand with a fixed timeout and no shell.  When
such a call finishes, the runner holds plain facts about it; this module turns
those facts into exactly one stable upper-case outcome code (R0) so the rest
of TreeGuard can react without re-deriving the verdict.

Contract for :func:`classify_git_call`:

* pure: no process, file, network or environment access;
* imports nothing from other TreeGuard modules;
* never raises: wrong-type input yields ``GitOutcome.INVALID_INPUT``;
* returns an immutable :class:`GitOutcome` member whose ``value`` is a fixed
  upper-case code; no input value ever appears in a reason.

Decision order (the documented order when several facts apply):

1. ``NOT_STARTED``      the process could not be started; the remaining facts
                         are meaningless, so this reason always wins.
2. ``TIMED_OUT``        the fixed time limit was reached and the process was
                         killed, so its exit status cannot be trusted.
3. ``NON_ZERO_EXIT``    the process exited on its own with a non-zero status
                         (this also covers negative statuses from signals).
4. ``OUTPUT_TOO_LARGE`` the output byte length exceeds the caller's maximum.
5. ``OK``               none of the above applied.
"""

from enum import Enum

__all__ = ('GitOutcome', 'classify_git_call')


class GitOutcome(Enum):
    """Stable upper-case outcome codes for one finished Git call (R0)."""

    OK = 'OK'
    NOT_STARTED = 'NOT_STARTED'
    TIMED_OUT = 'TIMED_OUT'
    NON_ZERO_EXIT = 'NON_ZERO_EXIT'
    OUTPUT_TOO_LARGE = 'OUTPUT_TOO_LARGE'
    INVALID_INPUT = 'INVALID_INPUT'


def _is_plain_int(value):
    """Return True for a real int.

    bool is a subclass of int, but a boolean is never a valid exit status or
    byte length, so it is rejected here.
    """
    return type(value) is int


def classify_git_call(time_limit_reached, started, exit_status, output_len,
                      max_output_len):
    """Return the single :class:`GitOutcome` for one finished Git call.

    Parameters are plain facts about the finished call:

    * ``time_limit_reached`` (bool): the fixed G1 time limit was reached.
    * ``started`` (bool): the process could be started.
    * ``exit_status`` (int): the process exit status (negative = signalled).
    * ``output_len`` (int): byte length of the call's output.
    * ``max_output_len`` (int): caller-given maximum allowed output length.

    When several failure facts apply, the documented module-level order
    decides: NOT_STARTED > TIMED_OUT > NON_ZERO_EXIT > OUTPUT_TOO_LARGE > OK.
    Wrong-type input returns INVALID_INPUT.  The function never raises and
    never embeds an input value in the returned reason.
    """
    try:
        if (type(time_limit_reached) is not bool
                or type(started) is not bool
                or not _is_plain_int(exit_status)
                or not _is_plain_int(output_len)
                or not _is_plain_int(max_output_len)):
            return GitOutcome.INVALID_INPUT
        if not started:
            return GitOutcome.NOT_STARTED
        if time_limit_reached:
            return GitOutcome.TIMED_OUT
        if exit_status != 0:
            return GitOutcome.NON_ZERO_EXIT
        if output_len > max_output_len:
            return GitOutcome.OUTPUT_TOO_LARGE
        return GitOutcome.OK
    except Exception:
        # Every check above is total, but the public promise is "never raises".
        return GitOutcome.INVALID_INPUT
