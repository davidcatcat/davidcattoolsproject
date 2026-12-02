"""Read-only listing of the A13.1 project registry (sections 2.2 and 2.5).

Builds one row per registered project key from a caller-supplied registry
document and a mapping from each key to that project's trust-file bytes. A
row contains only the key, the repository slug, the target branch and a
status. The status is :data:`OK` or a fixed refusal code: the code the
existing trust reader or project-scoped trust schema check raises for that
entry, or the code raised by
:func:`llmtool.project_selection.check_project_selection` for the selection
binding. One bad entry never hides the other rows.

Parsing follows the existing trust reader: the same 16 KiB byte cap, strict
UTF-8 (no BOM), JSON with no duplicate keys and no non-finite constants;
oversized bytes refuse with ``TRUST_TOO_LARGE`` and malformed bytes with
``TRUST_MALFORMED``. A parsed document is checked against the section 4.2
trust schema before it may be reported as ``OK``.

No file loading, git or network access, or policy evaluation is performed;
the registry and trust bytes are caller-supplied inputs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from llmtool import project_key, project_trust_schema, trust
from llmtool.project_selection import check_project_selection

OK = "OK"
TRUST_MISSING = "TRUST_MISSING"
TRUST_MALFORMED = "TRUST_MALFORMED"
TRUST_TOO_LARGE = "TRUST_TOO_LARGE"
TRUST_SCHEMA_INVALID = "TRUST_SCHEMA_INVALID"
# The existing trust reader's size cap (design section 2.2, O12).
_MAX_TRUST_BYTES = 16 * 1024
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
    """Parse trust bytes, refusing exactly like the existing trust reader.

    Strict UTF-8 (a BOM is refused), duplicate keys and non-finite constants
    are refused as ``TRUST_MALFORMED``; a document that is not a JSON object
    is refused as invalid schema. Bytes over the reader's size cap are
    refused as ``TRUST_TOO_LARGE`` before parsing. No file access is made.
    """
    if len(raw) > _MAX_TRUST_BYTES:
        trust._fail(TRUST_TOO_LARGE)
    try:
        text = raw.decode("utf-8")
        document = json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        trust._fail(TRUST_MALFORMED)
    if type(document) is not dict:
        trust._fail(TRUST_SCHEMA_INVALID)
    return document


def _trust_document_error(document):
    """Return the refusal code for an invalid trust document, else ``None``.

    Runs the section 4.2 shape checks, including the slug and target-branch
    rules and the repository, CI and tools rules of the existing schema
    validator. Host-environment root resolution is left to the selection
    binding; it needs the filesystem and is not part of a listing.
    """
    schema = project_trust_schema
    try:
        trust._exact(document, schema._TOP_LEVEL_KEYS)
        if (type(document["schema_version"]) is not int
                or document["schema_version"] != 1):
            trust._fail("TRUST_SCHEMA_VERSION_UNSUPPORTED")
        schema._validate_project_id(document["project_id"])
        schema._validate_repository_identity(document["repository_identity"])
        schema._validate_root_identity(document["root_identity"])
        target_branch = document["target_branch"]
        if (type(target_branch) is not str
                or schema._TARGET_BRANCH.fullmatch(target_branch) is None):
            trust._fail(TRUST_SCHEMA_INVALID)
        schema._validate_github_identity(document["github_identity"])
        schema._validate_permissions(document["permissions"])
        trust._validate_schema(schema._build_legacy_view(document))
        schema._validate_checks(document["checks"], document["ci_trust"])
    except trust.TrustError as error:
        return error.code
    return None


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

    try:
        document = _parse_trust(raw)
        code = _trust_document_error(document)
        if code is not None:
            return ProjectListingRow(key, None, None, code)
        check_project_selection(
            key, {key: entry["trust_sha256"]}, raw, document["project_id"])
    except trust.TrustError as error:
        return ProjectListingRow(key, None, None, error.code)

    repository = document["repository"]
    return ProjectListingRow(
        key, repository["slug"], document["target_branch"], OK)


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
    "TRUST_MALFORMED",
    "TRUST_MISSING",
    "TRUST_SCHEMA_INVALID",
    "TRUST_TOO_LARGE",
    "list_projects",
]
