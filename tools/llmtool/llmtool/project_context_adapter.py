"""Adapter from a project trust document to a ProjectContext.

Source: docs/design/a13-1-registration-trust-design.md, section 4.1
(tracking #2793).

A project trust document is the mapping registered for one project: it
carries a ``project_id`` together with the trust fields
``canonical_root``, ``workspace_root``, ``tasks_root`` and
``repository`` and may carry further registration fields. This module
exposes one function, :func:`project_context_from_trust_document`. It
copies the trust fields into a fresh mapping with exactly the keys
``canonical_root``, ``workspace_root``, ``tasks_root`` and
``repository`` (lists in place of tuples) and passes it, together with
the document's ``project_id``, to the existing
:meth:`ProjectContext.from_trust` construction, which performs the real
validation. A missing trust field and any refusal by the construction
surface as :class:`ProjectContextError` with the fixed code
:data:`PROJECT_CONTEXT_INVALID`. This module performs no filesystem,
network or git access and never mutates the document it is given.
"""

from collections.abc import Mapping

from llmtool.project_context import (
    PROJECT_CONTEXT_INVALID,
    ProjectContext,
    ProjectContextError,
)


def project_context_from_trust_document(document):
    """Build a ProjectContext from a shape-valid project trust document.

    ``document`` must be a mapping carrying ``project_id`` plus the
    trust fields ``canonical_root``, ``workspace_root``, ``tasks_root``
    and ``repository``; further fields are ignored. A document that is
    not a mapping or that is missing one of those fields, as well as
    any refusal by the :meth:`ProjectContext.from_trust` construction,
    raise :class:`ProjectContextError` with the code
    :data:`PROJECT_CONTEXT_INVALID`.
    """
    if not isinstance(document, Mapping):
        raise ProjectContextError(PROJECT_CONTEXT_INVALID)
    try:
        project_id = document["project_id"]
        repository = document["repository"]
        if isinstance(repository, Mapping):
            trust_repository = {
                key: (list(value) if type(value) is tuple else value)
                for key, value in repository.items()
            }
            approval_refs = trust_repository.get("approval_refs")
            if isinstance(approval_refs, Mapping):
                trust_repository["approval_refs"] = {
                    key: (list(value) if type(value) is tuple else value)
                    for key, value in approval_refs.items()
                }
        else:
            trust_repository = repository
        trust = {
            "canonical_root": document["canonical_root"],
            "workspace_root": document["workspace_root"],
            "tasks_root": document["tasks_root"],
            "repository": trust_repository,
        }
    except (KeyError, TypeError):
        raise ProjectContextError(PROJECT_CONTEXT_INVALID)
    return ProjectContext.from_trust(project_id, trust)


__all__ = ["project_context_from_trust_document"]