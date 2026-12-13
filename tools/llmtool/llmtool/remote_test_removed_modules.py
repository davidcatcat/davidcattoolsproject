"""#3989: Task-declared test files that the Task's own change removes.

The change is the one between the Task's D6 base and the tested head.  A path
counts as removed only when it is tracked at the base and not tracked at the
head.  Every unknown answer (a revision that is not a full SHA, a base equal to
the head, a tree that cannot be read) removes nothing, so the module stays
required; a path that was never tracked at the base is not removed either and
keeps the #4106 path.
"""

import re

from . import read_scope_advice

_HEX40 = re.compile(r'[0-9a-f]{40}\Z')


def removed_paths(root, base, head, paths):
    """Return the paths tracked at base and absent at head, as a frozenset."""
    wanted = {path for path in paths if type(path) is str and path}
    if (not wanted or type(root) is not str or not root or
            not all(type(value) is str and _HEX40.fullmatch(value) for value in (base, head)) or
            base == head):
        return frozenset()
    try:
        at_head = set(read_scope_advice.git_tracked_files(root, head))
        absent = wanted - at_head
        if not absent:
            return frozenset()
        at_base = set(read_scope_advice.git_tracked_files(root, base))
    except Exception:
        return frozenset()
    return frozenset(path for path in absent if path in at_base)


def removed_stems(pairs, removed):
    """Stems whose every declared path is in removed; pairs are (stem, path)."""
    by_stem = {}
    for stem, path in pairs:
        by_stem.setdefault(stem, set()).add(path)
    return frozenset(stem for stem, paths in by_stem.items() if paths <= removed)
