"""Read-only plan for ``llmtool project register --plan`` (A13 CLI contract 4.1).

``build_register_plan`` composes checks that already exist and writes nothing:
it takes no lock, creates no file and starts no Git or ``gh`` write.  The
order is fail closed; the first refusal ends the plan and carries one fixed
code (and, for a permission refusal, the fixed probe name) and no value.

1. the project key (``project_key.check_key``) and its ASCII case-folded
   collision check against every registered key and every ``projects/``
   entry name, orphans included;
2. the explicit config file: strict JSON, exact field set, never inside the
   target repository or its workspace;
3. the registry and every registered project, read only through
   ``project_files_read``;
4. the project trust schema validator on the proposed document, built by
   ``project_registration_draft``; root identity (device and inode pairs) comes
   from ``project_root_stat.observe_root_identity`` and the repository identity
   from a fresh GitHub observation;
5. uniqueness against every registered project (registered roots are
   validated first; roots are compared by string and by device and inode
   along each root's ancestors; an unverifiable registered root refuses),
   then the legacy separation
   checks (``legacy_operation_separation`` and ``project_legacy_separation``)
   with legacy inputs from ``trust.load_trust`` of the legacy file;
6. the mutation preflight (``project_mutation_preflight``), which applies the
   exact fetch and push origin check of ``origin_url_check``;
7. the GitHub permission probes joined by ``github_permission_summary``.  No
   real probe exists yet, so every probe not supplied is reported as
   ``GITHUB_PERMISSIONS_UNVERIFIABLE`` and the plan fails closed naming it.

Every reader that starts a process or reaches the network is a keyword
argument, so a caller (or test) supplies a fake instead of replacing the state
of a shared module such as ``trust.subprocess``.  This module never assigns to
another module's attributes.

Plan digest serialization (the contract leaves it open): SHA-256 over the
compact, key-sorted JSON of the command name, the project key, the SHA-256 of
the config bytes, the proposed trust document and the SHA-256 of the registry
bytes (``null`` when absent).
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import stat

from . import project_files_read, project_observers, trust
from .github_permission_summary import (
    PERMISSION_REFUSAL_CODES,
    REQUIRED_PROBES,
    summarize_github_permissions,
)
from .legacy_operation_separation import (
    RegisteredProjectData,
    check_legacy_operation_separation,
)
from .project_github_permissions import GITHUB_PERMISSIONS_UNVERIFIABLE, PASS
from .project_identity import check_identity_uniqueness
from .project_key import check_key, check_key_collision
from .project_legacy_separation import (
    ProjectRoots,
    RepositoryIdentity,
    check_legacy_separation,
)
from .project_mutation_preflight import verify_project_mutation_preflight
from .project_paths import registry_paths
from .project_registration_draft import build_registration_draft
from .project_root_stat import observe_root_identity
from .project_selection import check_project_selection
from .project_trust_schema import validate_project_trust
from .trust import TrustError

PLAN_CONFIG_INVALID = "PLAN_CONFIG_INVALID"
PROJECT_SELECTION_REQUIRED = "PROJECT_SELECTION_REQUIRED"
PROJECT_REGISTRY_MISSING = "PROJECT_REGISTRY_MISSING"
PROJECT_IDENTITY_UNVERIFIED = "PROJECT_IDENTITY_UNVERIFIED"
PROJECT_UNIQUENESS_UNVERIFIED = "PROJECT_UNIQUENESS_UNVERIFIED"
PROJECT_IDENTITY_COLLISION = "PROJECT_IDENTITY_COLLISION"
TRUST_MISSING = "TRUST_MISSING"

# The only fields a config file may supply (contract 4.1, "Plan and apply").
# Repository and root identity are observed, never supplied.
CONFIG_FIELDS = frozenset({
    "canonical_root",
    "workspace_root",
    "tasks_root",
    "repository",
    "target_branch",
    "github_identity",
    "permissions",
    "ci_trust",
    "checks",
    "tools",
})

# No permission probe is implemented yet; each required probe is therefore
# reported as unverifiable unless the caller supplies it.
DEFAULT_PERMISSION_PROBES = {}

_GITHUB_HOST = "github.com"
_COMMAND = "project register"


class RegisterPlanError(TrustError):
    """Sanitized plan refusal: a fixed ``code`` and, optionally, a probe name."""

    def __init__(self, code, probe=None):
        super().__init__(code)
        self.probe = probe


@dataclass(frozen=True)
class RegisterPlan:
    """The proposed trust document, its digest and the text to print."""

    project_id: str
    document: dict
    plan_digest: str
    text: str


def _config_invalid():
    return RegisterPlanError(PLAN_CONFIG_INVALID)


def _read_config_bytes(path):
    """Return the config file bytes, refusing anything but a plain own file."""
    if type(path) is not str or not path or "\x00" in path:
        raise _config_invalid()
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
             getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(path, flags)
    except (OSError, ValueError):
        raise _config_invalid() from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
                stat.S_IMODE(info.st_mode) & 0o022 or
                not 1 <= info.st_size <= trust.MAX_TRUST_BYTES):
            raise _config_invalid()
        raw = os.read(fd, trust.MAX_TRUST_BYTES + 1)
    except OSError:
        raise _config_invalid() from None
    finally:
        os.close(fd)
    if len(raw) != info.st_size:
        raise _config_invalid()
    return raw


def _parse_config(raw):
    """Parse strict JSON and require an object of known fields only."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raise _config_invalid()
    try:
        text = raw.decode("utf-8")
        trust._check_json_nesting(text)
        value = json.loads(text, object_pairs_hook=trust._pairs,
                           parse_constant=trust._constant)
    except (UnicodeError, ValueError, RecursionError):
        raise _config_invalid() from None
    if type(value) is not dict or not set(value) <= CONFIG_FIELDS:
        # Unknown fields, including any that would carry a secret value or a
        # consent, are refused here and never read.
        raise _config_invalid()
    return value


def _draft(key, config, repository_identity, root_identity):
    fields = {name: config[name] for name in CONFIG_FIELDS if name in config}
    return build_registration_draft(
        schema_version=1,
        project_id=key,
        repository_identity=repository_identity,
        root_identity=root_identity,
        **fields,
    )


def _provisional_identities():
    # Placeholders that satisfy the shape check only; they are replaced by the
    # observed values before any check that depends on them.
    return (
        {"host": _GITHUB_HOST, "repository_id": 1},
        {"canonical_root": {"device": 0, "inode": 0},
         "git_dir": {"device": 0, "inode": 0}},
    )


def _config_outside_roots(config_path, document):
    """Refuse a config file inside the target repository or its workspace."""
    try:
        real = os.path.realpath(config_path)
        for name in ("canonical_root", "workspace_root"):
            root = document[name]
            if real == root or trust._strict_child(real, root):
                raise _config_invalid()
    except (OSError, ValueError, TypeError):
        raise _config_invalid() from None


def _observed_repository_identity(reader, slug):
    try:
        observation = reader(slug)
        host = observation["host"]
        repository_id = observation["repository_id"]
    except Exception:
        raise TrustError(PROJECT_IDENTITY_UNVERIFIED) from None
    if (host != _GITHUB_HOST or type(repository_id) is not int or
            type(host) is not str or repository_id < 1):
        raise TrustError(PROJECT_IDENTITY_UNVERIFIED)
    return {"host": host, "repository_id": repository_id}


def _unverified_uniqueness():
    return TrustError(PROJECT_UNIQUENESS_UNVERIFIED)


def _list_project_entries(home):
    """Return every entry name under the registry ``projects`` directory.

    Orphans and stray files are included, because the key collision rule
    (N2) folds ASCII case against every entry.  The walk is the reader walk of
    ``project_files_read``: no symlink is followed, ``llmtool`` and
    ``projects`` must be owner-only directories and a directory inside a
    worktree is refused.  Nothing is written.
    """
    files = project_files_read
    if not files.projects_directory_has_entries(home):
        return ()
    path = registry_paths(home, "a")[3].parent.parent
    parts = [part for part in path.parts if part not in ("", "/")]
    first_private = len(parts) - 2
    uid = os.geteuid()
    open_fds = []
    try:
        fd = os.open("/", files._FLAGS_DIR)
        open_fds.append(fd)
        for index, part in enumerate(parts):
            fd = os.open(part, files._FLAGS_DIR, dir_fd=fd)
            open_fds.append(fd)
            trust._check_directory(fd, uid, "TRUST_ANCESTOR_INVALID",
                                   private=index >= first_private)
        return tuple(os.listdir(fd))
    except TrustError:
        raise
    except (OSError, ValueError, TypeError, NotImplementedError):
        raise TrustError("TRUST_ANCESTOR_INVALID") from None
    finally:
        for item in reversed(open_fds):
            try:
                os.close(item)
            except OSError:
                pass


def _registered_projects(home, registry, files):
    """Return ``{key: (RegisteredProjectData, flat identity mapping)}``."""
    registered = {}
    uid = os.geteuid()
    digests = {key: entry["trust_sha256"]
               for key, entry in registry["projects"].items()}
    for key in digests:
        read = files.read_project_trust(home, key)
        if read is None:
            raise _unverified_uniqueness()
        try:
            document = json.loads(
                read.raw.decode("utf-8"), object_pairs_hook=trust._pairs,
                parse_constant=trust._constant)
            check_project_selection(key, digests, read.raw,
                                    document["project_id"])
            # The registered roots must still be verifiable directories of
            # this user (N27); an unverifiable registered root refuses.
            trust._validate_roots(document, uid, home)
            host = document["repository_identity"]["host"]
            repository_id = document["repository_identity"]["repository_id"]
            slug = document["repository"]["slug"]
            roots = ProjectRoots(document["canonical_root"],
                                 document["workspace_root"],
                                 document["tasks_root"])
        except (TrustError, UnicodeError, ValueError, RecursionError,
                KeyError, TypeError, AttributeError):
            raise _unverified_uniqueness() from None
        registered[key] = RegisteredProjectData(
            trust_bytes=read.raw,
            project_id=key,
            identity=RepositoryIdentity(
                repository_id=repository_id, slug=slug, host=host),
            roots=roots,
        )
    return registered, digests


def _stat_identity(path):
    """Return the (device, inode) pair of ``path``; refuse when unverifiable."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        raise _unverified_uniqueness() from None
    return (info.st_dev, info.st_ino)


def _identity_chain(path, stat_identity):
    """Return the (device, inode) pairs of ``/`` down to ``path`` itself."""
    if type(path) is not str or not os.path.isabs(path):
        raise _unverified_uniqueness()
    chain = [stat_identity("/")]
    current = ""
    for part in path.split("/"):
        if part:
            current += "/" + part
            chain.append(stat_identity(current))
    return chain


def _identity_related(left, right):
    """Whether two chains name the same directory or one contains the other."""
    return (left[-1] == right[-1] or left[-1] in right[:-1] or
            right[-1] in left[:-1])


def _check_uniqueness(document, registered, stat_identity):
    """Refuse a repository ID, slug or root shared with a registered project.

    Roots are compared by string and then by device and inode along each
    root's ancestors, because two spellings (a mount or bind alias) can name
    one directory.  A root that cannot be observed refuses as unverified.
    """
    new_flat = {"host": document["repository_identity"]["host"],
                "repository_id": document["repository_identity"]["repository_id"],
                "slug": document["repository"]["slug"]}
    flat = [{"host": data.identity.host,
             "repository_id": data.identity.repository_id,
             "slug": data.identity.slug} for data in registered.values()]
    check_identity_uniqueness(flat + [new_flat])
    new_roots = (document["canonical_root"], document["workspace_root"])
    for data in registered.values():
        other = (data.roots.canonical_root, data.roots.workspace_root)
        try:
            for left in new_roots:
                for right in other:
                    if trust._overlap(left, right):
                        raise TrustError(PROJECT_IDENTITY_COLLISION)
        except (TypeError, ValueError):
            raise _unverified_uniqueness() from None
    new_chains = [_identity_chain(root, stat_identity) for root in new_roots]
    for data in registered.values():
        for right in (data.roots.canonical_root, data.roots.workspace_root):
            other_chain = _identity_chain(right, stat_identity)
            for left_chain in new_chains:
                if _identity_related(left_chain, other_chain):
                    raise TrustError(PROJECT_IDENTITY_COLLISION)


def _legacy_checks(home, document, marker_set, registered, digests,
                   readers, load_legacy, verify_legacy_repository):
    """Run the legacy separation checks while a legacy file is unmigrated."""
    if marker_set:
        return
    try:
        legacy = load_legacy(home)
    except TrustError as error:
        if error.code == TRUST_MISSING:
            return  # No legacy file: nothing to separate from.
        raise
    verify_legacy_repository(legacy)
    legacy_slug = legacy.repository["slug"]
    legacy_project = {"canonical_root": legacy.canonical_root,
                      "tools": legacy.tools}
    reader = readers.make_repository_reader(legacy_project)
    try:
        observation = reader(legacy_slug)
        observed_slug = observation["slug"]
        legacy_identity = RepositoryIdentity(
            repository_id=observation["repository_id"],
            slug=observed_slug,
            host=observation["host"],
        )
        slug_matches = observed_slug.lower() == legacy_slug.lower()
    except Exception:
        raise TrustError(PROJECT_IDENTITY_UNVERIFIED) from None
    if not slug_matches:
        raise TrustError(PROJECT_IDENTITY_UNVERIFIED)
    legacy_roots = ProjectRoots(legacy.canonical_root, legacy.workspace_root,
                                legacy.tasks_root)
    check_legacy_operation_separation(
        legacy_identity, legacy_roots, digests, registered)
    check_legacy_separation(
        legacy_identity,
        legacy_roots,
        RepositoryIdentity(
            repository_id=document["repository_identity"]["repository_id"],
            slug=document["repository"]["slug"],
            host=document["repository_identity"]["host"],
        ),
        ProjectRoots(document["canonical_root"], document["workspace_root"],
                     document["tasks_root"]),
        migration_marker_set=False,
    )


def _probe_results(probes, project):
    results = {}
    for name in REQUIRED_PROBES:
        probe = probes.get(name)
        if probe is None:
            results[name] = GITHUB_PERMISSIONS_UNVERIFIABLE
            continue
        try:
            results[name] = probe(project)
        except Exception:
            results[name] = GITHUB_PERMISSIONS_UNVERIFIABLE
    return results


def _failing_probe(results, verdict):
    """Name the probe that decided ``verdict`` (the first one, in fixed order)."""
    accepted = PERMISSION_REFUSAL_CODES | {PASS}
    for name in REQUIRED_PROBES:
        value = results[name]
        valid = type(value) is str and value in accepted
        if verdict == GITHUB_PERMISSIONS_UNVERIFIABLE:
            if not valid or value == GITHUB_PERMISSIONS_UNVERIFIABLE:
                return name
        elif valid and value == verdict:
            return name
    return None


def _check_permissions(probes, project):
    results = _probe_results(probes, project)
    verdict = summarize_github_permissions(results)
    if verdict != PASS:
        raise RegisterPlanError(verdict, _failing_probe(results, verdict))


def _digest(key, config_raw, document, registry_sha256):
    payload = {
        "command": _COMMAND,
        "project_key": key,
        "config_sha256": hashlib.sha256(config_raw).hexdigest(),
        "trust_file": document,
        "registry_sha256": registry_sha256,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                         separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _render(key, document, registry_exists, digest):
    lines = [
        "project register plan",
        "project_id=" + key,
        "registry=" + ("update" if registry_exists else "create"),
        "write=projects/" + key + "/trust.json",
        "write=registry.json",
        "trust_file=" + json.dumps(document, sort_keys=True,
                                   separators=(",", ":")),
        "plan_digest=" + digest,
    ]
    return "\n".join(lines)


def build_register_plan(key, config_path, *, home, readers=None,
                        load_legacy=None, verify_legacy_repository=None,
                        permission_probes=None, list_project_entries=None,
                        stat_identity=None):
    """Return the registration plan, or raise the first fixed refusal.

    ``readers`` supplies ``make_git_reader``, ``make_origin_urls_reader``,
    ``make_repository_reader`` and ``make_github_user_reader`` (default:
    ``project_observers``).  ``load_legacy(home)`` and
    ``verify_legacy_repository(legacy)`` default to ``trust.load_trust`` and
    ``trust.verify_repository``.  ``permission_probes`` maps a probe name to a
    function of the proposed project mapping returning ``PASS`` or a refusal
    code (default: none, so the plan fails closed).  ``list_project_entries(
    home)`` returns the entry names under the registry ``projects`` directory
    and ``stat_identity(path)`` returns a (device, inode) pair; both default
    to read-only observers in this module.  Nothing is written.
    """
    list_project_entries = (_list_project_entries
                            if list_project_entries is None
                            else list_project_entries)
    stat_identity = _stat_identity if stat_identity is None else stat_identity
    readers = project_observers if readers is None else readers
    load_legacy = trust.load_trust if load_legacy is None else load_legacy
    verify_legacy_repository = (trust.verify_repository
                                if verify_legacy_repository is None
                                else verify_legacy_repository)
    probes = (DEFAULT_PERMISSION_PROBES if permission_probes is None
              else permission_probes)
    files = project_files_read

    # 1. Key. No default and no inference (contract 3.3).
    if key is None:
        raise TrustError(PROJECT_SELECTION_REQUIRED)
    check_key(key)

    # 2. Explicit config, read once.
    config_raw = _read_config_bytes(config_path)
    config = _parse_config(config_raw)

    # 3. Registry state and key collision, read-only.
    registry_read = files.read_registry(home)
    if registry_read is None:
        if files.projects_directory_has_entries(home):
            raise TrustError(PROJECT_REGISTRY_MISSING)
        registry = {"schema_version": 1, "projects": {},
                    "legacy_migration": None}
        registry_sha256 = None
    else:
        registry = registry_read.document
        registry_sha256 = registry_read.sha256
    # Every ``projects/`` entry name, orphans included, is folded against the
    # key (N2).  Names come from the reader walk, never from a path join.
    check_key_collision(
        key,
        registered_keys=tuple(registry["projects"]),
        entry_names=tuple(list_project_entries(home)),
    )

    # 4. Shape and file checks on the proposed document, then identity.
    repository_identity, root_identity = _provisional_identities()
    provisional = _draft(key, config, repository_identity, root_identity)
    validate_project_trust(provisional, home=home)
    _config_outside_roots(config_path, provisional)

    root_identity = observe_root_identity(provisional["canonical_root"])
    repository_identity = _observed_repository_identity(
        readers.make_repository_reader(provisional),
        provisional["repository"]["slug"],
    )
    document = _draft(key, config, repository_identity, root_identity)
    validate_project_trust(document, home=home)

    # 5. Uniqueness, then legacy separation.
    registered, digests = _registered_projects(home, registry, files)
    _check_uniqueness(document, registered, stat_identity)
    _legacy_checks(
        home, document, registry["legacy_migration"] is not None,
        registered, digests, readers, load_legacy, verify_legacy_repository)

    # 6. Mutation preflight: repository checks, exact origin URLs, device and
    # inode, fresh repository identity and the authenticated GitHub user.
    verify_project_mutation_preflight(
        document,
        git_reader=readers.make_git_reader(document),
        origin_urls_reader=readers.make_origin_urls_reader(document),
        repository_reader=readers.make_repository_reader(document),
        github_user_reader=readers.make_github_user_reader(document),
    )

    # 7. Permission probes; a probe that does not exist fails closed.
    _check_permissions(probes, document)

    digest = _digest(key, config_raw, document, registry_sha256)
    return RegisterPlan(
        project_id=key,
        document=document,
        plan_digest=digest,
        text=_render(key, document, registry_read is not None, digest),
    )


__all__ = [
    "CONFIG_FIELDS",
    "DEFAULT_PERMISSION_PROBES",
    "PLAN_CONFIG_INVALID",
    "RegisterPlan",
    "RegisterPlanError",
    "build_register_plan",
]
