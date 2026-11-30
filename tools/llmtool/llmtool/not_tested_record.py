"""Bounded ``NOT_TESTED`` evidence for a project with zero automated checks.

This implements the no-test path described in
``docs/design/a13-test-execution-modes.md`` (section "Manual acceptance,
no-test path, and merge gates") and the A13.2 row in
``docs/design/a13-dry-run-acceptance-crosswalk.md``.  It is a pure value
builder: it reads no file, repository, GitHub or network state and is not
wired into any caller.

A ``NOT_TESTED`` record is allowed only when no required automated check is
configured.  If any check is present, or the check configuration is not an
explicit concrete collection or mapping, the builder refuses instead of
downgrading required evidence.  Refusals carry only a fixed upper-case code;
they never echo the offending value.
"""

from dataclasses import dataclass

STATUS_NOT_TESTED = 'NOT_TESTED'

# Deliberately small, finite bounds: a NOT_TESTED record must stay a short
# human-readable statement of where and why no automated checks apply.
MAX_SCOPE_LENGTH = 160
MAX_REASON_LENGTH = 500

_CHECKS_PRESENT_CODE = 'NOT_TESTED_REQUIRED_CHECKS_PRESENT'
_CHECKS_UNKNOWN_CODE = 'NOT_TESTED_CHECKS_UNKNOWN'
_SCOPE_CODE = 'NOT_TESTED_SCOPE_INVALID'
_REASON_CODE = 'NOT_TESTED_REASON_INVALID'
_RECORD_CODE = 'NOT_TESTED_RECORD_INVALID'


class NotTestedRecordError(ValueError):
    """A fail-closed refusal with a fixed upper-case code.

    ``str(error)`` is always the code, so a caller may log it without
    exposing the value that was refused.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _bounded_text(value, code, limit):
    if not isinstance(value, str):
        raise NotTestedRecordError(code)
    text = value.strip()
    if not text or len(text) > limit:
        raise NotTestedRecordError(code)
    return text


_EXPLICIT_CHECK_CONTAINERS = (list, tuple, set, frozenset, dict)


def _required_checks_present(required_checks):
    # An explicit zero-check configuration is an exact built-in empty
    # collection or mapping.  Subclasses may override iteration or length, so
    # they are refused along with None, strings and arbitrary iterables: an
    # unknown configuration is never guessed to mean zero checks.  The exact
    # built-in types have no overridable iterator, so ``len`` is authoritative.
    if not any(
            type(required_checks) is container
            for container in _EXPLICIT_CHECK_CONTAINERS):
        raise NotTestedRecordError(_CHECKS_UNKNOWN_CODE)
    return len(required_checks) > 0


@dataclass(frozen=True)
class NotTestedRecord:
    """An immutable, bounded ``NOT_TESTED`` record.

    The record is never an automated PASS.
    """

    status: str
    scope: str
    reason: str

    def __post_init__(self):
        if self.status != STATUS_NOT_TESTED:
            raise NotTestedRecordError(_RECORD_CODE)
        object.__setattr__(
            self, 'scope',
            _bounded_text(self.scope, _SCOPE_CODE, MAX_SCOPE_LENGTH))
        object.__setattr__(
            self, 'reason',
            _bounded_text(self.reason, _REASON_CODE, MAX_REASON_LENGTH))

    @property
    def automated_pass(self):
        return False


def build_not_tested_record(required_checks, scope, reason):
    """Return a bounded ``NOT_TESTED`` record for a zero-check project.

    ``required_checks`` must be an explicit empty collection or mapping of
    an exact built-in type; subclasses and arbitrary iterables are treated as
    unknown shapes.  Any configured check refuses with
    ``NOT_TESTED_REQUIRED_CHECKS_PRESENT``; unknown configuration shapes
    refuse with ``NOT_TESTED_CHECKS_UNKNOWN``.  ``scope`` and ``reason`` must
    be non-empty strings within their finite bounds.
    """

    if _required_checks_present(required_checks):
        raise NotTestedRecordError(_CHECKS_PRESENT_CODE)
    return NotTestedRecord(
        status=STATUS_NOT_TESTED,
        scope=scope,
        reason=reason,
    )
