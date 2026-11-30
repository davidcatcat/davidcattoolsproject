"""Pure A13.1 orphan detection for the registration trust registry.

Implements the unreferenced-entry rule (registration-trust design,
section 2.3): entries under the projects directory that are not
referenced by the registry are reported as orphans and are never adopted
or deleted. A case-folded twin of a registered key is refused through
:func:`llmtool.project_key.check_key_collision` rather than reported as
a plain orphan. No filesystem, Git, gh or network access is made; inputs
are caller-supplied.
"""

from __future__ import annotations

from llmtool.project_key import (
    PROJECT_KEY_INVALID,
    ProjectKeyError,
    check_key,
    check_key_collision,
)


def _as_tuple(values):
    """Return ``values`` as a tuple, refusing non-iterables and string/bytes."""
    if isinstance(values, (str, bytes, bytearray)):
        raise ProjectKeyError(PROJECT_KEY_INVALID)
    try:
        return tuple(values)
    except TypeError:
        raise ProjectKeyError(PROJECT_KEY_INVALID)


def find_orphans(registered_keys, entry_names):
    """Return unreferenced ``entry_names`` as a tuple of orphan names.

    Each key in ``registered_keys`` must pass :func:`check_key`. Each
    entry in ``entry_names`` must be an exact ``str``. Entries equal to
    a registered key are ignored; any other entry is checked with
    :func:`check_key_collision` against ``registered_keys`` so an ASCII
    case-folded twin raises :class:`ProjectKeyError` with
    :data:`PROJECT_KEY_COLLISION` instead of being returned as a plain
    orphan. Never adopts, deletes or mutates anything.
    """
    registered = _as_tuple(registered_keys)
    for key in registered:
        check_key(key)
    registered_set = set(registered)

    entries = _as_tuple(entry_names)
    orphans = []
    for entry in entries:
        if type(entry) is not str:
            raise ProjectKeyError(PROJECT_KEY_INVALID)
        if entry in registered_set:
            continue
        check_key_collision(entry, registered_keys=registered)
        orphans.append(entry)
    return tuple(orphans)


__all__ = [
    "find_orphans",
]
