"""Commit a confirmed project registration plan (A13.1 design 2.3, 2.4 step 5).

``commit_register_plan`` takes a ``RegisterPlan`` built by
``project_register_plan.build_register_plan``, the plan digest the caller
confirmed and the same inputs the plan was built from, and writes the
registration.  It is a library step only; the command line is unchanged.

Which existing function serves which step:

- writer lock: ``project_registry_lock.acquire_registry_lock`` (exclusive),
  held from before the first registry read until the commit is finished;
- repeated checks of design 2.4 step 3: ``build_register_plan`` again, with
  the caller's inputs and seams, while the lock is held; its digest must
  equal the confirmed digest;
- registry and entry reads: ``project_files_read.read_registry`` and the
  plan module's ``projects/`` listing (or the caller's
  ``list_project_entries`` seam);
- the new registry document, its key order and validation:
  ``project_registry_update.update_registry``;
- exclusive owner-only directories and atomic file replacement:
  ``project_atomic_write.create_project_directory`` and
  ``write_project_file``.

Registration has exactly three results:

1. refused before ``registry.json`` is replaced: ``RegisterCommitError``
   with a fixed code and nothing else; nothing is committed, and at most an
   unreferenced ``projects/<key>/`` directory (an orphan, design 2.3) or a
   temporary file remains;
2. ``registry.json`` replaced and its directory synced: a
   ``RegisterCommit`` with ``durability == DURABILITY_CONFIRMED``;
3. ``registry.json`` replaced but the directory sync not confirmed: a
   ``RegisterCommit`` with ``durability == DURABILITY_UNKNOWN``.  This is a
   result, not a refusal; nothing is replayed, rolled back or deleted.

The function writes only below ``<home>/.config/llmtool``.  It starts no
Git, ``gh`` or network call of its own; the repeated plan checks use the
readers the caller supplies, as the plan module does.  An orphan directory
left by an earlier interrupted call is neither adopted nor deleted: the
repeated key check refuses it as ``PROJECT_KEY_COLLISION``.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import re
import stat

from . import project_files_read, project_register_plan
from .project_atomic_write import (
    ProjectWriteError,
    create_project_directory,
    write_project_file,
)
from .project_github_user import ProjectGitHubUserError
from .project_key import ProjectKeyError, check_key
from .project_paths import registry_paths
from .project_register_plan import RegisterPlan, build_register_plan
from .project_registry_lock import (
    DEFAULT_LOCK_TIMEOUT,
    RegistryLockError,
    acquire_registry_lock,
)
from .project_registry_update import (
    ProjectRegistryUpdateError,
    update_registry,
)
from .project_root_stat import ProjectRootStatError
from .trust import TrustError

DURABILITY_CONFIRMED = "CONFIRMED"
DURABILITY_UNKNOWN = "UNKNOWN"

# Design section 6, N32: the confirmation does not cover this plan.
PROJECT_INPUT_REQUIRED = "PROJECT_INPUT_REQUIRED"
# Legacy trust design (section 7.1, name reused by design section 6, N31):
# the value confirmed earlier differs from the one read again under the lock.
TRUST_CHANGED_DURING_RUN = "TRUST_CHANGED_DURING_RUN"
PROJECT_KEY_COLLISION = "PROJECT_KEY_COLLISION"
PROJECT_WRITE_FAILED = "PROJECT_WRITE_FAILED"
_TRUST_HOME_INVALID = "TRUST_HOME_INVALID"
_TRUST_TOO_LARGE = "TRUST_TOO_LARGE"
_TRUST_ANCESTOR_INVALID = "TRUST_ANCESTOR_INVALID"
_DIRECTORY_EXISTS = "PROJECT_DIRECTORY_EXISTS"

_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,99}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_REFUSALS = (TrustError, ProjectKeyError, ProjectRootStatError,
             ProjectGitHubUserError, ProjectRegistryUpdateError,
             RegistryLockError, ProjectWriteError)


class RegisterCommitError(TrustError):
    """Result 1: refused before the commit point; ``code`` is the only detail."""


@dataclass(frozen=True)
class RegisterCommit:
    """Results 2 and 3: the registry names the project.

    ``durability`` is ``DURABILITY_CONFIRMED`` when the directory holding
    ``registry.json`` was synced after the replacement, and
    ``DURABILITY_UNKNOWN`` when that sync was not confirmed.
    """

    project_id: str
    trust_sha256: str
    registry_sha256: str
    durability: str


def _refuse(code):
    raise RegisterCommitError(code)


def _code_of(error):
    """Return the fixed code of a sanitized refusal, never a message."""
    code = getattr(error, "code", None)
    if type(code) is str and _CODE.fullmatch(code):
        return code
    # Every refusal class used here sets a fixed code; anything else is not
    # passed on as text.
    return PROJECT_WRITE_FAILED


def _check_home(home):
    """The same home rule as ``project_files_read`` before any path is used."""
    try:
        value = os.fspath(home)
    except TypeError:
        _refuse(_TRUST_HOME_INVALID)
    if (type(value) is not str or not os.path.isabs(value) or
            os.path.normpath(value) != value or "\x00" in value):
        _refuse(_TRUST_HOME_INVALID)
    return value


def _trust_bytes(document):
    """The trust file bytes: the exact JSON the plan prints as ``trust_file``."""
    raw = json.dumps(document, sort_keys=True,
                     separators=(",", ":")).encode("ascii")
    if not 1 <= len(raw) <= project_files_read.MAX_FILE_BYTES:
        _refuse(_TRUST_TOO_LARGE)
    return raw


def _registry_bytes(document):
    """Serialize the registry in the key order ``update_registry`` built."""
    raw = json.dumps(document, ensure_ascii=True,
                     separators=(",", ":")).encode("ascii")
    if len(raw) > project_files_read.MAX_FILE_BYTES:
        _refuse(_TRUST_TOO_LARGE)
    return raw


def _sync_directory(path):
    """Sync one directory so a newly created entry in it is durable."""
    flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
             getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(path, flags)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        _refuse(PROJECT_WRITE_FAILED)


def _ensure_projects_directory(path):
    """Create ``projects/`` exclusively, or accept the existing private one.

    The repeated plan already walked an existing ``projects/`` with the
    reader rules; this only re-checks it is still a real owner-only
    directory before a child is created in it.
    """
    try:
        create_project_directory(path)
    except ProjectWriteError as error:
        if error.code != _DIRECTORY_EXISTS:
            _refuse(error.code)
        try:
            info = os.lstat(path)
        except OSError:
            _refuse(_TRUST_ANCESTOR_INVALID)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or
                stat.S_IMODE(info.st_mode) != 0o700):
            _refuse(_TRUST_ANCESTOR_INVALID)
        return False
    return True


def _create_key_directory(path):
    """Create ``projects/<key>/`` exclusively; an existing entry is N2."""
    try:
        create_project_directory(path)
    except ProjectWriteError as error:
        if error.code == _DIRECTORY_EXISTS:
            # An orphan or stray entry: neither adopted nor deleted.
            _refuse(PROJECT_KEY_COLLISION)
        _refuse(error.code)


def _registry_digest(read):
    return None if read is None else read.sha256


def _commit_locked(plan, confirmed_digest, config_path, home, seams):
    key = plan.project_id
    _, registry_path, _, trust_path = registry_paths(home, key)
    key_directory = trust_path.parent
    projects_directory = key_directory.parent

    # Design 2.4 step 5: repeat the checks of step 3 while the lock is held.
    rebuilt = build_register_plan(key, config_path, home=home, **seams)
    if (rebuilt.plan_digest != confirmed_digest or
            rebuilt.document != plan.document or rebuilt.project_id != key):
        _refuse(TRUST_CHANGED_DURING_RUN)

    registry_read = project_files_read.read_registry(home)
    list_entries = seams.get("list_project_entries")
    if list_entries is None:
        list_entries = project_register_plan._list_project_entries
    entry_names = tuple(list_entries(home))

    trust_raw = _trust_bytes(rebuilt.document)
    new_registry = update_registry(
        None if registry_read is None else registry_read.document,
        key, trust_raw, entry_names)
    registry_raw = _registry_bytes(new_registry)

    # Writes, in the order of design 2.3.  Every refusal below happens before
    # the commit point and may leave only the orphan or a temporary file.
    if _ensure_projects_directory(projects_directory):
        _sync_directory(projects_directory.parent)
    _create_key_directory(key_directory)
    _sync_directory(projects_directory)
    try:
        write_project_file(trust_path, trust_raw)
    except ProjectWriteError:
        _refuse(PROJECT_WRITE_FAILED)

    # The registry must still be the one the update was computed from.
    again = project_files_read.read_registry(home)
    if _registry_digest(again) != _registry_digest(registry_read):
        _refuse(TRUST_CHANGED_DURING_RUN)

    durability = DURABILITY_CONFIRMED
    try:
        write_project_file(registry_path, registry_raw)  # the commit point
    except ProjectWriteError as error:
        if not error.replaced:
            _refuse(PROJECT_WRITE_FAILED)
        # Result 3: committed; the sync is not confirmed.  Nothing is
        # replayed, rolled back or deleted.
        durability = DURABILITY_UNKNOWN
    return RegisterCommit(
        project_id=key,
        trust_sha256=hashlib.sha256(trust_raw).hexdigest(),
        registry_sha256=hashlib.sha256(registry_raw).hexdigest(),
        durability=durability,
    )


def commit_register_plan(plan, confirmed_digest, config_path, *, home,
                         lock_timeout=DEFAULT_LOCK_TIMEOUT, **seams):
    """Commit ``plan`` when it is exactly the plan the caller confirmed.

    ``config_path`` and ``seams`` (``readers``, ``load_legacy``,
    ``verify_legacy_repository``, ``permission_probes``,
    ``list_project_entries``, ``stat_identity``, ``check_ref_format``) are
    the inputs ``build_register_plan`` received; the plan is built again
    with them under the writer lock.  ``home`` is the account home; writes go
    only below ``<home>/.config/llmtool``, which must already exist as an
    owner-only directory (the lock lives there).

    Returns a ``RegisterCommit`` (results 2 and 3) or raises
    ``RegisterCommitError`` with a fixed code (result 1).  Refusal codes:
    ``PROJECT_INPUT_REQUIRED`` (not a plan, or the confirmed digest is not
    this plan's digest), ``PROJECT_REGISTRY_LOCKED`` (lock not taken), every
    code the plan checks raise, ``TRUST_CHANGED_DURING_RUN`` (the plan built
    again under the lock, or the registry before the commit, differs from
    what was confirmed), ``PROJECT_KEY_COLLISION`` (``projects/<key>`` now
    exists), the ``update_registry`` codes, ``TRUST_TOO_LARGE`` and the
    ``project_atomic_write`` codes (``PROJECT_DIRECTORY_NOT_PRIVATE``,
    ``PROJECT_WRITE_FAILED``).
    """
    if (type(plan) is not RegisterPlan or type(confirmed_digest) is not str or
            not _DIGEST.fullmatch(confirmed_digest) or
            plan.plan_digest != confirmed_digest):
        _refuse(PROJECT_INPUT_REQUIRED)
    try:
        check_key(plan.project_id)
        home = _check_home(home)
        lock_directory = registry_paths(home, plan.project_id)[1].parent
        lock = acquire_registry_lock(lock_directory, timeout=lock_timeout)
        try:
            return _commit_locked(plan, confirmed_digest, config_path, home,
                                  seams)
        finally:
            lock.release()
    except RegisterCommitError:
        raise
    except _REFUSALS as error:
        raise RegisterCommitError(_code_of(error)) from None


__all__ = [
    "DURABILITY_CONFIRMED",
    "DURABILITY_UNKNOWN",
    "RegisterCommit",
    "RegisterCommitError",
    "commit_register_plan",
]
