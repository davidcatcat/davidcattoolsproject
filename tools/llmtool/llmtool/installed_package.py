"""Installed-package identity and safe packed-file reads for llmtool callers.

Delivery receipts, role-card loaders, rule readers and helper-script readers
use this module to name the running package and read its packed files.
Read-only: starts no program, uses no network, reads no trust or user file and
writes nothing. Refusals name only a fixed code, never a machine path.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import llmtool

from . import artifact_identity, artifact_manifest, install_mode, source_freshness
from .errors import LLMToolError


FRESH = 'FRESH'
LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN = 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'
LLMTOOL_ARTIFACT_IDENTITY_MISMATCH = 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'

PACKED_FILE_UNLISTED = 'LLMTOOL_PACKED_FILE_UNLISTED'
PACKED_FILE_MISSING = 'LLMTOOL_PACKED_FILE_MISSING'
PACKED_FILE_LINK = 'LLMTOOL_PACKED_FILE_LINK'
PACKED_FILE_NOT_REGULAR = 'LLMTOOL_PACKED_FILE_NOT_REGULAR'
PACKED_FILE_TOO_LARGE = 'LLMTOOL_PACKED_FILE_TOO_LARGE'
PACKED_FILE_CHANGED = 'LLMTOOL_PACKED_FILE_CHANGED'
PACKED_FILE_UNREADABLE = 'LLMTOOL_PACKED_FILE_UNREADABLE'
PACKED_FILE_INVALID = 'LLMTOOL_PACKED_FILE_INVALID'

_METADATA_NAME = 'install-metadata.json'
_MANIFEST_NAME = 'artifact-manifest.json'
_PACKAGE_JSON_NAME = 'package.json'
_METADATA_LIMIT = 64 * 1024
_PACKAGE_JSON_LIMIT = 1024 * 1024
_MANIFEST_LIMIT = 64 * 1024 * 1024
_SHA256_HEX = re.compile(r'[0-9a-f]{64}\Z')
_ARTIFACT_CODE = re.compile(r'LLMTOOL_ARTIFACT_[A-Z0-9_]{1,64}\Z')
_ENTRY_FIELDS = frozenset(('path', 'sha256', 'size'))
_O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
_O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_O_NONBLOCK = getattr(os, 'O_NONBLOCK', 0)
_LINK_ERRNOS = frozenset(
    value for value in (errno.ELOOP, getattr(errno, 'EMLINK', None)) if value is not None
)


@dataclass(frozen=True)
class InstalledPackage:
    """The verified installed package tree and its identity."""

    folder: Path
    name: str
    version: str
    manifest_digest: str


class _ReadRefusal(Exception):
    """Internal bounded-read refusal carrying only a reason label."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _refuse(code):
    error = LLMToolError(code)
    error.completion_code = code
    raise error


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate key')
        value[key] = item
    return value


def _read_regular_path(path, limit):
    """Read one regular, non-symlink file of at most ``limit`` bytes.

    Raises ``_ReadRefusal`` with a fixed reason and no path.
    """
    if not _O_NOFOLLOW:
        raise _ReadRefusal('unreadable')
    flags = os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError as exc:
        raise _ReadRefusal('missing') from exc
    except OSError as exc:
        if exc.errno in _LINK_ERRNOS:
            raise _ReadRefusal('link') from exc
        raise _ReadRefusal('unreadable') from exc
    try:
        info = os.fstat(descriptor)
        if stat.S_ISLNK(info.st_mode):
            raise _ReadRefusal('link')
        if not stat.S_ISREG(info.st_mode):
            raise _ReadRefusal('not_regular')
        if info.st_size > limit:
            raise _ReadRefusal('too_large')
        chunks = []
        total = 0
        while True:
            chunk = os.read(descriptor, 1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise _ReadRefusal('too_large')
            chunks.append(chunk)
        return b''.join(chunks)
    except _ReadRefusal:
        raise
    except OSError as exc:
        raise _ReadRefusal('unreadable') from exc
    finally:
        os.close(descriptor)


def _open_root(folder):
    try:
        value = os.fspath(folder)
    except TypeError as exc:
        raise _ReadRefusal('unreadable') from exc
    if type(value) is not str or not value:
        raise _ReadRefusal('unreadable')
    flags = os.O_RDONLY | _O_DIRECTORY | _O_NONBLOCK
    try:
        descriptor = os.open(value, flags)
    except FileNotFoundError as exc:
        raise _ReadRefusal('missing') from exc
    except OSError as exc:
        raise _ReadRefusal('unreadable') from exc
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise _ReadRefusal('unreadable')
    except _ReadRefusal:
        raise
    except OSError as exc:
        os.close(descriptor)
        raise _ReadRefusal('unreadable') from exc
    return descriptor


def _read_relative(root_descriptor, relative, limit):
    """Read one manifest-relative regular file under ``root_descriptor`` safely."""
    if not _O_NOFOLLOW:
        raise _ReadRefusal('unreadable')
    parts = relative.split('/')
    directories = []
    current = root_descriptor
    try:
        for part in parts[:-1]:
            try:
                child = os.open(
                    part,
                    os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW,
                    dir_fd=current,
                )
            except FileNotFoundError as exc:
                raise _ReadRefusal('missing') from exc
            except OSError as exc:
                if exc.errno in _LINK_ERRNOS:
                    raise _ReadRefusal('link') from exc
                raise _ReadRefusal('not_regular') from exc
            directories.append(child)
            current = child
        try:
            descriptor = os.open(
                parts[-1],
                os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK,
                dir_fd=current,
            )
        except FileNotFoundError as exc:
            raise _ReadRefusal('missing') from exc
        except OSError as exc:
            if exc.errno in _LINK_ERRNOS:
                raise _ReadRefusal('link') from exc
            if exc.errno == errno.EISDIR:
                raise _ReadRefusal('not_regular') from exc
            raise _ReadRefusal('unreadable') from exc
        try:
            info = os.fstat(descriptor)
            if stat.S_ISLNK(info.st_mode):
                raise _ReadRefusal('link')
            if not stat.S_ISREG(info.st_mode):
                raise _ReadRefusal('not_regular')
            if info.st_size > limit:
                raise _ReadRefusal('too_large')
            chunks = []
            total = 0
            while True:
                chunk = os.read(descriptor, 1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise _ReadRefusal('too_large')
                chunks.append(chunk)
            return b''.join(chunks)
        except _ReadRefusal:
            raise
        except OSError as exc:
            raise _ReadRefusal('unreadable') from exc
        finally:
            os.close(descriptor)
    finally:
        for directory in reversed(directories):
            try:
                os.close(directory)
            except OSError:
                pass


def _read_json_regular(path, limit):
    raw = _read_regular_path(path, limit)
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise _ReadRefusal('invalid') from exc


def _parse_manifest_entries(manifest_bytes):
    """Return validated (path, sha256, size) entries, or refuse PACKED_FILE_INVALID."""
    if type(manifest_bytes) is not bytes:
        _refuse(PACKED_FILE_INVALID)
    digests = artifact_manifest.manifest_digests(manifest_bytes)
    if type(digests) is not tuple:
        _refuse(PACKED_FILE_INVALID)
    try:
        entries = json.loads(manifest_bytes.decode('utf-8'))
    except (UnicodeError, ValueError, RecursionError):
        _refuse(PACKED_FILE_INVALID)
    if type(entries) is not list:
        _refuse(PACKED_FILE_INVALID)
    parsed = []
    seen = set()
    for entry in entries:
        if type(entry) is not dict or set(entry) != _ENTRY_FIELDS:
            _refuse(PACKED_FILE_INVALID)
        path = entry['path']
        digest = entry['sha256']
        size = entry['size']
        if (type(path) is not str or type(digest) is not str or
                type(size) is not int):
            _refuse(PACKED_FILE_INVALID)
        if _SHA256_HEX.fullmatch(digest) is None or size < 0:
            _refuse(PACKED_FILE_INVALID)
        parts = path.split('/')
        if (not path or path.startswith('/') or '\\' in path or
                any(part in ('', '.', '..') for part in parts)):
            _refuse(PACKED_FILE_INVALID)
        try:
            path.encode('utf-8')
        except UnicodeError:
            _refuse(PACKED_FILE_INVALID)
        if path in seen:
            _refuse(PACKED_FILE_INVALID)
        seen.add(path)
        parsed.append((path, digest, size))
    return parsed, digests[0]


def installed_package():
    """Return the verified installed package identity, or None for a source checkout.

    A source checkout (``source_freshness.install_state()`` answers None)
    answers None. ``FRESH`` returns an :class:`InstalledPackage` with the tree
    folder, package name, version and manifest digests. Every other answer is
    refused with that answer's fixed code.
    """
    state = source_freshness.install_state()
    if state is None:
        return None
    if state != FRESH:
        if type(state) is str and _ARTIFACT_CODE.fullmatch(state):
            _refuse(state)
        _refuse(LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN)

    try:
        package_file = Path(llmtool.__file__).resolve()
        package_dir = package_file.parent
        tree_root = package_dir.parents[1]
        candidates = (
            package_dir / _METADATA_NAME,
            package_dir.parent / _METADATA_NAME,
        )
        found = next((path for path in candidates if os.path.lexists(path)), None)
    except (OSError, RuntimeError, ValueError, IndexError):
        _refuse(LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN)
    if found is None:
        _refuse(install_mode.ARTIFACT_METADATA_INVALID)

    try:
        metadata = _read_json_regular(found, _METADATA_LIMIT)
    except _ReadRefusal:
        _refuse(install_mode.ARTIFACT_METADATA_INVALID)

    git_roots = [tree_root]
    if len(package_file.parents) > 3:
        git_roots.append(package_file.parents[3])
    has_git_dir = any(os.path.lexists(root / '.git') for root in git_roots)
    try:
        decision = install_mode.decide_install_mode(
            metadata, has_git_dir=has_git_dir
        )
    except LLMToolError as exc:
        code = getattr(exc, 'completion_code', None)
        if code in install_mode.ARTIFACT_ERROR_CODES:
            _refuse(code)
        _refuse(install_mode.ARTIFACT_METADATA_INVALID)
    if decision.mode is not install_mode.InstallMode.INSTALLED:
        _refuse(LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN)

    try:
        root_descriptor = _open_root(tree_root)
    except _ReadRefusal:
        _refuse(LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN)
    try:
        try:
            package_raw = _read_relative(
                root_descriptor, _PACKAGE_JSON_NAME, _PACKAGE_JSON_LIMIT
            )
            manifest_raw = _read_relative(
                root_descriptor, _MANIFEST_NAME, _MANIFEST_LIMIT
            )
        except _ReadRefusal:
            _refuse(LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN)
    finally:
        os.close(root_descriptor)

    try:
        package = json.loads(
            package_raw.decode('utf-8'), object_pairs_hook=_unique_object
        )
    except (UnicodeError, ValueError, RecursionError):
        package = None
    name = package.get('name') if type(package) is dict else None
    version = package.get('version') if type(package) is dict else None
    digests = artifact_manifest.manifest_digests(manifest_raw)
    if type(digests) is not tuple:
        _refuse(LLMTOOL_ARTIFACT_IDENTITY_MISMATCH)
    manifest_digest = digests[0]
    verified = (
        artifact_manifest.verify_manifest(tree_root, manifest_raw) ==
        artifact_manifest.ARTIFACT_VERIFY_MATCH
    )
    record = {
        'name': decision.package_name,
        'version': decision.package_version,
        'integrity': decision.artifact_digest,
    }
    observed = {
        'name': name if type(name) is str and name else None,
        'version': version if type(version) is str and version else None,
        'integrity': manifest_digest if verified else None,
    }
    if (artifact_identity.check_artifact_identity(record, observed) !=
            artifact_identity.ARTIFACT_IDENTITY_MATCH):
        _refuse(LLMTOOL_ARTIFACT_IDENTITY_MISMATCH)
    return InstalledPackage(
        folder=tree_root,
        name=decision.package_name,
        version=decision.package_version,
        manifest_digest=manifest_digest,
    )


def _packed_code(reason):
    return {
        'missing': PACKED_FILE_MISSING,
        'link': PACKED_FILE_LINK,
        'not_regular': PACKED_FILE_NOT_REGULAR,
        'too_large': PACKED_FILE_TOO_LARGE,
        'unreadable': PACKED_FILE_UNREADABLE,
    }.get(reason, PACKED_FILE_UNREADABLE)


def read_packed_file(package, relative_path, max_bytes):
    """Return the bytes of one manifest-listed packed file.

    ``package`` is the verified answer of :func:`installed_package`.
    ``relative_path`` is the manifest-relative path and ``max_bytes`` the
    largest accepted size. The manifest must still match the answer's digest,
    list the path, and the bytes read must match the listed size and digest.
    Every refusal raises ``LLMToolError`` with a fixed ``LLMTOOL_PACKED_FILE_*``
    code and no path in its message.
    """
    if type(package) is not InstalledPackage:
        _refuse(PACKED_FILE_INVALID)
    if not isinstance(package.folder, Path):
        _refuse(PACKED_FILE_INVALID)
    if (type(package.manifest_digest) is not str or
            _SHA256_HEX.fullmatch(package.manifest_digest) is None):
        _refuse(PACKED_FILE_INVALID)
    if type(relative_path) is not str:
        _refuse(PACKED_FILE_UNLISTED)
    if type(max_bytes) is not int or max_bytes < 0:
        _refuse(PACKED_FILE_INVALID)

    try:
        root_descriptor = _open_root(package.folder)
    except _ReadRefusal as exc:
        _refuse(_packed_code(exc.reason))
    try:
        try:
            manifest_raw = _read_relative(
                root_descriptor, _MANIFEST_NAME, _MANIFEST_LIMIT
            )
        except _ReadRefusal as exc:
            _refuse(_packed_code(exc.reason))
        entries, manifest_digest = _parse_manifest_entries(manifest_raw)
        if manifest_digest != package.manifest_digest:
            _refuse(PACKED_FILE_CHANGED)
        listed = {path: (digest, size) for path, digest, size in entries}
        if relative_path not in listed:
            _refuse(PACKED_FILE_UNLISTED)
        expected_digest, expected_size = listed[relative_path]
        if expected_size > max_bytes:
            _refuse(PACKED_FILE_TOO_LARGE)
        try:
            data = _read_relative(root_descriptor, relative_path, max_bytes)
        except _ReadRefusal as exc:
            _refuse(_packed_code(exc.reason))
        if (len(data) != expected_size or
                hashlib.sha256(data).hexdigest() != expected_digest):
            _refuse(PACKED_FILE_CHANGED)
        return data
    finally:
        os.close(root_descriptor)


__all__ = [
    'FRESH',
    'InstalledPackage',
    'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN',
    'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH',
    'PACKED_FILE_CHANGED',
    'PACKED_FILE_INVALID',
    'PACKED_FILE_LINK',
    'PACKED_FILE_MISSING',
    'PACKED_FILE_NOT_REGULAR',
    'PACKED_FILE_TOO_LARGE',
    'PACKED_FILE_UNLISTED',
    'PACKED_FILE_UNREADABLE',
    'installed_package',
    'read_packed_file',
]
