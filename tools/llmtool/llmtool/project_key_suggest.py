"""Suggest a default project key from an ``owner/name`` repository slug.

Registration should offer a default project key. This module is a
suggestion only: :func:`suggest_project_key` derives a candidate from
the ``name`` part of a slug; it never registers anything. It is pure and
performs no I/O of any kind.

Derivation: the name part is lower-cased first (full Unicode
lowercasing, so a character such as K (U+212A) becomes the ASCII
letter ``k``), then every run of characters outside ``a-z0-9`` is
replaced with one hyphen, hyphens at both ends are trimmed and the
result is cut to 64 characters. A character whose lower-case form is
not ASCII, such as the capital sharp S (U+1E9E), is dropped by the run
replacement. The candidate must pass the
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


def _lower_case(value):
    """Lower-case ``value`` before any other transformation.

    Full Unicode lowercasing: the K (U+212A) maps to the ASCII letter
    ``k`` (which then survives the run replacement), the dotted
    capital I (U+0130) expands to two characters (``i`` and a dot, the
    dot then folded into the following run), and a character whose
    lower-case form is not ASCII, such as the capital sharp S
    (U+1E9E), is dropped by the run replacement.
    """
    return value.lower()


def suggest_project_key(slug):
    """Suggest a default project key from an ``owner/name`` slug.

    ``slug`` must be a ``str`` (no subclass) of exactly two non-empty
    parts separated by a single ``/``. The ``name`` part (after the
    slash) is lower-cased first, then every run of characters outside
    ``a-z0-9`` becomes one hyphen, hyphens at both ends are trimmed,
    and the result is cut to 64 characters; any trailing hyphen exposed
    by the cut is trimmed again. The candidate is returned unchanged
    when it passes ``check_key`` from ``llmtool/project_key.py``.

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
    candidate = _RUN.sub("-", _lower_case(parts[1])).strip("-")
    if len(candidate) > _MAX_KEY_LENGTH:
        candidate = candidate[:_MAX_KEY_LENGTH].rstrip("-")
    if not candidate:
        raise ProjectKeyError(PROJECT_KEY_INVALID)
    return check_key(candidate)


__all__ = ["suggest_project_key"]
