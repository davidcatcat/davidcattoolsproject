"""Pure repository identity and uniqueness checks for registered projects.

Implements the section 3.2, 3.3, and 6.3 checks from
``docs/design/a13-1-registration-trust-design.md`` using caller-supplied
recorded and observed facts without filesystem, Git, or network access.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from . import trust
from .trust import TrustError


@dataclass(frozen=True)
class DeviceInode:
    device: int
    inode: int


@dataclass(frozen=True)
class RepositoryIdentity:
    host: str
    repository_id: int
    slug: str
    canonical_root: DeviceInode
    git_dir: DeviceInode


def _validate_int(value: object, minimum: int, code: str) -> int:
    if type(value) is not int or value < minimum:
        raise TrustError(code)
    return value


def _validate_slug(value: object, code: str) -> str:
    payload = {
        "schema_version": 1,
        "canonical_root": "/a",
        "workspace_root": "/b",
        "tasks_root": "/c",
        "repository": {
            "slug": value,
            "allowed_origins": [f"https://github.com/{value}.git"] if type(value) is str else [],
            "approval_refs": {
                "reviewer_host_policy_issue": 1,
                "worker_dispatch_issue": 1,
                "worker_dispatch_evidence_pr": 1,
                "retain_release_issues": [1],
            },
        },
        "ci_trust": {
            "mode": "github-hosted",
            "github_actions_app_id": 15368,
            "workflows": [
                {
                    "path": ".github/workflows/ci.yml",
                    "name": "ci",
                    "runner_names": None,
                    "runner_labels": ["ubuntu-latest"],
                    "code_check": "code",
                    "docs_check": "docs",
                }
            ],
            "not_run_checks": [],
        },
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }
    try:
        trust._validate_schema(payload)
    except TrustError:
        raise TrustError(code) from None
    if type(value) is not str:
        raise TrustError(code)
    return value


def _parse_device_inode(value: object, code: str) -> DeviceInode:
    if isinstance(value, DeviceInode):
        return DeviceInode(
            device=_validate_int(value.device, 0, code),
            inode=_validate_int(value.inode, 0, code),
        )
    if isinstance(value, Mapping):
        if "device" not in value or "inode" not in value:
            raise TrustError(code)
        return DeviceInode(
            device=_validate_int(value["device"], 0, code),
            inode=_validate_int(value["inode"], 0, code),
        )
    raise TrustError(code)


def _extract_identity_fields(value: object, *, require_roots: bool, code: str) -> tuple[str, int, str, DeviceInode | None, DeviceInode | None]:
    if isinstance(value, RepositoryIdentity):
        host = value.host
        repository_id = value.repository_id
        slug = value.slug
        canonical_root = value.canonical_root
        git_dir = value.git_dir
    elif isinstance(value, Mapping):
        if "repository_identity" in value or "repository" in value or "root_identity" in value:
            repo_ident = value.get("repository_identity")
            repo = value.get("repository")
            roots = value.get("root_identity")
            if not isinstance(repo_ident, Mapping) or not isinstance(repo, Mapping):
                raise TrustError(code)
            host = repo_ident.get("host")
            repository_id = repo_ident.get("repository_id")
            slug = repo.get("slug")
            if require_roots:
                if not isinstance(roots, Mapping):
                    raise TrustError(code)
                canonical_root = roots.get("canonical_root")
                git_dir = roots.get("git_dir")
            else:
                canonical_root = None
                git_dir = None
        else:
            host = value.get("host")
            repository_id = value.get("repository_id")
            slug = value.get("slug")
            canonical_root = value.get("canonical_root")
            git_dir = value.get("git_dir")
    else:
        raise TrustError(code)

    if type(host) is not str or not host:
        raise TrustError(code)
    validated_id = _validate_int(repository_id, 1, code)
    validated_slug = _validate_slug(slug, code)

    if not require_roots:
        return host, validated_id, validated_slug, None, None

    return (
        host,
        validated_id,
        validated_slug,
        _parse_device_inode(canonical_root, code),
        _parse_device_inode(git_dir, code),
    )


def _ascii_casefold(slug: str) -> str:
    # _validate_slug guarantees ASCII-only characters via trust._SLUG.
    return slug.lower()


def verify_repository_identity(recorded: object, observed: object) -> bool:
    """Verify a recorded repository identity against observed facts."""
    rec_host, rec_id, rec_slug, rec_canonical, rec_git = _extract_identity_fields(
        recorded, require_roots=True, code="TRUST_SCHEMA_INVALID"
    )
    if rec_host != "github.com":
        raise TrustError("TRUST_SCHEMA_INVALID")

    obs_host, obs_id, obs_slug, obs_canonical, obs_git = _extract_identity_fields(
        observed, require_roots=True, code="PROJECT_IDENTITY_UNVERIFIED"
    )

    if obs_canonical != rec_canonical or obs_git != rec_git:
        raise TrustError("PROJECT_ROOT_STALE")

    if (obs_host != rec_host or obs_id != rec_id or
            _ascii_casefold(obs_slug) != _ascii_casefold(rec_slug)):
        raise TrustError("PROJECT_IDENTITY_STALE")

    return True


def check_identity_uniqueness(identities: Iterable[object]) -> bool:
    """Verify no two registered identities share a repository ID or ASCII-folded slug."""
    if identities is None or isinstance(identities, (str, bytes, Mapping)):
        raise TrustError("PROJECT_UNIQUENESS_UNVERIFIED")

    try:
        items = list(identities)
    except TypeError:
        raise TrustError("PROJECT_UNIQUENESS_UNVERIFIED") from None

    parsed: list[tuple[int, str]] = []
    for item in items:
        _, repo_id, slug, _, _ = _extract_identity_fields(
            item, require_roots=False, code="PROJECT_UNIQUENESS_UNVERIFIED"
        )
        parsed.append((repo_id, _ascii_casefold(slug)))

    seen_ids: set[int] = set()
    seen_slugs: set[str] = set()
    for repo_id, folded_slug in parsed:
        if repo_id in seen_ids or folded_slug in seen_slugs:
            raise TrustError("PROJECT_IDENTITY_COLLISION")
        seen_ids.add(repo_id)
        seen_slugs.add(folded_slug)

    return True
