"""Pure decision step for TreeGuard's verify answer.

``decide`` is given the verdict, code and fields that llmtool read from a
verify answer.  It says the worktree matches its record, differs with the
reasons TreeGuard gave, or is not trusted.  It is pure: it touches no
environment, starts no process and never changes its arguments.
"""

from dataclasses import dataclass
from typing import List, Optional

DONE = "done"
REFUSED = "refused"

VERIFIED = "VERIFIED"
IDENTITY_MISMATCH = "IDENTITY_MISMATCH"

MATCHES = "matches"
DIFFERS = "differs"
UNTRUSTED = "untrusted"

_MATCHES_FIELDS = frozenset()
_DIFFERS_FIELDS = frozenset(("reasons",))


@dataclass(frozen=True)
class Decision:
    """What the identity step decided: an outcome and its payload, if any."""

    outcome: str
    reasons: Optional[List[str]] = None


def _untrusted():
    return Decision(UNTRUSTED)


def _reasons(value):
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(reason, str) for reason in value):
        return None
    return list(value)


def decide(verdict, code, fields):
    """Return a :class:`Decision` for one verify answer.

    ``fields`` is the mapping of fields read from the answer.  Only the exact
    shapes TreeGuard promises are trusted; every other input is untrusted and
    carries no reasons.
    """
    if not isinstance(fields, dict):
        return _untrusted()

    if verdict == DONE and code == VERIFIED:
        if set(fields) != _MATCHES_FIELDS:
            return _untrusted()
        return Decision(MATCHES)

    if verdict == REFUSED and code == IDENTITY_MISMATCH:
        if set(fields) != _DIFFERS_FIELDS:
            return _untrusted()
        reasons = _reasons(fields["reasons"])
        if reasons is None:
            return _untrusted()
        return Decision(DIFFERS, reasons=reasons)

    return _untrusted()