"""Pure builder for the proposed project trust document at registration.

Implements the assembly part of A13.1 section 2.4 step 2 (negative case N32):
every value comes from an explicit caller input. There is no default, no
discovery and no I/O. The result is not validated here; validation stays with
the registration checks.
"""

from __future__ import annotations

from collections.abc import Mapping
import copy
from typing import Any

from llmtool.trust import TrustError

# Marks an argument the caller did not pass. ``None`` cannot do this for
# ``ci_trust``, where it is a value the caller may choose explicitly.
_ABSENT: Any = object()


def _to_plain(value: Any) -> Any:
    """Recursively copy a value, using dicts for mappings and lists for tuples."""
    if isinstance(value, Mapping):
        return {key: _to_plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_to_plain(item) for item in value]
    return copy.deepcopy(value)


def build_registration_draft(
    *,
    project_id: Any = _ABSENT,
    repository_identity: Any = _ABSENT,
    root_identity: Any = _ABSENT,
    canonical_root: Any = _ABSENT,
    workspace_root: Any = _ABSENT,
    tasks_root: Any = _ABSENT,
    repository: Any = _ABSENT,
    target_branch: Any = _ABSENT,
    github_identity: Any = _ABSENT,
    permissions: Any = _ABSENT,
    ci_trust: Any = _ABSENT,
    tools: Any = _ABSENT,
) -> dict[str, Any]:
    """Assemble an unvalidated project trust document from explicit inputs.

    Every argument must be passed. ``None`` counts as absent for each one
    except ``ci_trust``, where an explicit ``None`` is kept as the format's
    ``null``. An absent value raises ``PROJECT_INPUT_REQUIRED``. An input that
    cannot be copied raises ``TRUST_SCHEMA_INVALID``. Neither refusal carries
    an input value.
    """
    non_null_inputs = {
        "project_id": project_id,
        "repository_identity": repository_identity,
        "root_identity": root_identity,
        "canonical_root": canonical_root,
        "workspace_root": workspace_root,
        "tasks_root": tasks_root,
        "repository": repository,
        "target_branch": target_branch,
        "github_identity": github_identity,
        "permissions": permissions,
        "tools": tools,
    }
    if ci_trust is _ABSENT or any(
        value is _ABSENT or value is None for value in non_null_inputs.values()
    ):
        raise TrustError("PROJECT_INPUT_REQUIRED")

    # The format version is fixed by the file format, not chosen by the caller.
    draft: dict[str, Any] = {"schema_version": 1}
    try:
        for key, value in {**non_null_inputs, "ci_trust": ci_trust}.items():
            draft[key] = _to_plain(value)
    except Exception:
        # A copy error may quote the value, so its context is suppressed.
        raise TrustError("TRUST_SCHEMA_INVALID") from None
    return draft
