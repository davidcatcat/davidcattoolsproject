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
    approved and recomputed digests differ. The comparison is a plain
    string comparison (unbound ``str.__eq__``) made fail-closed, so a
    ``str`` subclass that overrides ``__ne__`` (to lie, or to raise
    and break the never-raises contract) cannot suppress this reason.
``FRESH_REFUSALS_PRESENT``
    ``fresh_reasons`` is a list and is non-empty. The count is derived
    from the validated snapshot of the list items (its iterator), not
    from ``__len__``, so a list subclass whose ``__len__`` lies about
    the number of items cannot hide the reason. The count is reported
    in ``GateDecision.fresh_count``; the count is never embedded in the
    reason.
``MALFORMED_DIGEST``
    ``approved_digest`` or ``recomputed_digest`` is not a well-formed
    lowercase SHA-256 hex string: not a string, not exactly 64
    characters of ``0-9a-f`` (too short, too long, non-hex characters,
    upper-case characters, or a trailing newline).
``INVALID_INPUT``
    ``fresh_reasons`` is not a list, an element of it is not an
    upper-case reason string (lower-case text, a space, a dash, a
    trailing newline, digits only, the empty string, or a non-string
    value), or iteration over the list raises so no validated snapshot
    of its items can be built (reported with ``fresh_count == 0`` and
    empty ``passthrough``). A ``__len__`` override that raises or lies
    does not matter: the count is derived from the iterator snapshot,
    never from ``__len__``.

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
        The number of fresh refusal reasons in the validated snapshot
        of the list items (its iterator), or ``0`` when
        ``fresh_reasons`` is not a list or iteration over it raised.
        Never taken from ``__len__``, which a list subclass may lie
        about or break.
    ``passthrough``
        The fresh reasons passed through unchanged: only the elements that
        are upper-case reason strings, in their original order.
    """
    allowed: bool
    reasons: tuple
    fresh_count: int
    passthrough: tuple


def _is_wellformed_digest(value):
    return isinstance(value, str) and _DIGEST_RE.fullmatch(value) is not None


def _is_uppercase_reason(value):
    if not isinstance(value, str):
        return False
    if _REASON_RE.fullmatch(value) is None:
        return False
    return _REASON_HAS_LETTER_RE.search(value) is not None


def _digests_differ(a, b):
    """Whether two known-well-formed digests differ as plain strings.

    Both values have already been validated as well-formed lowercase
    SHA-256 hex strings. The comparison goes through the unbound
    ``str.__eq__`` rather than the ``==``/``!=`` operators, so a
    ``str`` subclass that overrides ``__ne__`` (to lie, returning
    ``False`` for different digests) or that raises from it (to break
    the never-raises contract) cannot affect the result: an
    ``str.__eq__`` comparison consults ``__eq__``, never ``__ne__``.
    The result is fail-closed: only a definite ``True`` counts as
    "equal"; anything else (a non-bool, ``NotImplemented``, or an
    exception from an override) is treated as differing.
    """
    try:
        equal = str.__eq__(a, b)
    except Exception:
        return True
    return equal is not True


def decide_execute_gate(approved_digest, recomputed_digest, fresh_reasons):
    """Decide the execute gate from plain facts; never raises.

    See the module docstring for the exact inputs and the fixed reasons.
    Returns a :class:`GateDecision`.
    """
    approved_ok = _is_wellformed_digest(approved_digest)
    recomputed_ok = _is_wellformed_digest(recomputed_digest)

    fresh_is_list = isinstance(fresh_reasons, list)
    fresh_count = 0
    fresh_elements_ok = False
    passthrough = ()
    items = None
    if fresh_is_list:
        # A list subclass may raise from __len__ or __iter__, or report a
        # different length than its iterator yields. The never-raises
        # contract and the "every refusal reason" rule require a
        # validated snapshot of the items. The snapshot is built with
        # explicit iter()/next() calls -- never with list(), which on
        # some CPython versions routes through the argument's __len__
        # for list subclasses, and never with __len__ itself -- so the
        # count depends only on what the iterator yields, on every
        # version.
        try:
            iterator = iter(fresh_reasons)
        except Exception:
            iterator = None
        if iterator is not None:
            items = []
            while True:
                try:
                    items.append(next(iterator))
                except StopIteration:
                    break
                except Exception:
                    items = None
                    break
        if items is not None:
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
