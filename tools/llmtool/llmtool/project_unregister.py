"""Take one registered project off the registry: plan step and commit step.

``build_unregister_plan`` is read-only: it takes no lock and writes nothing.
``commit_unregister_plan`` takes that plan, the digest the user confirmed and
the same inputs, holds the registry writer lock, builds the plan again and
replaces ``registry.json``.  It is a library step only; no command calls it.

What is taken away is the project's entry in the registry and nothing else.
Every other entry and the migration marker stay as they are, and a registry
without any project is kept as a valid registry.  The project's folder with
its settings, its Task records, its worktrees and its repository are neither
changed nor deleted.  The settings file is not read, so a project whose
settings are missing or were edited by hand can be taken off as well.

Refused, with a fixed code and without a write:

- a key that is not a project key, or that the registry does not name;
- the project the migration marker names (rollback is a separate operation);
- a project with an unfinished Task.  ``scan_records`` is the caller's
  function without arguments that answers in the form of
  ``TaskStore.scan_records``; ``task_end_worktrees.task_ended_by_line``
  decides.  A record that cannot be read or judged counts as unfinished, and
  the refusal carries the number as ``unfinished_tasks``;
- Task records that cannot be listed at all.

The commit has the three results of ``project_register_commit``: refused, the
entry removed with the directory sync confirmed, or the entry removed with
the sync not confirmed (``DURABILITY_UNKNOWN``; nothing is replayed or rolled
back).
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from . import project_files_read
from .project_atomic_write import ProjectWriteError, write_project_file
from .project_key import ProjectKeyError, check_key, check_registry
from .project_paths import registry_paths
from .project_register_commit import (
    DURABILITY_CONFIRMED,
    DURABILITY_UNKNOWN,
    PROJECT_INPUT_REQUIRED,
    PROJECT_WRITE_FAILED,
    TRUST_CHANGED_DURING_RUN,
)
from .project_registry_lock import (
    DEFAULT_LOCK_TIMEOUT,
    RegistryLockError,
    acquire_registry_lock,
)
from .task_end_worktrees import task_ended_by_line
from .trust import TrustError

PROJECT_NOT_REGISTERED = "PROJECT_NOT_REGISTERED"
# The migration marker names this project.
PROJECT_LEGACY_MIGRATED = "PROJECT_LEGACY_MIGRATED"
PROJECT_TASKS_UNFINISHED = "PROJECT_TASKS_UNFINISHED"
# The Task records could not be listed, so no number can be given.
PROJECT_TASKS_UNREADABLE = "PROJECT_TASKS_UNREADABLE"

_COMMAND = "project unregister"
_DIGEST = re.compile(r"[0-9a-f]{64}")


class UnregisterError(TrustError):
    """Refused, nothing written; ``code`` is fixed.

    ``unfinished_tasks`` is the number of unfinished Tasks for
    ``PROJECT_TASKS_UNFINISHED`` and ``None`` for every other code.
    """

    def __init__(self, code, unfinished_tasks=None):
        super().__init__(code)
        self.unfinished_tasks = unfinished_tasks


@dataclass(frozen=True)
class UnregisterPlan:
    """The registry without the project, the plan digest and the text to print."""

    project_id: str
    document: dict
    registry_sha256: str
    plan_digest: str
    text: str


@dataclass(frozen=True)
class UnregisterCommit:
    """The registry no longer names the project.

    ``durability`` has the meaning it has in ``RegisterCommit``.
    """

    project_id: str
    registry_sha256: str
    durability: str


def _ended_task_ids(scan_records):
    """Return the sorted IDs of the project's Tasks when all of them ended."""
    try:
        entries = scan_records()
    except Exception:
        raise UnregisterError(PROJECT_TASKS_UNREADABLE) from None
    if type(entries) not in (list, tuple):
        raise UnregisterError(PROJECT_TASKS_UNREADABLE)
    readable = []
    for entry in entries:
        if type(entry) is not tuple or len(entry) != 3:
            continue
        task_id, record, error = entry
        if (error is None and type(record) is dict and
                type(task_id) is str and record.get("task_id") == task_id):
            readable.append(record)
    # Whatever is not judged as ended counts as unfinished.
    ended = [record["task_id"] for record in readable
             if task_ended_by_line(record, readable) is True]
    unfinished = len(entries) - len(ended)
    if unfinished:
        raise UnregisterError(PROJECT_TASKS_UNFINISHED, unfinished)
    return sorted(ended)


def _digest(key, registry_sha256, task_ids):
    payload = {
        "command": _COMMAND,
        "project_key": key,
        "registry_sha256": registry_sha256,
        "ended_tasks": task_ids,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                         separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _render(key, task_count, projects_left, digest):
    folder = "projects/" + key + "/"
    return "\n".join([
        "project unregister plan",
        "project_id=" + key,
        "registry=remove this project's entry",
        "projects_left=" + str(projects_left),
        "ended_tasks=" + str(task_count),
        "write=registry.json",
        "Nothing is deleted: the folder " + folder + " with the project's "
        "settings, the Task records, the worktrees and the repository stay.",
        "The key " + key + " cannot be registered again while the folder " +
        folder + " is there; a new registration takes another key.",
        "plan_digest=" + digest,
    ])


def _build(key, home, scan_records):
    check_key(key)
    registry = project_files_read.read_registry(home)
    if registry is None or key not in registry.document["projects"]:
        raise UnregisterError(PROJECT_NOT_REGISTERED)
    marker = registry.document["legacy_migration"]
    if marker is not None and marker["project_id"] == key:
        raise UnregisterError(PROJECT_LEGACY_MIGRATED)
    task_ids = _ended_task_ids(scan_records)

    document = dict(registry.document)
    document["projects"] = {
        name: entry for name, entry in registry.document["projects"].items()
        if name != key}
    check_registry(document)
    digest = _digest(key, registry.sha256, task_ids)
    return UnregisterPlan(
        project_id=key,
        document=document,
        registry_sha256=registry.sha256,
        plan_digest=digest,
        text=_render(key, len(task_ids), len(document["projects"]), digest),
    )


def build_unregister_plan(key, *, home, scan_records):
    """Return the plan, or raise ``UnregisterError`` with the first refusal.

    The digest binds the key, the registry bytes and the IDs of the project's
    Tasks, all of which have ended.  Besides the codes of this module the
    refusals are those of ``check_key`` and of the registry reader.
    """
    try:
        return _build(key, home, scan_records)
    except UnregisterError:
        raise
    except (TrustError, ProjectKeyError) as error:
        raise UnregisterError(error.code) from None


def _commit_locked(plan, confirmed_digest, home, registry_path, scan_records):
    rebuilt = _build(plan.project_id, home, scan_records)
    if rebuilt.plan_digest != confirmed_digest or rebuilt != plan:
        raise UnregisterError(TRUST_CHANGED_DURING_RUN)
    raw = json.dumps(rebuilt.document, ensure_ascii=True,
                     separators=(",", ":")).encode("ascii")

    # The registry must still be the one the new document was computed from.
    again = project_files_read.read_registry(home)
    if again is None or again.sha256 != rebuilt.registry_sha256:
        raise UnregisterError(TRUST_CHANGED_DURING_RUN)

    durability = DURABILITY_CONFIRMED
    try:
        write_project_file(registry_path, raw)  # the commit point
    except ProjectWriteError as error:
        if not error.replaced:
            raise UnregisterError(PROJECT_WRITE_FAILED) from None
        durability = DURABILITY_UNKNOWN
    return UnregisterCommit(
        project_id=plan.project_id,
        registry_sha256=hashlib.sha256(raw).hexdigest(),
        durability=durability,
    )


def commit_unregister_plan(plan, confirmed_digest, *, home, scan_records,
                           lock_timeout=DEFAULT_LOCK_TIMEOUT):
    """Commit ``plan`` when it is exactly the plan the user confirmed.

    ``scan_records`` is called again while the writer lock is held.  Returns
    an ``UnregisterCommit`` or raises ``UnregisterError``:
    ``PROJECT_INPUT_REQUIRED`` (not a plan, or not this plan's digest),
    ``PROJECT_REGISTRY_LOCKED``, every code of ``build_unregister_plan``,
    ``TRUST_CHANGED_DURING_RUN`` (what is read under the lock differs from
    what was confirmed) and ``PROJECT_WRITE_FAILED``.
    """
    if (type(plan) is not UnregisterPlan or type(confirmed_digest) is not str or
            not _DIGEST.fullmatch(confirmed_digest) or
            plan.plan_digest != confirmed_digest):
        raise UnregisterError(PROJECT_INPUT_REQUIRED)
    try:
        home = project_files_read._home_text(home)
        registry_path = registry_paths(home, plan.project_id)[1]
        with acquire_registry_lock(registry_path.parent, timeout=lock_timeout):
            return _commit_locked(plan, confirmed_digest, home, registry_path,
                                  scan_records)
    except UnregisterError:
        raise
    except (TrustError, ProjectKeyError, RegistryLockError) as error:
        raise UnregisterError(error.code) from None


__all__ = [
    "DURABILITY_CONFIRMED",
    "DURABILITY_UNKNOWN",
    "PROJECT_LEGACY_MIGRATED",
    "PROJECT_NOT_REGISTERED",
    "PROJECT_TASKS_UNFINISHED",
    "PROJECT_TASKS_UNREADABLE",
    "UnregisterCommit",
    "UnregisterError",
    "UnregisterPlan",
    "build_unregister_plan",
    "commit_unregister_plan",
]
