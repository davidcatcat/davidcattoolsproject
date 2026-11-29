"""Strict A13.1 project-key checks for the registration trust registry.

Implements the design's pre-join gates (registration-trust design,
sections 2.1 and 6.1; cases N1 and N2) and the parsed registry-document
check (sections 2.2 and 5.2). A key must pass both checks before it may be
joined to a path. The raw key is checked: it is never trimmed, case-folded
or normalized. No filesystem access is made; keys, entry names and the
registry document are caller-supplied inputs.
"""

from __future__ import annotations

import re

PROJECT_KEY_INVALID = "PROJECT_KEY_INVALID"
PROJECT_KEY_COLLISION = "PROJECT_KEY_COLLISION"
PROJECT_REGISTRY_INVALID = "PROJECT_REGISTRY_INVALID"

_MAX_KEY_LENGTH = 64
# Whole-string match: only lowercase ASCII letters, digits and hyphens,
# no leading or trailing hyphen. A fullmatch on a str with \A and \Z
# anchors refuses any trailing newline or other extra character.
_KEY = re.compile(r"\A[a-z0-9](?:[a-z0-9-]{0,62})[a-z0-9]\Z|\A[a-z0-9]\Z")
# Whole-string match for a 64-character lower-case hexadecimal digest.
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")


class ProjectKeyError(ValueError):
    """Sanitized project-key refusal; ``code`` is the only detail."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def check_key(value):
    """Refuse ``value`` with :data:`PROJECT_KEY_INVALID` unless it is a strict
    project key.

    A strict key is exactly a ``str`` (no subclass) of 1 to 64 characters,
    containing only lowercase ASCII letters, digits and hyphens, with no
    leading or trailing hyphen. The value is matched against the whole
    string, so a trailing newline is refused. The raw value is checked;
    it is never trimmed, folded or normalized. Returns the value unchanged
    when it is valid.
    """
    if (type(value) is not str or not 1 <= len(value) <= _MAX_KEY_LENGTH
            or _KEY.fullmatch(value) is None):
        raise ProjectKeyError(PROJECT_KEY_INVALID)
    return value


def _ascii_case_fold(value):
    """ASCII-only case folding for a raw string input (input is never
    altered).

    Only A-Z is lowered; every other character, including non-ASCII
    characters such as K, is left unchanged, so a non-ASCII name can
    never produce a case-folded collision with an ASCII name.
    """
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in value)


def check_key_collision(key, registered_keys=(), entry_names=(), existing=False):
    """Refuse ``key`` with :data:`PROJECT_KEY_COLLISION` on a case-folded
    collision.

    For a new key (``existing`` is false, the default) the check refuses
    when the key equals, after ASCII case folding, any registered key or
    any entry name under the projects directory, orphan entries included.

    For an existing key (``existing`` is true) the check refuses unless
    the key's own entry equals it byte for byte and no other entry is a
    case-folded twin; registered keys are not consulted in that mode.

    ``registered_keys`` and ``entry_names`` are inputs; no filesystem
    access is made. Returns ``True`` when the key is collision-free.
    """
    folded = _ascii_case_fold(key)
    if existing:
        # The key's own entry must be present, equal to the key byte for
        # byte, and unique: any second case-folded twin is a collision.
        matches = [name for name in entry_names
                   if _ascii_case_fold(name) == folded]
        if len(matches) != 1 or matches[0] != key:
            raise ProjectKeyError(PROJECT_KEY_COLLISION)
        return True
    for name in tuple(registered_keys):
        if _ascii_case_fold(name) == folded:
            raise ProjectKeyError(PROJECT_KEY_COLLISION)
    for name in entry_names:
        if _ascii_case_fold(name) == folded:
            raise ProjectKeyError(PROJECT_KEY_COLLISION)
    return True


def _check_digest(value):
    """Refuse ``value`` with :data:`PROJECT_REGISTRY_INVALID` unless it is a
    ``str`` of exactly 64 lower-case hexadecimal characters.

    The raw value is checked; it is never trimmed, folded or normalized, so
    any uppercase character, any non-hex character, any embedded newline and
    any other length are refused.
    """
    if (type(value) is not str or len(value) != 64
            or _HEX64.fullmatch(value) is None):
        raise ProjectKeyError(PROJECT_REGISTRY_INVALID)


def check_registry(document):
    """Check a parsed A13.1 registry document and refuse it with
    :data:`PROJECT_REGISTRY_INVALID` unless it is valid.

    The document must be a ``dict`` (not a subclass or any other mapping)
    with exactly the top-level keys ``schema_version``, ``projects`` and
    ``legacy_migration``. ``schema_version`` must be the integer ``1``
    (``bool`` is refused). ``projects`` must be a ``dict`` (not a
    subclass) mapping keys that pass :func:`check_key` to ``dict`` entries
    (not subclasses) with exactly the key ``trust_sha256``, a string of
    64 lower-case hexadecimal characters. ``legacy_migration`` must be
    ``None`` or a ``dict`` (not a subclass) with exactly the keys
    ``project_id`` and ``legacy_trust_sha256``; ``project_id`` must name a
    key of ``projects`` and ``legacy_trust_sha256`` must be a string of
    64 lower-case hexadecimal characters. Every refusal is reported under
    :data:`PROJECT_REGISTRY_INVALID`, including a key refusal from
    :func:`check_key`.

    ``document`` is a caller-supplied input; no filesystem access is made.
    Returns ``True`` when the document is valid.
    """
    if type(document) is not dict:
        raise ProjectKeyError(PROJECT_REGISTRY_INVALID)
    if set(document) != {"schema_version", "projects", "legacy_migration"}:
        raise ProjectKeyError(PROJECT_REGISTRY_INVALID)

    version = document["schema_version"]
    if type(version) is not int or version is not 1:
        raise ProjectKeyError(PROJECT_REGISTRY_INVALID)

    projects = document["projects"]
    if type(projects) is not dict:
        raise ProjectKeyError(PROJECT_REGISTRY_INVALID)
    for key, entry in projects.items():
        # Each project key must pass the existing strict key check; a
        # key refusal inside a registry document is reported under the
        # registry refusal code.
        try:
            check_key(key)
        except ProjectKeyError:
            raise ProjectKeyError(PROJECT_REGISTRY_INVALID)
        if type(entry) is not dict or set(entry) != {"trust_sha256"}:
            raise ProjectKeyError(PROJECT_REGISTRY_INVALID)
        _check_digest(entry["trust_sha256"])

    legacy = document["legacy_migration"]
    if legacy is not None:
        if type(legacy) is not dict \
                or set(legacy) != {"project_id", "legacy_trust_sha256"}:
            raise ProjectKeyError(PROJECT_REGISTRY_INVALID)
        project_id = legacy["project_id"]
        try:
            known = project_id in projects
        except TypeError:
            # An unhashable project_id cannot name a key of projects.
            known = False
        if not known:
            raise ProjectKeyError(PROJECT_REGISTRY_INVALID)
        _check_digest(legacy["legacy_trust_sha256"])
    return True


__all__ = [
    "PROJECT_KEY_INVALID",
    "PROJECT_KEY_COLLISION",
    "PROJECT_REGISTRY_INVALID",
    "ProjectKeyError",
    "check_key",
    "check_key_collision",
    "check_registry",
]
