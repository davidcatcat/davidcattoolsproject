"""Single source of truth for TreeGuard outcome codes, kinds, and exit statuses.

To add a new outcome code in a later slice, add its ``(CODE, OutcomeKind)``
entry to ``_OUTCOME_DEFINITIONS`` (and optionally a module-level constant) in
this module only, without changing any existing code string or exit status.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping


class OutcomeKind(str, Enum):
    """Fixed outcome classes for TreeGuard results."""

    SUCCESS = "SUCCESS"
    REFUSAL = "REFUSAL"


EXIT_STATUS_BY_KIND: Mapping[OutcomeKind, int] = MappingProxyType({
    OutcomeKind.SUCCESS: 0,
    OutcomeKind.REFUSAL: 2,
})

OK = "OK"
UNSUPPORTED_PLATFORM_OR_FILESYSTEM = "UNSUPPORTED_PLATFORM_OR_FILESYSTEM"

_OUTCOME_DEFINITIONS: tuple[tuple[str, OutcomeKind], ...] = (
    (OK, OutcomeKind.SUCCESS),
    (UNSUPPORTED_PLATFORM_OR_FILESYSTEM, OutcomeKind.REFUSAL),
)


@dataclass(frozen=True)
class OutcomeSpec:
    """Resolved metadata for a registered TreeGuard outcome code."""

    code: str
    kind: OutcomeKind
    exit_status: int


class UnknownOutcomeCodeError(KeyError):
    """Raised when looking up an unregistered TreeGuard outcome code."""

    def __init__(self, code: object) -> None:
        self.code = code
        super().__init__(f"Unknown TreeGuard outcome code: {code!r}")


def _build_outcome_specs() -> Mapping[str, OutcomeSpec]:
    if len(set(EXIT_STATUS_BY_KIND.values())) != len(EXIT_STATUS_BY_KIND):
        raise ValueError("Each OutcomeKind must have a distinct exit status")
    for kind in OutcomeKind:
        status = EXIT_STATUS_BY_KIND.get(kind)
        if type(status) is not int:
            raise ValueError(f"OutcomeKind {kind!r} must map to an int exit status")

    specs: dict[str, OutcomeSpec] = {}
    for code, kind in _OUTCOME_DEFINITIONS:
        if not isinstance(code, str) or not code or code != code.upper():
            raise ValueError(f"Outcome code must be a non-empty upper-case string: {code!r}")
        if code in specs:
            raise ValueError(f"Duplicate TreeGuard outcome code: {code!r}")
        if not isinstance(kind, OutcomeKind):
            raise ValueError(f"Invalid OutcomeKind for {code!r}: {kind!r}")
        specs[code] = OutcomeSpec(
            code=code,
            kind=kind,
            exit_status=EXIT_STATUS_BY_KIND[kind],
        )
    return MappingProxyType(specs)


OUTCOME_SPECS: Mapping[str, OutcomeSpec] = _build_outcome_specs()


def lookup_outcome(code: str) -> OutcomeSpec:
    """Return the OutcomeSpec for a registered outcome code.

    Raises UnknownOutcomeCodeError if ``code`` is not registered.
    """
    if not isinstance(code, str) or code not in OUTCOME_SPECS:
        raise UnknownOutcomeCodeError(code)
    return OUTCOME_SPECS[code]
