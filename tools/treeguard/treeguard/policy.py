"""A1 - Adapter interface: typed policy callbacks for evidence and approval.

Pure definitions only: the evidence context, the decision value, the policy
interface and the default policy that denies. No process is started and no
file is read in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Union

__all__ = [
    'EvidenceContext',
    'EvidenceContextError',
    'Decision',
    'Policy',
    'DefaultDenyPolicy',
    'evaluate_policy',
    'REASON_DEFAULT_DENY',
    'REASON_POLICY_NOT_DECISION',
    'REASON_POLICY_RAISED',
]

# Stable, plain-string reasons defined in this module. This module does not
# use the open outcome-code slice (PR #3550) or the module of PR #3562.
REASON_EVIDENCE_INVALID = 'EVIDENCE_CONTEXT_INVALID'
REASON_DEFAULT_DENY = 'POLICY_DEFAULT_DENY'
REASON_POLICY_NOT_DECISION = 'POLICY_ANSWER_NOT_DECISION'
REASON_POLICY_RAISED = 'POLICY_RAISED'


class EvidenceContextError(ValueError):
    """Raised when an evidence context cannot be built."""


def _require_field(name: str, value: object) -> None:
    """Refuse a missing, empty or non-string evidence part in a defined way."""
    if value is None:
        raise EvidenceContextError(f'{name} is missing')
    if not isinstance(value, str):
        raise EvidenceContextError(
            f'{name} must be a string, got {type(value).__name__}')
    if value == '':
        raise EvidenceContextError(f'{name} must not be empty')


@dataclass(frozen=True, init=False)
class EvidenceContext:
    """Immutable evidence bound to repository, worktree, HEAD and action."""

    repository: str
    worktree: str
    head: str
    action: str

    def __init__(self, repository: str = None, worktree: str = None,
                 head: str = None, action: str = None) -> None:
        _require_field('repository', repository)
        _require_field('worktree', worktree)
        _require_field('head', head)
        _require_field('action', action)
        object.__setattr__(self, 'repository', repository)
        object.__setattr__(self, 'worktree', worktree)
        object.__setattr__(self, 'head', head)
        object.__setattr__(self, 'action', action)


@dataclass(frozen=True, init=False)
class Decision:
    """A policy outcome: allowed or denied, with a stable reason string."""

    allowed: bool
    reason: str

    def __init__(self, allowed: bool = None, reason: str = None) -> None:
        if not isinstance(allowed, bool):
            raise TypeError('allowed must be a bool')
        if not isinstance(reason, str) or reason == '':
            raise ValueError('reason must be a non-empty string')
        if reason != reason.upper():
            raise ValueError('reason must be a stable upper-case string')
        object.__setattr__(self, 'allowed', allowed)
        object.__setattr__(self, 'reason', reason)

    @property
    def denied(self) -> bool:
        return not self.allowed

    def __repr__(self) -> str:  # keep the value type stable in logs
        return f'Decision(allowed={self.allowed}, reason={self.reason!r})'


class Policy:
    """Interface a policy implements: one evidence context in, one decision out."""

    def evaluate(self, context: EvidenceContext) -> Decision:
        raise NotImplementedError


class DefaultDenyPolicy(Policy):
    """Default policy: denies every context with one fixed reason."""

    def evaluate(self, context: EvidenceContext) -> Decision:
        return Decision(allowed=False, reason=REASON_DEFAULT_DENY)


# A policy is an object of the defined Policy interface or anything
# callable with one EvidenceContext argument.
PolicyCallback = Union[Policy, Callable[[EvidenceContext], object]]


def _invoke(policy: PolicyCallback,
            context: EvidenceContext) -> object:
    """Invoke the policy for one evidence context and return its answer.

    An object of the defined Policy interface is invoked through its
    evaluate(context) method; anything else callable is called directly.
    """
    if isinstance(policy, Policy):
        return policy.evaluate(context)
    return policy(context)


def evaluate_policy(policy: PolicyCallback,
                    context: EvidenceContext) -> Decision:
    """Turn the answer of any policy into a final decision.

    The policy may be an object of the defined Policy interface or any
    callable taking one EvidenceContext. An answer that is not a Decision
    (a boolean, a dictionary, a string, nothing at all) and a policy that
    raises are each treated as denied with their own stable reason. A
    policy that raises, including with a BaseException subclass such as
    SystemExit, is denied with REASON_POLICY_RAISED. Only an allowed
    Decision value from the policy gives an allowed result.
    """
    try:
        answer = _invoke(policy, context)
    except BaseException:
        return Decision(allowed=False, reason=REASON_POLICY_RAISED)
    if type(answer) is not Decision:
        return Decision(allowed=False, reason=REASON_POLICY_NOT_DECISION)
    if answer.allowed:
        return Decision(allowed=True, reason=answer.reason)
    return Decision(allowed=False, reason=answer.reason)
