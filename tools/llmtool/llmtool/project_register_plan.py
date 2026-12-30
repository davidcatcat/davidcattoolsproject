"""Read-only plan for ``llmtool project register --plan`` (A13 CLI contract 4.1).

``build_register_plan`` composes checks that already exist and writes nothing:
it takes no lock, creates no file and starts no Git or ``gh`` write.  The
order is fail closed; the first refusal ends the plan and carries one fixed
code and no value.  No GitHub permission probe is run, and a probe function
supplied by a caller is ignored.

1. the project key (``project_key.check_key``) and its ASCII case-folded
   collision check against every registered key and every ``projects/``
   entry name, orphans included;
2. the explicit config file: strict JSON, exact field set, never inside the
   target repository or its workspace; the declaration fields
   ``data_class`` and ``allowed_providers`` are optional but come both or
   neither (with neither the document is undeclared, as before);
3. the registry and every registered project, read only through
   ``project_files_read``;
4. the project trust schema validator on the proposed document, built by
   ``project_registration_draft``, then the read-only Git ref-format check of
   ``target_branch`` (the validator checks the pattern only); root identity
   (device and inode pairs) comes from
   ``project_root_stat.observe_root_identity`` and the repository identity
   from a fresh GitHub observation;
5. uniqueness against every registered project (registered roots are
   validated first; roots are compared by string and by device and inode
   along each root's ancestors; an unverifiable registered root refuses),
   then the legacy separation
   checks (``legacy_operation_separation`` and ``project_legacy_separation``,
   then the device and inode comparison of each legacy root with every
   proposed and registered root) with legacy inputs from ``trust.load_trust``
   of the legacy file;
6. the mutation preflight (``project_mutation_preflight``), which applies the
   exact fetch and push origin check of ``origin_url_check``.

Every reader that starts a process or reaches the network is a keyword
argument, so a caller (or test) supplies a fake instead of replacing the state
of a shared module such as ``trust.subprocess``.  This module never assigns to
another module's attributes.

Plan digest serialization (the contract leaves it open): SHA-256 over the
compact, key-sorted JSON of the command name, the project key, the SHA-256 of
the config bytes, the proposed trust document, the SHA-256 of the registry
bytes (``null`` when absent) and every observed value the checks used: the
repository and root identity, each device and inode pair read, the Git and
origin URL output, the fresh repository observation, the authenticated user,
the registered trust digests, and the legacy file digest and identity (or that
the legacy file is absent or migrated).  No permission probe result is bound.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import errno
import hashlib
import json
import os
import stat
import subprocess

from . import project_files_read, project_observers, trust
from .github_permission_summary import PERMISSION_REFUSAL_CODES
from .legacy_operation_separation import (
    RegisteredProjectData,
    check_legacy_operation_separation,
)
from .project_checks import PROJECT_CHECKS_REFUSAL_CODES
from .project_files_read import READER_REFUSAL_CODES
from .project_identity import check_identity_uniqueness
from .project_key import (
    PROJECT_KEY_COLLISION,
    PROJECT_KEY_INVALID,
    PROJECT_REGISTRY_INVALID,
    check_key,
    check_key_collision,
)
from .project_legacy_separation import (
    ProjectRoots,
    RepositoryIdentity,
    check_legacy_separation,
)
from .project_mutation_preflight import verify_project_mutation_preflight
from .project_paths import registry_paths
from .project_registration_draft import build_registration_draft
from .project_root_stat import ProjectRootStatError, observe_root_identity
from .project_selection import check_project_selection
from .project_trust_schema import validate_project_trust
from .trust import TRUST_REFUSAL_CODES, TrustError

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
    "data_class",
    "allowed_providers",
})

# The optional project declaration: both fields or neither.  With neither the
# trust document is the undeclared one; the values themselves are checked by
# ``validate_project_trust`` like every other value of the document.
DECLARATION_FIELDS = frozenset({"data_class", "allowed_providers"})

_GITHUB_HOST = "github.com"
_COMMAND = "project register"
_TRUST_SCHEMA_INVALID = "TRUST_SCHEMA_INVALID"
_TRUST_ANCESTOR_INVALID = "TRUST_ANCESTOR_INVALID"
_LEGACY_MIGRATION_REQUIRED = "PROJECT_LEGACY_MIGRATION_REQUIRED"
_DEFAULT_GIT = "/usr/bin/git"
_REF_FORMAT_TIMEOUT = 10
_ROOT_NOT_CHECKOUT_REASON = (
    "the folder in canonical_root is not the main folder of a Git checkout "
    "because it holds no .git folder of its own")

REGISTER_PLAN_REFUSAL_CODES = frozenset({
    PLAN_CONFIG_INVALID,
    PROJECT_SELECTION_REQUIRED,
    PROJECT_KEY_INVALID,
    PROJECT_KEY_COLLISION,
    PROJECT_REGISTRY_MISSING,
    PROJECT_REGISTRY_INVALID,
    "PROJECT_INPUT_REQUIRED",
    PROJECT_IDENTITY_UNVERIFIED,
    PROJECT_IDENTITY_COLLISION,
    PROJECT_UNIQUENESS_UNVERIFIED,
    _LEGACY_MIGRATION_REQUIRED,
    "PROJECT_ROOT_STALE",
    "PROJECT_IDENTITY_STALE",
    "PROJECT_GITHUB_IDENTITY_MISMATCH",
}) | (
    TRUST_REFUSAL_CODES
    | READER_REFUSAL_CODES
    | PERMISSION_REFUSAL_CODES
    | PROJECT_CHECKS_REFUSAL_CODES
)


class RegisterPlanError(TrustError):
    """Sanitized plan refusal: a fixed ``code`` and optional fixed reason."""

    def __init__(self, code, reason=None):
        super().__init__(code)
        self.reason = reason


@dataclass(frozen=True)
class RegisterPlan:
    """The proposed trust document, its digest and the text to print."""

    project_id: str
    document: dict
    plan_digest: str
    text: str


def _config_invalid(reason):
    return RegisterPlanError(PLAN_CONFIG_INVALID, reason)


# Fields llmtool observes itself; naming one of these is safe, while any
# other unknown field name is never shown.
_OBSERVED_CONFIG_FIELDS = (
    "project_id", "schema_version", "repository_identity", "root_identity")


def _read_config_bytes(path):
    """Return the config file bytes, refusing anything but a plain own file."""
    if type(path) is not str or not path or "\x00" in path:
        raise _config_invalid("the config file path is invalid")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
             getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise _config_invalid("the config file does not exist") from None
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.EISDIR):
            raise _config_invalid(
                "the config file is not a regular file") from None
        raise _config_invalid("the config file cannot be opened") from None
    except ValueError:
        raise _config_invalid("the config file path is invalid") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _config_invalid("the config file is not a regular file")
        if info.st_uid != os.geteuid():
            raise _config_invalid("the config file belongs to another user")
        if stat.S_IMODE(info.st_mode) & 0o022:
            raise _config_invalid(
                "the config file may be written to by group or others")
        if info.st_size < 1:
            raise _config_invalid("the config file is empty")
        if info.st_size > trust.MAX_TRUST_BYTES:
            raise _config_invalid("the config file is too large")
        raw = os.read(fd, trust.MAX_TRUST_BYTES + 1)
    except OSError:
        raise _config_invalid("the config file cannot be read") from None
    finally:
        os.close(fd)
    if len(raw) != info.st_size:
        raise _config_invalid("the config file changed while it was read")
    return raw


def _parse_config(raw):
    """Parse strict JSON and require an object of known fields only."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raise _config_invalid("the config file is not strict JSON")
    try:
        text = raw.decode("utf-8")
        trust._check_json_nesting(text)
        value = json.loads(text, object_pairs_hook=trust._pairs,
                           parse_constant=trust._constant)
    except (UnicodeError, ValueError, RecursionError):
        raise _config_invalid("the config file is not strict JSON") from None
    if type(value) is not dict:
        raise _config_invalid("the config file is not strict JSON")
    unknown = set(value) - CONFIG_FIELDS
    if unknown:
        # Unknown fields, including any that would carry a secret value or a
        # consent, are refused here and never read.  Only an observed field
        # name may be shown; any other name stays hidden.
        if unknown - set(_OBSERVED_CONFIG_FIELDS):
            raise _config_invalid("the config file has an unknown field")
        names = [name for name in _OBSERVED_CONFIG_FIELDS if name in unknown]
        if len(names) == 1:
            reason = ("the field " + names[0] +
                      " is set by llmtool and cannot be supplied")
        else:
            reason = ("the fields " + ", ".join(names) +
                      " are set by llmtool and cannot be supplied")
        raise _config_invalid(reason)
    if len(DECLARATION_FIELDS & set(value)) == 1:
        # Half a declaration is neither declared nor undeclared.
        raise _config_invalid(
            "the config file must give both data_class and allowed_providers "
            "or neither")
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


def _git_check_ref_format(branch, project):
    """Default ref-format reader: read-only ``git check-ref-format --branch``.

    Returns ``True`` only when Git exits 0 and prints the branch unchanged.
    The query needs no repository and writes nothing.  Any failure, a missing
    Git or an unexpected output is ``False``.  The Git program is the
    project's ``tools["git"]`` (default ``/usr/bin/git``) and the child
    environment is the isolated one of the observers.
    """
    try:
        configured = project["tools"]["git"]
    except Exception:
        return False
    executable = _DEFAULT_GIT if configured is None else configured
    if (type(executable) is not str or not os.path.isabs(executable) or
            type(branch) is not str):
        return False
    try:
        result = subprocess.run(
            [executable, "-c", "core.hooksPath=/dev/null",
             "check-ref-format", "--branch", branch],
            env=project_observers._git_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_REF_FORMAT_TIMEOUT,
            shell=False,
            check=False,
        )
        return (result.returncode == 0 and
                result.stdout.decode("utf-8") == branch + "\n")
    except Exception:
        return False


def _refuse_target_branch():
    error = TrustError(_TRUST_SCHEMA_INVALID)
    error.reason = "the value of field target_branch was refused"
    raise error


def _check_ref_format(reader, document, observed):
    """Refuse a ``target_branch`` that Git's ref-format rules do not accept.

    ``validate_project_trust`` checks only the character pattern (the design
    section 4.2 rule also requires ``git check-ref-format --branch``), so the
    ref-format rule runs here through an injectable reader.
    """
    branch = document["target_branch"]
    try:
        accepted = reader(branch, document)
    except Exception:
        _refuse_target_branch()
    if accepted is not True:
        _refuse_target_branch()
    observed["ref_format_accepted"] = branch


def _plain(value):
    """Return ``value`` as plain JSON data for the digest (no objects)."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if value is None or type(value) in (str, int, bool):
        return value
    return {"unserializable": type(value).__name__}


def _recording_stat(stat_identity, record):
    """Wrap ``stat_identity`` so each observed (device, inode) pair is kept."""
    def observe(path):
        pair = stat_identity(path)
        record[path] = _plain(pair)
        return pair
    return observe


def _recording_readers(readers, document, observed):
    """Return preflight readers that keep every value they observed.

    The wrappers pass results and exceptions through unchanged; they only
    record, so the preflight applies its checks to exactly what was observed.
    """
    git = readers.make_git_reader(document)
    origin_urls = readers.make_origin_urls_reader(document)
    repository = readers.make_repository_reader(document)
    github_user = readers.make_github_user_reader(document)
    record = observed.setdefault("preflight", {"git": {}})

    def git_reader(*args):
        value = git(*args)
        record["git"][" ".join(str(item) for item in args)] = _plain(value)
        return value

    def origin_urls_reader():
        value = origin_urls()
        record["origin_urls"] = _plain(value)
        return value

    def repository_reader(slug):
        value = repository(slug)
        record["repository"] = _plain(value)
        return value

    def github_user_reader():
        value = github_user()
        record["github_user"] = _plain(value)
        return value

    return git_reader, origin_urls_reader, repository_reader, github_user_reader


def _config_outside_roots(config_path, document):
    """Refuse a config file inside the target repository or its workspace."""
    try:
        real = os.path.realpath(config_path)
        for name in ("canonical_root", "workspace_root"):
            root = document[name]
            if real == root or trust._strict_child(real, root):
                raise _config_invalid(
                    "the config file lies inside a folder of the project")
    except (OSError, ValueError, TypeError):
        raise _config_invalid(
            "the config file location could not be checked") from None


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
            trust._check_directory(fd, uid, _TRUST_ANCESTOR_INVALID,
                                   private=index >= first_private)
        return tuple(os.listdir(fd))
    except TrustError:
        raise
    except (OSError, ValueError, TypeError, NotImplementedError):
        raise TrustError(_TRUST_ANCESTOR_INVALID) from None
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


def _check_legacy_identity_separation(legacy_roots, document, registered,
                                      stat_identity):
    """Refuse a legacy root that shares a device and inode with another root.

    Each legacy root is compared, along its ancestors, with every root of the
    proposed project and of every registered project, because a mount or bind
    path can name one directory under a different string.  A root that cannot
    be observed refuses ``PROJECT_UNIQUENESS_UNVERIFIED``.
    """
    legacy_chains = [
        _identity_chain(path, stat_identity)
        for path in (legacy_roots.canonical_root, legacy_roots.workspace_root,
                     legacy_roots.tasks_root)
    ]
    others = [document[name] for name in
              ("canonical_root", "workspace_root", "tasks_root")]
    for data in registered.values():
        others.extend((data.roots.canonical_root, data.roots.workspace_root,
                       data.roots.tasks_root))
    for path in others:
        chain = _identity_chain(path, stat_identity)
        for legacy_chain in legacy_chains:
            if _identity_related(legacy_chain, chain):
                raise TrustError(_LEGACY_MIGRATION_REQUIRED)


def _legacy_file_digest(legacy):
    digest = getattr(legacy, "sha256", None)
    if (type(digest) is not str or len(digest) != 64 or
            any(char not in "0123456789abcdef" for char in digest)):
        raise _unverified_uniqueness()
    return digest


def _legacy_checks(home, document, marker_set, registered, digests,
                   readers, load_legacy, verify_legacy_repository,
                   stat_identity, observed):
    """Run the legacy separation checks while a legacy file is unmigrated.

    The checks compare roots by string and by device and inode.  What they
    observed (the legacy file digest and the fresh legacy repository identity)
    is kept in ``observed`` for the plan digest.
    """
    if marker_set:
        observed["legacy"] = "migrated"
        return
    try:
        legacy = load_legacy(home)
    except TrustError as error:
        if error.code == TRUST_MISSING:
            observed["legacy"] = "absent"
            return  # No legacy file: nothing to separate from.
        raise
    verify_legacy_repository(legacy)
    legacy_sha256 = _legacy_file_digest(legacy)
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
    # The string checks above do not see a mount or bind alias.
    _check_legacy_identity_separation(
        legacy_roots, document, registered, stat_identity)
    observed["legacy"] = {
        "file_sha256": legacy_sha256,
        "repository_identity": {
            "host": legacy_identity.host,
            "repository_id": legacy_identity.repository_id,
            "slug": legacy_identity.slug,
        },
    }


def _digest(key, config_raw, document, registry_sha256, observed):
    payload = {
        "command": _COMMAND,
        "project_key": key,
        "config_sha256": hashlib.sha256(config_raw).hexdigest(),
        "trust_file": document,
        "registry_sha256": registry_sha256,
        "observed": observed,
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
                        stat_identity=None, check_ref_format=None):
    """Return the registration plan, or raise the first fixed refusal.

    ``readers`` supplies ``make_git_reader``, ``make_origin_urls_reader``,
    ``make_repository_reader`` and ``make_github_user_reader`` (default:
    ``project_observers``).  ``load_legacy(home)`` and
    ``verify_legacy_repository(legacy)`` default to ``trust.load_trust`` and
    ``trust.verify_repository``.  ``permission_probes`` is accepted for caller
    compatibility and ignored: no probe function is called.
    ``list_project_entries(home)`` returns the entry names under the registry
    ``projects`` directory
    and ``stat_identity(path)`` returns a (device, inode) pair; both default
    to read-only observers in this module.  ``check_ref_format(branch,
    project)`` returns ``True`` when Git accepts ``branch`` as a branch name
    (default: read-only ``git check-ref-format --branch``).  Nothing is
    written.

    Every value the checks observe (repository identity, root identity, the
    Git and origin URL output, the authenticated user, each device and inode
    pair, the legacy file digest and identity and the registered trust digests)
    is bound into the plan digest.
    """
    list_project_entries = (_list_project_entries
                            if list_project_entries is None
                            else list_project_entries)
    observed = {"stat": {}}
    stat_identity = _recording_stat(
        _stat_identity if stat_identity is None else stat_identity,
        observed["stat"])
    check_ref_format = (_git_check_ref_format if check_ref_format is None
                        else check_ref_format)
    readers = project_observers if readers is None else readers
    load_legacy = trust.load_trust if load_legacy is None else load_legacy
    verify_legacy_repository = (trust.verify_repository
                                if verify_legacy_repository is None
                                else verify_legacy_repository)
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
    # The validator checks the branch pattern only; Git's ref-format rule
    # (design section 4.2) is applied here, before any observation.
    _check_ref_format(check_ref_format, provisional, observed)

    try:
        root_identity = observe_root_identity(provisional["canonical_root"])
    except ProjectRootStatError as error:
        if error.code != PROJECT_IDENTITY_UNVERIFIED:
            raise
        error.reason = _ROOT_NOT_CHECKOUT_REASON
        raise
    repository_identity = _observed_repository_identity(
        readers.make_repository_reader(provisional),
        provisional["repository"]["slug"],
    )
    observed["repository_identity"] = _plain(repository_identity)
    observed["root_identity"] = _plain(root_identity)
    document = _draft(key, config, repository_identity, root_identity)
    validate_project_trust(document, home=home)

    # 5. Uniqueness, then legacy separation.
    registered, digests = _registered_projects(home, registry, files)
    observed["registered_trust_sha256"] = _plain(digests)
    _check_uniqueness(document, registered, stat_identity)
    _legacy_checks(
        home, document, registry["legacy_migration"] is not None,
        registered, digests, readers, load_legacy, verify_legacy_repository,
        stat_identity, observed)

    # 6. Mutation preflight: repository checks, exact origin URLs, device and
    # inode, fresh repository identity and the authenticated GitHub user.  The
    # readers are wrapped only to keep what they observed for the digest.
    (git_reader, origin_urls_reader, repository_reader,
     github_user_reader) = _recording_readers(readers, document, observed)
    verify_project_mutation_preflight(
        document,
        git_reader=git_reader,
        origin_urls_reader=origin_urls_reader,
        repository_reader=repository_reader,
        github_user_reader=github_user_reader,
    )

    digest = _digest(key, config_raw, document, registry_sha256, observed)
    return RegisterPlan(
        project_id=key,
        document=document,
        plan_digest=digest,
        text=_render(key, document, registry_read is not None, digest),
    )


__all__ = [
    "CONFIG_FIELDS",
    "DECLARATION_FIELDS",
    "PLAN_CONFIG_INVALID",
    "REGISTER_PLAN_REFUSAL_CODES",
    "RegisterPlan",
    "RegisterPlanError",
    "build_register_plan",
]
