"""Pure decision logic for TreeGuard R4 (Record result).

Given already-gathered facts, decides whether a proposed new head SHA may be
recorded and returns all applicable refusal reasons in a fixed order.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Any

REASON_MISSING_FACT = "MISSING_FACT"
REASON_INVALID_FACT_TYPE = "INVALID_FACT_TYPE"
REASON_INVALID_SHA = "INVALID_SHA"
REASON_ANCESTRY_UNKNOWN = "ANCESTRY_UNKNOWN"
REASON_NOT_DESCENDANT = "NOT_DESCENDANT"
REASON_NO_LEASE_RECORDED = "NO_LEASE_RECORDED"
REASON_LEASE_HOLDER_MISMATCH = "LEASE_HOLDER_MISMATCH"
REASON_LEASE_GENERATION_MISMATCH = "LEASE_GENERATION_MISMATCH"

REASON_ORDER: tuple[str, ...] = (
    REASON_MISSING_FACT,
    REASON_INVALID_FACT_TYPE,
    REASON_INVALID_SHA,
    REASON_ANCESTRY_UNKNOWN,
    REASON_NOT_DESCENDANT,
    REASON_NO_LEASE_RECORDED,
    REASON_LEASE_HOLDER_MISMATCH,
    REASON_LEASE_GENERATION_MISMATCH,
)

REQUIRED_FACT_KEYS: tuple[str, ...] = (
    "base_sha",
    "new_head_sha",
    "descends_from_base",
    "lease_holder_token",
    "lease_generation",
    "caller_token",
    "caller_generation",
)

_SHA_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


@dataclass(frozen=True)
class RecordResultDecision:
    """Outcome of evaluating whether a new head SHA may be recorded."""

    allowed: bool
    reasons: list[str]


def _is_strict_int(value: Any) -> bool:
    """Return True if value is an int and not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_non_empty_str(value: Any) -> bool:
    """Return True if value is a non-empty, non-whitespace string."""
    return isinstance(value, str) and value.strip() != ""


def _is_valid_sha(value: str) -> bool:
    """Return True if value is a 40- or 64-character lower-case hex SHA."""
    return _SHA_PATTERN.fullmatch(value) is not None


def decide_record_result(facts: Mapping[str, Any]) -> RecordResultDecision:
    """Decide whether a new head SHA may be recorded from gathered facts.

    Expected keys in ``facts``:
      - ``base_sha``: str (40 or 64 lower-case hex chars)
      - ``new_head_sha``: str (40 or 64 lower-case hex chars)
      - ``descends_from_base``: bool or None (None means ancestry unknown)
      - ``lease_holder_token``: non-empty str or None (None means no lease)
      - ``lease_generation``: int or None (None means no lease)
      - ``caller_token``: non-empty str
      - ``caller_generation``: int

    All applicable reasons are collected and returned in ``REASON_ORDER``.
    """
    if not isinstance(facts, Mapping):
        return RecordResultDecision(allowed=False, reasons=[REASON_INVALID_FACT_TYPE])

    found: set[str] = set()

    for key in REQUIRED_FACT_KEYS:
        if key not in facts:
            found.add(REASON_MISSING_FACT)

    # Validate SHAs.
    for sha_key in ("base_sha", "new_head_sha"):
        if sha_key in facts:
            sha_val = facts[sha_key]
            if not isinstance(sha_val, str):
                found.add(REASON_INVALID_FACT_TYPE)
            elif not _is_valid_sha(sha_val):
                found.add(REASON_INVALID_SHA)

    # Validate ancestry.
    if "descends_from_base" in facts:
        descends = facts["descends_from_base"]
        if descends is None:
            found.add(REASON_ANCESTRY_UNKNOWN)
        elif not isinstance(descends, bool):
            found.add(REASON_INVALID_FACT_TYPE)
        elif not descends:
            found.add(REASON_NOT_DESCENDANT)

    # Validate recorded lease fields and caller fields.
    lease_holder: str | None = None
    lease_holder_valid = False
    if "lease_holder_token" in facts:
        raw_holder = facts["lease_holder_token"]
        if raw_holder is None:
            found.add(REASON_NO_LEASE_RECORDED)
        elif _is_non_empty_str(raw_holder):
            lease_holder = raw_holder
            lease_holder_valid = True
        else:
            found.add(REASON_INVALID_FACT_TYPE)

    lease_gen: int | None = None
    lease_gen_valid = False
    if "lease_generation" in facts:
        raw_gen = facts["lease_generation"]
        if raw_gen is None:
            found.add(REASON_NO_LEASE_RECORDED)
        elif _is_strict_int(raw_gen):
            lease_gen = raw_gen
            lease_gen_valid = True
        else:
            found.add(REASON_INVALID_FACT_TYPE)

    caller_token: str | None = None
    caller_token_valid = False
    if "caller_token" in facts:
        raw_caller = facts["caller_token"]
        if _is_non_empty_str(raw_caller):
            caller_token = raw_caller
            caller_token_valid = True
        else:
            found.add(REASON_INVALID_FACT_TYPE)

    caller_gen: int | None = None
    caller_gen_valid = False
    if "caller_generation" in facts:
        raw_caller_gen = facts["caller_generation"]
        if _is_strict_int(raw_caller_gen):
            caller_gen = raw_caller_gen
            caller_gen_valid = True
        else:
            found.add(REASON_INVALID_FACT_TYPE)

    if lease_holder_valid and caller_token_valid and caller_token != lease_holder:
        found.add(REASON_LEASE_HOLDER_MISMATCH)

    if lease_gen_valid and caller_gen_valid and caller_gen != lease_gen:
        found.add(REASON_LEASE_GENERATION_MISMATCH)

    ordered_reasons = [reason for reason in REASON_ORDER if reason in found]
    return RecordResultDecision(
        allowed=len(ordered_reasons) == 0,
        reasons=ordered_reasons,
    )
