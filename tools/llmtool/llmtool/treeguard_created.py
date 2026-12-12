"""Pure decision step for one TreeGuard create answer.

``decide`` is given the verdict, code and fields that llmtool read from a
create answer, and the name that was asked for.  It says created, with the
path TreeGuard recorded, or not trusted: a done answer with the code CREATED
that belongs to another command or to another worktree must not count as
created.  It is pure: it touches no environment, starts no process and never
changes its arguments.
"""

from dataclasses import dataclass
from typing import Optional

DONE = "done"
CREATED_CODE = "CREATED"
CREATED = "created"
UNTRUSTED = "untrusted"

_ALLOWED_FIELDS = frozenset(("name", "worktree_path"))


@dataclass(frozen=True)
class Decision:
    """What the create step decided: an outcome and its payload, if any."""

    outcome: str
    worktree_path: Optional[str] = None


def _untrusted():
    return Decision(UNTRUSTED)


def _non_empty_string(value):
    return isinstance(value, str) and bool(value)


def decide(verdict, code, fields, asked_name):
    """Return a :class:`Decision` for one create answer.

    ``fields`` is the mapping of fields read from the answer.  Only a done
    answer with the code CREATED that carries exactly the two fields ``name``
    and ``worktree_path``, where the name matches the name asked for and the
    path is a non-empty string, is trusted; every other input is untrusted
    and carries no path.
    """
    if not _non_empty_string(asked_name):
        return _untrusted()
    if not isinstance(fields, dict):
        return _untrusted()
    if verdict != DONE or code != CREATED_CODE:
        return _untrusted()
    if (len(fields) != 2 or "name" not in fields
            or "worktree_path" not in fields):
        return _untrusted()
    if not _non_empty_string(fields["name"]) or fields["name"] != asked_name:
        return _untrusted()
    worktree_path = fields["worktree_path"]
    if not _non_empty_string(worktree_path):
        return _untrusted()
    return Decision(CREATED, worktree_path=worktree_path)
