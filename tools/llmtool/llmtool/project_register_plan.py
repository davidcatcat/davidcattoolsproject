"""Read-only plan step for project registration (A13.1 section 2.4).

:func:`build_registration_plan` runs the checks of section 2.4 step 3 by
calling the existing project modules and returns what a later confirmed
registration would write. It writes nothing, starts no process and uses no
network. Its own observations come only from four injected readers (Git,
the GitHub repository query, the authenticated GitHub user and the directory
stat); the reused trust schema validation performs its read-only root and tool
checks.

The local Git checks of section 3.2 items 1 and 2 reuse ``verify_repository``
in ``trust.py`` rather than copying it. That function starts Git through the
``subprocess`` name of the ``trust`` module, so for the duration of one call
this module points that name at a shim that hands each command to the injected
Git reader. The shim is removed again before the call returns.

The caller remains responsible for what this plan does not do:

- holding the writer lock, and listing the ``projects/`` entry names;
- loading each registered trust file, binding its bytes to the registry
  digest, and loading the legacy file with all of its checks;
- ``git check-ref-format`` for the target branch;
- confirmation, repeating the checks and writing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import os
import subprocess
import threading
from types import SimpleNamespace
from typing import Any

from . import trust
from .project_context import PROJECT_CONTEXT_INVALID, ProjectContextError
from .project_context_adapter import project_context_from_trust_document
from .project_github_user import ProjectGitHubUserError, verify_project_github_user
from .project_identity import check_identity_uniqueness, verify_repository_identity
from .project_legacy_separation import (
    ProjectRoots,
    RepositoryIdentity,
    check_legacy_separation,
)
from .project_registration_draft import build_registration_draft
from .project_registry_update import ProjectRegistryUpdateError, update_registry
from .project_root_uniqueness import ProjectRootUniquenessError, require_unique_roots
from .project_trust_schema import validate_project_trust
from .trust import MAX_TRUST_BYTES, TrustError

_PROJECT_IDENTITY_STALE = "PROJECT_IDENTITY_STALE"
_PROJECT_IDENTITY_UNVERIFIED = "PROJECT_IDENTITY_UNVERIFIED"
_PROJECT_INPUT_REQUIRED = "PROJECT_INPUT_REQUIRED"
_PROJECT_REGISTRY_INVALID = "PROJECT_REGISTRY_INVALID"
_PROJECT_UNIQUENESS_UNVERIFIED = "PROJECT_UNIQUENESS_UNVERIFIED"
_TRUST_REPOSITORY_INVALID = "TRUST_REPOSITORY_INVALID"
_TRUST_SCHEMA_INVALID = "TRUST_SCHEMA_INVALID"
_TRUST_TOO_LARGE = "TRUST_TOO_LARGE"

# ``trust.verify_repository`` runs Git as
# ``[git, "-c", "core.hooksPath=/dev/null", "-C", root, *arguments]``.
_GIT_PREFIX_LENGTH = 5
_ALL_URL_QUERIES = (
    ("remote", "get-url", "--all", "origin"),
    ("remote", "get-url", "--push", "--all", "origin"),
)
# The swap of ``trust.subprocess`` is process-wide; one swap at a time.
_SWAP_LOCK = threading.Lock()

# The trust document values the user supplies. ``repository_identity`` and
# ``root_identity`` are observed (section 3.2) and are never accepted here.
_USER_VALUE_KEYS = frozenset({
    "schema_version",
    "project_id",
    "canonical_root",
    "workspace_root",
    "tasks_root",
    "repository",
    "target_branch",
    "github_identity",
    "permissions",
    "ci_trust",
    "tools",
})
_ROOT_NAMES = ("canonical_root", "workspace_root", "tasks_root")


class ProjectRegisterPlanError(ValueError):
    """Sanitized registration-plan refusal; ``code`` is the only detail."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class RegistrationPlan:
    """What a confirmed registration would write.

    ``trust_bytes`` are the exact bytes that ``trust_sha256`` and the record in
    ``registry_document`` describe. ``plan_digest`` covers the trust document,
    its digest and the proposed registry document.
    """

    trust_document: dict[str, Any]
    trust_bytes: bytes
    trust_sha256: str
    registry_document: dict[str, Any]
    plan_digest: str


def _refuse(code: str) -> None:
    raise ProjectRegisterPlanError(code) from None


def _canonical_json(value: object) -> bytes:
    text = json.dumps(value, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False)
    return text.encode("ascii")


def _validate_content(document: object, home: str) -> None:
    try:
        validate_project_trust(document, home=home)
    except (OSError, TypeError, ValueError):
        # For example a NUL character in a tool or home path.
        _refuse(_TRUST_SCHEMA_INVALID)


def _check_context(document: dict[str, Any]) -> None:
    """Construct the ``ProjectContext`` of section 2.4 step 3 or refuse.

    The context is only constructed to prove the content is accepted; it is
    not part of the plan.
    """
    try:
        project_context_from_trust_document(document)
    except (ProjectContextError, OSError, TypeError, ValueError):
        _refuse(PROJECT_CONTEXT_INVALID)


class _GitReads:
    """Stand-in for ``subprocess`` inside ``trust.verify_repository``.

    Every command goes to the injected reader; nothing is started here. The
    first command's prefix (Git, options and ``-C`` root) and environment are
    kept so the further URL queries use the same ones.
    """

    PIPE = subprocess.PIPE
    DEVNULL = subprocess.DEVNULL
    TimeoutExpired = subprocess.TimeoutExpired

    def __init__(self, read_git: Callable[[tuple[str, ...], dict[str, str]], object]):
        self._read_git = read_git
        self.prefix: tuple[str, ...] | None = None
        self.env: dict[str, str] | None = None

    def run(self, command: object, **kwargs: Any) -> SimpleNamespace:
        # ``verify_repository`` treats OSError as a failed Git run, so every
        # reader failure or malformed reply is reported that way.
        try:
            command = tuple(command)  # type: ignore[call-overload]
            env = dict(kwargs["env"])
            if self.prefix is None:
                self.prefix = command[:_GIT_PREFIX_LENGTH]
                self.env = env
            reply = self._read_git(command, env)
            returncode = reply["returncode"]  # type: ignore[index]
            stdout = reply["stdout"]  # type: ignore[index]
        except Exception:
            raise OSError from None
        if type(returncode) is not int or type(stdout) is not bytes:
            raise OSError
        return SimpleNamespace(returncode=returncode, stdout=stdout)


def _check_all_urls(reads: _GitReads, document: dict[str, Any]) -> None:
    """Section 3.2 item 2: every fetch and push URL is in ``allowed_origins``."""
    allowed = document["repository"]["allowed_origins"]
    if reads.prefix is None:
        _refuse(_TRUST_REPOSITORY_INVALID)
    for arguments in _ALL_URL_QUERIES:
        try:
            reply = reads.run((*reads.prefix, *arguments), env=reads.env)  # type: ignore[misc]
            output = reply.stdout.decode("utf-8", "strict")
        except (OSError, UnicodeError):
            _refuse(_TRUST_REPOSITORY_INVALID)
        if reply.returncode or not output.strip():
            _refuse(_TRUST_REPOSITORY_INVALID)
        if any(url not in allowed for url in output.strip().split("\n")):
            _refuse(_TRUST_REPOSITORY_INVALID)


def _check_local_repository(
    document: dict[str, Any],
    read_git: Callable[[tuple[str, ...], dict[str, str]], object],
) -> None:
    """Section 3.2 items 1 and 2 through the injected Git reader."""
    reads = _GitReads(read_git)
    configuration = SimpleNamespace(
        canonical_root=document["canonical_root"],
        tools=document["tools"],
        repository=document["repository"],
    )
    with _SWAP_LOCK:
        original = trust.subprocess
        trust.subprocess = reads
        try:
            trust.verify_repository(configuration)
        finally:
            trust.subprocess = original
    _check_all_urls(reads, document)


def _query_repository(
    query_repository: Callable[[str], object], slug: str
) -> tuple[int, str]:
    """Return the observed ``(repository_id, slug)`` or refuse."""
    try:
        reply = query_repository(slug)
        host = reply["host"]  # type: ignore[index]
        repository_id = reply["repository_id"]  # type: ignore[index]
        observed_slug = reply["slug"]  # type: ignore[index]
    except Exception:
        _refuse(_PROJECT_IDENTITY_UNVERIFIED)
    if (type(host) is not str or host != "github.com" or
            type(repository_id) is not int or repository_id < 1 or
            type(observed_slug) is not str):
        _refuse(_PROJECT_IDENTITY_UNVERIFIED)
    return repository_id, observed_slug


def _stat_pair(
    stat_directory: Callable[[str], object], path: str, code: str
) -> tuple[int, int]:
    """Return the observed ``(device, inode)`` of one directory or refuse."""
    try:
        reply = stat_directory(path)
        pair = (reply["device"], reply["inode"])  # type: ignore[index]
    except Exception:
        _refuse(code)
    if any(type(number) is not int or number < 0 for number in pair):
        _refuse(code)
    return pair


def _root_chains(
    stat_directory: Callable[[str], object], roots: Mapping[str, Any]
) -> dict[str, tuple[str, list[tuple[int, int]]]]:
    """Return the canonical and workspace roots with their ancestor chains."""
    result = {}
    for name in ("canonical_root", "workspace_root"):
        path = roots[name]
        current = path
        chain = []
        while True:
            chain.append(_stat_pair(stat_directory, current,
                                    _PROJECT_UNIQUENESS_UNVERIFIED))
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        result[name] = (path, chain)
    return result


def _registered_trust(
    registry_document: dict[str, Any] | None,
    registered_documents: object,
    home: str,
) -> dict[str, dict[str, Any]]:
    """Return a verified trust document for every registered project."""
    if registry_document is None:
        return {}
    result = {}
    for key in registry_document["projects"]:
        try:
            document = registered_documents[key]  # type: ignore[index]
            validate_project_trust(document, home=home)
        except Exception:
            _refuse(_PROJECT_UNIQUENESS_UNVERIFIED)
        if document["project_id"] != key:
            _refuse(_PROJECT_UNIQUENESS_UNVERIFIED)
        result[key] = document
    return result


def _check_legacy(
    legacy_trust: object,
    document: dict[str, Any],
    new_chains: dict[str, tuple[str, list[tuple[int, int]]]],
    query_repository: Callable[[str], object],
    stat_directory: Callable[[str], object],
) -> None:
    """Run the section 5.1 separation check for an unmigrated legacy file."""
    try:
        legacy_roots = {name: legacy_trust[name]  # type: ignore[index]
                        for name in _ROOT_NAMES}
        legacy_slug = legacy_trust["repository"]["slug"]  # type: ignore[index]
    except Exception:
        _refuse(_PROJECT_UNIQUENESS_UNVERIFIED)
    if (type(legacy_slug) is not str or not legacy_slug.isascii() or
            any(type(root) is not str for root in legacy_roots.values())):
        _refuse(_PROJECT_UNIQUENESS_UNVERIFIED)

    legacy_id, observed_slug = _query_repository(query_repository, legacy_slug)
    if (not observed_slug.isascii() or
            observed_slug.lower() != legacy_slug.lower()):
        _refuse(_PROJECT_IDENTITY_STALE)

    check_legacy_separation(
        RepositoryIdentity(repository_id=legacy_id, slug=legacy_slug),
        ProjectRoots(**legacy_roots),
        RepositoryIdentity(
            repository_id=document["repository_identity"]["repository_id"],
            slug=document["repository"]["slug"],
        ),
        ProjectRoots(**{name: document[name] for name in _ROOT_NAMES}),
        migration_marker_set=False,
    )
    # The check above compares spellings; section 5.1 also requires the device
    # and inode root relations of section 3.3.
    filesystem_root = _stat_pair(stat_directory, os.sep,
                                 _PROJECT_UNIQUENESS_UNVERIFIED)
    require_unique_roots(
        {"new": new_chains,
         "legacy": _root_chains(stat_directory, legacy_roots)},
        filesystem_root,
    )


def _plan(
    user_values: object,
    home: str,
    registry_document: dict[str, Any] | None,
    entry_names: object,
    registered_documents: object,
    legacy_trust: object,
    read_git: Callable[[tuple[str, ...], dict[str, str]], object],
    query_repository: Callable[[str], object],
    query_user: Callable[[], object],
    stat_directory: Callable[[str], object],
) -> RegistrationPlan:
    if user_values is None or home is None:
        _refuse(_PROJECT_INPUT_REQUIRED)
    if (type(user_values) is not dict or
            any(type(key) is not str or key not in _USER_VALUE_KEYS
                for key in user_values)):
        _refuse(_TRUST_SCHEMA_INVALID)
    # Well-formed placeholders let the content be validated before anything is
    # observed; both are replaced by observations below.
    document = build_registration_draft(
        repository_identity={"host": "github.com", "repository_id": 1},
        root_identity={"canonical_root": {"device": 0, "inode": 0},
                       "git_dir": {"device": 0, "inode": 0}},
        **user_values,
    )
    key = document["project_id"]

    if type(entry_names) not in (list, tuple):
        _refuse(_PROJECT_REGISTRY_INVALID)
    names = tuple(entry_names)  # type: ignore[arg-type]
    # Key syntax, registry shape and key collisions (section 2.1), before any
    # other use of the registry. The empty trust bytes result is discarded.
    update_registry(registry_document, key, b"", names)

    _validate_content(document, home)
    _check_context(document)
    _check_local_repository(document, read_git)

    slug = document["repository"]["slug"]
    repository_id, observed_slug = _query_repository(query_repository, slug)
    observed_roots = {}
    for name, path in (
        ("canonical_root", document["canonical_root"]),
        ("git_dir", os.path.join(document["canonical_root"], ".git")),
    ):
        device, inode = _stat_pair(stat_directory, path,
                                   _PROJECT_IDENTITY_UNVERIFIED)
        observed_roots[name] = {"device": device, "inode": inode}
    document["repository_identity"] = {"host": "github.com",
                                       "repository_id": repository_id}
    document["root_identity"] = {
        name: dict(identity) for name, identity in observed_roots.items()
    }
    _validate_content(document, home)
    verify_repository_identity(document, {
        "host": "github.com",
        "repository_id": repository_id,
        "slug": observed_slug,
        **observed_roots,
    })

    try:
        user = query_user()
        probe = {"login": user["login"],  # type: ignore[index]
                 "user_id": user["user_id"]}  # type: ignore[index]
    except Exception:
        _refuse(_PROJECT_IDENTITY_UNVERIFIED)
    verify_project_github_user(probe, document["github_identity"])

    registered = _registered_trust(registry_document, registered_documents, home)
    check_identity_uniqueness([*registered.values(), document])
    filesystem_root = _stat_pair(stat_directory, os.sep,
                                 _PROJECT_UNIQUENESS_UNVERIFIED)
    new_chains = _root_chains(stat_directory, document)
    chains = {name: _root_chains(stat_directory, other)
              for name, other in registered.items()}
    chains[key] = new_chains
    require_unique_roots(chains, filesystem_root)

    migrated = (registry_document is not None and
                registry_document["legacy_migration"] is not None)
    if legacy_trust is not None and not migrated:
        _check_legacy(legacy_trust, document, new_chains, query_repository,
                      stat_directory)

    trust_bytes = (json.dumps(document, sort_keys=True, ensure_ascii=True,
                              indent=2, allow_nan=False) + "\n").encode("ascii")
    if len(trust_bytes) > MAX_TRUST_BYTES:
        _refuse(_TRUST_TOO_LARGE)
    trust_sha256 = hashlib.sha256(trust_bytes).hexdigest()
    proposed = update_registry(registry_document, key, trust_bytes, names)
    plan_digest = hashlib.sha256(_canonical_json({
        "trust_document": document,
        "trust_sha256": trust_sha256,
        "registry_document": proposed,
    })).hexdigest()
    return RegistrationPlan(document, trust_bytes, trust_sha256, proposed,
                            plan_digest)


def build_registration_plan(
    *,
    user_values: dict[str, Any],
    home: str,
    registry_document: dict[str, Any] | None,
    entry_names: list[str] | tuple[str, ...],
    registered_documents: Mapping[str, dict[str, Any]],
    legacy_trust: Mapping[str, Any] | None,
    read_git: Callable[[tuple[str, ...], dict[str, str]], object],
    query_repository: Callable[[str], object],
    query_user: Callable[[], object],
    stat_directory: Callable[[str], object],
) -> RegistrationPlan:
    """Check one ordinary registration and return its plan without writing.

    Every argument is required.

    user_values: a ``dict`` with every trust document value except
        ``repository_identity`` and ``root_identity``.
    home: the account home directory.
    registry_document: the parsed current registry, or ``None`` when absent.
    entry_names: the entry names under ``projects/``.
    registered_documents: parsed trust document per registered project key.
    legacy_trust: a mapping with the legacy ``canonical_root``,
        ``workspace_root``, ``tasks_root`` and ``repository.slug``, or ``None``
        only when no legacy file exists. It is not consulted once the registry
        records a legacy migration.
    read_git: given the full Git command (Git executable, ``-c`` option,
        ``-C`` canonical root and arguments) and the environment to use,
        returns a mapping with ``returncode`` (``int``) and ``stdout``
        (``bytes``). It runs the command as given, without a shell. The plan
        sends it the ``verify_repository`` queries of ``trust.py`` (top level,
        both Git directory queries, ``remote get-url origin``) and the
        ``remote get-url --all`` and ``--push --all`` queries of origin.
    query_repository: given a slug, returns a mapping with ``host``,
        ``repository_id`` and ``slug`` from an authenticated GitHub query.
    query_user: returns a mapping with the authenticated ``login`` and
        ``user_id``.
    stat_directory: given a path, returns a mapping with its ``device`` and
        ``inode``. It must not follow links and must raise for anything that is
        not a directory.

    Raises :class:`ProjectRegisterPlanError` carrying the fixed code of the
    first failing check. A reader that raises or returns incomplete data is
    refused with a fixed code as well.
    """
    try:
        return _plan(user_values, home, registry_document, entry_names,
                     registered_documents, legacy_trust, read_git,
                     query_repository, query_user, stat_directory)
    except (TrustError, ProjectGitHubUserError, ProjectRegistryUpdateError,
            ProjectRootUniquenessError) as exc:
        raise ProjectRegisterPlanError(exc.code) from None


__all__ = [
    "ProjectRegisterPlanError",
    "RegistrationPlan",
    "build_registration_plan",
]
