"""Pure decision step for TreeGuard's repair answer.

``decide`` is given the verdict, code and fields that llmtool read from a
repair answer.  It says one of five things: the worktree is in use again,
the removal is complete, nothing was cut short, refused with TreeGuard's
reasons, or not trusted.  It is pure: it touches no environment, starts no
process and never changes its arguments.
"""

from dataclasses import dataclass
from typing import List, Optional

DONE = "done"
REFUSED = "refused"

REPAIRED = "REPAIRED"
NOTHING_TO_REPAIR = "NOTHING_TO_REPAIR"
REPAIR_REFUSED = "REPAIR_REFUSED"

ACTIVE = "ACTIVE"
RETIRED = "RETIRED"

IN_USE = "in use again"
REMOVED = "removed"
NOTHING = "nothing to repair"
REFUSED_OUTCOME = "refused"
UNTRUSTED = "untrusted"


@dataclass(frozen=True)
class Decision:
    """What the repair step decided: an outcome and its reasons, if any."""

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
    """Return a :class:`Decision` for one repair answer.

    ``fields`` is the mapping of fields read from the answer.  Only the exact
    shapes TreeGuard promises are trusted; every other input is untrusted and
    carries no reasons.
    """
    if not isinstance(fields, dict):
        return _untrusted()

    if verdict == DONE and code == REPAIRED:
        if set(fields) != {"state"}:
            return _untrusted()
        state = fields["state"]
        if state == ACTIVE:
            return Decision(IN_USE)
        if state == RETIRED:
            return Decision(REMOVED)
        return _untrusted()

    if verdict == REFUSED and code == NOTHING_TO_REPAIR:
        if fields:
            return _untrusted()
        return Decision(NOTHING)

    if verdict == REFUSED and code == REPAIR_REFUSED:
        if set(fields) != {"reasons"}:
            return _untrusted()
        reasons = _reasons(fields["reasons"])
        if reasons is None:
            return _untrusted()
        return Decision(REFUSED_OUTCOME, reasons=reasons)

    return _untrusted()
