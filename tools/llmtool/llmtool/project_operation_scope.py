"""Combined project selection and operation ownership check (A13.1 section 2.5).

Runs the selection binding first, then checks ownership of every path and
repository slug used by an operation, stopping at the first refusal. No file,
Git, ``gh`` or network access is performed.
"""

from __future__ import annotations

from llmtool.project_ownership import (
    PROJECT_CONTEXT_MISMATCH,
    ProjectOwnershipError,
    require_project_ownership,
)
from llmtool.project_selection import check_project_selection


def check_project_operation_scope(
    selected_key,
    registry,
    trust_bytes,
    project_id,
    roots,
    repository_slug,
    paths=(),
    slugs=(),
):
    """Verify project selection binding and ownership of every operation item.

    Runs :func:`check_project_selection` first, then
    :func:`require_project_ownership` for every item in ``paths`` and ``slugs``.
    Both ``paths`` and ``slugs`` must be ``list`` or ``tuple``, and at least one
    must be non-empty; otherwise raises :class:`ProjectOwnershipError` with
    :data:`PROJECT_CONTEXT_MISMATCH`.
    """
    check_project_selection(selected_key, registry, trust_bytes, project_id)
    if type(paths) not in (tuple, list) or type(slugs) not in (tuple, list):
        raise ProjectOwnershipError(PROJECT_CONTEXT_MISMATCH)
    if not paths and not slugs:
        raise ProjectOwnershipError(PROJECT_CONTEXT_MISMATCH)
    for path in paths:
        require_project_ownership(roots, repository_slug, path=path)
    for slug in slugs:
        require_project_ownership(roots, repository_slug, slug=slug)


__all__ = [
    "PROJECT_CONTEXT_MISMATCH",
    "ProjectOwnershipError",
    "check_project_operation_scope",
]
