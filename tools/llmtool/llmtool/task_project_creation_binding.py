"""Pure producer of the A13.1 Task-record project creation binding.

For an explicitly selected project, this module turns the values supplied by
the caller into the three fields the Task store accepts together at creation:
the project key, the project's binding digest and the audit digest of the
trust file's bytes. It applies the section 2.5 selection rule after the strict
project key check: the key must be registered, the sha256 of the supplied trust
bytes must equal the registered digest and the parsed document's ``project_id``
must equal the key. The binding digest is the trust module's own binding digest
over the same document, so it is the value D6 worktree records are stamped with
and the value the Task-record binding check compares.

Refusals are fixed codes only. The key check and the selection check keep their
own codes, and a document whose identity fields cannot produce a binding digest
is refused with :data:`PROJECT_BINDING_DOCUMENT_INVALID`. A refusal never
carries a path, a key, a digest or file content.

The module reads no file, starts no process, never chooses or defaults a
project and does not change its inputs. It has no caller in this work.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from . import trust
from .project_key import check_key
from .project_selection import check_project_selection

PROJECT_BINDING_DOCUMENT_INVALID = "PROJECT_BINDING_DOCUMENT_INVALID"


@dataclass(frozen=True)
class TaskProjectCreationBinding:
    """The three Task-record fields produced for one selected project."""

    project_id: str
    trust_binding_sha256: str
    trust_sha256: str


def _document_project_id(document):
    """Return the document's ``project_id`` or refuse an unusable identity."""
    if not isinstance(document, Mapping):
        raise trust.TrustError(PROJECT_BINDING_DOCUMENT_INVALID) from None
    project_id = document.get("project_id")
    if type(project_id) is not str:
        raise trust.TrustError(PROJECT_BINDING_DOCUMENT_INVALID) from None
    return project_id


def _binding_digest(document):
    """Return the trust module's binding digest over ``document``."""
    try:
        return trust._binding(document)
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    # Raised outside the handler so no underlying error is chained.
    raise trust.TrustError(PROJECT_BINDING_DOCUMENT_INVALID)


def build_task_project_creation_binding(
        selected_key, registry, trust_bytes, trust_document):
    """Build the three creation fields for ``selected_key``.

    ``selected_key`` is the explicitly selected project key, or ``None`` when
    no project is selected. ``registry`` maps registered project keys to the
    trust file digest recorded for each. ``trust_bytes`` are the raw bytes of
    the selected project's trust file and ``trust_document`` is its parsed
    document.

    Returns :class:`TaskProjectCreationBinding` with the key, the trust
    module's binding digest of ``trust_document`` and the sha256 of
    ``trust_bytes``. Refuses with the unchanged key-check or selection-check
    code, or with :data:`PROJECT_BINDING_DOCUMENT_INVALID` when the document
    cannot produce a binding digest. No file is read, no process is started
    and no input is changed.
    """
    if selected_key is None:
        # No selection is the selection check's own fixed refusal, not a key
        # fault, and it is judged before the document is inspected.
        check_project_selection(selected_key, registry, trust_bytes, None)
    else:
        check_key(selected_key)

    project_id = _document_project_id(trust_document)
    check_project_selection(selected_key, registry, trust_bytes, project_id)
    return TaskProjectCreationBinding(
        selected_key,
        _binding_digest(trust_document),
        hashlib.sha256(trust_bytes).hexdigest(),
    )


__all__ = [
    "PROJECT_BINDING_DOCUMENT_INVALID",
    "TaskProjectCreationBinding",
    "build_task_project_creation_binding",
]
