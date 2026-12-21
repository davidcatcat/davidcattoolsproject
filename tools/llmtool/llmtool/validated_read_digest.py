"""Validator digest for the persistent validated-read cache (#4380 piece 4a).

A later piece (4b) keeps a persistent cache of Task records that already
passed the read-time validation. It may reuse such a verdict only while
everything that decides the verdict and is fixed for one process is
unchanged. ``validator_digest`` returns one value that covers exactly these
inputs:

1. the bytes of every Python source file (``*.py``) of the package, each
   bound to its path relative to the package root, whatever the order the
   files are listed in; compiled cache files (``__pycache__``, ``.pyc``) do
   not count;
2. the caller's named rule values, given as text, whatever their order (for
   example a limit that follows a bound read from a policy data file when
   the package is imported);
3. the Python version and the Unicode data version of the interpreter;
4. ``FORMAT_VERSION``, the cache format number.

The result is a 64-character lowercase hex text. Equal inputs give an equal
digest in any process. The encoding is length-prefixed and field-tagged, so
two different input sets never share one encoding.

Safety rule: this function never makes a record read fail. When the package
directory or any source file cannot be listed or read, or the inputs are not
of the documented kind, it returns ``NO_DIGEST`` (``None``), which a caller
must treat as cache off, and raises nothing.

Per-read inputs (the repository token of a record with an owner assignment
reference, the place history file the remote test host check reads) are not
part of this digest; the caller keys on them separately.

This module uses only the standard library and imports no llmtool module.
"""

import hashlib
import os
import stat
import struct
import sys
import threading
import unicodedata
from collections.abc import Mapping

FORMAT_VERSION = 1
NO_DIGEST = None

_DOMAIN = b'llmtool.validated_read_digest\x00'
_SOURCE_SUFFIX = '.py'
_CACHE_DIR = '__pycache__'
_CHUNK = 1 << 20
_MEMO_MAX = 16

# The installed package directory: this file's own directory.
_PACKAGE_ROOT = os.path.dirname(os.path.abspath(__file__))

_MEMO = {}
_MEMO_LOCK = threading.Lock()


class _Unavailable(Exception):
    """A source tree or file could not be listed or read."""


def validator_digest(package_root=None, rule_values=None,
                     python_version=None, unicode_version=None):
    """Return the validator digest for these inputs, or ``NO_DIGEST``.

    ``package_root`` defaults to the installed llmtool package; for that
    default the value is worked out at most once per process for each set
    of rule values and versions. ``rule_values`` maps rule names to value
    texts (``None`` means no rule values). ``python_version`` and
    ``unicode_version`` default to ``sys.version`` and
    ``unicodedata.unidata_version``.

    Never raises for an unreadable or missing source tree; returns
    ``NO_DIGEST`` instead.
    """
    try:
        rules = _rule_items(rule_values)
        if python_version is None:
            python_version = sys.version
        if unicode_version is None:
            unicode_version = unicodedata.unidata_version
        if not isinstance(python_version, str) or not isinstance(unicode_version, str):
            return NO_DIGEST
        fixed = (FORMAT_VERSION, rules, python_version, unicode_version)
        if package_root is not None:
            return _compute(os.fspath(package_root), fixed)
        with _MEMO_LOCK:
            if fixed in _MEMO:
                return _MEMO[fixed]
            value = _compute(_PACKAGE_ROOT, fixed)
            if len(_MEMO) >= _MEMO_MAX:
                _MEMO.clear()
            _MEMO[fixed] = value
            return value
    except (OSError, ValueError, TypeError, _Unavailable):
        return NO_DIGEST


def _rule_items(rule_values):
    """Return the rule values as a sorted tuple of (name, value) texts."""
    if rule_values is None:
        return ()
    if not isinstance(rule_values, Mapping):
        raise TypeError('rule values must be a mapping')
    items = []
    for name, value in rule_values.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise TypeError('rule names and values must be text')
        items.append((name, value))
    return tuple(sorted(items))


def _text(value):
    # surrogatepass keeps the encoding one-to-one for every str.
    return value.encode('utf-8', 'surrogatepass')


def _compute(root, fixed):
    format_version, rules, python_version, unicode_version = fixed
    sources = _source_digests(root)
    hasher = hashlib.sha256(_DOMAIN)

    def field(tag, data):
        hasher.update(tag + struct.pack('>Q', len(data)) + data)

    field(b'F', _text(str(format_version)))
    field(b'P', _text(python_version))
    field(b'U', _text(unicode_version))
    field(b'R', _text(str(len(rules))))
    for name, value in rules:
        field(b'n', _text(name))
        field(b'v', _text(value))
    field(b'S', _text(str(len(sources))))
    for relative, content_digest in sources:
        field(b'p', relative)
        field(b'c', content_digest)
    return hasher.hexdigest()


def _raise(error):
    raise _Unavailable() from error


def _source_digests(root):
    """Return sorted ``(relative path bytes, sha256 bytes)`` for every source.

    Raises ``_Unavailable`` (or ``OSError``) when the tree cannot be listed
    or a source cannot be read. A symlinked directory inside the tree is
    treated as unavailable rather than skipped, so no source is left out.
    """
    if not os.path.isdir(root):
        raise _Unavailable()
    found = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=_raise):
        dirnames[:] = [name for name in dirnames if name != _CACHE_DIR]
        for name in dirnames:
            if os.path.islink(os.path.join(dirpath, name)):
                raise _Unavailable()
        for name in filenames:
            if not name.endswith(_SOURCE_SUFFIX):
                continue
            path = os.path.join(dirpath, name)
            relative = os.path.relpath(path, root).replace(os.sep, '/')
            found.append((os.fsencode(relative), _file_digest(path)))
    found.sort()
    return found


def _file_digest(path):
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise _Unavailable() from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise _Unavailable()
        hasher = hashlib.sha256()
        while True:
            chunk = os.read(descriptor, _CHUNK)
            if not chunk:
                break
            hasher.update(chunk)
        return hasher.digest()
    finally:
        os.close(descriptor)
