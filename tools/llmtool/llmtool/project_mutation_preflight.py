"""Ordered identity checks immediately before a selected project mutation.

The caller supplies every Git, origin-URL and GitHub reader. This module
starts no process and makes no network call. It keeps no cache: each run
calls the readers again, in the order of design section 3.2.

Check order:

1. the repository checks of ``trust.verify_repository``;
2. the origin URL check on every fetch and push URL;
3. the recorded root device and inode comparison;
4. the recorded repository identity against a fresh observation;
5. the authenticated GitHub user against the recorded identity.

A refusal raises the failing check's existing error type and code. No
earlier result is reused and no later check runs.
"""

from __future__ import annotations

from collections.abc import Mapping
import os

from .origin_url_check import verify_origin_urls
from .project_github_user import (
    PROJECT_IDENTITY_UNVERIFIED as GITHUB_IDENTITY_UNVERIFIED,
    ProjectGitHubUserError,
    verify_project_github_user,
)
from .project_identity import verify_repository_identity
from .project_root_stat import compare_root_identity
from .trust import TrustError

_REPOSITORY_INVALID = "TRUST_REPOSITORY_INVALID"
_IDENTITY_UNVERIFIED = "PROJECT_IDENTITY_UNVERIFIED"


def _git_value(git_reader, *args):
    """Return one stripped Git reader value, refusing malformed output."""
    try:
        value = git_reader(*args)
    except Exception:
        raise TrustError(_REPOSITORY_INVALID) from None
    if type(value) is not str:
        raise TrustError(_REPOSITORY_INVALID)
    return value.strip()


def _field(value, name):
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def verify_project_mutation_preflight(
    project,
    *,
    git_reader,
    origin_urls_reader,
    repository_reader,
    github_user_reader,
):
    """Run the five checks in order and return ``True`` when all pass.

    ``git_reader(*args)`` returns the output of the read-only Git query
    ``args`` for the project's canonical root. ``origin_urls_reader()``
    returns ``(fetch_urls, push_urls)`` from ``git remote get-url``.
    ``repository_reader(slug)`` returns the fresh GitHub repository
    observation. ``github_user_reader()`` returns the fresh authenticated
    GitHub user probe.

    ``project`` is the selected project's validated trust mapping. Any
    reader failure or malformed reader result raises that check's fixed
    code; no input value appears in the error.
    """
    canonical_root = project["canonical_root"]
    repository = project["repository"]

    # 1. The repository checks of trust.verify_repository.
    try:
        expected_git_dir = os.path.join(canonical_root, ".git")
    except (TypeError, ValueError):
        raise TrustError(_REPOSITORY_INVALID) from None
    top_level = _git_value(git_reader, "rev-parse", "--show-toplevel")
    if top_level != canonical_root:
        raise TrustError(_REPOSITORY_INVALID)
    common_dir = _git_value(
        git_reader, "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    if common_dir != expected_git_dir:
        raise TrustError(_REPOSITORY_INVALID)
    git_dir = _git_value(git_reader, "rev-parse", "--absolute-git-dir")
    if git_dir != expected_git_dir:
        raise TrustError(_REPOSITORY_INVALID)

    # 2. Every fetch and push origin URL is exactly allowed.
    try:
        fetch_urls, push_urls = origin_urls_reader()
    except Exception:
        raise TrustError(_REPOSITORY_INVALID) from None
    verify_origin_urls(fetch_urls, push_urls, repository["allowed_origins"])

    # 3. Both recorded device and inode pairs still match.
    root_identity = project["root_identity"]
    compare_root_identity(canonical_root, root_identity)

    # 4. A fresh GitHub observation matches the recorded repository identity.
    try:
        observation = repository_reader(repository["slug"])
    except Exception:
        raise TrustError(_IDENTITY_UNVERIFIED) from None
    recorded = {
        "repository_identity": project["repository_identity"],
        "repository": repository,
        "root_identity": root_identity,
    }
    try:
        observed = {
            "repository_identity": {
                "host": _field(observation, "host"),
                "repository_id": _field(observation, "repository_id"),
            },
            "repository": {"slug": _field(observation, "slug")},
            "root_identity": root_identity,
        }
        verify_repository_identity(recorded, observed)
    except TrustError:
        raise
    except Exception:
        raise TrustError(_IDENTITY_UNVERIFIED) from None

    # 5. The fresh authenticated GitHub user matches the recorded identity.
    try:
        probe = github_user_reader()
    except Exception:
        raise ProjectGitHubUserError(GITHUB_IDENTITY_UNVERIFIED) from None
    verify_project_github_user(probe, project["github_identity"])
    return True
