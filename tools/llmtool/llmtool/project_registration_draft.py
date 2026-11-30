"""Pure builder for the proposed project trust document at registration.

Implements the assembly part of A13.1 section 2.4 step 2 (negative case N32):
every value comes from an explicit caller input. There is no default, no
discovery and no I/O. The result is not validated here; validation stays with
the registration checks.
"""

from __future__ import annotations

import gc
from types import MappingProxyType
from typing import Any

from llmtool.trust import TrustError

# Marks an argument the caller did not pass. ``None`` cannot do this for
# ``ci_trust``, where it is a value the caller may choose explicitly.
_ABSENT: Any = object()

# Immutable built-in types, safe to reuse in the draft and to hash.
_SCALAR_TYPES = (str, int, float, bool, type(None))


def _is_scalar(value: Any) -> bool:
    # Types are compared by identity: ``==`` or ``in`` could run a caller's
    # metaclass hook.
    kind = type(value)
    return any(kind is allowed for allowed in _SCALAR_TYPES)


def _scalar(value: Any) -> Any:
    if not _is_scalar(value):
        raise TrustError("TRUST_SCHEMA_INVALID")
    return value


def _to_plain(value: Any) -> Any:
    """Copy a value of exact built-in types without running any caller code.

    Dicts and read-only views of dicts become new dicts, lists and tuples
    become new lists, and sets of scalars become new sets. Every other type,
    including any subclass, is refused: reading or copying it could run its
    own methods.
    """
    kind = type(value)
    if kind is MappingProxyType:
        # A view forwards each method to the object it wraps, so inspect that
        # object directly and accept it only if it is an exact dict.
        referents = gc.get_referents(value)
        if len(referents) != 1 or type(referents[0]) is not dict:
            raise TrustError("TRUST_SCHEMA_INVALID")
        value = referents[0]
        kind = dict
    if kind is dict:
        return {_scalar(key): _to_plain(item) for key, item in value.items()}
    if kind is list or kind is tuple:
        return [_to_plain(item) for item in value]
    if kind is set:
        # Every item is checked before the new set hashes any of them.
        return set([_scalar(item) for item in value])
    return _scalar(value)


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
    cannot be copied without running caller code, or that is nested too deeply,
    raises ``TRUST_SCHEMA_INVALID``. Neither refusal carries an input value.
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
