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
    The list of fresh refusal reasons returned by that recomputation.
    Must be exactly a built-in ``list`` (checked with ``type(x) is list``,
    never ``isinstance``) whose elements are exactly built-in ``str``
    upper-case reason strings (uppercase ASCII letters, digits and
    underscores, containing at least one letter); anything else --
    including any subclass of ``list`` or ``str`` -- is invalid input.

The decision answers ``allowed`` only when both digests are well-formed
lowercase SHA-256 hex strings (exactly 64 characters of ``0-9a-f``), the
two digests are equal, and the fresh list is empty. Otherwise the decision
is a refusal carrying every applicable fixed reason, in this order:

``STALE_PLAN``
    Both digests are well-formed lowercase SHA-256 hex strings but the
    approved and recomputed digests differ. A digest must be exactly a
    built-in ``str`` (``type(x) is str``), so the comparison is made on
    exact built-in values only and no overridden method of either input
    can ever be called or affect the result.
``FRESH_REFUSALS_PRESENT``
    ``fresh_reasons`` is exactly a built-in list and is non-empty. The
    count is the list's length, reported in
    ``GateDecision.fresh_count``; the count is never embedded in the
    reason.
``MALFORMED_DIGEST``
    ``approved_digest`` or ``recomputed_digest`` is not a well-formed
    lowercase SHA-256 hex string: not exactly a built-in string (a
    ``str`` subclass counts as not), not exactly 64 characters of
    ``0-9a-f`` (too short, too long, non-hex characters, upper-case
    characters, or a trailing newline -- the check is a full match
    against the whole string, never a "$" anchor).
``INVALID_INPUT``
    ``fresh_reasons`` is not exactly a built-in list (any ``list``
    subclass, even one whose ``__iter__`` yields nothing, counts as
    not, and its overridden methods are never called), or an element of
    it is not exactly a built-in ``str`` upper-case reason string
    (lower-case text, a space, a dash, a trailing newline, digits only,
    the empty string, a non-string value, or a ``str`` subclass).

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

# Well-formed digest: exactly 64 lowercase hexadecimal characters and
# nothing else. re.fullmatch performs true full-string matching (unlike the
# "$" anchor, which also matches just before a final newline).
_DIGEST_RE = re.compile(r'[0-9a-f]{64}')
# Upper-case reason string: uppercase ASCII letters, digits and underscores,
# with at least one letter. fullmatch again rejects a trailing newline.
_REASON_RE = re.compile(r'[A-Z0-9_]+', re.ASCII)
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
        The number of fresh refusal reasons when ``fresh_reasons`` is
        exactly a built-in list; ``0`` otherwise. Never embedded in a
        reason.
    ``passthrough``
        The fresh reasons passed through unchanged: only the elements
        that are exactly a built-in ``str`` and an upper-case reason
        string, in their original order.
    """
    allowed: bool
    reasons: tuple
    fresh_count: int
    passthrough: tuple


def _is_wellformed_digest(value):
    """Whether ``value`` is a well-formed plan digest.

    The type must be exactly the built-in ``str`` (``type(value) is
    str``, never ``isinstance``), so no overridden method of the input
    is ever called. The value must then be a full match of the whole
    string against ``[0-9a-f]{64}`` -- a true full-string match (``$``
    would allow a final newline), so a trailing newline or any other
    extra character makes the digest malformed.
    """
    return type(value) is str and _DIGEST_RE.fullmatch(value) is not None


def _is_uppercase_reason(value):
    """Whether ``value`` is an upper-case reason string.

    The type must be exactly the built-in ``str`` (``type(value) is
    str``, never ``isinstance``), so a ``str`` subclass counts as not
    and no overridden method of the input is ever called. The string
    must then be a full match of ``[A-Z0-9_]+`` (ASCII) and contain at
    least one letter; full-string matching rejects a trailing newline.
    """
    if type(value) is not str:
        return False
    if _REASON_RE.fullmatch(value) is None:
        return False
    return _REASON_HAS_LETTER_RE.search(value) is not None


def _digests_differ(a, b):
    """Whether two exactly-``str`` digests differ as values.

    Both values have already been validated by ``_is_wellformed_digest``
    as exactly the built-in ``str``, so their ``__eq__`` is the real one:
    the comparison uses plain ``==`` on exact built-in values, and no
    overridden method of either input can ever affect the result.
    """
    return not (a == b)


def decide_execute_gate(approved_digest, recomputed_digest, fresh_reasons):
    """Decide the execute gate from plain facts; never raises.

    See the module docstring for the exact inputs and the fixed reasons.
    Returns a :class:`GateDecision`.
    """
    approved_ok = _is_wellformed_digest(approved_digest)
    recomputed_ok = _is_wellformed_digest(recomputed_digest)

    fresh_is_list = type(fresh_reasons) is list
    fresh_count = 0
    fresh_elements_ok = False
    passthrough = ()
    if fresh_is_list:
        # fresh_reasons is exactly the built-in list, so len() and the
        # index lookups below call no overridden methods of the input;
        # likewise each item has already been validated as exactly a
        # built-in str, so passthrough stores plain strings.
        items = fresh_reasons
        fresh_count = len(items)
        fresh_elements_ok = all(
            _is_uppercase_reason(item) for item in items)
        passthrough = tuple(
            item for item in items
            if _is_uppercase_reason(item))

    reasons = []
    if approved_ok and recomputed_ok and _digests_differ(
            approved_digest, recomputed_digest):
        reasons.append(REASON_STALE_PLAN)
    if fresh_count > 0:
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
