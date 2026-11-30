"""Pure per-operation legacy separation check against every registered project.

Implements the "per operation" bullet of
``docs/design/a13-1-registration-trust-design.md`` section 5.1 (cases N26,
N27; tracking #2793) over supplied values, without filesystem, Git, gh or
network access. Nothing is cached between calls.

A pass covers only the supplied values. The caller remains responsible for
the registry lock, validating the registry (including its migration marker),
loading and verifying the legacy file, the fresh GitHub query, parsing each
trust file, the device and inode root relations, and acting only on the
legacy values that were checked.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .project_legacy_separation import (
    ProjectRoots,
    RepositoryIdentity,
    check_legacy_separation,
)
from .project_selection import check_project_selection
from .trust import TrustError


@dataclass(frozen=True)
class RegisteredProjectData:
    """Data supplied for one registered project.

    ``project_id``, ``identity`` and ``roots`` must be the values the caller
    parsed from exactly these ``trust_bytes``; they are not re-parsed here.
    """

    trust_bytes: bytes
    project_id: str
    identity: RepositoryIdentity
    roots: ProjectRoots


def _refuse_unverified() -> None:
    raise TrustError("PROJECT_UNIQUENESS_UNVERIFIED") from None


def _require_all_roots(roots: object) -> None:
    """Refuse root sets that the string-level overlap check cannot fully cover.

    ``ProjectRoots`` permits an absent ``tasks_root``, and a leading ``//``
    survives normalization but defeats the containment comparison. Both would
    let an overlap go unnoticed. All other path rules are applied by
    ``check_legacy_separation``.
    """
    if not isinstance(roots, ProjectRoots):
        _refuse_unverified()
    for root in (roots.canonical_root, roots.workspace_root, roots.tasks_root):
        if type(root) is not str or root.startswith("//"):
            _refuse_unverified()


def check_legacy_operation_separation(
    legacy_identity: RepositoryIdentity,
    legacy_roots: ProjectRoots,
    registry: Mapping[str, str],
    projects: Mapping[str, RegisteredProjectData],
) -> None:
    """Check one legacy operation against every registered project.

    legacy_identity, legacy_roots: the legacy values the operation will use.
    registry: mapping from each registered project key to its trust_sha256.
    projects: mapping from project key to the data supplied for it. Only keys
        in ``registry`` are consulted.

    Returns None if every registered project is verified and separate, which
    includes an empty registry. Refuses PROJECT_UNIQUENESS_UNVERIFIED for
    missing, unbound or invalid data, and PROJECT_LEGACY_MIGRATION_REQUIRED
    for a repository ID, slug or root overlap. The first failing project in
    registry order decides the code.

    There is deliberately no migration marker argument: the check is always
    applied as for an unmigrated legacy repository.
    """
    if not isinstance(registry, Mapping):
        _refuse_unverified()

    for key in registry:
        if not isinstance(projects, Mapping):
            _refuse_unverified()
        data = projects.get(key)
        if not isinstance(data, RegisteredProjectData) or type(data.trust_bytes) is not bytes:
            _refuse_unverified()
        try:
            check_project_selection(key, registry, data.trust_bytes, data.project_id)
        except TrustError:
            _refuse_unverified()
        _require_all_roots(legacy_roots)
        _require_all_roots(data.roots)
        check_legacy_separation(
            legacy_identity,
            legacy_roots,
            data.identity,
            data.roots,
            migration_marker_set=False,
        )
