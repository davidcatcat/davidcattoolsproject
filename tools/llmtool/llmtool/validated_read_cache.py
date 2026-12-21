"""Setting, entry key and document of the validated-read cache (#4380 piece 4b, part 1).

Source: the Owner accepted option 1 of
``docs/design/store-scan-revalidation-4380.md`` on 2026-12-21 (PM-relayed
record on #4380, a relayed record): a persistent cache of Task records that
already passed the read-time validation. Piece 4a
(``validated_read_digest``) gives the validator digest. The Task store uses
this module in part 2; nothing imports it in this part.

The module offers three things.

1. The setting. ``enabled()`` says whether the cache is on. The cache is off
   unless the user of the machine turns it on with the user-level settings
   file ``~/.config/llmtool/validated-read-cache.json``, beside
   ``formal-review.json`` and found the same way. It is read at every call
   and the answer is never cached. The cache is on only for a file that holds
   exactly ``{"validated_read_cache": "on"}``. A file that is absent,
   unreadable, not a regular file owned by this user, too large, not JSON, of
   another shape or with another value means off. ``enabled()`` raises
   nothing.

2. The entry key. ``entry_key()`` turns the four inputs of one cached verdict
   (the digest of the record's exact bytes, the validator digest, the
   repository pattern text of the read or None, the place history digest or
   None) into one 64-character lowercase hex text. The encoding hashed is
   field-tagged and length-prefixed, and None is tagged apart from every
   text (an empty text included), so two different input sets never share
   one encoding.

3. The cache document. ``encode_document()`` turns a validator digest and a
   set of entry keys into the bytes of one JSON document carrying
   ``FORMAT_VERSION``; the same inputs give the same bytes whatever the order
   of the keys. ``decode_document()`` reads such bytes back for a given
   validator digest and gives the set of entry keys. It gives the empty set,
   and raises nothing, for bytes that are not such a document: not JSON,
   another shape, another format number, a different validator digest, an
   entry that is not a key of the right form, a repeated JSON key, or more
   than ``MAX_ENTRIES`` entries (or more than ``MAX_DOCUMENT_BYTES`` bytes).
   ``merge_entries()`` joins stored entries with new ones and, when the result
   would pass ``MAX_ENTRIES``, keeps only the new ones.

Safety rule: a validator digest of None (``validated_read_digest.NO_DIGEST``,
cache off) or of any other form is refused in the safe direction: no key is
made, nothing is encoded and reading back gives the empty set.

This module uses only the standard library and imports no llmtool module.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct

# Beside the other llmtool user settings files (formal_review_setting
# SETTING_RELATIVE).
SETTING_RELATIVE = '.config/llmtool/validated-read-cache.json'
SETTING_KEY = 'validated_read_cache'
VALUE_ON = 'on'
MAX_SETTING_BYTES = 4096

# The cache document format number.
FORMAT_VERSION = 1

# The same count as the bound of the Task store's in-memory read memo
# (task_store TASK_READ_MEMO_MAX). This module keeps its own constant.
MAX_ENTRIES = 50000

_DOMAIN = b'llmtool.validated_read_cache.entry\x00'
_HEX64 = re.compile(r'[0-9a-f]{64}')
_DOCUMENT_KEYS = frozenset(('format', 'validator_digest', 'entries'))
_EMPTY = frozenset()


def setting_path(home=None):
    """The user settings file that says whether the validated-read cache is on."""
    return (Path(home) if home is not None else Path.home()) / SETTING_RELATIVE


def _read_setting_bytes(path):
    """The file bytes, or None for anything that is not a small regular file of this user."""
    try:
        before = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) |
             getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOCTTY', 0))
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or
                (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino) or
                info.st_uid != os.getuid() or info.st_size > MAX_SETTING_BYTES):
            return None
        raw = os.read(fd, MAX_SETTING_BYTES + 1)
        return raw if len(raw) <= MAX_SETTING_BYTES else None
    except OSError:
        return None
    finally:
        os.close(fd)


def enabled(path=None):
    """True only when the settings file, read now, is exactly ``{"validated_read_cache": "on"}``.

    ``path`` is the settings file to read (tests pass one in a temporary
    place); None reads ``setting_path()``. Any doubt means off. Read at each
    call; never cached. Raises nothing.
    """
    try:
        raw = _read_setting_bytes(str(setting_path() if path is None else path))
        if raw is None:
            return False
        data = json.loads(raw.decode('utf-8'))
        return (type(data) is dict and set(data) == {SETTING_KEY} and
                type(data[SETTING_KEY]) is str and data[SETTING_KEY] == VALUE_ON)
    except Exception:
        return False


def _is_key(value):
    return type(value) is str and _HEX64.fullmatch(value) is not None


def _valid_validator(value):
    return _is_key(value)


def _text(value):
    # surrogatepass keeps the encoding one-to-one for every str.
    return value.encode('utf-8', 'surrogatepass')


def entry_key(record_digest, validator_digest, repository_pattern, place_history_digest):
    """The entry key of one cached verdict, or None when the inputs are refused.

    ``record_digest`` is a text (the digest of the record's exact bytes);
    ``validator_digest`` is a 64-character lowercase hex text (None, cache
    off, is refused); ``repository_pattern`` and ``place_history_digest`` are
    each a text or None, and None differs from every text. Raises nothing.
    """
    try:
        if (type(record_digest) is not str or not _valid_validator(validator_digest) or
                (repository_pattern is not None and type(repository_pattern) is not str) or
                (place_history_digest is not None and type(place_history_digest) is not str)):
            return None
        hasher = hashlib.sha256(_DOMAIN)
        hasher.update(_text(str(FORMAT_VERSION)) + b'\x00')
        for tag, value in ((b'D', record_digest), (b'V', validator_digest),
                           (b'R', repository_pattern), (b'H', place_history_digest)):
            if value is None:
                hasher.update(tag + b'n')
            else:
                data = _text(value)
                hasher.update(tag + b's' + struct.pack('>Q', len(data)) + data)
        return hasher.hexdigest()
    except Exception:
        return None


def _encode(validator_digest, keys):
    document = {'format': FORMAT_VERSION, 'validator_digest': validator_digest,
                'entries': sorted(keys)}
    return json.dumps(document, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True).encode('ascii')


# The largest size in bytes of a document of MAX_ENTRIES entries: each entry
# is a quoted 64-character key and entries are joined by one comma.
MAX_DOCUMENT_BYTES = len(_encode('0' * 64, ())) + MAX_ENTRIES * 66 + (MAX_ENTRIES - 1)


def encode_document(validator_digest, keys):
    """The bytes of the cache document, or None when the inputs are refused.

    ``keys`` is any iterable of entry keys; the order and repeats do not
    change the bytes. A validator digest that is None or not of the right
    form, an item that is not an entry key, or more than ``MAX_ENTRIES``
    distinct keys is refused: nothing is encoded. Raises nothing.
    """
    try:
        if not _valid_validator(validator_digest) or isinstance(keys, (str, bytes)):
            return None
        distinct = set()
        for key in keys:
            if not _is_key(key):
                return None
            distinct.add(key)
            if len(distinct) > MAX_ENTRIES:
                return None
        return _encode(validator_digest, distinct)
    except Exception:
        return None


class _Malformed(Exception):
    """The bytes are not a cache document."""


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _Malformed()
    return result


def _refuse_constant(_name):
    raise _Malformed()


def decode_document(raw, validator_digest):
    """The set of entry keys in ``raw`` for this validator digest, else the empty set.

    Returns a frozenset. Any doubt (see the module text) gives the empty set.
    Raises nothing.
    """
    try:
        if (not _valid_validator(validator_digest) or
                type(raw) not in (bytes, bytearray) or len(raw) > MAX_DOCUMENT_BYTES):
            return _EMPTY
        data = json.loads(bytes(raw).decode('utf-8'), object_pairs_hook=_unique_pairs,
                          parse_constant=_refuse_constant)
        if type(data) is not dict or set(data) != _DOCUMENT_KEYS:
            return _EMPTY
        entries = data['entries']
        if (type(data['format']) is not int or data['format'] != FORMAT_VERSION or
                type(data['validator_digest']) is not str or
                data['validator_digest'] != validator_digest or
                type(entries) is not list or len(entries) > MAX_ENTRIES or
                not all(_is_key(entry) for entry in entries)):
            return _EMPTY
        keys = frozenset(entries)
        if len(keys) != len(entries):
            return _EMPTY
        return keys
    except Exception:
        return _EMPTY


def merge_entries(stored, new):
    """Join stored entry keys with new ones, kept to ``MAX_ENTRIES``.

    Items that are not entry keys are dropped. When the join would pass the
    bound only the new keys are kept; when the new keys alone pass it the
    result is empty. Returns a frozenset. Raises nothing.
    """
    try:
        fresh = frozenset(key for key in new if _is_key(key))
    except Exception:
        fresh = _EMPTY
    try:
        kept = frozenset(key for key in stored if _is_key(key))
    except Exception:
        kept = _EMPTY
    if len(fresh) > MAX_ENTRIES:
        return _EMPTY
    joined = kept | fresh
    return joined if len(joined) <= MAX_ENTRIES else fresh
