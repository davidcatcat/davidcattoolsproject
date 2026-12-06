"""Single source of truth for TreeGuard outcome codes, kinds, and exit statuses.

To add a new outcome code in a later slice, add its constant and register it
in ``_CODE_REGISTRATIONS`` with its ``OutcomeKind``. Do not change existing
code strings or kind exit statuses.
"""

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping, Tuple


class OutcomeKind(str, Enum):
    """Fixed outcome classifications for TreeGuard results."""

    SUCCESS = "SUCCESS"
    REFUSAL = "REFUSAL"


KIND_EXIT_STATUS: Mapping[OutcomeKind, int] = MappingProxyType(
    {
        OutcomeKind.SUCCESS: 0,
        OutcomeKind.REFUSAL: 1,
    }
)


@dataclass(frozen=True)
class OutcomeInfo:
    """Immutable metadata describing a registered TreeGuard outcome code."""

    code: str
    kind: OutcomeKind
    exit_status: int


class UnknownOutcomeCodeError(ValueError):
    """Raised when looking up an unregistered TreeGuard outcome code."""


OK = "OK"
UNSUPPORTED_PLATFORM_OR_FILESYSTEM = "UNSUPPORTED_PLATFORM_OR_FILESYSTEM"

_CODE_REGISTRATIONS: Tuple[Tuple[str, OutcomeKind], ...] = (
    (OK, OutcomeKind.SUCCESS),
    (UNSUPPORTED_PLATFORM_OR_FILESYSTEM, OutcomeKind.REFUSAL),
)


def _build_outcome_codes(
    registrations: Tuple[Tuple[str, OutcomeKind], ...],
) -> Mapping[str, OutcomeInfo]:
    """Validate and build the immutable outcome code registry."""
    registry = {}
    for code, kind in registrations:
        if not isinstance(code, str) or not code or code != code.upper():
            raise ValueError(f"Outcome code must be a non-empty upper-case string: {code!r}")
        if code in registry:
            raise ValueError(f"Duplicate outcome code: {code!r}")
        if not isinstance(kind, OutcomeKind):
            raise ValueError(f"Invalid outcome kind for {code!r}: {kind!r}")
        exit_status = KIND_EXIT_STATUS[kind]
        registry[code] = OutcomeInfo(code=code, kind=kind, exit_status=exit_status)
    return MappingProxyType(registry)


OUTCOME_CODES: Mapping[str, OutcomeInfo] = _build_outcome_codes(_CODE_REGISTRATIONS)


def lookup_outcome(code: str) -> OutcomeInfo:
    """Look up an outcome code and return its OutcomeInfo (kind and exit status).

    Raises UnknownOutcomeCodeError if ``code`` is not registered.
    """
    if not isinstance(code, str) or code not in OUTCOME_CODES:
        raise UnknownOutcomeCodeError(f"Unknown TreeGuard outcome code: {code!r}")
    return OUTCOME_CODES[code]
