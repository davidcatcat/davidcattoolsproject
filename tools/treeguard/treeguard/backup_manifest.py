"""SHA-256 backup artefact manifests (issue #2787, slice B1).

Build a manifest of SHA-256 digests and byte sizes for the files in a backup
directory, re-verify a directory against a manifest, and round-trip the
manifest as JSON text.  The module is deliberately standalone: it uses only the
standard library and does not import any other TreeGuard module.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from typing import Mapping, Optional, Tuple

#: Version written to, and required from, JSON manifests.
SCHEMA_VERSION = 1

#: Digest reads are bounded by this many bytes per ``read`` call.
CHUNK_SIZE = 64 * 1024

INVALID_NAME = 'INVALID_NAME'
MISSING = 'MISSING'
SYMLINK = 'SYMLINK'
NOT_REGULAR_FILE = 'NOT_REGULAR_FILE'
UNREADABLE = 'UNREADABLE'
SIZE_CHANGED = 'SIZE_CHANGED'
DIGEST_CHANGED = 'DIGEST_CHANGED'
UNKNOWN_SCHEMA_VERSION = 'UNKNOWN_SCHEMA_VERSION'
UNKNOWN_FIELD = 'UNKNOWN_FIELD'
MALFORMED_DIGEST = 'MALFORMED_DIGEST'
MALFORMED_MANIFEST = 'MALFORMED_MANIFEST'
MALFORMED_JSON = 'MALFORMED_JSON'

_TOP_LEVEL_FIELDS = frozenset({'schema_version', 'files'})
_ENTRY_FIELDS = frozenset({'sha256', 'size'})
_HEX_DIGITS = frozenset('0123456789abcdefABCDEF')


class ManifestError(Exception):
    """A refusal raised by this module with a stable upper-case reason."""

    def __init__(self, reason: str, detail: Optional[str] = None):
        self.reason = reason
        self.detail = detail
        message = reason if detail is None else '%s: %s' % (reason, detail)
        super().__init__(message)


@dataclass(frozen=True)
class FileEntry:
    """The expected digest and size of one manifest entry."""

    digest: str
    size: int


@dataclass(frozen=True)
class Manifest:
    """A mapping of plain file name to its expected digest and size."""

    files: Mapping[str, FileEntry]
    schema_version: int = SCHEMA_VERSION


@dataclass(frozen=True)
class Difference:
    """One file that did not match its manifest entry."""

    name: str
    reason: str


@dataclass(frozen=True)
class VerificationResult:
    """The outcome of re-verifying a directory against a manifest."""

    verified: bool
    differences: Tuple[Difference, ...] = ()


def _plain_name(name: str) -> str:
    """Return a plain file name, or refuse anything that resolves elsewhere."""
    if not isinstance(name, str) or not name:
        raise ManifestError(INVALID_NAME, repr(name))
    if name in ('.', '..') or os.path.basename(name) != name:
        raise ManifestError(INVALID_NAME, name)
    if '/' in name or '\\' in name:
        raise ManifestError(INVALID_NAME, name)
    if '\x00' in name:
        raise ManifestError(INVALID_NAME, name)
    return name


def _valid_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in _HEX_DIGITS for character in value)
    )


def _no_follow_opener(path: str, flags: int) -> int:
    """Open ``path`` without following a symbolic link in the final component."""
    return os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0))


def _digest_regular_file(path: str) -> Tuple[str, int]:
    """Hash a regular file in bounded chunks without following symlinks.

    The path is opened with ``O_NOFOLLOW`` and the *opened descriptor* is
    checked with ``fstat`` before any byte is read.  A symlink or other
    non-regular file swapped in after an earlier ``lstat`` therefore cannot be
    read, and its target's bytes can never be mistaken for the expected file.
    """
    name = os.path.basename(path)
    try:
        handle = open(path, 'rb', opener=_no_follow_opener)
    except FileNotFoundError:
        raise ManifestError(MISSING, name) from None
    except OSError as error:
        if error.errno == getattr(errno, 'ELOOP', None):
            raise ManifestError(SYMLINK, name) from None
        raise ManifestError(UNREADABLE, name) from error
    with handle:
        try:
            info = os.fstat(handle.fileno())
        except OSError as error:
            raise ManifestError(UNREADABLE, name) from error
        if not stat.S_ISREG(info.st_mode):
            reason = SYMLINK if stat.S_ISLNK(info.st_mode) else NOT_REGULAR_FILE
            raise ManifestError(reason, name)
        digest = hashlib.sha256()
        size = 0
        try:
            while True:
                chunk = handle.read(CHUNK_SIZE)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
        except OSError as error:
            raise ManifestError(UNREADABLE, name) from error
    return digest.hexdigest(), size


def build_manifest(directory: object, names: object) -> Manifest:
    """Build a manifest for ``names`` (plain names) inside ``directory``."""
    base = os.fspath(directory)
    files = {}
    for name in names:
        clean = _plain_name(name)
        path = os.path.join(base, clean)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            raise ManifestError(MISSING, clean) from None
        except OSError as error:
            raise ManifestError(UNREADABLE, clean) from error
        if stat.S_ISLNK(info.st_mode):
            raise ManifestError(SYMLINK, clean)
        if not stat.S_ISREG(info.st_mode):
            raise ManifestError(NOT_REGULAR_FILE, clean)
        digest, size = _digest_regular_file(path)
        files[clean] = FileEntry(digest, size)
    return Manifest(files=files)


def verify_manifest(directory: object, manifest: Manifest) -> VerificationResult:
    """Re-verify every manifest entry against ``directory``."""
    base = os.fspath(directory)
    differences = []
    for name, entry in manifest.files.items():
        try:
            clean = _plain_name(name)
        except ManifestError:
            differences.append(Difference(name, INVALID_NAME))
            continue
        path = os.path.join(base, clean)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            differences.append(Difference(clean, MISSING))
            continue
        except OSError:
            differences.append(Difference(clean, UNREADABLE))
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            differences.append(Difference(clean, NOT_REGULAR_FILE))
            continue
        if info.st_size != entry.size:
            differences.append(Difference(clean, SIZE_CHANGED))
            continue
        try:
            digest, size = _digest_regular_file(path)
        except ManifestError as error:
            reason = (NOT_REGULAR_FILE if error.reason == SYMLINK
                      else error.reason)
            differences.append(Difference(clean, reason))
            continue
        except FileNotFoundError:
            differences.append(Difference(clean, MISSING))
            continue
        except OSError:
            differences.append(Difference(clean, UNREADABLE))
            continue
        if size != entry.size:
            differences.append(Difference(clean, SIZE_CHANGED))
        elif digest != entry.digest:
            differences.append(Difference(clean, DIGEST_CHANGED))
    return VerificationResult(not differences, tuple(differences))


def manifest_to_json(manifest: Manifest) -> str:
    """Serialise ``manifest`` as JSON text including ``schema_version``."""
    payload = {
        'schema_version': manifest.schema_version,
        'files': {
            name: {'sha256': entry.digest, 'size': entry.size}
            for name, entry in manifest.files.items()
        },
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def manifest_from_json(text: object) -> Manifest:
    """Read a JSON text back into a manifest, refusing unknown shapes."""
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise ManifestError(MALFORMED_JSON) from None
    if not isinstance(payload, dict):
        raise ManifestError(MALFORMED_MANIFEST, 'top level')
    if 'schema_version' not in payload:
        raise ManifestError(MALFORMED_MANIFEST, 'schema_version')
    version = payload['schema_version']
    if (not isinstance(version, int) or isinstance(version, bool)
            or version != SCHEMA_VERSION):
        raise ManifestError(UNKNOWN_SCHEMA_VERSION, str(version))
    unknown = set(payload) - _TOP_LEVEL_FIELDS
    if unknown:
        raise ManifestError(UNKNOWN_FIELD, sorted(unknown)[0])
    files = payload.get('files')
    if not isinstance(files, dict):
        raise ManifestError(MALFORMED_MANIFEST, 'files')
    entries = {}
    for name, raw in files.items():
        clean = _plain_name(name)
        if not isinstance(raw, dict):
            raise ManifestError(MALFORMED_MANIFEST, clean)
        unknown = set(raw) - _ENTRY_FIELDS
        if unknown:
            raise ManifestError(UNKNOWN_FIELD, sorted(unknown)[0])
        digest = raw.get('sha256')
        size = raw.get('size')
        if not _valid_digest(digest):
            raise ManifestError(MALFORMED_DIGEST, str(digest))
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ManifestError(MALFORMED_MANIFEST, clean)
        entries[clean] = FileEntry(digest.lower(), size)
    return Manifest(files=entries, schema_version=SCHEMA_VERSION)
