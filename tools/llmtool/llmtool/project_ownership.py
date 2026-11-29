"""Ownership checks for the selected project of one operation.

An operation may use only a path and a repository that belong to the project
chosen by the caller. Paths are compared as already resolved absolute strings
against the project's roots; this module reads no files and performs no
``stat`` calls, so device and inode identity is out of scope here.

Issue and branch numbers are not ownership evidence. Equal numbers in two
projects never match. Tasks, worktree records and evidence items are outside
this module.
"""

from __future__ import annotations

import os

PROJECT_CONTEXT_MISMATCH = "PROJECT_CONTEXT_MISMATCH"

_ASCII_LOWER = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)


class ProjectOwnershipError(ValueError):
    """Sanitized ownership rejection; ``code`` is the only detail."""

    def __init__(self, code=PROJECT_CONTEXT_MISMATCH):
        self.code = code
        super().__init__(code)


def _fail():
    raise ProjectOwnershipError()


def _is_resolved_absolute(value):
    return (type(value) is str and os.path.isabs(value) and
            os.path.normpath(value) == value)


def _validated_roots(value):
    if type(value) not in (tuple, list) or not value:
        _fail()
    for root in value:
        if not _is_resolved_absolute(root):
            _fail()
    return tuple(value)


def _inside_any_root(path, roots):
    for root in roots:
        if path == root:
            return True
        try:
            if os.path.commonpath((path, root)) == root:
                return True
        except ValueError:
            # Different drives or schemes cannot share an owned path.
            continue
    return False


def _validated_slug(value):
    if type(value) is not str or not value:
        _fail()
    return value


def _ascii_casefold(value):
    return value.translate(_ASCII_LOWER)


def require_project_ownership(roots, repository_slug, *, path=None, slug=None):
    """Refuse values that do not belong to the selected project.

    ``roots`` holds the project's canonical, workspace and tasks roots, and
    ``repository_slug`` its repository. ``path`` must equal or be inside one
    root. ``slug`` must equal ``repository_slug`` ignoring ASCII case. A value
    of ``None`` skips that check.

    Every refusal raises :class:`ProjectOwnershipError` with
    :data:`PROJECT_CONTEXT_MISMATCH` and no offending value. At least one of
    ``path`` and ``slug`` must be supplied.
    """

    checked_roots = _validated_roots(roots)
    selected_slug = _validated_slug(repository_slug)
    if path is None and slug is None:
        _fail()
    if path is not None:
        if not _is_resolved_absolute(path) or not _inside_any_root(
                path, checked_roots):
            _fail()
    if slug is not None:
        candidate = _validated_slug(slug)
        if _ascii_casefold(candidate) != _ascii_casefold(selected_slug):
            _fail()


__all__ = [
    "PROJECT_CONTEXT_MISMATCH",
    "ProjectOwnershipError",
    "require_project_ownership",
]
