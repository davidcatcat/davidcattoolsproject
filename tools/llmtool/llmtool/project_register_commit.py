"""Commit a confirmed project registration plan (A13.1 design 2.3, 2.4 step 5).

``commit_register_plan`` takes a ``RegisterPlan`` built by
``project_register_plan.build_register_plan`` and the plan digest the caller
confirmed, repeats the checks while holding the registry writer lock and then
writes as design section 2.3 states.  It is a library step only; the command
line is unchanged.

Which existing function serves which step (no second implementation):

- writer lock: ``project_registry_lock.acquire_registry_lock`` (exclusive),
  taken before the first registry read and released after the commit;
- repeated checks of design 2.4 step 3 (key and collision, registry, trust
  schema, repository and root identity, uniqueness, legacy separation,
  mutation preflight, permission probes): ``build_register_plan`` again with
  the same key, config and seams; its digest binds the registry digest and
  every observed value, so it must equal the confirmed digest;
- configuration directory check before the lock, without reading the
  registry: the reader walk of ``project_register_plan._list_project_entries``
  (``project_files_read._FLAGS_DIR``, ``trust._check_directory``) and
  ``project_files_read.projects_directory_has_entries``;
- registry reads, all under the lock: ``project_files_read.read_registry``;
  ``projects/`` entry names: the plan module's listing (or the caller's
  ``list_project_entries``);
- new registry document (validation, key order, collision):
  ``project_registry_update.update_registry``;
- paths: ``project_paths.registry_paths``;
- project directory: ``project_atomic_write.create_project_directory``
  (exclusive, ``0700``; an orphan is refused, never adopted);
- trust file and registry file: ``project_atomic_write.write_project_file``
  (exclusive ``0600`` temporary file, sync, rename, directory sync).

Order: the confirmed digest is compared first, without any I/O.  Then the
configuration directory is checked by the reader walk, which opens
directories only and never ``registry.json``, so a home inside a repository
is refused before the lock module could create ``registry.lock`` there.  Then
the lock is taken and the registry is read for the first time; the checks are
repeated (the repeated plan's digest binds its own registry read), and the
trust bytes are serialized at once from the rebuilt document and compared
with the confirmed one, so a later change to either document dict cannot
reach the disk; the registry is read again and must equal the first read
under the lock, so a change during a later check is refused; the new
registry is built and the size and ``projects/`` directory checks run; the
registry is read a last time, right before the first write, so a change made
by the entry listing is refused too.  Every refusal up to here happens
before any file is written (the existing lock module may create the empty
``registry.lock`` itself).  Writes follow: ``projects/`` when absent, the
project directory, the trust file, then the registry replacement, which is
the single commit point.  An interruption before it leaves ``registry.json``
byte-identical and at most an unreferenced project directory (an orphan),
which a later call neither adopts nor deletes: the repeated key check refuses
it with ``PROJECT_KEY_COLLISION``.

Every refusal is a ``RegisterCommitError`` that carries a fixed code only,
never a path, value or probe name.  Codes beyond those of the reused modules:
``PROJECT_INPUT_REQUIRED`` (design N32) when the plan or the confirmed digest
is missing or the confirmed digest is not this plan's digest, and
``TRUST_CHANGED_DURING_RUN`` (design N31's name for a change between load and
commit) when the repeated plan or the registry bytes differ from what was
confirmed.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import re
import stat

from . import (
    project_atomic_write,
    project_files_read,
    project_listing,
    project_register_plan,
    trust,
)
from .project_github_user import ProjectGitHubUserError
from .project_key import ProjectKeyError
from .project_paths import registry_paths
from .project_registry_lock import (
    DEFAULT_LOCK_TIMEOUT,
    RegistryLockError,
    acquire_registry_lock,
)
from .project_registry_update import ProjectRegistryUpdateError, update_registry
from .project_root_stat import ProjectRootStatError
from .trust import TrustError

PROJECT_INPUT_REQUIRED = "PROJECT_INPUT_REQUIRED"
TRUST_CHANGED_DURING_RUN = "TRUST_CHANGED_DURING_RUN"
_ANCESTOR_INVALID = "TRUST_ANCESTOR_INVALID"
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")

# Refusals of the reused modules; each carries a fixed ``code``.
_CODED_ERRORS = (
    TrustError,
    ProjectKeyError,
    ProjectRegistryUpdateError,
    RegistryLockError,
    project_atomic_write.ProjectWriteError,
    ProjectRootStatError,
    ProjectGitHubUserError,
)


class RegisterCommitError(TrustError):
    """Sanitized commit refusal: a fixed ``code`` and nothing else."""

    def __init__(self, code):
        super().__init__(code)


@dataclass(frozen=True)
class RegisterCommitResult:
    """The committed project key and the digests that were written."""

    project_id: str
    trust_sha256: str
    registry_sha256: str


def _refuse(code):
    raise RegisterCommitError(code)


def trust_file_bytes(document):
    """Return the trust file bytes for ``document``.

    The encoding is the one the plan prints as ``trust_file=`` (key-sorted,
    compact, ASCII), so the written file is the content the user confirmed.
    """
    return json.dumps(document, sort_keys=True,
                      separators=(",", ":")).encode("ascii")


def _registry_bytes(document):
    # No ``sort_keys``: the key order is the one ``update_registry`` built.
    return json.dumps(document, separators=(",", ":")).encode("ascii")


def _registry_state(home):
    """Return ``(document or None, sha256 or None)`` from the shared reader."""
    read = project_files_read.read_registry(home)
    if read is None:
        return None, None
    return read.document, read.sha256


def _check_projects_directory(path):
    """Refuse an existing ``projects`` entry that is not an owner-only dir.

    Returns whether it exists.  A link is refused, so no write follows one.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        _refuse(_ANCESTOR_INVALID)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or
            stat.S_IMODE(info.st_mode) != 0o700):
        _refuse(_ANCESTOR_INVALID)
    return True


def _check_confirmation(plan, confirmed_digest):
    if not isinstance(plan, project_register_plan.RegisterPlan):
        _refuse(PROJECT_INPUT_REQUIRED)
    if (type(confirmed_digest) is not str or
            _HEX64.fullmatch(confirmed_digest) is None or
            plan.plan_digest != confirmed_digest):
        _refuse(PROJECT_INPUT_REQUIRED)


def _check_configuration_directory(home):
    """Validate ``home``'s configuration directory before the lock is taken.

    The lock module creates ``registry.lock`` in the directory it is given, so
    the directory is checked first, without reading ``registry.json`` (design
    2.3: the writer reads the registry only while it holds the lock).  The
    walk is the reader walk ``project_register_plan._list_project_entries``
    applies: every component opened from ``/`` without following links
    (``project_files_read._FLAGS_DIR``) and checked by
    ``trust._check_directory`` (the ``.git`` ancestor check, and the
    owner-only rule for ``llmtool``).  Then
    ``project_files_read.projects_directory_has_entries`` checks
    ``projects/``.  Only directories are opened; nothing read here is used
    for any decision of the commit.
    """
    files = project_files_read
    path = registry_paths(home, "a")[2].parent
    parts = [part for part in path.parts if part not in ("", "/")]
    first_private = len(parts) - 1
    uid = os.geteuid()
    open_fds = []
    try:
        fd = os.open("/", files._FLAGS_DIR)
        open_fds.append(fd)
        for index, part in enumerate(parts):
            fd = os.open(part, files._FLAGS_DIR, dir_fd=fd)
            open_fds.append(fd)
            trust._check_directory(fd, uid, _ANCESTOR_INVALID,
                                   private=index >= first_private)
    except TrustError:
        raise
    except (OSError, ValueError, TypeError, NotImplementedError):
        raise RegisterCommitError(_ANCESTOR_INVALID) from None
    finally:
        for item in reversed(open_fds):
            try:
                os.close(item)
            except OSError:
                pass
    files.projects_directory_has_entries(home)


def _commit_locked(plan, confirmed_digest, config_path, home, create_directory,
                   write_file, plan_seams):
    key = plan.project_id
    # First registry read under the lock.  The repeated plan below reads the
    # registry again and binds that read into its digest, so a digest equal
    # to the confirmed one means the plan saw the confirmed registry state.
    _, registry_sha256_before = _registry_state(home)
    # Design 2.4 step 5: repeat the checks of step 3 under the lock.  The
    # plan module raises the first refusal with its own code.
    again = project_register_plan.build_register_plan(
        key, config_path, home=home, **plan_seams)
    # Immutable snapshot: the trust bytes are serialized from the rebuilt,
    # validated document at once, before any further caller code (a seam)
    # runs, and must equal the serialization of the confirmed document.  The
    # written file and the digest ``update_registry`` records both come from
    # these bytes, so a later change to either dict cannot reach the disk.
    trust_raw = trust_file_bytes(again.document)
    if (again.plan_digest != confirmed_digest or
            trust_raw != trust_file_bytes(plan.document)):
        _refuse(TRUST_CHANGED_DURING_RUN)

    _, registry_path, _, trust_path = registry_paths(home, key)
    project_directory = trust_path.parent
    projects_directory = project_directory.parent

    # The registry the update is built from must be the one read before the
    # repeated plan; a change during a later plan check (a probe, say) is a
    # change between the confirmed state and the commit.
    registry, registry_sha256 = _registry_state(home)
    if registry_sha256 != registry_sha256_before:
        _refuse(TRUST_CHANGED_DURING_RUN)
    list_entries = plan_seams.get("list_project_entries")
    if list_entries is None:
        list_entries = project_register_plan._list_project_entries
    entry_names = tuple(list_entries(home))

    new_registry = update_registry(registry, key, trust_raw, entry_names)
    registry_raw = _registry_bytes(new_registry)
    limit = project_files_read.MAX_FILE_BYTES
    if len(trust_raw) > limit or len(registry_raw) > limit:
        _refuse(project_listing.TRUST_TOO_LARGE)
    projects_exist = _check_projects_directory(projects_directory)

    # Final state check before the first write: no caller code runs between
    # this read and the writes below, so a registry changed by the entry
    # listing (or anything after the second read) is refused before any file
    # is written.
    if _registry_state(home)[1] != registry_sha256:
        _refuse(TRUST_CHANGED_DURING_RUN)

    # Writes (design 2.3): directory exclusively, trust file first.
    if not projects_exist:
        create_directory(projects_directory)
    create_directory(project_directory)
    write_file(trust_path, trust_raw)

    # Defence in depth against a writer that ignores the lock: the registry
    # must still be the one the repeated checks read.  A refusal here leaves
    # at most an orphan project directory (design 2.3), never a commit.
    if _registry_state(home)[1] != registry_sha256:
        _refuse(TRUST_CHANGED_DURING_RUN)
    # Single commit point.
    write_file(registry_path, registry_raw)
    return RegisterCommitResult(
        project_id=key,
        trust_sha256=hashlib.sha256(trust_raw).hexdigest(),
        registry_sha256=hashlib.sha256(registry_raw).hexdigest(),
    )


def commit_register_plan(plan, confirmed_digest, *, config_path, home,
                         lock_timeout=DEFAULT_LOCK_TIMEOUT,
                         create_directory=None, write_file=None,
                         **plan_seams):
    """Commit ``plan`` when it is still the plan the caller confirmed.

    ``config_path`` is the config file the plan was built from; ``home`` is
    the account home under whose ``.config/llmtool`` everything is written
    (that directory must already exist, owner-only).  ``plan_seams`` are the
    keyword seams of ``build_register_plan`` (readers, probes, legacy loader,
    stat and ref-format readers, entry listing) used for the repeated checks.
    ``create_directory`` and ``write_file`` default to the
    ``project_atomic_write`` functions; they are seams for interruption tests.

    Returns a ``RegisterCommitResult`` or raises ``RegisterCommitError``.
    """
    create_directory = (project_atomic_write.create_project_directory
                        if create_directory is None else create_directory)
    write_file = (project_atomic_write.write_project_file
                  if write_file is None else write_file)
    try:
        _check_confirmation(plan, confirmed_digest)
        _check_configuration_directory(home)
        lock_directory = registry_paths(home, plan.project_id)[2].parent
        with acquire_registry_lock(lock_directory, timeout=lock_timeout):
            return _commit_locked(plan, confirmed_digest, config_path, home,
                                  create_directory, write_file, plan_seams)
    except RegisterCommitError:
        raise
    except _CODED_ERRORS as error:
        # Only the fixed code is kept; a probe name or any detail is dropped.
        raise RegisterCommitError(error.code) from None


__all__ = [
    "PROJECT_INPUT_REQUIRED",
    "RegisterCommitError",
    "RegisterCommitResult",
    "TRUST_CHANGED_DURING_RUN",
    "commit_register_plan",
    "trust_file_bytes",
]
