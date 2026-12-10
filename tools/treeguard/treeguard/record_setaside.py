"""Pure decision rule for setting aside a retired TreeGuard worktree record.

TreeGuard keeps one record for each worktree forever and re-reads every
record whenever it creates a new worktree.  A record of a worktree that no
longer exists may be *set aside* so that the registry no longer reads it.
This module decides, from four plain facts about one record, whether the
record may be set aside.  It is the sole decision rule; the registry wiring
is a later change and nothing here knows about the registry.

The four plain facts (each exactly one key in the record):

    state             how the registry currently marks the record
                      (``STATE_RETIRED`` for a retired worktree)
    git_lists_worktree  ``True`` only if Git still lists a worktree at the
                      record's path
    path_exists       ``True`` only if anything still exists at that path
    has_lease         ``True`` only if anyone holds a lease on the record

A record may be set aside if and only if all four hold at once:

    state == STATE_RETIRED
    git_lists_worktree is False
    path_exists is False
    has_lease is False

Strictness: ``record`` must be a ``dict`` with exactly these four keys,
and every value must be exactly the expected value.  A missing fact, a
fact whose key is unknown, or a fact whose value is not the exact expected
type and value (including any other truthy or falsy value) means the record
may not be set aside.

This module is pure: it performs no file, process, network or Git access,
reads no environment, and imports nothing.
"""

# The only state in which a record may be set aside.
STATE_RETIRED = "retired"

# The only keys a record may hold.  Any other key is an unknown fact.
FACT_KEYS = ("state", "git_lists_worktree", "path_exists", "has_lease")

# A set-aside candidate: retired, gone from Git's worktree listing, gone
# from disk, and unleased.  The three facts must be the literal value False.
_SET_ASIDE_FACTS = {
    "state": STATE_RETIRED,
    "git_lists_worktree": False,
    "path_exists": False,
    "has_lease": False,
}


def can_set_aside(record):
    """Return True iff ``record`` may be set aside.

    ``record`` must be a plain ``dict`` holding exactly the four documented
    facts.  The record may be set aside only when the state is
    ``STATE_RETIRED`` and all three remaining facts are exactly ``False``
    (Git no longer lists a worktree at the path, nothing exists at the
    path, and no lease is held).  A missing fact, an unknown key, or any
    other value means the record may not be set aside, so the function
    returns ``False`` for anything it cannot fully verify, including a
    ``record`` that is not a dict.
    """
    if not isinstance(record, dict):
        return False
    if set(record) != set(_SET_ASIDE_FACTS):
        return False
    for key, value in _SET_ASIDE_FACTS.items():
        if record[key] is not value:
            return False
    return True
