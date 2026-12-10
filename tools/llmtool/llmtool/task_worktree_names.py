"""Worktree names stored in a finished Task's record (Issue 3364).

A finished Task leaves several worktrees behind: the Developer's, one for each
Review and one for each AI Debug. This pure module names them all from the
Task's stored record, so that a later change can delete them when the Task
ends:

* the Developer's worktree is stored as ``executor_task_id`` in the record's
  completion part;
* each Reviewer's worktree is stored as ``reviewer_task`` in the entries of
  its ``review_dispatch_claim`` list;
* each AI Debug's worktree is stored as ``d6`` in the entries of its
  ``high_debug`` list.

Any of these parts may be missing. A missing part names no worktree; a part
that is present but malformed names none of its worktrees, and the result
then says that the names are incomplete while still giving the names that
are certain. The names are never guessed.
"""

from dataclasses import dataclass, field

DEVELOPER = 'developer'
REVIEWER = 'reviewer'
AI_DEBUG = 'ai_debug'

KINDS = (DEVELOPER, REVIEWER, AI_DEBUG)


@dataclass(frozen=True)
class WorktreeName:
    """One worktree named from the record: its kind and its name."""

    kind: str
    name: str


@dataclass(frozen=True)
class WorktreeNaming:
    """The naming answer for one record.

    ``entries`` holds the certain worktree names, in record order: the
    Developer's first, then the Reviewers', then the AI Debugs'. A part that
    is present but malformed contributes no entries and makes
    ``naming_incomplete`` true. A record without any of the parts names no
    worktree and is complete.
    """

    entries: tuple = field(default_factory=tuple)
    naming_incomplete: bool = False

    def names(self, kind=None):
        """The certain names, in record order, optionally only for ``kind``."""
        if kind is not None and kind not in KINDS:
            return ()
        return tuple(entry.name for entry in self.entries
                     if kind is None or entry.kind is kind)


def _is_name(value):
    """A stored worktree name is a non-empty string with no whitespace."""
    return type(value) is str and value != '' and not any(c.isspace()
                                                           for c in value)


def _list_part(record, key, field_name, kind):
    """One list part: the certain entries, and whether the part is malformed.

    A missing part names no worktree and is not incomplete. A part that is
    present but is not a list of objects, or that holds an entry without a
    well-formed ``field_name``, is malformed; its malformed entries are not
    guessed, while the well-formed entries are still given.
    """
    if key not in record:
        return (), False
    part = record[key]
    if type(part) is not list:
        return (), True
    entries = []
    malformed = False
    for entry in part:
        if type(entry) is dict and _is_name(entry.get(field_name)):
            entries.append(WorktreeName(kind, entry[field_name]))
        else:
            malformed = True
    return tuple(entries), malformed


def worktree_names(record):
    """Name the worktrees stored in one Task record.

    ``record`` is the Task's stored record (any value may be passed; a value
    that is not an object names no worktree). Returns a ``WorktreeNaming``:
    the certain worktree names, each with its kind, and ``naming_incomplete``
    true when a part is present but malformed and some of its worktree names
    therefore could not be given.
    """
    if type(record) is not dict:
        return WorktreeNaming()
    entries = []
    incomplete = False

    # The Developer's worktree, stored as executor_task_id in the
    # record's completion part.
    if 'completion' in record:
        if type(record['completion']) is dict and \
                _is_name(record['completion'].get('executor_task_id')):
            entries.append(WorktreeName(
                DEVELOPER, record['completion']['executor_task_id']))
        else:
            incomplete = True

    # The Reviewers' worktrees, one entry per claimed review.
    reviewer_entries, reviewer_malformed = _list_part(
        record, 'review_dispatch_claim', 'reviewer_task', REVIEWER)
    entries.extend(reviewer_entries)
    incomplete = incomplete or reviewer_malformed

    # The AI Debugs' worktrees, one entry per debug.
    debug_entries, debug_malformed = _list_part(
        record, 'high_debug', 'd6', AI_DEBUG)
    entries.extend(debug_entries)
    incomplete = incomplete or debug_malformed

    return WorktreeNaming(tuple(entries), incomplete)
