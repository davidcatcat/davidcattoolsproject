"""Pure Task-record binding check for the A13.1 project registry.

Implements the O9 decision in section 5.3 of
``docs/design/a13-1-registration-trust-design.md`` and negative case N34,
with the correction that separates the two kinds of legacy digest. A Task
record that names the selected project is bound to it; one that names another
project is refused under the existing cross-project code. A record with no
project binding is bound through a migration marker only when all three
hold: the marker names the selected project, the supplied digest of the
legacy trust file's bytes equals the marker's ``legacy_trust_sha256``, and the
record's ``trust_binding_sha256`` binding digest equals the supplied binding
digest of that same legacy file. The record's ``trust_sha256`` trust-file
stamp is audit-only and takes no part in the comparison. Everything else is
unbound and refused with ``PROJECT_RECORD_UNBOUND``.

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
# The marker's ``legacy_trust_sha256`` is the digest of the legacy trust
# file's bytes recorded at migration. The record's ``trust_binding_sha256``
# is a binding digest of that project, so it answers to the separately
# supplied binding digest of the legacy file, never to the marker's bytes
# digest. A record's ``trust_sha256`` trust-file digest is a third, audit-only
# stamp: every stamp is shape-checked, but only the binding digest is
# compared, and the marker's bytes digest is compared only with the supplied
# bytes digest.
_MIGRATION_DIGEST_KEY = "trust_binding_sha256"
_DIGEST_KEYS = ("trust_sha256", _MIGRATION_DIGEST_KEY)
# Distinguishes an omitted supplied digest (absent) from an explicit None
# (present but null, therefore malformed).
_UNSET = object()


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
    if "project_id" not in record:
        return None, None
    if record["project_id"] is None:
        # An explicit null is a malformed record, not an absent binding.
        return None, BindingCode.RECORD_INVALID
    try:
        return check_key(record["project_id"]), None
    except ProjectKeyError:
        return None, BindingCode.KEY_INVALID


def _record_digest(record):
    """Return ``(binding_digest, error_code)`` for a record's stamps.

    ``trust_binding_sha256`` is the record's trust-binding digest, the one the
    supplied legacy binding digest answers to. ``trust_sha256`` is a distinct
    audit-only trust-file stamp: it is shape-checked when present but never
    compared, so a different well-formed stamp does not prevent a binding.
    ``None`` means no ``trust_binding_sha256`` stamp is present. A stamp that
    is present but null, or present with any other malformed value, is a
    malformed record and is never treated as absent or compared.
    """
    for key in _DIGEST_KEYS:
        if key not in record:
            continue
        value = record[key]
        if type(value) is not str or _HEX64.fullmatch(value) is None:
            return None, BindingCode.RECORD_INVALID
    return record.get(_MIGRATION_DIGEST_KEY), None


def _supplied_digest(value):
    """Return ``(digest, error_code)`` for one supplied legacy digest.

    An omitted value (:data:`_UNSET`) means no digest was supplied: it is
    absent, not malformed. An explicit ``None`` or any other malformed value
    is refused as a malformed record binding and is never compared or read as
    bound.
    """
    if value is _UNSET:
        return None, None
    if type(value) is not str or _HEX64.fullmatch(value) is None:
        return None, BindingCode.RECORD_INVALID
    return value, None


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


def resolve_task_project_binding(
        record,
        selected_project_key,
        migration_marker=None,
        legacy_trust_sha256=_UNSET,
        legacy_trust_binding_sha256=_UNSET):
    """Classify ``record`` against the selected project and migration marker.

    ``record`` is a caller-supplied mapping. A record whose ``project_id`` is
    :data:`BindingCode.BOUND` when it equals ``selected_project_key`` and
    :data:`BindingCode.OTHER_PROJECT` when it names another project. A record
    with no ``project_id`` is :data:`BindingCode.BOUND_BY_MIGRATION` only when
    all three hold: the marker names ``selected_project_key``, the supplied
    ``legacy_trust_sha256`` bytes digest equals the marker's
    ``legacy_trust_sha256``, and the record's ``trust_binding_sha256`` equals
    the supplied ``legacy_trust_binding_sha256``; every other such record is
    :data:`BindingCode.UNBOUND`. The record's audit-only ``trust_sha256``
    takes no part.

    A malformed record, selected key, marker or supplied digest is refused
    with its fixed code and is never reported as bound. A field or argument
    that is present but null is malformed, not absent.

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

    # A record that names another project has its own fixed refusal code.
    if project_id is not None and project_id != selected_project_key:
        return BindingCode.OTHER_PROJECT

    # Judge the marker before any bound answer: a malformed supplied marker
    # is refused even when the record names the selected project explicitly.
    marker_project_id, marker_digest, error = _marker_fields(migration_marker)
    if error is not None:
        return error

    digest, error = _record_digest(record)
    if error is not None:
        return error

    supplied_bytes, error = _supplied_digest(legacy_trust_sha256)
    if error is not None:
        return error
    supplied_binding, error = _supplied_digest(legacy_trust_binding_sha256)
    if error is not None:
        return error

    if project_id is not None:
        return BindingCode.BOUND

    if marker_project_id is None or marker_project_id != selected_project_key:
        return BindingCode.UNBOUND
    if supplied_bytes is None or supplied_bytes != marker_digest:
        return BindingCode.UNBOUND
    if (digest is None or supplied_binding is None
            or digest != supplied_binding):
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
