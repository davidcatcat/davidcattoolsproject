"""Plan step for migrating a legacy single-project setup to a registered one.

Implements the plan part of A13.1 registration-trust design section 5.3,
steps 1 to 5, for ``llmtool project migrate-legacy``. :func:`build_migration_plan`
takes explicit inputs, writes nothing and takes no lock. Its own observations
come only through the injected readers; the reused checks
(``trust.verify_repository`` and project trust validation) make their existing
read-only observations.

The legacy separation check is not applied (section 5.3 step 5). Showing the
plan, confirmation, the second read of the legacy bytes and the write (steps 6
to 8) belong to the caller.

Reader contracts:

``read_github_repository(slug)``
    Returns a mapping with ``host``, ``repository_id`` and ``slug`` from a
    fresh authenticated GitHub query.
``read_github_user()``
    Returns a mapping with ``login`` and ``user_id`` of the authenticated user.
``read_root_chain(path)``
    Returns a list or tuple of ``(device, inode)`` pairs, taken without
    following links, from ``path`` up to the filesystem root. The first pair is
    that of ``path`` itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from typing import Any

from llmtool import trust
from llmtool.project_github_user import (
    ProjectGitHubUserError,
    verify_project_github_user,
)
from llmtool.project_identity import (
    check_identity_uniqueness,
    verify_repository_identity,
)
from llmtool.project_key import check_key, check_key_collision, check_registry
from llmtool.project_migration_draft import build_migration_draft
from llmtool.project_migration_marker import require_migration_allowed
from llmtool.project_root_uniqueness import (
    ProjectRootUniquenessError,
    require_unique_roots,
)
from llmtool.trust import TrustError

_PLAN_FORMAT = "llmtool.project-migrate-plan.v1"
_LEGACY_VALUE_KEYS = (
    "canonical_root",
    "workspace_root",
    "tasks_root",
    "repository",
    "ci_trust",
    "tools",
)
_REPOSITORY_READING_KEYS = ("host", "repository_id", "slug")
_UNIQUENESS_ROOT_KEYS = ("canonical_root", "workspace_root")
# Errors whose only detail is a fixed code; a reader may raise them unchanged.
_FIXED_CODE_ERRORS = (TrustError, ProjectGitHubUserError, ProjectRootUniquenessError)


@dataclass(frozen=True)
class MigrationPlan:
    """A validated, not yet confirmed or written, legacy migration.

    ``trust_bytes`` is the encoding of ``trust_document`` that
    ``trust_sha256`` is the digest of.
    """

    project_id: str
    trust_document: dict[str, Any]
    trust_bytes: bytes
    trust_sha256: str
    legacy_trust_sha256: str
    plan_digest: str


def _canonical_json(value: object) -> bytes:
    text = json.dumps(value, sort_keys=True, ensure_ascii=True,
                      allow_nan=False, separators=(",", ":"))
    return text.encode("ascii")


def _read(reader: Callable[..., Any], code: str, *args: str) -> Any:
    """Call an injected reader; an unexpected failure becomes ``code`` only."""
    try:
        return reader(*args)
    except _FIXED_CODE_ERRORS:
        raise
    except Exception:
        raise TrustError(code) from None


def _check_key_and_registry(
    project_id: object,
    registry: object,
    project_entry_names: object,
) -> tuple[str, ...]:
    """Apply section 5.3 step 1 and return the registered project keys."""
    check_key(project_id)
    if (type(project_entry_names) not in (list, tuple, set, frozenset)
            or any(type(name) is not str for name in project_entry_names)):
        raise TrustError("PROJECT_INPUT_REQUIRED")
    entry_names = tuple(project_entry_names)

    if registry is None:
        # An absent registry is valid only while no project entry exists.
        if entry_names:
            raise TrustError("PROJECT_REGISTRY_MISSING")
        return ()

    check_registry(registry)
    projects = registry["projects"]
    require_migration_allowed(registry["legacy_migration"], projects)
    check_key_collision(project_id, tuple(projects), entry_names)
    for key in projects:
        check_key_collision(key, entry_names=entry_names, existing=True)
    return tuple(projects)


def _device_inode(
    read_root_chain: Callable[[str], Any],
    path: str,
) -> dict[str, Any]:
    chain = _read(read_root_chain, "PROJECT_IDENTITY_UNVERIFIED", path)
    if (type(chain) not in (list, tuple) or not chain
            or type(chain[0]) not in (list, tuple) or len(chain[0]) != 2):
        raise TrustError("PROJECT_IDENTITY_UNVERIFIED")
    device, inode = chain[0]
    return {"device": device, "inode": inode}


def _observe_identity(
    slug: str,
    canonical_root: str,
    read_github_repository: Callable[[str], Any],
    read_root_chain: Callable[[str], Any],
) -> dict[str, Any]:
    """Read the repository identity parts of section 3.2 once."""
    reading = _read(read_github_repository, "PROJECT_IDENTITY_UNVERIFIED", slug)
    if (not isinstance(reading, Mapping)
            or any(reading.get(key) is None for key in _REPOSITORY_READING_KEYS)):
        raise TrustError("PROJECT_IDENTITY_UNVERIFIED")
    observed = {key: reading[key] for key in _REPOSITORY_READING_KEYS}
    observed["canonical_root"] = _device_inode(read_root_chain, canonical_root)
    observed["git_dir"] = _device_inode(
        read_root_chain, os.path.join(canonical_root, ".git"))
    return observed


def _check_uniqueness(
    draft: Mapping[str, Any],
    registered_projects: object,
    registered_keys: tuple[str, ...],
    read_root_chain: Callable[[str], Any],
) -> None:
    """Apply section 3.3 to the draft and every registered project."""
    documents = {} if registered_projects is None else registered_projects
    if (not isinstance(documents, Mapping)
            or set(documents) != set(registered_keys)):
        raise TrustError("PROJECT_UNIQUENESS_UNVERIFIED")
    for key, document in documents.items():
        if (not isinstance(document, Mapping)
                or document.get("project_id") != key
                or any(type(document.get(name)) is not str
                       for name in _UNIQUENESS_ROOT_KEYS)):
            raise TrustError("PROJECT_UNIQUENESS_UNVERIFIED")

    everything = {**documents, draft["project_id"]: draft}
    check_identity_uniqueness(everything.values())

    top = _read(read_root_chain, "PROJECT_UNIQUENESS_UNVERIFIED", os.sep)
    if type(top) not in (list, tuple) or not top:
        raise TrustError("PROJECT_UNIQUENESS_UNVERIFIED")
    roots = {
        key: {
            name: (
                document[name],
                _read(read_root_chain, "PROJECT_UNIQUENESS_UNVERIFIED",
                      document[name]),
            )
            for name in _UNIQUENESS_ROOT_KEYS
        }
        for key, document in everything.items()
    }
    require_unique_roots(roots, top[0])


def build_migration_plan(
    *,
    project_id: str,
    registry: Mapping[str, Any] | None,
    project_entry_names: list[str] | tuple[str, ...],
    legacy: trust.TrustConfig,
    target_branch: str,
    github_identity: Mapping[str, Any],
    permissions: Mapping[str, Any],
    read_github_repository: Callable[[str], Any],
    read_github_user: Callable[[], Any],
    read_root_chain: Callable[[str], Any],
    registered_projects: Mapping[str, Mapping[str, Any]] | None = None,
    uid: int | None = None,
    home: str | None = None,
) -> MigrationPlan:
    """Build the legacy migration plan, refusing with a fixed code.

    ``registry`` is the parsed current registry document, which carries the
    migration marker in ``legacy_migration``, or ``None`` when the registry
    file is absent. ``project_entry_names`` lists the entries of ``projects/``.
    ``legacy`` is the result of ``trust.load_trust``. ``registered_projects``
    maps every registered key to its parsed trust document, which the caller
    has already checked against the registry digest; it may be omitted only
    when no project is registered. ``uid`` and ``home`` are passed to project
    trust validation.

    Raises the error of the failing check, whose only detail is its code.
    """
    registered_keys = _check_key_and_registry(
        project_id, registry, project_entry_names)

    if legacy is None:
        raise TrustError("PROJECT_INPUT_REQUIRED")
    if not isinstance(legacy, trust.TrustConfig):
        raise TrustError("TRUST_SCHEMA_INVALID")
    trust.verify_repository(legacy)
    legacy_values = {key: getattr(legacy, key) for key in _LEGACY_VALUE_KEYS}
    slug = legacy.repository["slug"]
    canonical_root = legacy.canonical_root

    observed = _observe_identity(
        slug, canonical_root, read_github_repository, read_root_chain)
    draft = build_migration_draft(
        legacy_values,
        project_id=project_id,
        target_branch=target_branch,
        github_identity=github_identity,
        permissions=permissions,
        repository_identity={
            "host": observed["host"],
            "repository_id": observed["repository_id"],
        },
        root_identity={
            "canonical_root": observed["canonical_root"],
            "git_dir": observed["git_dir"],
        },
        uid=uid,
        home=home,
    )
    verify_repository_identity(draft, observed)
    verify_project_github_user(
        _read(read_github_user, "PROJECT_IDENTITY_UNVERIFIED"),
        draft["github_identity"],
    )
    _check_uniqueness(draft, registered_projects, registered_keys, read_root_chain)
    # A fresh reading, so a change made while the checks ran is refused.
    verify_repository_identity(
        draft,
        _observe_identity(
            slug, canonical_root, read_github_repository, read_root_chain),
    )

    trust_bytes = _canonical_json(draft)
    if len(trust_bytes) > trust.MAX_TRUST_BYTES:
        raise TrustError("TRUST_TOO_LARGE")
    trust_sha256 = hashlib.sha256(trust_bytes).hexdigest()
    plan_digest = hashlib.sha256(_canonical_json({
        "format": _PLAN_FORMAT,
        "project_id": project_id,
        "trust_sha256": trust_sha256,
        "legacy_trust_sha256": legacy.sha256,
    })).hexdigest()
    return MigrationPlan(
        project_id=project_id,
        trust_document=draft,
        trust_bytes=trust_bytes,
        trust_sha256=trust_sha256,
        legacy_trust_sha256=legacy.sha256,
        plan_digest=plan_digest,
    )


__all__ = ["MigrationPlan", "build_migration_plan"]
