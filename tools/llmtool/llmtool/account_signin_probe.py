"""Issue #3645: decide, before a Claude start begins, whether the
configured account can sign in.

This package adds only the decision, as a standalone module. One pure
function takes the account label and the four plain facts of one finished
minimal probe call (whether it started, whether it timed out, its exit
status, and whether the CLI reported an authentication error) and returns
one immutable decision: allowed, refused with
CLAUDE_ACCOUNT_SIGNIN_FAILED, or refused with
CLAUDE_ACCOUNT_PROBE_UNKNOWN. Running the probe and wiring the decision
into dispatch are later packages.

Standard library only. No process, file, network or environment access.
The decision function never raises.
"""

from dataclasses import dataclass
from typing import Optional

__all__ = ["SigninProbeDecision", "decide_signin_probe"]

_STATUS_ALLOWED = "allowed"
_STATUS_REFUSED = "refused"
_CODE_SIGNIN_FAILED = "CLAUDE_ACCOUNT_SIGNIN_FAILED"
_CODE_PROBE_UNKNOWN = "CLAUDE_ACCOUNT_PROBE_UNKNOWN"


@dataclass(frozen=True)
class SigninProbeDecision:
    """Immutable decision for one finished minimal probe call.

    status: "allowed" or "refused".
    code: refusal code, or None when the start is allowed.
    account: the account label this decision is about, or None when the
        label was missing or of the wrong type.
    """

    status: str
    code: Optional[str]
    account: Optional[str]


def decide_signin_probe(
    account_label=None,
    started=None,
    timed_out=None,
    exit_status=None,
    auth_error=None,
):
    """Decide whether a Claude start may begin for the configured account.

    Takes the account label and the four plain facts of one finished
    minimal probe call: whether it started, whether it timed out, its
    exit status, and whether the CLI reported an authentication error.

    Pure: depends only on its arguments and always returns a
    SigninProbeDecision. It never raises. Omitted arguments are treated
    as missing. A missing or wrongly typed fact, or a missing or
    wrongly typed account label, refuses with
    CLAUDE_ACCOUNT_PROBE_UNKNOWN. The exit status must be exactly an int;
    a bool or any other int subclass refuses with
    CLAUDE_ACCOUNT_PROBE_UNKNOWN.
    """
    try:
        label_ok = isinstance(account_label, str) and account_label != ""
        account = account_label if label_ok else None
        started_is_bool = isinstance(started, bool)
        timed_out_is_bool = isinstance(timed_out, bool)
        # Exactly int: bool and every other int subclass are refused, so a
        # subclass cannot override comparison to fake a zero exit status.
        exit_is_int = type(exit_status) is int
        auth_is_bool = isinstance(auth_error, bool)

        if not (
            label_ok
            and started_is_bool
            and timed_out_is_bool
            and exit_is_int
            and auth_is_bool
        ):
            return SigninProbeDecision(
                status=_STATUS_REFUSED, code=_CODE_PROBE_UNKNOWN, account=account
            )
        if not started:
            return SigninProbeDecision(
                status=_STATUS_REFUSED, code=_CODE_PROBE_UNKNOWN, account=account
            )
        if timed_out:
            return SigninProbeDecision(
                status=_STATUS_REFUSED, code=_CODE_PROBE_UNKNOWN, account=account
            )
        if auth_error:
            return SigninProbeDecision(
                status=_STATUS_REFUSED,
                code=_CODE_SIGNIN_FAILED,
                account=account,
            )
        if exit_status != 0:
            return SigninProbeDecision(
                status=_STATUS_REFUSED, code=_CODE_PROBE_UNKNOWN, account=account
            )
        return SigninProbeDecision(
            status=_STATUS_ALLOWED, code=None, account=account
        )
    except Exception:
        return SigninProbeDecision(
            status=_STATUS_REFUSED, code=_CODE_PROBE_UNKNOWN, account=None
        )
