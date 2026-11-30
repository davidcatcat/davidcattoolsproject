"""Suggest a default project key from an ``owner/name`` repository slug.

Registration should offer a default project key. This module is a
suggestion only: :func:`suggest_project_key` derives a candidate from
the ``name`` part of a slug; it never registers anything. It is pure and
performs no I/O of any kind.

Derivation: the name part is lower-cased (ASCII only, mirroring the case
folding of ``llmtool/project_key.py``), every run of characters outside
``a-z0-9`` is replaced with one hyphen, hyphens at both ends are trimmed
and the result is cut to 64 characters. The candidate must pass the
existing strict project key check (``check_key``); when nothing valid
remains, or the input is malformed, the suggestion is refused with the
fixed code ``PROJECT_KEY_INVALID``. A refusal carries only that code and
never any input value.
"""

from __future__ import annotations

import re

from .project_key import (
    PROJECT_KEY_INVALID,
    ProjectKeyError,
    check_key,
)

# The length limit the strict key check enforces.
_MAX_KEY_LENGTH = 64
# One hyphen for every maximal run of characters outside a-z0-9.
_RUN = re.compile(r"[^a-z0-9]+")


def _ascii_lower(value):
    """Lower-case ``A-Z`` only; every other character is left unchanged.

    Mirrors the ASCII-only case folding of ``llmtool/project_key.py``: a
    non-ASCII letter can never fold into an ASCII one, so it is dropped
    by the subsequent run replacement.
    """
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in value)


def suggest_project_key(slug):
    """Suggest a default project key from an ``owner/name`` slug.

    ``slug`` must be a ``str`` (no subclass) of exactly two non-empty
    parts separated by a single ``/``. The ``name`` part (after the
    slash) is lower-cased, every run of characters outside ``a-z0-9``
    becomes one hyphen, hyphens at both ends are trimmed, and the result
    is cut to 64 characters; any trailing hyphen exposed by the cut is
    trimmed again. The candidate is returned unchanged when it passes
    ``check_key`` from ``llmtool/project_key.py``.

    Refuses with the fixed code ``PROJECT_KEY_INVALID`` (and only that
    detail, never an input value) when the slug is malformed or nothing
    valid remains. Suggestion only: nothing is registered and no I/O is
    performed.
    """
    if type(slug) is not str:
        raise ProjectKeyError(PROJECT_KEY_INVALID)
    parts = slug.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ProjectKeyError(PROJECT_KEY_INVALID)
    candidate = _RUN.sub("-", _ascii_lower(parts[1])).strip("-")
    if len(candidate) > _MAX_KEY_LENGTH:
        candidate = candidate[:_MAX_KEY_LENGTH].rstrip("-")
    if not candidate:
        raise ProjectKeyError(PROJECT_KEY_INVALID)
    return check_key(candidate)


__all__ = ["suggest_project_key"]
