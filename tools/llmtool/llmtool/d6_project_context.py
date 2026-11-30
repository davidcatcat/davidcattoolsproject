"""Fail-closed D6 project-context check for an explicitly selected project.

This module performs pure string and type checks on already resolved paths and
registered :class:`~llmtool.project_context.ProjectContext` mappings. It reads
no files, makes no network calls, and never infers or defaults a project key.
"""

from __future__ import annotations

from collections.abc import Mapping
import os

from llmtool.project_context import ProjectContext

D6_PROJECT_CONTEXT_INVALID = "D6_PROJECT_CONTEXT_INVALID"


class D6ProjectContextError(ValueError):
    """Sanitized D6 project-context rejection; ``code`` is the only detail."""

    def __init__(self, code=D6_PROJECT_CONTEXT_INVALID):
        self.code = code
        super().__init__(code)


def _fail():
    raise D6ProjectContextError()


def _is_normalized_absolute(value):
    return (type(value) is str and bool(value) and
            "\x00" not in value and
            os.path.isabs(value) and
            os.path.normpath(value) == value and
            not (os.name == "posix" and value.startswith("//")))


def _is_within_or_equal(path, root):
    if path == root:
        return True
    try:
        return os.path.commonpath((path, root)) == root
    except ValueError:
        return False


def require_d6_project_context(project_key, path, projects):
    """Verify that ``path`` belongs unambiguously to ``project_key``.

    Returns ``None`` when ``project_key`` is a valid key in the non-empty
    ``projects`` mapping of ``ProjectContext`` instances (each with
    ``context.project_id == key``), ``path`` is a
    resolved, normalized absolute path inside or equal to the selected
    project's ``canonical_root`` or ``workspace_root``, and ``path`` is not
    inside or equal to any root of any other project in ``projects``.

    Every refusal raises :class:`D6ProjectContextError` with
    :data:`D6_PROJECT_CONTEXT_INVALID` and no offending value.
    """

    if not isinstance(projects, Mapping) or not projects:
        _fail()
    for key, context in projects.items():
        if (type(key) is not str or not key or
                not isinstance(context, ProjectContext) or
                type(context.project_id) is not str or
                context.project_id != key):
            _fail()
    if type(project_key) is not str or not project_key or project_key not in projects:
        _fail()
    if not _is_normalized_absolute(path):
        _fail()

    selected = projects[project_key]
    if not (_is_within_or_equal(path, selected.canonical_root) or
            _is_within_or_equal(path, selected.workspace_root)):
        _fail()

    for other_key, other_context in projects.items():
        if other_key == project_key:
            continue
        for other_root in (other_context.canonical_root,
                           other_context.workspace_root,
                           other_context.tasks_root):
            if _is_within_or_equal(path, other_root):
                _fail()

    return None


__all__ = [
    "D6_PROJECT_CONTEXT_INVALID",
    "D6ProjectContextError",
    "require_d6_project_context",
]
