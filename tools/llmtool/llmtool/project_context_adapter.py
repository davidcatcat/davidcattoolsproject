"""Adapter from a project trust document to a ProjectContext.

Source: docs/design/a13-1-registration-trust-design.md, section 4.1
(tracking #2793).

A project trust document is the mapping registered for one project: a
``project_id`` plus the trust fields ``canonical_root``, ``workspace_root``,
``tasks_root`` and ``repository``. This module exposes one function,
:func:`project_context_from_trust_document`. It copies the trust fields
into a fresh mapping with exactly the keys ``canonical_root``,
``workspace_root``, ``tasks_root`` and ``repository`` (lists in place of
tuples) and passes it, together with the document's ``project_id``, to
the existing :meth:`ProjectContext.from_trust` construction, which
performs the real validation. Every refusal surfaces as
:class:`ProjectContextError` with the fixed code
:data:`PROJECT_CONTEXT_INVALID`. This module performs no filesystem,
network or git access and never mutates the document it is given.
"""

from collections.abc import Mapping

from llmtool.project_context import (
    PROJECT_CONTEXT_INVALID,
    ProjectContext,
    ProjectContextError,
)

_DOCUMENT_KEYS = frozenset({
    "project_id",
    "canonical_root",
    "workspace_root",
    "tasks_root",
    "repository",
})


def _as_lists(value):
    """Return a copy of ``value`` with every tuple replaced by a list."""
    if type(value) is tuple:
        return [_as_lists(item) for item in value]
    if isinstance(value, Mapping):
        return {key: _as_lists(item) for key, item in value.items()}
    return value


def project_context_from_trust_document(document):
    """Build a ProjectContext from a shape-valid project trust document.

    ``document`` must be a mapping with exactly the keys ``project_id``,
    ``canonical_root``, ``workspace_root``, ``tasks_root`` and
    ``repository``. A missing or extra key, and any refusal by the
    :meth:`ProjectContext.from_trust` construction, raise
    :class:`ProjectContextError` with the code
    :data:`PROJECT_CONTEXT_INVALID`.
    """
    if (not isinstance(document, Mapping) or
            set(document.keys()) != _DOCUMENT_KEYS):
        raise ProjectContextError(PROJECT_CONTEXT_INVALID)
    trust = {
        "canonical_root": document["canonical_root"],
        "workspace_root": document["workspace_root"],
        "tasks_root": document["tasks_root"],
        "repository": _as_lists(document["repository"]),
    }
    return ProjectContext.from_trust(document["project_id"], trust)


__all__ = ["project_context_from_trust_document"]