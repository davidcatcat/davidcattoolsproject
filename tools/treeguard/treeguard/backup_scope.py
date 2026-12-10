"""Decide how much history a worktree backup must hold (TreeGuard).

Before TreeGuard removes a worktree it backs up the branch with its
whole history.  Most worktrees are removed after their work was
published, so most of that history is already safe elsewhere; this
module decides, from plain facts about one worktree, how much history
its backup actually needs:

    "none"  the worktree's commit is proved published; its history is
            already safe, so nothing needs backing up.
    "after" the worktree's commit is proved unpublished and the newest
            published commit of its branch below it is known; only the
            commits after that one need backing up.
    "all"   every other case -- missing, unknown or malformed facts
            included; the whole history needs backing up.

``backup_scope(facts)`` takes one dict of plain facts about one
worktree.  Two facts are read:

    commit_published
        The proven answer to "is the worktree's commit published?".
        Well-formed means exactly ``True`` or exactly ``False`` -- a
        real boolean, the proof itself.  A missing key, ``None``
        (unknown) or any other value (malformed) is not a proof.
    latest_published_commit
        The proven identity of the newest commit of the worktree's
        branch that is published, which lies below the worktree's
        commit.  Well-formed means a non-empty string containing no
        whitespace; anything else is not a usable identity.

Decision table:

    commit_published proved True
        -> "none", regardless of the other fact.
    commit_published proved False and
        latest_published_commit well formed
        -> "after", with that commit carried as the boundary.
    everything else (missing, unknown or malformed facts, or a facts
        object that is not a dict)
        -> "all".

The decision is deliberately conservative: any doubt about a fact
falls back to the whole history.  Keys other than the two read above
are ignored, so further facts can be added to the dict later without
changing this decision.

The result is a ``BackupScope`` namedtuple with:

    kind   one of "none", "after" or "all"
    since  the boundary commit for an "after" scope, else None

This module is pure: it does no file, environment, process or network
access, never mutates the facts it is given, and imports only the
standard-library ``collections`` module.
"""

import collections

#: The three scope kinds a decision can take.
SCOPE_KINDS = ("none", "after", "all")

_COMMIT_PUBLISHED = "commit_published"
_LATEST_PUBLISHED_COMMIT = "latest_published_commit"

#: The decision result: the scope kind plus the boundary commit
#: carried by an "after" scope (None for the other kinds).
BackupScope = collections.namedtuple("BackupScope", ["kind", "since"])


def _is_commit_id(value):
    """Return True if value is a usable commit identity.

    A usable identity is a non-empty string containing no whitespace;
    everything else (a missing key, None, an empty string, a string
    with whitespace, or a value that is not a string) is not.
    """
    if not isinstance(value, str):
        return False
    if value == "":
        return False
    for char in value:
        if char.isspace():
            return False
    return True


def backup_scope(facts):
    """Decide how much history this worktree's backup must hold.

    ``facts`` is a dict of plain facts about one worktree (the module
    docstring lists the fact keys read and what counts as well
    formed).  The result is a ``BackupScope`` namedtuple:

        BackupScope("none", None)
            the worktree's commit is proved published; no history.
        BackupScope("after", commit_id)
            the worktree's commit is proved unpublished and
            ``commit_id`` is the newest published commit of its branch
            below it; only the commits after ``commit_id``.
        BackupScope("all", None)
            everything else -- missing, unknown or malformed facts
            included; the whole history.
    """
    if not isinstance(facts, dict):
        return BackupScope("all", None)

    published = facts.get(_COMMIT_PUBLISHED)
    if type(published) is not bool:
        # Not proved either way: the key is missing, the value is
        # None (unknown) or the value is not a boolean (malformed).
        return BackupScope("all", None)

    if published:
        # Proved published: the history is already safe, nothing to
        # back up -- no other fact can change that.
        return BackupScope("none", None)

    # Proved unpublished: a well-formed published boundary limits the
    # backup to the commits after it.
    latest = facts.get(_LATEST_PUBLISHED_COMMIT)
    if _is_commit_id(latest):
        return BackupScope("after", latest)
    return BackupScope("all", None)
