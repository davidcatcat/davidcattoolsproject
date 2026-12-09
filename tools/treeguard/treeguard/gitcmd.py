"""G1 decision layer for the TreeGuard Git runner (issue #2787).

This module answers one pure decision: given a Git subcommand and its
arguments, is the request allowed, or is it refused with a stable,
upper-case reason string?

It runs no process, reads no file, builds no environment, and touches no
network.  It is deliberately standalone: it does not import the
outcome-code module of the open slice (PR #3550); the refusal reasons below
are plain strings defined in this module.
"""

from dataclasses import dataclass

__all__ = [
    'ALLOWED_GIT_SUBCOMMANDS',
    'GIT_SUBCOMMAND_ALLOW_LIST',
    'REASON_ARGUMENT_NOT_A_STRING',
    'REASON_SUBCOMMAND_EMPTY',
    'REASON_SUBCOMMAND_NOT_A_STRING',
    'REASON_SUBCOMMAND_NOT_ALLOWED',
    'GitCommandDecision',
    'decide_git_command',
]

# Refusal reasons, defined here as plain upper-case strings.  They are stable
# contracts: production code and tests compare against these exact values.
REASON_SUBCOMMAND_NOT_A_STRING = 'SUBCOMMAND_NOT_A_STRING'
REASON_SUBCOMMAND_EMPTY = 'SUBCOMMAND_EMPTY'
REASON_SUBCOMMAND_NOT_ALLOWED = 'SUBCOMMAND_NOT_ALLOWED'
REASON_ARGUMENT_NOT_A_STRING = 'ARGUMENT_NOT_A_STRING'

# The allow-list holds only the subcommands the G1 requirements R1-R9, B1 and
# P1 of issue #2787 need, each paired with the requirement it serves.
# A requirement that is satisfied without a Git subcommand serves no entry:
# P1 is the process-holder discovery (lsof), not a Git operation.  Any
# addition must extend this mapping with its own requirement and update the
# pinned tests; nothing else may reach the Git runner.
ALLOWED_GIT_SUBCOMMANDS = {
    'rev-parse': 'R1 resolving HEAD, refs and commit identifiers',
    'worktree': 'R2 worktree add, R3 worktree verify via list, R9 worktree lock',
    'diff': 'R6 comparing tree contents between commits',
    'merge-base': 'R4 ancestry check (new head descends from base)',
    'bundle': 'B1 repository backup as a bundle',
    'ls-files': 'B1 untracked-file detection via --others --exclude-standard',
    'config': 'R2 listing the settings a supported repository may not have',
    'ls-tree': 'R2 finding submodules in the base commit',
}

# Immutable view of the allowed subcommands (the keys of the mapping above).
GIT_SUBCOMMAND_ALLOW_LIST = frozenset(ALLOWED_GIT_SUBCOMMANDS)


@dataclass(frozen=True)
class GitCommandDecision:
    """Outcome of decide_git_command().

    allowed
        True when the request passed every check.
    reason
        A stable upper-case refusal reason string when refused, otherwise an
        empty string; a decision is never both allowed and carrying a reason.
    subcommand
        Echoed unchanged on the allowed path, an empty string when refused.
    args
        The arguments as a list of strings on the allowed path, an empty list
        when refused.
    """

    allowed: bool
    reason: str
    subcommand: str
    args: list


def _refused(reason):
    """Build a refused decision: never allowed, always carrying its reason."""
    return GitCommandDecision(
        allowed=False, reason=reason, subcommand='', args=[])


def decide_git_command(subcommand, args=()):
    """Decide whether a Git subcommand and its arguments are allowed.

    The checks, in order: the subcommand must be a plain ``str`` (exact
    type; a ``str`` subclass could compare equal to an allowed name while
    carrying other content, so it is refused), must be non-empty, must sit on
    the allow-list; ``args`` must be a list or a tuple (a bare string would
    otherwise be split into characters) and every argument must be a plain
    ``str``.  Each failure is refused with its stable upper-case reason; an
    allowed decision echoes the subcommand and returns the arguments as a new
    list of strings, unchanged.  The decision layer fails closed: it refuses,
    it never raises.
    """
    if type(subcommand) is not str:
        return _refused(REASON_SUBCOMMAND_NOT_A_STRING)
    if subcommand == '':
        return _refused(REASON_SUBCOMMAND_EMPTY)
    if subcommand not in GIT_SUBCOMMAND_ALLOW_LIST:
        return _refused(REASON_SUBCOMMAND_NOT_ALLOWED)
    if type(args) not in (list, tuple):
        return _refused(REASON_ARGUMENT_NOT_A_STRING)
    argument_list = list(args)
    for argument in argument_list:
        if type(argument) is not str:
            return _refused(REASON_ARGUMENT_NOT_A_STRING)
    return GitCommandDecision(
        allowed=True,
        reason='',
        subcommand=subcommand,
        args=argument_list,
    )
