"""Read-only listing of the A13.1 project registry (sections 2.2 and 2.5).

Builds one row per registered project key from a caller-supplied registry
document and a mapping from each key to that project's trust-file bytes. A
row contains only the key, the repository slug, the target branch and a
status. The status is :data:`OK` or a fixed refusal code: the code raised by
:func:`llmtool.project_selection.check_project_selection` for that entry, or
the code for an unreadable trust document or an invalid registry entry. One
bad entry never hides the other rows.

No file loading, git or network access, or policy evaluation is performed;
the registry and trust bytes are caller-supplied inputs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from llmtool import project_key
from llmtool.errors import LLMToolError
from llmtool.project_selection import check_project_selection

OK = "OK"
TRUST_MISSING = "TRUST_MISSING"
TRUST_JSON_INVALID = "TRUST_JSON_INVALID"
TRUST_SCHEMA_INVALID = "TRUST_SCHEMA_INVALID"
PROJECT_REGISTRY_INVALID = project_key.PROJECT_REGISTRY_INVALID


@dataclass(frozen=True)
class ProjectListingRow:
    """One registry row: key, slug, target branch and status."""

    key: object
    slug: Optional[str]
    target_branch: Optional[str]
    status: str


def _reject_constant(value):
    # JSON constants such as NaN and Infinity are not valid trust content.
    raise ValueError("non-finite JSON constant: %s" % value)


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON key")
        result[name] = value
    return result


def _parse_trust(raw):
    """Parse trust bytes, returning ``None`` when they are unreadable.

    BOM, strict UTF-8, duplicate keys and non-finite constants are handled
    the same way as the existing trust reader. No file access is made.
    """
    if type(raw) is not bytes:
        return None
    try:
        text = raw.decode("utf-8-sig")
        document = json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if type(document) is not dict:
        return None
    return document


def _registry_entry_is_valid(key, entry):
    """Return ``True`` when one registry entry passes the existing checks."""
    document = {
        "schema_version": 1,
        "projects": {key: entry},
        "legacy_migration": None,
    }
    try:
        project_key.check_registry(document)
    except project_key.ProjectKeyError:
        return False
    return True


def _row_for(key, entry, trust_files):
    if not _registry_entry_is_valid(key, entry):
        return ProjectListingRow(key, None, None, PROJECT_REGISTRY_INVALID)

    raw = trust_files.get(key)
    if type(raw) is not bytes:
        return ProjectListingRow(key, None, None, TRUST_MISSING)

    document = _parse_trust(raw)
    if document is None:
        return ProjectListingRow(key, None, None, TRUST_JSON_INVALID)

    project_id = document.get("project_id")
    try:
        check_project_selection(
            key, {key: entry["trust_sha256"]}, raw, project_id)
    except LLMToolError as error:
        return ProjectListingRow(key, None, None, error.code)

    repository = document.get("repository")
    slug = repository.get("slug") if type(repository) is dict else None
    target_branch = document.get("target_branch")
    if type(slug) is not str or type(target_branch) is not str:
        return ProjectListingRow(key, None, None, TRUST_SCHEMA_INVALID)
    return ProjectListingRow(key, slug, target_branch, OK)


def list_projects(registry, trust_files):
    """Return one row per registered project key, sorted by key.

    ``registry`` is a parsed registry document (section 2.2) and
    ``trust_files`` maps each project key to that project's raw trust-file
    bytes. An unreadable trust document and an invalid registry entry are
    reported in their own row, so the other rows are still returned. The
    function performs no I/O.
    """
    if type(registry) is not dict:
        raise project_key.ProjectKeyError(PROJECT_REGISTRY_INVALID)
    projects = registry.get("projects")
    if type(projects) is not dict:
        raise project_key.ProjectKeyError(PROJECT_REGISTRY_INVALID)

    return [_row_for(key, projects[key], trust_files)
            for key in sorted(projects)]


__all__ = [
    "OK",
    "PROJECT_REGISTRY_INVALID",
    "ProjectListingRow",
    "TRUST_JSON_INVALID",
    "TRUST_MISSING",
    "TRUST_SCHEMA_INVALID",
    "list_projects",
]
