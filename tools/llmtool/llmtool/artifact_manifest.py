"""Build and verify a packed-file artifact manifest.

The manifest is canonical JSON bytes: a list of ``path``, ``sha256`` and
``size`` entries sorted by path, with sorted keys and no insignificant
whitespace. Paths are relative POSIX form and name only regular, non-symlink
files under the supplied root.

The module reads the listed files but never writes and never uses the network.
A refusal is a fixed code and never repeats a path or file content.
"""

import base64
import hashlib
import json
import os
import re
import stat

from .npm_integrity import parse_npm_integrity

ARTIFACT_MANIFEST_INVALID = 'ARTIFACT_MANIFEST_INVALID'
ARTIFACT_MANIFEST_PATH_INVALID = 'ARTIFACT_MANIFEST_PATH_INVALID'
ARTIFACT_MANIFEST_DUPLICATE_PATH = 'ARTIFACT_MANIFEST_DUPLICATE_PATH'
ARTIFACT_MANIFEST_UNREADABLE = 'ARTIFACT_MANIFEST_UNREADABLE'
ARTIFACT_MANIFEST_NOT_REGULAR = 'ARTIFACT_MANIFEST_NOT_REGULAR'
ARTIFACT_VERIFY_MATCH = 'ARTIFACT_VERIFY_MATCH'
ARTIFACT_VERIFY_MISSING = 'ARTIFACT_VERIFY_MISSING'
ARTIFACT_VERIFY_UNREADABLE = 'ARTIFACT_VERIFY_UNREADABLE'
ARTIFACT_VERIFY_WRONG_SIZE = 'ARTIFACT_VERIFY_WRONG_SIZE'
ARTIFACT_VERIFY_CHANGED = 'ARTIFACT_VERIFY_CHANGED'
ARTIFACT_VERIFY_UNLISTED = 'ARTIFACT_VERIFY_UNLISTED'

_SHA256_HEX = re.compile(r'[0-9a-f]{64}\Z')
_ENTRY_FIELDS = frozenset(('path', 'sha256', 'size'))
_O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
_O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_O_NONBLOCK = getattr(os, 'O_NONBLOCK', 0)
_READ_MISSING = 'missing'
_READ_NOT_REGULAR = 'not_regular'
_READ_UNREADABLE = 'unreadable'


def _validated_paths(relative_paths):
    """Return the validated path list, or a fixed refusal code."""
    if type(relative_paths) not in (list, tuple):
        return ARTIFACT_MANIFEST_INVALID
    seen = set()
    paths = []
    for relative in relative_paths:
        if type(relative) is not str or not relative or '\x00' in relative:
            return ARTIFACT_MANIFEST_PATH_INVALID
        try:
            relative.encode('utf-8')
        except UnicodeEncodeError:
            return ARTIFACT_MANIFEST_PATH_INVALID
        if relative.startswith('/') or '\\' in relative:
            return ARTIFACT_MANIFEST_PATH_INVALID
        if relative[1:2] == ':':
            return ARTIFACT_MANIFEST_PATH_INVALID
        parts = relative.split('/')
        if any(part in ('', '.', '..') for part in parts):
            return ARTIFACT_MANIFEST_PATH_INVALID
        if relative in seen:
            return ARTIFACT_MANIFEST_DUPLICATE_PATH
        seen.add(relative)
        paths.append(relative)
    return paths


def _open_root_directory(root_value):
    """Open ``root_value`` as a directory descriptor without reading it.

    Returns ``(descriptor, None)`` or ``(None, reason)`` where ``reason`` is an
    internal ``_READ_*`` value. Checking the descriptor type keeps an absent
    root and a root that is a file from both reaching a tree match.
    """
    try:
        descriptor = os.open(
            root_value, os.O_RDONLY | _O_DIRECTORY | _O_NONBLOCK
        )
    except FileNotFoundError:
        return None, _READ_MISSING
    except OSError:
        return None, _READ_UNREADABLE
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            return None, _READ_UNREADABLE
    except OSError:
        os.close(descriptor)
        return None, _READ_UNREADABLE
    return descriptor, None


def _read_at(root_descriptor, relative):
    """Read one listed file through descriptors rooted at ``root_descriptor``.

    Every component is opened relative to its parent descriptor without
    following a symlink, so a path replaced after a prior check cannot redirect
    the read outside the root. Returns ``(bytes, None)`` or ``(None, reason)``
    with an internal ``_READ_*`` value.
    """
    if not _O_NOFOLLOW:
        return None, _READ_UNREADABLE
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
            except FileNotFoundError:
                return None, _READ_MISSING
            except NotImplementedError:
                return None, _READ_UNREADABLE
            except OSError:
                return None, _READ_NOT_REGULAR
            directories.append(child)
            current = child
        try:
            descriptor = os.open(
                parts[-1],
                os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK,
                dir_fd=current,
            )
        except FileNotFoundError:
            return None, _READ_MISSING
        except NotImplementedError:
            return None, _READ_UNREADABLE
        except OSError:
            return None, _READ_NOT_REGULAR
        try:
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    return None, _READ_NOT_REGULAR
                chunks = []
                while True:
                    chunk = os.read(descriptor, 1 << 20)
                    if not chunk:
                        break
                    chunks.append(chunk)
            except OSError:
                return None, _READ_UNREADABLE
            return b''.join(chunks), None
        finally:
            os.close(descriptor)
    finally:
        for directory in reversed(directories):
            try:
                os.close(directory)
            except OSError:
                pass


def _root_path(root):
    """Return the root as a filesystem path, or ``None`` when unusable."""
    try:
        value = os.fspath(root)
    except TypeError:
        return None
    return value if type(value) is str and value else None


def build_manifest(root, relative_paths):
    """Return canonical manifest bytes for ``relative_paths`` under ``root``.

    Each listed path must be relative POSIX form without parent references,
    absolute prefixes or duplicates. Every listed file is read and must be a
    regular non-symlink file. On any refusal this returns one of the fixed
    ``ARTIFACT_MANIFEST_*`` codes instead of bytes.
    """
    paths = _validated_paths(relative_paths)
    if type(paths) is not list:
        return paths
    root_value = _root_path(root)
    if root_value is None:
        return ARTIFACT_MANIFEST_INVALID
    root_descriptor, _reason = _open_root_directory(root_value)
    if root_descriptor is None:
        return ARTIFACT_MANIFEST_UNREADABLE
    try:
        entries = []
        for relative in paths:
            data, reason = _read_at(root_descriptor, relative)
            if reason == _READ_NOT_REGULAR:
                return ARTIFACT_MANIFEST_NOT_REGULAR
            if reason is not None:
                return ARTIFACT_MANIFEST_UNREADABLE
            entries.append({
                'path': relative,
                'sha256': hashlib.sha256(data).hexdigest(),
                'size': len(data),
            })
        entries.sort(key=lambda entry: entry['path'])
        return json.dumps(
            entries,
            sort_keys=True,
            separators=(',', ':'),
            ensure_ascii=False,
        ).encode('utf-8')
    finally:
        os.close(root_descriptor)


def manifest_digests(manifest_bytes):
    """Return ``(artifact_digest, integrity)`` or a fixed refusal code.

    ``artifact_digest`` is the 64 lowercase hexadecimal SHA-256 of the
    manifest bytes. ``integrity`` is their SHA-512 SRI value, validated with
    the existing npm integrity parser.
    """
    if type(manifest_bytes) is not bytes:
        return ARTIFACT_MANIFEST_INVALID
    artifact_digest = hashlib.sha256(manifest_bytes).hexdigest()
    integrity = 'sha512-' + base64.b64encode(
        hashlib.sha512(manifest_bytes).digest()
    ).decode('ascii')
    if parse_npm_integrity(integrity) != ('sha512', 64):
        return ARTIFACT_MANIFEST_INVALID
    return artifact_digest, integrity


def _parse_manifest(manifest_bytes):
    """Return parsed entries or a fixed refusal code."""
    if type(manifest_bytes) is not bytes:
        return ARTIFACT_MANIFEST_INVALID
    try:
        entries = json.loads(manifest_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return ARTIFACT_MANIFEST_INVALID
    if type(entries) is not list:
        return ARTIFACT_MANIFEST_INVALID
    parsed = []
    paths = []
    for entry in entries:
        if type(entry) is not dict or set(entry) != _ENTRY_FIELDS:
            return ARTIFACT_MANIFEST_INVALID
        path = entry['path']
        digest = entry['sha256']
        size = entry['size']
        if type(path) is not str or type(digest) is not str or type(size) is not int:
            return ARTIFACT_MANIFEST_INVALID
        if _SHA256_HEX.fullmatch(digest) is None or size < 0:
            return ARTIFACT_MANIFEST_INVALID
        paths.append(path)
        parsed.append((path, digest, size))
    paths_result = _validated_paths(paths)
    if type(paths_result) is not list:
        return paths_result
    return parsed


def _unlisted_file(root_value, listed):
    """Return True when the tree holds one file whose path is not listed.

    A directory that cannot be scanned raises its ``OSError`` instead of being
    skipped, so an incomplete scan never reads as a tree with no extras.
    """
    def _raise(error):
        raise error

    for directory, _directories, filenames in os.walk(
            root_value, followlinks=False, onerror=_raise):
        for name in filenames:
            relative = os.path.relpath(
                os.path.join(directory, name), root_value
            ).replace(os.sep, '/')
            if relative not in listed:
                return True
    return False


def verify_manifest(root, manifest_bytes, *, include_unlisted=False):
    """Compare the tree under ``root`` with ``manifest_bytes``.

    Every listed file is re-read. The result is ``ARTIFACT_VERIFY_MATCH`` or a
    fixed code for a missing, unreadable, wrongly sized or changed file. With
    ``include_unlisted`` true, a file present in the tree but absent from the
    manifest is reported as ``ARTIFACT_VERIFY_UNLISTED`` after the listed
    files pass. Results never include a path or file content.
    """
    parsed = _parse_manifest(manifest_bytes)
    if type(parsed) is not list:
        return parsed
    root_value = _root_path(root)
    if root_value is None:
        return ARTIFACT_MANIFEST_INVALID
    root_descriptor, root_reason = _open_root_directory(root_value)
    if root_descriptor is None:
        if root_reason == _READ_MISSING:
            return ARTIFACT_VERIFY_MISSING
        return ARTIFACT_VERIFY_UNREADABLE
    try:
        listed = set()
        for relative, expected_digest, expected_size in parsed:
            listed.add(relative)
            data, reason = _read_at(root_descriptor, relative)
            if reason == _READ_MISSING:
                return ARTIFACT_VERIFY_MISSING
            if reason is not None:
                return ARTIFACT_VERIFY_UNREADABLE
            if len(data) != expected_size:
                return ARTIFACT_VERIFY_WRONG_SIZE
            if hashlib.sha256(data).hexdigest() != expected_digest:
                return ARTIFACT_VERIFY_CHANGED
        if include_unlisted:
            try:
                has_unlisted = _unlisted_file(root_value, listed)
            except OSError:
                return ARTIFACT_VERIFY_UNREADABLE
            if has_unlisted:
                return ARTIFACT_VERIFY_UNLISTED
        return ARTIFACT_VERIFY_MATCH
    finally:
        os.close(root_descriptor)
