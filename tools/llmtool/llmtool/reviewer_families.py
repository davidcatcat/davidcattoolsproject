"""Model families that wrote a reviewed head (#3678, package HF-1a)."""

from . import direct_reassignment, task_completion
from .errors import LLMToolError

REVIEWER_FAMILIES = {
    'claude-reviewer': 'claude',
    'codex-reviewer': 'codex',
    # #1019: the AGY Reviewer route authors Claude-family models.
    'agy-reviewer': 'claude',
}


def _verified_handoff_developers(task, store):
    """Yield each successor developer dict whose handoff passes existing verification."""
    if type(task) is not dict or store is None:
        return
    claims = task.get('review_repair_claims')
    if type(claims) is not list or not claims:
        return
    completion = task.get('completion')
    if type(completion) is not dict or type(completion.get('evidence')) is not dict:
        return
    executor_task = completion.get('executor_task_id')
    if type(executor_task) is not str or not executor_task:
        return
    for claim in claims:
        if type(claim) is not dict:
            continue
        if claim.get('executor_task') != executor_task or claim.get('state') != 'DISPATCHED':
            continue
        repair_task_id = claim.get('repair_task_id')
        if type(repair_task_id) is not str or not repair_task_id:
            continue
        try:
            repair = store.get(repair_task_id)
        except (LLMToolError, KeyError):
            continue
        if type(repair) is not dict:
            continue
        repair_dev = repair.get('developer')
        if type(repair_dev) is not dict:
            continue
        handoffs = repair_dev.get('direct_handoffs')
        if (type(handoffs) is not list or not handoffs or
                type(handoffs[-1]) is not dict or
                'new_assignment' not in handoffs[-1] or
                repair_dev.get('state') != 'DEVELOPER_RESPONDED'):
            continue
        repair_completion = repair.get('completion')
        if (type(repair_completion) is not dict or
                type(repair_completion.get('evidence')) is not dict or
                type(repair_dev.get('execution')) is not dict):
            continue
        audit = repair.get('dispatch_audit')
        if type(audit) is not list or any(type(entry) is not dict for entry in audit):
            continue
        try:
            direct_reassignment.verified_repair_result(task, claim, repair)
        except LLMToolError:
            continue
        yield repair_dev


def head_writer_families(task, store):
    """Return the frozenset of writer families for a reviewed head, or None.

    Includes the root author's family and that of every successor recorded by
    a verified direct handoff, each derived via
    ``task_completion._reviewer_author_family``. Returns ``None`` when any
    writer's family cannot be established (never an empty set or ``'other'``).
    Unverified handoffs contribute nothing and never raise.
    """
    developer = task.get('developer') if type(task) is dict else None
    root_family = task_completion._reviewer_author_family(developer)
    if root_family is None:
        return None
    families = {root_family}
    for successor_dev in _verified_handoff_developers(task, store):
        successor_family = task_completion._reviewer_author_family(successor_dev)
        if successor_family is None:
            return None
        families.add(successor_family)
    return frozenset(families)


def reviewer_allowed_for_families(families, reviewer_identity):
    """Return True iff reviewer_identity's family differs from every writer family.

    Never allows when ``families`` is ``None`` (cannot be established), empty,
    or when ``reviewer_identity`` has no known Reviewer family.
    """
    if (families is None or not isinstance(families, (set, frozenset)) or
            not families or any(type(item) is not str or not item for item in families)):
        return False
    reviewer_family = REVIEWER_FAMILIES.get(reviewer_identity)
    if reviewer_family is None:
        return False
    return reviewer_family not in families
