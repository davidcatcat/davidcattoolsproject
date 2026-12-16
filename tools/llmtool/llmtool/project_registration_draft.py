"""Draft builder for project registration.

Implements the assembly part of A13.1 section 2.4 step 2 (refusal N32): every
trust file value comes from an explicit caller input, with no defaults and no
discovery. It performs no file I/O, process, network or registry access.

``build_registration_draft`` only assembles. Validation of the content stays
with the registration checks of section 2.4 step 3.

Assembly runs no caller-supplied object hook. Only exact built-in types are
read: ``dict`` with ``str`` keys, ``list``, ``tuple``, ``str``, ``int``,
``float``, ``bool`` and ``None``. Everything else, including subclasses,
other mappings and mapping proxies, is refused because reading or copying it
could execute caller code.
"""

from __future__ import annotations

from typing import Any

from llmtool.trust import MAX_JSON_NESTING, MAX_TRUST_BYTES, TrustError

# Marks an omitted argument; it is never a value of the document.
_ABSENT: Any = object()


def _copy_plain(value: Any, depth: int, remaining: list[int]) -> Any:
    """Copy exact built-in data, converting tuples to lists.

    Types are compared by identity only, so that neither the value nor its
    class or metaclass is asked to run any code. ``depth`` and the shared
    ``remaining`` value count stop cyclic or expanding inputs; a document
    within the trust file size cap and nesting limit exceeds neither bound.
    """
    remaining[0] -= 1
    if remaining[0] < 0:
        raise TrustError("TRUST_SCHEMA_INVALID")

    kind = type(value)
    if (value is None or kind is str or kind is int or kind is bool or
            kind is float):
        return value

    if depth > MAX_JSON_NESTING:
        raise TrustError("TRUST_SCHEMA_INVALID")

    if kind is dict:
        result = {}
        for key, item in value.items():
            # Checked before insertion, which would hash and compare the key.
            if type(key) is not str:
                raise TrustError("TRUST_SCHEMA_INVALID")
            result[key] = _copy_plain(item, depth + 1, remaining)
        return result

    if kind is list or kind is tuple:
        return [_copy_plain(item, depth + 1, remaining) for item in value]

    raise TrustError("TRUST_SCHEMA_INVALID")


def build_registration_draft(
    *,
    schema_version: int = _ABSENT,
    project_id: str = _ABSENT,
    repository_identity: dict[str, Any] = _ABSENT,
    root_identity: dict[str, Any] = _ABSENT,
    canonical_root: str = _ABSENT,
    workspace_root: str = _ABSENT,
    tasks_root: str = _ABSENT,
    repository: dict[str, Any] = _ABSENT,
    target_branch: str = _ABSENT,
    github_identity: dict[str, Any] = _ABSENT,
    permissions: dict[str, Any] = _ABSENT,
    ci_trust: dict[str, Any] | None = _ABSENT,
    checks: list[Any] = _ABSENT,
    tools: dict[str, Any] = _ABSENT,
    data_class: str = _ABSENT,
    allowed_providers: list[Any] = _ABSENT,
) -> dict[str, Any]:
    """Assemble the proposed project trust document from explicit inputs.

    Every base argument must be supplied. An omitted base argument, or
    ``None`` for any base argument other than ``ci_trust`` (whose format
    allows an explicit null), raises ``TrustError("PROJECT_INPUT_REQUIRED")``.

    The declaration (``data_class`` and ``allowed_providers``) is optional
    but comes as a pair: when neither is supplied the result holds the base
    keys only, exactly as before; when both are supplied they are appended
    after the base keys; supplying only one raises
    ``TrustError("PROJECT_INPUT_REQUIRED")``. Their values are copied, not
    validated (the project trust schema checks them).

    A value that cannot be copied without possibly running caller code raises
    ``TrustError("TRUST_SCHEMA_INVALID")``. The result shares no mutable
    container with the inputs and is not validated.
    """
    inputs = {
        "schema_version": schema_version,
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
        "ci_trust": ci_trust,
        "checks": checks,
        "tools": tools,
    }
    for name, value in inputs.items():
        if value is _ABSENT or (value is None and name != "ci_trust"):
            raise TrustError("PROJECT_INPUT_REQUIRED")
    declared = (data_class is not _ABSENT, allowed_providers is not _ABSENT)
    if declared[0] != declared[1]:
        raise TrustError("PROJECT_INPUT_REQUIRED")
    if declared[0]:
        inputs["data_class"] = data_class
        inputs["allowed_providers"] = allowed_providers

    # The document itself is the first nesting level.
    remaining = [MAX_TRUST_BYTES]
    return {
        name: _copy_plain(value, 2, remaining)
        for name, value in inputs.items()
    }
