"""Per-project consent records for external writes.

The O5 ruling keeps a user-confirmed consent for external writes per
project.  A record has exactly the shape validated by
:mod:`llmtool.external_write_authorization`; this module only stores it.

Records live in one JSON file per project key under ``consents`` in the
per-user configuration directory.  The module performs no prompting and
creates no record on its own: a caller supplies a record that already
carries the confirmation.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

from .external_write_authorization import RESULT_ALLOWED, check_external_write
from .project_atomic_write import (
    ProjectWriteError,
    create_project_directory,
    write_project_file,
)
from .project_key import check_key
from .user_config_paths import user_config_dir

#: Directory below the user configuration directory that holds records.
CONSENT_DIRECTORY = 'consents'

#: Fixed refusal when a record offered for saving is not acceptable.
CONSENT_RECORD_INVALID = 'CONSENT_RECORD_INVALID'

#: Fixed refusal when a stored file or its directory cannot be trusted.
CONSENT_STORE_INVALID = 'CONSENT_STORE_INVALID'

#: Largest stored consent file accepted, matching the trust-file cap.
MAX_CONSENT_BYTES = 16 * 1024


class ConsentStoreError(Exception):
    """A record or stored file was refused; ``code`` is the only detail."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _unique_object(pairs):
    """Build a JSON object, refusing duplicate keys."""
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate key')
        value[key] = item
    return value


def _reject_constant(value):
    """Refuse non-finite JSON constants."""
    raise ValueError('non-finite number')


def _is_private_directory(path):
    """Return True when *path* is an existing owner-only directory.

    A missing path returns False.  A symlink, another file type, a foreign
    owner or any mode other than 0700 raises the fixed store refusal.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        raise ConsentStoreError(CONSENT_STORE_INVALID) from None
    if (not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_uid != os.geteuid()):
        raise ConsentStoreError(CONSENT_STORE_INVALID)
    return True


def _consents_directory(env, home):
    """Return the consents directory path below the user config directory."""
    return Path(user_config_dir(env, home)) / CONSENT_DIRECTORY


def _existing_directory(env, home):
    """Return the private consents directory, or None when it is absent."""
    directory = _consents_directory(env, home)
    if _is_private_directory(directory):
        return directory
    return None


def _missing_directories(path):
    """Return the absent ancestors of *path*, nearest first."""
    missing = []
    current = Path(path)
    while not os.path.lexists(current):
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    return missing


def _ensure_parent_directories(path):
    """Create any missing ancestors of *path* as owner-only directories.

    A fresh home has neither the user configuration directory nor its
    ``.config`` parent.  Existing ancestors are left untouched, so a caller
    supplied ``XDG_CONFIG_HOME`` keeps its own permissions.
    """
    for directory in reversed(_missing_directories(Path(path).parent)):
        try:
            create_project_directory(directory)
        except ProjectWriteError:
            if os.path.islink(directory) or not os.path.isdir(directory):
                raise


def _ensure_directory(env, home):
    """Return the private consents directory, creating it if absent."""
    directory = _consents_directory(env, home)
    if _is_private_directory(directory):
        return directory
    try:
        _ensure_parent_directories(directory)
        create_project_directory(directory)
    except (ProjectWriteError, OSError):
        raise ConsentStoreError(CONSENT_STORE_INVALID) from None
    return directory


def _record_path(env, home, project_key, create_directory):
    """Return the record path for an already checked project key."""
    directory = (_ensure_directory(env, home) if create_directory
                 else _existing_directory(env, home))
    if directory is None:
        return None
    return directory / (project_key + '.json')


def _validate_record(record, project_key, code):
    """Refuse *record* unless it is exactly a confirmed, valid record.

    The shape check is the existing authorization module's own validation,
    reached through :func:`check_external_write`.  Passing the record's own
    trust digest and an operation it lists makes the result ``allowed``
    exactly when the record is well formed and belongs to *project_key*.
    """
    if not isinstance(record, dict):
        raise ConsentStoreError(code)
    operations = record.get('operations')
    if not isinstance(operations, list) or not operations:
        raise ConsentStoreError(code)
    result = check_external_write(record, project_key,
                                  record.get('trust_sha256'), operations[0])
    if result != RESULT_ALLOWED:
        raise ConsentStoreError(code)
    return record


def _record_project_key(record, code):
    """Return the checked project key of a record offered for saving."""
    if not isinstance(record, dict):
        raise ConsentStoreError(code)
    project_id = record.get('project_id')
    if not isinstance(project_id, str):
        raise ConsentStoreError(code)
    _validate_record(record, project_id, code)
    return check_key(project_id)


def _read_record(path, project_key):
    """Read and validate one stored record; None when the file is absent."""
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
             getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NONBLOCK', 0))
    descriptor = None
    try:
        descriptor = os.open(path, flags)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1):
            raise ConsentStoreError(CONSENT_STORE_INVALID)
        if info.st_size > MAX_CONSENT_BYTES:
            raise ConsentStoreError(CONSENT_STORE_INVALID)
        with os.fdopen(descriptor, 'rb', closefd=True) as stream:
            descriptor = None
            raw = stream.read(MAX_CONSENT_BYTES + 1)
    except FileNotFoundError:
        return None
    except ConsentStoreError:
        raise
    except OSError:
        raise ConsentStoreError(CONSENT_STORE_INVALID) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if len(raw) > MAX_CONSENT_BYTES:
        raise ConsentStoreError(CONSENT_STORE_INVALID)
    try:
        record = json.loads(raw.decode('utf-8'),
                            object_pairs_hook=_unique_object,
                            parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ConsentStoreError(CONSENT_STORE_INVALID) from None
    return _validate_record(record, project_key, CONSENT_STORE_INVALID)


def save(env, home, record):
    """Store *record* for its project, replacing any earlier record.

    *record* must be exactly the confirmed authorization record accepted by
    :mod:`llmtool.external_write_authorization` and its project key must pass
    :func:`llmtool.project_key.check_key`.  The file is written atomically
    with mode 0600 into an owner-only 0700 consents directory.
    """
    project_key = _record_project_key(record, CONSENT_RECORD_INVALID)
    raw = json.dumps(record, sort_keys=True, separators=(',', ':'),
                     ensure_ascii=True).encode('utf-8')
    if len(raw) > MAX_CONSENT_BYTES:
        raise ConsentStoreError(CONSENT_RECORD_INVALID)
    path = _record_path(env, home, project_key, True)
    try:
        write_project_file(path, raw)
    except ProjectWriteError:
        raise ConsentStoreError(CONSENT_STORE_INVALID) from None
    return None


def load(env, home, project_key):
    """Return the stored record for *project_key*, or None when absent.

    An unreadable, symlinked, oversized, non-private or malformed stored
    file refuses with :data:`CONSENT_STORE_INVALID` and is never returned as
    consent.
    """
    key = check_key(project_key)
    path = _record_path(env, home, key, False)
    if path is None:
        return None
    return _read_record(path, key)


def revoke(env, home, project_key):
    """Remove the stored record for *project_key*.

    The call is a no-op when no record exists.
    """
    key = check_key(project_key)
    path = _record_path(env, home, key, False)
    if path is None:
        return None
    try:
        os.unlink(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise ConsentStoreError(CONSENT_STORE_INVALID) from None
    return None


def allowed(env, home, project_key, current_trust_sha256, operation_class):
    """Load the record and return the external write check result unchanged.

    A missing or refused record therefore refuses, and a record whose trust
    digest no longer matches *current_trust_sha256* lapses.
    """
    record = load(env, home, project_key)
    return check_external_write(record, project_key, current_trust_sha256,
                                operation_class)


# Explicitly named aliases by which callers may also refer to the functions.
save_consent = save
load_consent = load
revoke_consent = revoke
allowed_external_write = allowed
external_write_allowed = allowed

ExternalWriteConsentError = ConsentStoreError

__all__ = (
    'CONSENT_DIRECTORY',
    'CONSENT_RECORD_INVALID',
    'CONSENT_STORE_INVALID',
    'MAX_CONSENT_BYTES',
    'ConsentStoreError',
    'ExternalWriteConsentError',
    'save',
    'load',
    'revoke',
    'allowed',
    'save_consent',
    'load_consent',
    'revoke_consent',
    'allowed_external_write',
    'external_write_allowed',
)
