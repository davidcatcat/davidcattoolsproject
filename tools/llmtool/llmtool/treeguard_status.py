"""Pure decision step for one TreeGuard status answer.

``decide`` is given the verdict, code and fields that llmtool read from a
status answer, and the name that was asked for.  It says one of four
things: the record's state, with the state word; no record; refused, with
the code TreeGuard gave; or not trusted.  A done answer with the code
STATUS is trusted only if its field ``name`` is the name asked for and its
field ``state`` is one of the four words CREATING, ACTIVE, RETIRING or
RETIRED.  Unlike the create step, it reads only those two fields: a status
answer carries fourteen to seventeen of them, and later versions may add
more, so every other field, in any number, changes nothing and is not
handed back.  A refused answer is trusted only if it carries no field at
all and its code is a non-empty string: the code RECORD_NOT_FOUND says no
record, and any other code says refused with that code unchanged.  A
refused answer whose code is not a non-empty string is not trusted, and so
is every answer when the name asked for is not a non-empty string.  It is
pure: it touches no environment, starts no process and never changes its
arguments.
"""

from dataclasses import dataclass
from typing import Optional

DONE = "done"
REFUSED = "refused"
STATUS_CODE = "STATUS"
RECORD_NOT_FOUND = "RECORD_NOT_FOUND"
STATES = ("CREATING", "ACTIVE", "RETIRING", "RETIRED")
STATE = "state"
NO_RECORD = "no_record"
UNTRUSTED = "untrusted"


@dataclass(frozen=True)
class Decision:
    """What the status step decided: an outcome and its payload, if any.

    The state outcome carries the state word in ``state``; the refused
    outcome carries the code TreeGuard gave in ``code`` and reuses the word
    ``refused``; the no record and not trusted outcomes carry no payload.
    """

    outcome: str
    state: Optional[str] = None
    code: Optional[str] = None


def _untrusted():
    return Decision(UNTRUSTED)


def _non_empty_string(value):
    return isinstance(value, str) and bool(value)


def decide(verdict, code, fields, asked_name):
    """Return a :class:`Decision` for one status answer.

    ``fields`` is the mapping of fields read from the answer.  Only the
    fields ``name`` and ``state`` are read; a trusted refused answer
    carries no field at all.  Every other input is not trusted and
    carries no state and no code.
    """
    if not _non_empty_string(asked_name):
        return _untrusted()
    if not isinstance(fields, dict):
        return _untrusted()
    if verdict == DONE:
        if code != STATUS_CODE:
            return _untrusted()
        if fields.get("name") != asked_name:
            return _untrusted()
        state = fields.get("state")
        if state not in STATES:
            return _untrusted()
        return Decision(STATE, state=state)
    if verdict == REFUSED:
        if fields:
            return _untrusted()
        if not _non_empty_string(code):
            return _untrusted()
        if code == RECORD_NOT_FOUND:
            return Decision(NO_RECORD)
        return Decision(REFUSED, code=code)
    return _untrusted()