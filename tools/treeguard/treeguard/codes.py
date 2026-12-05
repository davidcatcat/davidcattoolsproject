"""Outcome codes, outcome kinds and process exit statuses for TreeGuard.

This module is the single home for every outcome code the tool can report:
each code is a stable upper-case string, belongs to exactly one outcome kind,
and every outcome kind maps to exactly one fixed process exit status.
Success and refusal kinds never share a status.

Later slices add outcomes here only: a new code is one entry in ``OUTCOMES``
using a fresh stable upper-case string and an existing (or newly added) kind.
Existing code strings and the exit status of existing kinds are never changed.

This module is standard-library only and defines data only; importing it has
no side effects and touches no file, network or Git.
"""
from __future__ import annotations

import enum

__all__ = ["OutcomeKind", "UnknownCodeError", "OUTCOMES", "get_outcome"]

# Fixed process exit statuses. Success uses 0; every refusal kind uses its
# own distinct non-zero value, so success and refusal statuses cannot collide.
SUCCESS_EXIT_STATUS = 0
UNSUPPORTED_PLATFORM_EXIT_STATUS = 10
UNSUPPORTED_FILESYSTEM_EXIT_STATUS = 11


class OutcomeKind(enum.Enum):
    """Outcome kinds: each kind owns exactly one fixed exit status."""

    SUCCESS = SUCCESS_EXIT_STATUS
    UNSUPPORTED_PLATFORM = UNSUPPORTED_PLATFORM_EXIT_STATUS
    UNSUPPORTED_FILESYSTEM = UNSUPPORTED_FILESYSTEM_EXIT_STATUS


class UnknownCodeError(KeyError):
    """Refused lookup of an unknown outcome code.

    Carries no exit status: an unknown code must never be reported as a
    success (or any other) status.
    """


#: Every outcome code the tool reports, in first-seen order.
#:
#: Key: the stable upper-case code string (unique across the tool).
#: Value: the outcome kind. Adding a code later means adding one entry here;
#: never rename or re-map an existing entry.
OUTCOMES = {
    "OK": OutcomeKind.SUCCESS,
    "UNSUPPORTED_PLATFORM": OutcomeKind.UNSUPPORTED_PLATFORM,
    "UNSUPPORTED_FILESYSTEM": OutcomeKind.UNSUPPORTED_FILESYSTEM,
}

_CODE_LOOKUP = {code: (kind, int(kind.value)) for code, kind in OUTCOMES.items()}


def get_outcome(code):
    """Return ``(kind, exit_status)`` for a known outcome code.

    ``kind`` is an :class:`OutcomeKind`; ``exit_status`` is the fixed integer
    the command line must exit with for that kind.

    Unknown codes are refused: :class:`UnknownCodeError` is raised, which
    carries no exit status, so an unknown code can never be answered with a
    success (or any other) status.
    """
    try:
        kind, status = _CODE_LOOKUP[code]
    except (KeyError, TypeError):
        raise UnknownCodeError(repr(code)) from None
    return kind, status
