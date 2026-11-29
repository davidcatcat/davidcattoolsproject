"""Pure legacy-separation check for ordinary project registration.

Implements the argument-based separation check described in
``docs/design/a13-1-registration-trust-design.md`` sections 5.1 and 6.4 (N29)
without filesystem, Git, or network access.
"""

from __future__ import annotations

from dataclasses import dataclass
import posixpath
import re

from .trust import TrustError

_SLUG = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}\Z")


@dataclass(frozen=True)
class RepositoryIdentity:
    """Repository identity fields used for legacy separation checks."""

    repository_id: int | None
    slug: str | None
    host: str = "github.com"


@dataclass(frozen=True)
class ProjectRoots:
    """Normalized POSIX root paths for a project or legacy configuration."""

    canonical_root: str | None
    workspace_root: str | None
    tasks_root: str | None = None


def _fail(code: str) -> None:
    raise TrustError(code)


def _valid_repo_id(value: object) -> bool:
    return type(value) is int and value >= 1


def _valid_slug(value: object) -> bool:
    if type(value) is not str or _SLUG.fullmatch(value) is None:
        return False
    return value.split("/", 1)[1] not in (".", "..")


def _valid_host(value: object) -> bool:
    return type(value) is str and value == "github.com"


def _valid_root_path(value: object) -> bool:
    if type(value) is not str or not value:
        return False
    if not value.isascii() or any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return False
    return posixpath.isabs(value) and posixpath.normpath(value) == value


def _extract_roots(roots: object) -> tuple[str, ...]:
    if not isinstance(roots, ProjectRoots):
        _fail("PROJECT_UNIQUENESS_UNVERIFIED")
    if not _valid_root_path(roots.canonical_root) or not _valid_root_path(roots.workspace_root):
        _fail("PROJECT_UNIQUENESS_UNVERIFIED")
    result = [roots.canonical_root, roots.workspace_root]
    if roots.tasks_root is not None:
        if not _valid_root_path(roots.tasks_root):
            _fail("PROJECT_UNIQUENESS_UNVERIFIED")
        result.append(roots.tasks_root)
    return tuple(result)


def _validate_identity(identity: object) -> RepositoryIdentity:
    if not isinstance(identity, RepositoryIdentity):
        _fail("PROJECT_UNIQUENESS_UNVERIFIED")
    if (
        not _valid_repo_id(identity.repository_id)
        or not _valid_slug(identity.slug)
        or not _valid_host(identity.host)
    ):
        _fail("PROJECT_UNIQUENESS_UNVERIFIED")
    return identity


def _strict_child(path: str, parent: str) -> bool:
    try:
        return posixpath.commonpath((path, parent)) == parent and path != parent
    except ValueError:
        return False


def _roots_overlap(left: str, right: str) -> bool:
    return left == right or _strict_child(left, right) or _strict_child(right, left)


def check_legacy_separation(
    legacy_identity: RepositoryIdentity | None,
    legacy_roots: ProjectRoots | None,
    registration_identity: RepositoryIdentity,
    registration_roots: ProjectRoots,
    migration_marker_set: bool,
) -> None:
    """Refuse ordinary registration if it targets or overlaps an unmigrated legacy repo.

    Once ``migration_marker_set`` is ``True``, the legacy separation check does
    not refuse. While unmigrated, missing or invalid legacy data refuses
    ``PROJECT_UNIQUENESS_UNVERIFIED``, and any repository ID, ASCII-case-folded
    slug, or string-level root overlap refuses
    ``PROJECT_LEGACY_MIGRATION_REQUIRED``.
    """
    if type(migration_marker_set) is not bool:
        _fail("PROJECT_UNIQUENESS_UNVERIFIED")
    if migration_marker_set:
        return

    legacy_id = _validate_identity(legacy_identity)
    legacy_paths = _extract_roots(legacy_roots)
    reg_id = _validate_identity(registration_identity)
    reg_paths = _extract_roots(registration_roots)

    if legacy_id.host == reg_id.host and legacy_id.repository_id == reg_id.repository_id:
        _fail("PROJECT_LEGACY_MIGRATION_REQUIRED")

    if legacy_id.slug.lower() == reg_id.slug.lower():
        _fail("PROJECT_LEGACY_MIGRATION_REQUIRED")

    for legacy_root in legacy_paths:
        for reg_root in reg_paths:
            if _roots_overlap(legacy_root, reg_root):
                _fail("PROJECT_LEGACY_MIGRATION_REQUIRED")
