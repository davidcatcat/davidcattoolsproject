"""Plan and commit an update of a registered project's settings (#2793).

An update may change only ``checks``, ``data_class``, ``allowed_providers``
and ``security_files`` (an empty list turns that one off).  Every other field
of the project trust file stays as it was registered, and a config file that
names another field is refused.

``build_settings_update_plan`` writes nothing.  It reads the registered
settings with the existing readers, puts in the new values, judges the result
by ``validate_project_trust`` and returns a digest and a text that shows each
changed field before and after.

``commit_settings_update_plan`` takes the plan and the digest the user
confirmed, holds the exclusive registry lock, builds the plan again and
refuses when anything differs.  It then writes, each with
``write_project_file``:

1. ``projects/<key>/trust.previous.json``: the settings before this update;
2. ``projects/<key>/trust.json``: the new settings;
3. ``registry.json``: the same document with this project's new digest.  This
   is the commit point.

An update cut between 2 and 3 leaves a settings file without the registered
digest, so every command refuses the project.  The kept copy then has the
registered digest and is the base of the next plan: the same update, planned
and confirmed again, completes it.  The kept copy is not written in that
case, because it is the only file that holds the registered settings.  When
neither file has the registered digest the update is refused, so a settings
file edited by hand is never adopted.

The commit has the three results of a registration:

1. ``SettingsUpdateError`` with a fixed code and no value: not committed.
   ``PROJECT_SETTINGS_UPDATE_INCOMPLETE`` says that the settings file and the
   registry do not agree, so the same update must be planned and confirmed
   again; every other code leaves the project as it was found;
2. a ``SettingsUpdate`` with ``DURABILITY_CONFIRMED``;
3. a ``SettingsUpdate`` with ``DURABILITY_UNKNOWN``: the registry was
   replaced, but the sync of its directory was not confirmed.

Nothing is rolled back or deleted.  A consent for external writes is bound to
the old digest and lapses; none is carried over.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from . import project_files_read, trust
from .project_atomic_write import ProjectWriteError, write_project_file
from .project_key import ProjectKeyError, check_key, check_registry
from .project_paths import registry_paths
from .project_register_commit import (
    DURABILITY_CONFIRMED,
    DURABILITY_UNKNOWN,
    PROJECT_INPUT_REQUIRED,
    PROJECT_WRITE_FAILED,
    TRUST_CHANGED_DURING_RUN,
    _DIGEST,
    _check_home,
    _code_of,
    _registry_bytes,
    _sync_directory,
    _trust_bytes,
)
from .project_register_plan import (
    PLAN_CONFIG_INVALID,
    _config_outside_roots,
    _read_config_bytes,
)
from .project_registry_lock import (
    DEFAULT_LOCK_TIMEOUT,
    RegistryLockError,
    acquire_registry_lock,
)
from .project_selection import check_project_selection
from .project_trust_schema import validate_project_trust
from .trust import TrustError

# The only fields an update may change, in the order the plan shows them.
UPDATE_FIELDS = ("checks", "data_class", "allowed_providers",
                 "security_files")
SETTINGS_COPY_NAME = "trust.previous.json"

PROJECT_SETTINGS_UNCHANGED = "PROJECT_SETTINGS_UNCHANGED"
PROJECT_SETTINGS_UPDATE_INCOMPLETE = "PROJECT_SETTINGS_UPDATE_INCOMPLETE"

_COMMAND = "project settings update"
_REFUSALS = (TrustError, ProjectKeyError, RegistryLockError,
             ProjectWriteError)


class SettingsUpdateError(TrustError):
    """Sanitized plan or commit refusal; ``code`` is the only detail."""


@dataclass(frozen=True)
class SettingsUpdatePlan:
    """The proposed settings, the digest to confirm and the text to print."""

    project_id: str
    document: dict
    plan_digest: str
    text: str


@dataclass(frozen=True)
class SettingsUpdate:
    """The registry names the new settings; see ``durability``."""

    project_id: str
    trust_sha256: str
    registry_sha256: str
    durability: str


@dataclass(frozen=True)
class _Prepared:
    """A plan with the exact bytes and registry state it was built from."""

    plan: SettingsUpdatePlan
    base_raw: bytes
    base_is_copy: bool
    new_raw: bytes
    registry: project_files_read.RegistryRead


def _refuse(code):
    raise SettingsUpdateError(code)


def _copy_path(home, key):
    return registry_paths(home, key)[3].parent / SETTINGS_COPY_NAME


def _read_changes(config_path):
    """Return the config bytes and its fields, refusing any other field."""
    raw = _read_config_bytes(config_path)
    try:
        value = trust._parse_document(raw)
    except TrustError:
        _refuse(PLAN_CONFIG_INVALID)
    if type(value) is not dict or not set(value) <= set(UPDATE_FIELDS):
        _refuse(PLAN_CONFIG_INVALID)
    return raw, value


def _read_base(home, key, digests):
    """Return ``(current file digest, base bytes, base is the kept copy)``.

    The base always has the registered digest.  The current file is not
    interpreted when it does not.
    """
    current = project_files_read.read_project_trust(home, key)
    if current is None:
        _refuse("TRUST_MISSING")
    if current.sha256 == digests[key]:
        return current.sha256, current.raw, False
    kept = project_files_read._read_path(_copy_path(home, key),
                                         private_tail=3)
    if kept is None or hashlib.sha256(kept).hexdigest() != digests[key]:
        _refuse("PROJECT_TRUST_DIGEST_MISMATCH")
    return current.sha256, kept, True


def _json(value):
    # ASCII only, so no control character of a value reaches a terminal.
    return json.dumps(value, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"))


def _shown(document, name):
    return _json(document[name]) if name in document else "(not set)"


def _render(key, base, document, changed, base_is_copy, digest):
    folder = "projects/" + key + "/"
    lines = [_COMMAND + " plan", "project_id=" + key]
    if base_is_copy:
        lines.append("base=" + folder + SETTINGS_COPY_NAME +
                     " (an earlier update was not completed; the present "
                     "trust.json is replaced)")
    for name in changed:
        lines.append(name + " before=" + _shown(base, name))
        lines.append(name + " after=" + _shown(document, name))
    if not base_is_copy:
        lines.append("write=" + folder + SETTINGS_COPY_NAME)
    lines += [
        "write=" + folder + "trust.json",
        "write=registry.json",
        "consent=An existing consent for external writes of this project "
        "lapses with this update and must be given again.",
        "plan_digest=" + digest,
    ]
    return "\n".join(lines)


def _prepare(key, config_path, home):
    """Build the plan from what is on disk now; write nothing."""
    check_key(key)
    config_raw, changes = _read_changes(config_path)

    registry = project_files_read.read_registry(home)
    projects = {} if registry is None else registry.document["projects"]
    digests = {name: entry["trust_sha256"]
               for name, entry in projects.items()}
    if key not in digests:
        _refuse("PROJECT_NOT_REGISTERED")
    current_sha256, base_raw, base_is_copy = _read_base(home, key, digests)
    base = trust._parse_document(base_raw)
    check_project_selection(
        key, digests, base_raw,
        base.get("project_id") if type(base) is dict else None)

    # Compared as JSON text, where ``1`` and ``true`` are not the same.
    changed = [name for name in UPDATE_FIELDS if name in changes and
               (name not in base or _json(changes[name]) != _json(base[name]))]
    if not changed:
        _refuse(PROJECT_SETTINGS_UNCHANGED)
    document = {**base, **{name: changes[name] for name in changed}}
    validate_project_trust(document, home=home)
    _config_outside_roots(config_path, document)
    new_raw = _trust_bytes(document)

    digest = hashlib.sha256(_json({
        "command": _COMMAND,
        "project_key": key,
        "config_sha256": hashlib.sha256(config_raw).hexdigest(),
        "trust_file": document,
        "registry_sha256": registry.sha256,
        "current_sha256": current_sha256,
        "base_is_copy": base_is_copy,
    }).encode("ascii")).hexdigest()
    plan = SettingsUpdatePlan(
        project_id=key, document=document, plan_digest=digest,
        text=_render(key, base, document, changed, base_is_copy, digest))
    return _Prepared(plan, base_raw, base_is_copy, new_raw, registry)


def build_settings_update_plan(key, config_path, *, home):
    """Return the update plan, or raise ``SettingsUpdateError``.

    ``config_path`` names a strict JSON file with one or more of
    ``UPDATE_FIELDS``.  It follows the rules of the registration config file:
    a plain file of this user, outside the project's repository and
    workspace.  Nothing is written and no lock is taken.
    """
    try:
        return _prepare(key, config_path, _check_home(home)).plan
    except _REFUSALS as error:
        raise SettingsUpdateError(_code_of(error)) from None


def _updated_registry(document, key, trust_sha256):
    """Return the registry with only this project's digest replaced."""
    projects = dict(document["projects"])
    projects[key] = {"trust_sha256": trust_sha256}
    updated = {**document, "projects": projects}
    check_registry(updated)
    return updated


def _registry_unchanged(home, expected):
    try:
        read = project_files_read.read_registry(home)
    except (TrustError, ProjectKeyError):
        return False
    return read is not None and read.sha256 == expected.sha256


def _commit_locked(plan, config_path, home):
    key = plan.project_id
    prepared = _prepare(key, config_path, home)
    if prepared.plan != plan:
        _refuse(TRUST_CHANGED_DURING_RUN)

    _, registry_path, _, trust_path = registry_paths(home, key)
    trust_sha256 = hashlib.sha256(prepared.new_raw).hexdigest()
    registry_raw = _registry_bytes(
        _updated_registry(prepared.registry.document, key, trust_sha256))

    # The registry read above may come from a commit whose sync was not
    # confirmed.  Make it durable before the copy it no longer needs is
    # replaced; otherwise a crash could bring back a digest no file has.
    _sync_directory(registry_path.parent)

    if not prepared.base_is_copy:
        write_project_file(_copy_path(home, key), prepared.base_raw)
    try:
        write_project_file(trust_path, prepared.new_raw)
    except ProjectWriteError as error:
        # The registry is not written after an unconfirmed sync: it must
        # never name settings that a crash could still undo.
        _refuse(PROJECT_SETTINGS_UPDATE_INCOMPLETE
                if error.replaced or prepared.base_is_copy
                else PROJECT_WRITE_FAILED)

    # The registry must still be the one the update was computed from.
    if not _registry_unchanged(home, prepared.registry):
        _refuse(PROJECT_SETTINGS_UPDATE_INCOMPLETE)
    durability = DURABILITY_CONFIRMED
    try:
        write_project_file(registry_path, registry_raw)  # the commit point
    except ProjectWriteError as error:
        if not error.replaced:
            _refuse(PROJECT_SETTINGS_UPDATE_INCOMPLETE)
        durability = DURABILITY_UNKNOWN
    return SettingsUpdate(
        project_id=key,
        trust_sha256=trust_sha256,
        registry_sha256=hashlib.sha256(registry_raw).hexdigest(),
        durability=durability,
    )


def commit_settings_update_plan(plan, confirmed_digest, config_path, *, home,
                                lock_timeout=DEFAULT_LOCK_TIMEOUT):
    """Commit ``plan`` when it is exactly the plan the user confirmed.

    ``config_path`` and ``home`` are the inputs the plan was built from.
    Returns a ``SettingsUpdate`` or raises ``SettingsUpdateError``:
    ``PROJECT_INPUT_REQUIRED`` (not a plan, or not this plan's digest),
    ``PROJECT_REGISTRY_LOCKED``, every code of the plan step,
    ``TRUST_CHANGED_DURING_RUN`` (the plan built again under the lock
    differs), ``PROJECT_WRITE_FAILED`` (the settings and the registry are
    unchanged) and ``PROJECT_SETTINGS_UPDATE_INCOMPLETE`` (plan and confirm
    the same update again).
    """
    if (type(plan) is not SettingsUpdatePlan or
            type(confirmed_digest) is not str or
            not _DIGEST.fullmatch(confirmed_digest) or
            plan.plan_digest != confirmed_digest):
        _refuse(PROJECT_INPUT_REQUIRED)
    try:
        home = _check_home(home)
        lock_directory = registry_paths(home, plan.project_id)[1].parent
        with acquire_registry_lock(lock_directory, timeout=lock_timeout):
            return _commit_locked(plan, config_path, home)
    except _REFUSALS as error:
        raise SettingsUpdateError(_code_of(error)) from None


__all__ = [
    "DURABILITY_CONFIRMED",
    "DURABILITY_UNKNOWN",
    "PROJECT_SETTINGS_UNCHANGED",
    "PROJECT_SETTINGS_UPDATE_INCOMPLETE",
    "SETTINGS_COPY_NAME",
    "SettingsUpdate",
    "SettingsUpdateError",
    "SettingsUpdatePlan",
    "UPDATE_FIELDS",
    "build_settings_update_plan",
    "commit_settings_update_plan",
]
