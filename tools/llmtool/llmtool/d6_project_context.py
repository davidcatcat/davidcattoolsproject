"""Fail-closed D6 project context resolution from an already resolved path.

Resolution here is pure: it performs no file, Git, gh or network access and
never falls back to a legacy or default root. Every rejection raises
:class:`D6ProjectContextError` with :data:`D6_PROJECT_CONTEXT_INVALID` and no
offending value.
"""

from __future__ import annotations

from collections.abc import Mapping
import os

from .project_context import ProjectContext

D6_PROJECT_CONTEXT_INVALID = "D6_PROJECT_CONTEXT_INVALID"


class D6ProjectContextError(ValueError):
    """Sanitized D6 project-context rejection; ``code`` is the only detail."""

    def __init__(self, code=D6_PROJECT_CONTEXT_INVALID):
        self.code = code
        super().__init__(code)


def _fail():
    raise D6ProjectContextError()


def _is_resolved_absolute(value):
    return (type(value) is str and bool(value) and "\x00" not in value and
            os.path.isabs(value) and os.path.normpath(value) == value and
            not (os.name == "posix" and value.startswith("//")))


def _equals_or_contains(root, path):
    if not _is_resolved_absolute(root):
        _fail()
    if path == root:
        return True
    try:
        return os.path.commonpath((path, root)) == root
    except ValueError:
        return False


def resolve_d6_project_key(path, projects):
    """Return the single project key whose canonical or workspace root owns ``path``.

    ``path`` must be an already resolved, normalized absolute path string, and
    ``projects`` must be a non-empty mapping of project key to
    :class:`ProjectContext`. Any invalid input, non-``ProjectContext`` value,
    missing match or ambiguous match raises :class:`D6ProjectContextError` with
    :data:`D6_PROJECT_CONTEXT_INVALID`.
    """

    if not _is_resolved_absolute(path):
        _fail()
    if not isinstance(projects, Mapping) or not projects:
        _fail()

    matches = []
    for key, context in projects.items():
        if not isinstance(context, ProjectContext):
            _fail()
        if (_equals_or_contains(context.canonical_root, path) or
                _equals_or_contains(context.workspace_root, path)):
            matches.append(key)

    if len(matches) != 1:
        _fail()
    return matches[0]


__all__ = [
    "D6_PROJECT_CONTEXT_INVALID",
    "D6ProjectContextError",
    "resolve_d6_project_key",
]
