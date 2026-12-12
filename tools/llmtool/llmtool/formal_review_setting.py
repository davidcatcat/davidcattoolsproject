"""#4139: the one setting that says whether a formal review PASS is required.

Source: Owner decision of 2026-12-12 (#4139, relay c7648178479, decision 3,
a relayed record): "no formal review on every PR; a QA review before an
integrated delivery stage". It changes the earlier decision 023:A for every PR.

The value is ``"formal_review_required"`` in tools/llmtool/policy.json.
``repair_policy_limits.load_policy`` checks it strictly: when present it must be
exactly JSON ``true`` or ``false``; any other value refuses ``POLICY_INVALID``.
The shipped value is off: the shipped policy.json does not hold the key, which
means ``false`` (as ``single_ai_mode`` is absent and off).

``required()`` reads the policy at every call and never caches the answer, so a
changed policy changes it with no restart. It is True (the formal PASS stays
required, every gate as before #4139) when the value is ``true`` and when the
policy cannot be read. Turning it back on is that one value.

With the requirement off, the security review gate stays as it was: a PR that
needs a security review (a path of the sensitive list, a rule file, or an
earlier security claim; ``review_result.security_required``) still needs its
security PASS at the exact head. ``security_gate_code`` answers that question
with the codes the formal dispatch gate uses (#3628): ``SECURITY_REVIEW_REQUIRED``
and ``SECURITY_REVIEW_REQUIRED_UNKNOWN``.

``completion_ready_without_formal_review`` reads a stored completion record made
without a formal review (``formal_review_state`` ``NOT_REQUIRED``).
"""

from . import repair_policy
from .errors import LLMToolError
# After repair_policy: repair_policy_limits reads that module object on import.
from .repair_policy_limits import FORMAL_REVIEW_REQUIRED_KEY

# The completion evidence value of a completion made without a formal review.
NOT_REQUIRED = 'NOT_REQUIRED'

SECURITY_REVIEW_REQUIRED = 'SECURITY_REVIEW_REQUIRED'
SECURITY_REVIEW_REQUIRED_UNKNOWN = 'SECURITY_REVIEW_REQUIRED_UNKNOWN'


def required():
    """True when the policy, read now, holds the value true or cannot be read.

    Absent (the shipped policy) or ``false`` is off. A policy that refuses to
    load keeps the formal PASS required. Read at each call; never cached.
    """
    try:
        policy = repair_policy.load_policy()
    except LLMToolError:
        return True
    if type(policy) is not dict:
        return True
    return policy.get(FORMAL_REVIEW_REQUIRED_KEY, False) is not False


def security_gate_code(record, number, head, github_get=None):
    """The security refusal code for (number, head), or None when it may go on.

    The same two checks the formal dispatch gate makes (#3628): the head needs a
    security review (``review_result.security_required``) and has no security
    PASS (``review_dispatch._head_has_security_pass``). An unknown requirement
    refuses ``SECURITY_REVIEW_REQUIRED_UNKNOWN``; any doubt refuses too.
    """
    from . import review_dispatch, review_result
    try:
        needed = review_result.security_required(
            record, number, head, github_get=github_get)
        if needed is None:
            return SECURITY_REVIEW_REQUIRED_UNKNOWN
        if needed is not True:
            return None
        raw = record.get('review_dispatch_claim')
        claims = [raw] if type(raw) is dict else raw if type(raw) is list else []
        if review_dispatch._head_has_security_pass(record, claims, number, head):
            return None
        return SECURITY_REVIEW_REQUIRED
    except Exception:
        return SECURITY_REVIEW_REQUIRED_UNKNOWN


def completion_ready_without_formal_review(record, head):
    """True when the stored completion is ready at ``head`` and had no formal review."""
    completion = record.get('completion') if type(record) is dict else None
    evidence = completion.get('evidence') if type(completion) is dict else None
    review_ci = evidence.get('review_pr_ci') if type(evidence) is dict else None
    result = evidence.get('result') if type(evidence) is dict else None
    return (type(completion) is dict and completion.get('state') == 'PM_EVIDENCE_READY' and
            type(review_ci) is dict and type(result) is dict and
            review_ci.get('formal_review_state') == NOT_REQUIRED and
            type(head) is str and result.get('result_head') == head and
            review_ci.get('head_sha') == head)
