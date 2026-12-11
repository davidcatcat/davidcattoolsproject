"""Pure Task-record binding check for the A13.1 project registry.

Implements the O9 decision in section 5.3 of
``docs/design/a13-1-registration-trust-design.md`` and negative case N34:
a Task record that names the selected project is bound to it, one that names
another project is refused under the existing cross-project code, and a
record with no project binding is bound only through a migration marker that
names the selected project and whose recorded legacy digest equals the
record's trust-binding digest. Everything else is unbound and refused with
``PROJECT_RECORD_UNBOUND``.

The check is a pure function over caller-supplied values. It reads no file,
starts no process and does not change its inputs. Wiring the store to this
function is deliberately out of scope; the module has no caller.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
import re

from .project_key import ProjectKeyError, check_key
from .project_migration_marker import LegacyMigrationMarker

_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
_MARKER_KEYS = frozenset({"project_id", "legacy_trust_sha256"})
# Existing Task records call the trust-binding stamp by one of these names.
_DIGEST_KEYS = ("trust_binding_sha256", "trust_sha256", "trust_binding_digest")
_NESTED_DIGEST_KEYS = ("sha256", "digest")


class BindingCode(str, Enum):
    """Fixed result code for one Task-record binding outcome."""

    BOUND = "PROJECT_RECORD_BOUND"
    BOUND_TO_PROJECT = "PROJECT_RECORD_BOUND"
    BOUND_BY_MIGRATION = "PROJECT_RECORD_BOUND_BY_MIGRATION"
    BOUND_VIA_MIGRATION = "PROJECT_RECORD_BOUND_BY_MIGRATION"
    BOUND_THROUGH_MARKER = "PROJECT_RECORD_BOUND_BY_MIGRATION"
    OTHER_PROJECT = "PROJECT_CONTEXT_MISMATCH"
    OTHER = "PROJECT_CONTEXT_MISMATCH"
    UNBOUND = "PROJECT_RECORD_UNBOUND"
    RECORD_INVALID = "PROJECT_RECORD_INVALID"
    INVALID = "PROJECT_RECORD_INVALID"
    KEY_INVALID = "PROJECT_KEY_INVALID"
    MARKER_INVALID = "PROJECT_REGISTRY_INVALID"

    def __bool__(self):
        return (self is BindingCode.BOUND
                or self is BindingCode.BOUND_BY_MIGRATION)

    def __str__(self):
        return self.value

    @property
    def code(self):
        """The fixed refusal or binding code as a plain string."""
        return self.value

    @property
    def bound(self):
        """True for a direct or migration-marker binding."""
        return bool(self)

    @property
    def is_bound(self):
        return bool(self)

    @property
    def via_migration(self):
        """True only when the record is bound through the migration marker."""
        return self is BindingCode.BOUND_BY_MIGRATION


TaskProjectBinding = BindingCode


def _record_project_id(record):
    """Return ``(project_id, error_code)`` for a record's explicit project."""
    if "project_id" not in record or record["project_id"] is None:
        return None, None
    try:
        return check_key(record["project_id"]), None
    except ProjectKeyError:
        return None, BindingCode.KEY_INVALID


def _record_digest(record):
    """Return ``(digest, error_code)`` for the record's trust-binding stamp.

    ``None`` means the record carries no stamp. A present but malformed stamp
    is a malformed record, never a value to compare.
    """
    values = []
    for key in _DIGEST_KEYS:
        if key in record and record[key] is not None:
            values.append(record[key])
    if "trust_binding" in record and record["trust_binding"] is not None:
        stamp = record["trust_binding"]
        if isinstance(stamp, Mapping):
            for key in _NESTED_DIGEST_KEYS:
                if key in stamp and stamp[key] is not None:
                    values.append(stamp[key])
        else:
            values.append(stamp)
    if not values:
        return None, None
    for value in values:
        if type(value) is not str or _HEX64.fullmatch(value) is None:
            return None, BindingCode.RECORD_INVALID
    if len(set(values)) != 1:
        return None, BindingCode.RECORD_INVALID
    return values[0], None


def _marker_fields(marker):
    """Return ``(project_id, digest, error_code)`` for a migration marker."""
    if marker is None:
        return None, None, None
    if isinstance(marker, LegacyMigrationMarker):
        project_id = marker.project_id
        digest = marker.legacy_trust_sha256
    elif isinstance(marker, Mapping):
        if set(marker.keys()) != _MARKER_KEYS:
            return None, None, BindingCode.MARKER_INVALID
        project_id = marker["project_id"]
        digest = marker["legacy_trust_sha256"]
    else:
        return None, None, BindingCode.MARKER_INVALID

    if type(project_id) is not str:
        return None, None, BindingCode.MARKER_INVALID
    try:
        check_key(project_id)
    except ProjectKeyError:
        return None, None, BindingCode.MARKER_INVALID
    if type(digest) is not str or _HEX64.fullmatch(digest) is None:
        return None, None, BindingCode.MARKER_INVALID
    return project_id, digest, None


def resolve_task_project_binding(record, selected_project_key,
                                 migration_marker=None):
    """Classify ``record`` against the selected project and migration marker.

    ``record`` is a caller-supplied mapping. A record whose ``project_id`` is
    :data:`BindingCode.BOUND` when it equals ``selected_project_key`` and
    :data:`BindingCode.OTHER_PROJECT` when it names another project. A record
    with no ``project_id`` is :data:`BindingCode.BOUND_BY_MIGRATION` only when
    the marker names ``selected_project_key`` and the record's trust-binding
    digest equals the marker's ``legacy_trust_sha256``; every other such
    record is :data:`BindingCode.UNBOUND`. A malformed record, selected key or
    marker is refused with its fixed code and is never reported as bound.

    No file is read, no process is started and no input is changed.
    """
    try:
        check_key(selected_project_key)
    except ProjectKeyError:
        return BindingCode.KEY_INVALID

    if not isinstance(record, Mapping):
        return BindingCode.RECORD_INVALID

    project_id, error = _record_project_id(record)
    if error is not None:
        return error
    digest, error = _record_digest(record)
    if error is not None:
        return error

    if project_id is not None:
        if project_id == selected_project_key:
            return BindingCode.BOUND
        return BindingCode.OTHER_PROJECT

    marker_project_id, marker_digest, error = _marker_fields(migration_marker)
    if error is not None:
        return error
    if marker_project_id is None or marker_project_id != selected_project_key:
        return BindingCode.UNBOUND
    if digest is None or digest != marker_digest:
        return BindingCode.UNBOUND
    return BindingCode.BOUND_BY_MIGRATION


classify_task_project_binding = resolve_task_project_binding
check_task_project_binding = resolve_task_project_binding
classify = resolve_task_project_binding
resolve = resolve_task_project_binding
check = resolve_task_project_binding


PROJECT_RECORD_BOUND = BindingCode.BOUND
PROJECT_RECORD_BOUND_BY_MIGRATION = BindingCode.BOUND_BY_MIGRATION
PROJECT_RECORD_BOUND_VIA_MIGRATION = BindingCode.BOUND_BY_MIGRATION
PROJECT_RECORD_BOUND_THROUGH_MARKER = BindingCode.BOUND_BY_MIGRATION
PROJECT_RECORD_OTHER_PROJECT = BindingCode.OTHER_PROJECT
PROJECT_CONTEXT_MISMATCH = BindingCode.OTHER_PROJECT
PROJECT_RECORD_UNBOUND = BindingCode.UNBOUND
PROJECT_RECORD_INVALID = BindingCode.RECORD_INVALID
PROJECT_KEY_INVALID = BindingCode.KEY_INVALID
PROJECT_REGISTRY_INVALID = BindingCode.MARKER_INVALID


__all__ = [
    "BindingCode",
    "TaskProjectBinding",
    "resolve_task_project_binding",
    "classify_task_project_binding",
    "check_task_project_binding",
    "classify",
    "resolve",
    "check",
    "PROJECT_RECORD_BOUND",
    "PROJECT_RECORD_BOUND_BY_MIGRATION",
    "PROJECT_RECORD_BOUND_VIA_MIGRATION",
    "PROJECT_RECORD_BOUND_THROUGH_MARKER",
    "PROJECT_RECORD_OTHER_PROJECT",
    "PROJECT_CONTEXT_MISMATCH",
    "PROJECT_RECORD_UNBOUND",
    "PROJECT_RECORD_INVALID",
    "PROJECT_KEY_INVALID",
    "PROJECT_REGISTRY_INVALID",
]
