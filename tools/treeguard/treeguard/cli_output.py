"""Single-line JSON CLI output for TreeGuard (issue #2787 R0).

The CLI prints exactly one JSON object per command, with a stable code
and a fixed exit status for each kind of outcome.  This module is pure:
it performs no file, process, network or environment access, and it
imports only ``__future__`` (deferred annotations), ``collections.abc``,
``json`` and ``re`` from the standard library -- nothing from the other
TreeGuard modules.

API
---
``render(outcome_kind, code, extra=None) -> tuple[str, int]``
    Return the ``(line, exit_status)`` pair for one outcome: ``line`` is
    the single JSON line to print and ``exit_status`` is the fixed exit
    status for the outcome kind.  ``extra`` is an optional flat mapping
    of extra fields.  Any invalid input returns the invalid-input line
    and never raises.

The public API is fully type-annotated (PEP 563, deferred via
``from __future__ import annotations``): ``render`` takes ``str``,
``str`` and an optional ``Mapping[str, object]`` and returns
``tuple[str, int]``; the :class:`OutcomeKind` constants are declared
``str``.

Outcome kinds (fixed set)
-------------------------
Documented as string constants on the :class:`OutcomeKind` class:

``ok``
    The command finished successfully.
``refused``
    The command was refused by a safety or permission decision.
``unknown``
    The requested operation or resource is unknown.
``invalid_input``
    The input did not type-check (unknown outcome kind, a code outside
    ``CODE_RE``, a field named like a reserved key, a non-mapping
    ``extra`` or an unsupported field value).  This outcome always
    carries ``INVALID_INPUT_CODE``.
``internal_error``
    The tool hit an internal error.

Exit status table (fixed)
-------------------------
====================  =============
kind                  exit status
====================  =============
``ok``                0
``refused``           1
``unknown``           2
``invalid_input``     3
``internal_error``    4
====================  =============

``ok`` is zero; every other kind is non-zero and distinct.  The table is
``EXIT_STATUSES``.

Reserved keys
-------------
``RESERVED_KEYS`` is ``("kind", "code")``.  The JSON object always holds
the outcome kind first and the stable code second; an extra field named
like a reserved key is rejected with the invalid-input outcome.

Codes
-----
A stable code must match ``CODE_RE``: one or more upper-case letters,
digits or underscores (for example ``OK``, ``NO_PERMISSION``,
``PATH_2``).  ``INVALID_INPUT_CODE`` (``"INVALID_INPUT"``) is the fixed
code printed for the invalid-input outcome; ``INVALID_INPUT_LINE`` is
the exact fixed line for it.

Field values
------------
``extra`` may be any flat mapping -- a ``dict``, a ``UserDict`` or any
other ``collections.abc.Mapping`` implementation -- from string keys
to values that are a string, an integer, a boolean, ``None`` or a
list of strings.  Anything else yields the invalid-input line.

Output
------
The line is ASCII-escaped (``ensure_ascii``), uses compact separators,
holds ``kind`` and ``code`` first, then the extra fields in sorted key
order, and contains no newline.  The same input always yields the same
bytes.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

__all__ = (
    "OutcomeKind",
    "EXIT_STATUSES",
    "RESERVED_KEYS",
    "CODE_RE",
    "INVALID_INPUT_CODE",
    "INVALID_INPUT_LINE",
    "render",
)


class OutcomeKind:
    """String constants for the fixed set of outcome kinds.

    ``all()`` returns the kinds in their documented order: ``ok``,
    ``refused``, ``unknown``, ``invalid_input``, ``internal_error``.
    """

    OK: str = "ok"
    REFUSED: str = "refused"
    UNKNOWN: str = "unknown"
    INVALID_INPUT: str = "invalid_input"
    INTERNAL_ERROR: str = "internal_error"

    _ALL: tuple[str, ...] = (OK, REFUSED, UNKNOWN, INVALID_INPUT,
                             INTERNAL_ERROR)

    @classmethod
    def all(cls) -> tuple[str, ...]:
        """Return the fixed set of outcome kinds in documented order."""
        return cls._ALL


#: Fixed exit status table: kind -> exit status.  ``ok`` is 0; every
#: other kind is non-zero and distinct.
EXIT_STATUSES: dict[str, int] = {
    OutcomeKind.OK: 0,
    OutcomeKind.REFUSED: 1,
    OutcomeKind.UNKNOWN: 2,
    OutcomeKind.INVALID_INPUT: 3,
    OutcomeKind.INTERNAL_ERROR: 4,
}

#: Field names the caller may not use for extra fields.
RESERVED_KEYS: tuple[str, ...] = ("kind", "code")

#: A stable code is one or more upper-case letters, digits or underscores.
CODE_RE: re.Pattern[str] = re.compile(r"[A-Z0-9_]+")

#: The fixed code printed for the invalid-input outcome.
INVALID_INPUT_CODE: str = "INVALID_INPUT"


def _dumps(mapping: Mapping[str, object]) -> str:
    """Serialize one object deterministically: ASCII-escaped, compact."""
    return json.dumps(mapping, ensure_ascii=True, separators=(",", ":"))


#: The exact fixed line for the invalid-input outcome.
INVALID_INPUT_LINE: str = _dumps(
    {"kind": OutcomeKind.INVALID_INPUT, "code": INVALID_INPUT_CODE})


def _invalid() -> tuple[str, int]:
    """Return the invalid-input ``(line, exit_status)`` pair."""
    return INVALID_INPUT_LINE, EXIT_STATUSES[OutcomeKind.INVALID_INPUT]


def _supported_value(value: object) -> bool:
    """Return True for str, int, bool, None or a list of strings."""
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, list):
        return all(isinstance(item, str) for item in value)
    return False


def render(
        outcome_kind: str,
        code: str,
        extra: Mapping[str, object] | None = None,
) -> tuple[str, int]:
    """Return the ``(line, exit_status)`` pair for one command outcome.

    ``line`` is the single JSON line to print -- no newline inside --
    with the outcome kind and the stable code first, then the ``extra``
    fields in sorted key order.  ``exit_status`` is the fixed status of
    the outcome kind (see ``EXIT_STATUSES``).

    Any invalid input -- an unknown outcome kind, a code that is not
    upper-case letters, digits and underscores, a field named like a
    reserved key, a non-mapping ``extra``, a non-string field key or an
    unsupported field value -- returns the invalid-input line
    (``INVALID_INPUT_LINE``) with the invalid-input exit status, and
    never raises.
    """
    try:
        if extra is None:
            extra = {}
        if (not isinstance(outcome_kind, str)
                or outcome_kind not in EXIT_STATUSES):
            return _invalid()
        if not isinstance(code, str) or CODE_RE.fullmatch(code) is None:
            return _invalid()
        if not isinstance(extra, Mapping):
            return _invalid()
        for key, value in extra.items():
            if (not isinstance(key, str) or key in RESERVED_KEYS
                    or not _supported_value(value)):
                return _invalid()
        fields = {"kind": outcome_kind, "code": code}
        fields.update({key: extra[key] for key in sorted(extra)})
        return _dumps(fields), EXIT_STATUSES[outcome_kind]
    except Exception:
        return _invalid()
