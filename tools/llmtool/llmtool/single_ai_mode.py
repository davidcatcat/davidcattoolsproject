"""#3830 T1: the single-AI mode setting and the one same-family question.

Design note: docs/design/single-ai-mode-3830.md, sections 2 and 3.1.

The mode is on only when tools/llmtool/policy.json holds ``"single_ai_mode":
true``. ``repair_policy_limits.load_policy`` checks the value strictly (exactly
JSON ``true`` or ``false``; anything else refuses ``POLICY_INVALID``). This
module reads it through ``repair_policy.load_policy()`` at every call. It never
caches the value and never stores it on a Task, so a changed policy changes the
answer with no restart. Nothing else turns the mode on: no command option,
environment variable, Task field, specification field, dispatch entry or label.

A policy that cannot be loaded never turns the mode on (``enabled`` answers
False). Every caller that loads the policy for its own work still refuses as it
does for any bad policy.

``same_family_allowed(families, key)`` is the one question later Tasks ask:
may a Reviewer of a writer's own family be accepted. It is a policy answer.
``reviewer_families.reviewer_allowed_for_families`` stays the cross-family fact
and is not changed.
"""

from . import repair_policy
from .errors import LLMToolError
# After repair_policy: repair_policy_limits reads that module object on import.
from .repair_policy_limits import SINGLE_AI_MODE_KEY
# Imported at module load, never inside a call: a call may run while the
# policy source is replaced, and reviewer_families' import chain must never
# load under a replaced (or refusing) policy reader.
from . import reviewer_families


def enabled():
    """True only when the policy, read now, holds the mode value exactly true.

    Absent, ``false`` or a policy that refuses to load is off. Read at each
    call; never cached.
    """
    try:
        policy = repair_policy.load_policy()
    except LLMToolError:
        return False
    return type(policy) is dict and policy.get(SINGLE_AI_MODE_KEY) is True


def _known_families(families):
    """True for a non-empty set or frozenset of non-empty str families."""
    return (isinstance(families, (set, frozenset)) and bool(families) and
            all(type(item) is str and item for item in families))


def same_family_allowed(families, key):
    """True only when a same-family Reviewer may be accepted for this head.

    All of these must hold: the mode is on (read now), ``families`` is the
    known, non-empty set of writer families (``None`` means not known), the
    Reviewer ``key`` has a known family (``reviewer_families.REVIEWER_FAMILIES``)
    and that family is among ``families``. Every other case is False.
    """
    if not _known_families(families) or type(key) is not str:
        return False
    family = reviewer_families.REVIEWER_FAMILIES.get(key)
    if type(family) is not str or family not in families:
        return False
    return enabled()
