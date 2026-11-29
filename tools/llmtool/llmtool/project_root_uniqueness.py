"""Cross-project root uniqueness from caller-supplied identity chains.

Section 3.3 of the A13.1 registration and trust design requires that two
registered projects never share or nest a canonical or workspace root. The
check must not touch the filesystem here: the caller passes each root's
spelling together with its chain of ``(device, inode)`` pairs from that root
up to the filesystem root.

This module validates those chains as complete, then refuses two projects
whose roots are equal or nested. Containment is decided both by the path
spelling and by identity, so two spellings of one directory collide even when
their strings look unrelated.

No filesystem, Git, network or process access happens here.
"""

from __future__ import annotations

from collections.abc import Mapping
import os

PROJECT_IDENTITY_COLLISION = "PROJECT_IDENTITY_COLLISION"
PROJECT_UNIQUENESS_UNVERIFIED = "PROJECT_UNIQUENESS_UNVERIFIED"

_ROOT_KEYS = frozenset({"canonical_root", "workspace_root"})


class ProjectRootUniquenessError(ValueError):
    """Sanitized refusal; ``code`` is the only detail reported."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _refuse(code):
    raise ProjectRootUniquenessError(code)


def _pair(value):
    """Return one validated non-negative ``(device, inode)`` pair."""
    if (type(value) not in (tuple, list) or len(value) != 2 or
            any(type(item) is not int or item < 0 for item in value)):
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    return (value[0], value[1])


def _root(value, filesystem_root):
    """Return ``(path, pairs)`` for one complete root chain."""
    if type(value) not in (tuple, list) or len(value) != 2:
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    path, chain = value
    if type(path) is not str or not path:
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    if type(chain) not in (tuple, list) or not chain:
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    pairs = tuple(_pair(pair) for pair in chain)
    if pairs[-1] != filesystem_root:
        # The chain stops before, or runs past, the filesystem root.
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    if len(set(pairs)) != len(pairs):
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    if filesystem_root in pairs[:-1]:
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    return (path, pairs)


def _project_roots(value, filesystem_root):
    if not isinstance(value, Mapping) or set(value.keys()) != _ROOT_KEYS:
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)
    return (
        _root(value["canonical_root"], filesystem_root),
        _root(value["workspace_root"], filesystem_root),
    )


def _paths_overlap(left, right):
    left = os.path.normpath(left)
    right = os.path.normpath(right)
    if left == right:
        return True
    try:
        common = os.path.commonpath((left, right))
    except ValueError:
        # Different drives: no lexical containment relation.
        return False
    return common in (left, right)


def _roots_collide(left, right):
    left_path, left_chain = left
    right_path, right_chain = right
    if _paths_overlap(left_path, right_path):
        return True
    # A root is inside the other project when its pair appears anywhere in
    # the other chain. Chains start with their own root pair, so this also
    # covers two spellings that resolve to the same directory.
    return right_chain[0] in left_chain or left_chain[0] in right_chain


def require_unique_roots(projects, filesystem_root):
    """Refuse projects whose canonical or workspace roots collide.

    ``projects`` is a mapping from a project label to a mapping with exactly
    ``canonical_root`` and ``workspace_root``. Each root is a ``(path, chain)``
    pair, where ``path`` is the caller's spelling and ``chain`` is a non-empty
    sequence of ``(device, inode)`` pairs from that root up to the filesystem
    root. ``filesystem_root`` is the ``(device, inode)`` pair that terminates
    every complete chain, so a truncated chain is refused rather than trusted.

    Raises :class:`ProjectRootUniquenessError` with
    :data:`PROJECT_UNIQUENESS_UNVERIFIED` for a missing or incomplete chain or
    any other malformed input, and with :data:`PROJECT_IDENTITY_COLLISION` for
    two projects whose roots are equal or nested. The filesystem is never
    consulted and no input value is included in the refusal.
    """
    filesystem_root = _pair(filesystem_root)
    if not isinstance(projects, Mapping):
        _refuse(PROJECT_UNIQUENESS_UNVERIFIED)

    parsed = [_project_roots(roots, filesystem_root)
              for roots in projects.values()]

    # Every chain is validated before any comparison, so an unverified input
    # can never be reported as a collision.
    for index, left in enumerate(parsed):
        for right in parsed[index + 1:]:
            for left_root in left:
                for right_root in right:
                    if _roots_collide(left_root, right_root):
                        _refuse(PROJECT_IDENTITY_COLLISION)


__all__ = [
    "PROJECT_IDENTITY_COLLISION",
    "PROJECT_UNIQUENESS_UNVERIFIED",
    "ProjectRootUniquenessError",
    "require_unique_roots",
]
