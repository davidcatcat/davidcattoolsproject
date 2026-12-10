"""End-of-Task worktree decision (#3364): delete, save-then-delete, keep.

When a Task ends, llmtool decides what to do with each worktree it used.
This module is the pure decision: given the plain facts about one
worktree, it says whether the worktree is deleted now, has its unsaved
changes saved first and is then deleted, or is kept. It reads no file,
git or process state and nothing uses it yet; the value it returns is
the whole contract.

The five facts, each exactly ``True`` or ``False``::

    all_tasks_ended    every Task that uses the worktree has ended
    process_in_use     a running process is still using it
    keep_as_evidence   it must be kept as evidence
    unique_commits     it holds commits that exist nowhere else
    unsaved_changes    it has changes not yet saved

The worktree is kept while any Task still uses it, while a process is
still using it, when it must be kept as evidence, and when it holds
commits that exist nowhere else. With none of those and no unsaved
changes it is deleted; with unsaved changes as the only thing against
it, they are saved first and it is then deleted.

Any deviation from the exact shape above -- a fact missing, a value
unknown or not exactly a bool, a key this module does not know, or
``facts`` not a mapping -- is a fact that cannot be read, and the
module keeps the worktree. It never guesses a fact and never returns a
delete on a guess.
"""

from collections.abc import Mapping

KEEP = 'KEEP'
DELETE = 'DELETE'
SAVE_THEN_DELETE = 'SAVE_THEN_DELETE'
DECISIONS = frozenset((KEEP, DELETE, SAVE_THEN_DELETE))

FACTS = (
    'all_tasks_ended',
    'process_in_use',
    'keep_as_evidence',
    'unique_commits',
    'unsaved_changes',
)


def decide(facts):
    """Return the end-of-Task fate of one worktree from its five facts.

    ``facts`` must be a mapping holding exactly the ``FACTS`` keys, each
    with a value whose type is exactly ``bool``. Any other input -- a
    missing fact, an unknown (``None``) value, a non-bool value, an
    extra key, or a non-mapping -- is kept; the decision is never
    guessed. Returns one of ``KEEP``, ``DELETE`` or ``SAVE_THEN_DELETE``.
    """
    try:
        if not isinstance(facts, Mapping):
            return KEEP
        if set(facts) != set(FACTS):
            return KEEP
        values = {key: facts[key] for key in FACTS}
    except Exception:
        # A shape that cannot be read is kept, never guessed: the safe
        # default for anything unexpected is to leave the worktree.
        return KEEP
    if any(type(value) is not bool for value in values.values()):
        return KEEP
    if (not values['all_tasks_ended'] or values['process_in_use']
            or values['keep_as_evidence'] or values['unique_commits']):
        return KEEP
    return SAVE_THEN_DELETE if values['unsaved_changes'] else DELETE
