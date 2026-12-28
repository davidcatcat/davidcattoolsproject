"""Issue #3645 (part 2): account sign-in facts from a Claude CLI probe result.

Part 1 of Issue #3645 decides, from plain probe facts, whether a Claude start
must be refused before it begins. The Claude route on main runs one minimal
probe call and reads the final JSON result object it prints. That object is a
JSON object with a boolean field ``is_error``, a string field ``subtype`` and
an optional ``api_error_status``. A good run of the real program sends ``is_error``
false, ``subtype`` ``"success"`` and ``api_error_status`` null. A refused
sign-in sends ``is_error`` true and ``api_error_status`` 401, also with
``subtype`` ``"success"``: that subtype alone does not mean a good run.

This standalone module takes that raw result text (or ``None`` when the call
produced no output) and returns an immutable value carrying the two facts a
start refusal needs: whether the CLI reported an error, and whether that
error is an authentication or authorization error (``api_error_status`` 401
or 403). When the account has no sign-in, the CLI reports an authentication
error with ``is_error`` true, ``api_error`` set to ``"no_credential"`` and a
null or absent ``api_error_status``.

It uses only the standard library, does no process, file, network or
environment access, and never raises on any input -- including very long
text and non-string input. Text that is not one JSON object, a missing or
wrongly typed ``is_error``, a non-integer ``api_error_status`` (null is read
only on a good run or the missing sign-in error), or any other invalid
shape yields a value marked unreadable. The
module never guesses.
"""

import json
from dataclasses import dataclass
from typing import Optional

__all__ = ["AccountSigninResult", "parse_account_signin_result"]

# API error statuses that mean the configured account cannot sign in.
_AUTH_ERROR_STATUSES = frozenset({401, 403})


@dataclass(frozen=True)
class AccountSigninResult:
    """Facts read from one Claude CLI probe result object.

    ``is_error`` is ``True`` or ``False`` when the result text was readable
    and ``None`` when it was not (the value is then marked unreadable).
    ``auth_error`` is ``True`` only when the result was readable, reported
    an error, and indicated status 401, 403 or a missing sign-in.
    """

    is_error: Optional[bool]
    auth_error: bool

    @property
    def readable(self) -> bool:
        """True when the result text was one readable JSON object."""
        return self.is_error is not None


def _reject_duplicate_keys(pairs):
    """Build a mapping from JSON object pairs, rejecting duplicate keys.

    The Claude route rejects a result object that repeats a key because
    the surviving value is ambiguous; ``json.loads`` would otherwise keep
    the last one silently.
    """
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key: %r" % (key,))
        result[key] = value
    return result


def _reject_nonstandard_constant(name):
    """Reject the nonstandard NaN/Infinity/-Infinity literals.

    Those tokens are not valid JSON; ``json.loads`` accepts them by
    default and turns them into floats, so a result object carrying one
    would otherwise be classified from text that is not valid JSON.
    """
    raise ValueError("nonstandard JSON literal: %s" % name)


def parse_account_signin_result(raw: Optional[str]) -> AccountSigninResult:
    """Read the sign-in facts from raw probe result text; never raises.

    ``raw`` is the final JSON result text of one minimal Claude CLI probe
    call, or ``None`` when the call produced no output. Inputs that do not
    yield the shape the Claude route reads -- text that is not one JSON
    object, a nonstandard numeric literal (NaN, Infinity), a missing or
    non-boolean ``is_error``, a missing or non-string ``subtype``,
    ``is_error`` false with another ``subtype`` than ``"success"``, a
    duplicate key in the result object, or a non-integer
    ``api_error_status`` -- return an unreadable result. A null
    ``api_error_status`` is read only on success or a ``"no_credential"``
    error. Errors are read the same way with every string ``subtype``,
    ``"success"`` included.
    The facts are never guessed.
    """
    if not isinstance(raw, str):
        return AccountSigninResult(is_error=None, auth_error=False)
    try:
        result = json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonstandard_constant,
        )
        is_error = result["is_error"]
    except Exception:
        # Not valid JSON, not one JSON object at the top level, a
        # nonstandard numeric literal, a duplicate key, no "is_error"
        # key, or a decoder limit hit on very long or deeply nested
        # text.
        return AccountSigninResult(is_error=None, auth_error=False)
    if type(is_error) is not bool:
        # is_error must be a real boolean; 0/1, strings and lists are not
        # the shape the Claude route reads.
        return AccountSigninResult(is_error=None, auth_error=False)
    subtype = result.get("subtype")
    if type(subtype) is not str:
        # A missing or non-string subtype is not the shape the Claude
        # route reads; do not guess.
        return AccountSigninResult(is_error=None, auth_error=False)
    status = result.get("api_error_status")
    if status is not None and type(status) is not int:
        return AccountSigninResult(is_error=None, auth_error=False)
    if is_error is False:
        if subtype != "success":
            # A non-error result reporting any other subtype is a
            # contradictory shape the route classifies as an error; do
            # not guess.
            return AccountSigninResult(is_error=None, auth_error=False)
        # A success result reads as no error; a well-typed status does
        # not make it an authentication error.
        return AccountSigninResult(is_error=False, auth_error=False)
    # The subtype does not matter for an error: the real program answers a
    # refused sign-in with is_error true and the "success" subtype.
    if status is None:
        if result.get("api_error") == "no_credential":
            return AccountSigninResult(is_error=True, auth_error=True)
        # For other errors, explicit null is unreadable but omission is valid.
        if "api_error_status" in result:
            return AccountSigninResult(is_error=None, auth_error=False)
        return AccountSigninResult(is_error=True, auth_error=False)
    return AccountSigninResult(
        is_error=True, auth_error=status in _AUTH_ERROR_STATUSES
    )
