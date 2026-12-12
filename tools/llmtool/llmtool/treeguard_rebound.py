"""Pure decision step for TreeGuard's rebind answer.

``decide`` is given the verdict, code and fields that llmtool read from a
rebind answer.  It says the worktree was rebound, was refused with the
reasons TreeGuard gave, or is not trusted.  It is pure: it touches no
environment, starts no process and never changes its arguments.
"""

from dataclasses import dataclass
from typing import List, Optional

DONE = "done"
REFUSED = "refused"

REBOUND = "REBOUND"
REBIND_REFUSED = "REBIND_REFUSED"

# Codes for a record whose state is not ACTIVE; no answer carries
# ``STATE_ACTIVE``.
STATE_CREATING = "STATE_CREATING"
STATE_RETIRING = "STATE_RETIRING"
STATE_RETIRED = "STATE_RETIRED"

NOT_IN_USE_CODES = frozenset((STATE_CREATING, STATE_RETIRING, STATE_RETIRED))

REBOUNDED = "rebounded"
REFUSED_OUTCOME = "refused"
RECORD_NOT_IN_USE = "record_not_in_use"
UNTRUSTED = "untrusted"

_REBOUNDED_FIELDS = frozenset()
_REFUSED_FIELDS = frozenset(("reasons",))


@dataclass(frozen=True)
class Decision:
    """What the rebind step decided: an outcome and its payload, if any."""

    outcome: str
    reasons: Optional[List[str]] = None
    state_code: Optional[str] = None


def _untrusted():
    return Decision(UNTRUSTED)


def _reasons(value):
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(reason, str) for reason in value):
        return None
    return list(value)


def decide(verdict, code, fields):
    """Return a :class:`Decision` for one rebind answer.

    ``fields`` is the mapping of fields read from the answer.  Only the exact
    shapes TreeGuard promises are trusted; every other input is untrusted and
    carries no reasons and no code.
    """
    if not isinstance(fields, dict):
        return _untrusted()

    if verdict == DONE and code == REBOUND:
        if set(fields) != _REBOUNDED_FIELDS:
            return _untrusted()
        return Decision(REBOUNDED)

    if verdict == REFUSED and code == REBIND_REFUSED:
        if set(fields) != _REFUSED_FIELDS:
            return _untrusted()
        reasons = _reasons(fields["reasons"])
        if reasons is None:
            return _untrusted()
        return Decision(REFUSED_OUTCOME, reasons=reasons)

    if verdict == REFUSED and not fields \
            and isinstance(code, str) and code in NOT_IN_USE_CODES:
        return Decision(RECORD_NOT_IN_USE, state_code=code)

    return _untrusted()
