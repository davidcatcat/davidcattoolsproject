"""Execute-gate decision for the #2787 R6 retire flow (issue #2787 R6).

Pure, side-effect-free module.

The ``plan`` step is read-only and returns every refusal reason plus a plan
digest. The ``execute`` step takes the digest the caller approved, recomputes
the digest from fresh facts under the registry lock, and refuses a stale
plan. This module answers the execute gate from plain facts only:

Inputs
------
``approved_digest``
    The plan digest the caller approved: the ``str`` value returned by
    ``plan``.
``recomputed_digest``
    The plan digest computed again from fresh facts (identity, HEAD, lease,
    cleanliness, publication/integration evidence via the adapter, and
    process holders) under the registry lock at execute time.
``fresh_reasons``
    The list of fresh refusal reasons returned by that recomputation. Must
    be a ``list`` of upper-case reason strings (uppercase ASCII letters,
    digits and underscores, containing at least one letter); anything else
    is invalid input.

The decision answers ``allowed`` only when both digests are well-formed
lowercase SHA-256 hex strings (exactly 64 characters of ``0-9a-f``), the
two digests are equal, and the fresh list is empty. Otherwise the decision
is a refusal carrying every applicable fixed reason, in this order:

``STALE_PLAN``
    Both digests are well-formed lowercase SHA-256 hex strings but the
    approved and recomputed digests differ.
``FRESH_REFUSALS_PRESENT``
    ``fresh_reasons`` is a list and is non-empty. Its count is reported in
    ``GateDecision.fresh_count``; the count is never embedded in the
    reason.
``MALFORMED_DIGEST``
    ``approved_digest`` or ``recomputed_digest`` is not a well-formed
    lowercase SHA-256 hex string (not a string, wrong length, non-hex or
    upper-case characters).
``INVALID_INPUT``
    ``fresh_reasons`` is not a list, or an element of it is not an
    upper-case reason string.

Guarantees: the module performs no file, process, network or environment
access, never raises, puts no digest into a reason (reasons are the fixed
constants above), and imports nothing from the other TreeGuard modules
(stdlib only). Fresh reason strings that are upper-case reason strings are
passed through unchanged in ``GateDecision.passthrough``; anything else is
not passed through.
"""

import dataclasses
import re

__all__ = (
    'GateDecision',
    'REASON_INVALID_INPUT',
    'REASON_MALFORMED_DIGEST',
    'REASON_STALE_PLAN',
    'REASON_FRESH_REFUSALS_PRESENT',
    'FIXED_REASONS',
    'decide_execute_gate',
)

# Fixed refusal reasons, in the order the decision reports them.
REASON_STALE_PLAN = 'STALE_PLAN'
REASON_FRESH_REFUSALS_PRESENT = 'FRESH_REFUSALS_PRESENT'
REASON_MALFORMED_DIGEST = 'MALFORMED_DIGEST'
REASON_INVALID_INPUT = 'INVALID_INPUT'

FIXED_REASONS = (
    REASON_STALE_PLAN,
    REASON_FRESH_REFUSALS_PRESENT,
    REASON_MALFORMED_DIGEST,
    REASON_INVALID_INPUT,
)

# Well-formed digest: exactly 64 lowercase hexadecimal characters.
_DIGEST_RE = re.compile(r'^[0-9a-f]{64}$')
# Upper-case reason string: uppercase ASCII letters, digits and underscores,
# with at least one letter.
_REASON_RE = re.compile(r'^[A-Z0-9_]+$', re.ASCII)
_REASON_HAS_LETTER_RE = re.compile(r'[A-Z]', re.ASCII)


@dataclasses.dataclass(frozen=True)
class GateDecision:
    """Outcome of :func:`decide_execute_gate`.

    ``allowed``
        ``True`` exactly when the gate passes (see the module docstring).
    ``reasons``
        Every applicable fixed refusal reason, in fixed order. Empty when
        ``allowed`` is ``True``. Never contains a digest or a count.
    ``fresh_count``
        The number of fresh refusal reasons supplied in ``fresh_reasons``
        when it was a list, otherwise ``0``.
    ``passthrough``
        The fresh reasons passed through unchanged: only the elements that
        are upper-case reason strings, in their original order.
    """
    allowed: bool
    reasons: tuple
    fresh_count: int
    passthrough: tuple


def _is_wellformed_digest(value):
    return isinstance(value, str) and _DIGEST_RE.match(value) is not None


def _is_uppercase_reason(value):
    if not isinstance(value, str):
        return False
    if _REASON_RE.match(value) is None:
        return False
    return _REASON_HAS_LETTER_RE.search(value) is not None


def decide_execute_gate(approved_digest, recomputed_digest, fresh_reasons):
    """Decide the execute gate from plain facts; never raises.

    See the module docstring for the exact inputs and the fixed reasons.
    Returns a :class:`GateDecision`.
    """
    approved_ok = _is_wellformed_digest(approved_digest)
    recomputed_ok = _is_wellformed_digest(recomputed_digest)

    fresh_is_list = isinstance(fresh_reasons, list)
    fresh_count = len(fresh_reasons) if fresh_is_list else 0
    fresh_elements_ok = fresh_is_list and all(
        _is_uppercase_reason(item) for item in fresh_reasons)
    if fresh_is_list:
        passthrough = tuple(
            item for item in fresh_reasons
            if _is_uppercase_reason(item))
    else:
        passthrough = ()

    reasons = []
    if approved_ok and recomputed_ok and approved_digest != recomputed_digest:
        reasons.append(REASON_STALE_PLAN)
    if fresh_is_list and fresh_count > 0:
        reasons.append(REASON_FRESH_REFUSALS_PRESENT)
    if not (approved_ok and recomputed_ok):
        reasons.append(REASON_MALFORMED_DIGEST)
    if not (fresh_is_list and fresh_elements_ok):
        reasons.append(REASON_INVALID_INPUT)

    return GateDecision(
        allowed=(len(reasons) == 0),
        reasons=tuple(reasons),
        fresh_count=fresh_count,
        passthrough=passthrough,
    )
