"""Pure decision step between TreeGuard's retire-plan and retire-execute.

``decide`` is given the verdict, code and fields that llmtool read from a
retire-plan answer.  It says go on with the digest for retire-execute, stop
with TreeGuard's refusal reasons, or not trusted.  It is pure: it touches no
environment, starts no process and never changes its arguments.
"""

from dataclasses import dataclass
from typing import List, Optional

DONE = "done"
REFUSED = "refused"

RETIRE_ALLOWED = "RETIRE_ALLOWED"
RETIRE_REFUSED = "RETIRE_REFUSED"

PROCEED = "proceed"
STOP = "stop"
UNTRUSTED = "untrusted"

_ALLOWED_FIELDS = frozenset(("digest",))
_REFUSED_FIELDS = frozenset(("digest", "reasons"))


@dataclass(frozen=True)
class Decision:
    """What the retire step decided: an outcome and its payload, if any."""

    outcome: str
    digest: Optional[str] = None
    reasons: Optional[List[str]] = None


def _untrusted():
    return Decision(UNTRUSTED)


def _non_empty_string(value):
    return isinstance(value, str) and bool(value)


def _reasons(value):
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(reason, str) for reason in value):
        return None
    return list(value)


def decide(verdict, code, fields):
    """Return a :class:`Decision` for one retire-plan answer.

    ``fields`` is the mapping of fields read from the answer.  Only the exact
    shapes TreeGuard promises are trusted; every other input is untrusted and
    carries neither a digest nor reasons.
    """
    if not isinstance(fields, dict):
        return _untrusted()

    if verdict == DONE and code == RETIRE_ALLOWED:
        if set(fields) != _ALLOWED_FIELDS:
            return _untrusted()
        digest = fields["digest"]
        if not _non_empty_string(digest):
            return _untrusted()
        return Decision(PROCEED, digest=digest)

    if verdict == REFUSED and code == RETIRE_REFUSED:
        if set(fields) != _REFUSED_FIELDS:
            return _untrusted()
        digest = fields["digest"]
        reasons = _reasons(fields["reasons"])
        if not _non_empty_string(digest) or reasons is None:
            return _untrusted()
        return Decision(STOP, reasons=reasons)

    return _untrusted()
