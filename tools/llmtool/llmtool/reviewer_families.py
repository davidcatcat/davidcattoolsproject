"""Model families that wrote a reviewed head (#3678, package HF-1a)."""

from . import direct_reassignment, lineage_counts, task_completion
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


def _lineage_earlier_tasks(task, store):
    """Return earlier Tasks in task's lineage, or None if lineage is in doubt.

    Includes every predecessor in task's continuation chain (via ``continues``)
    and, when the oldest Task in that chain is a split child or replan, its
    ROOT Task and every predecessor in that ROOT's continuation chain.
    """
    if type(task) is not dict:
        return None
    has_continues = 'continues' in task
    has_child_lineage = False
    if 'lineage' in task and task['lineage'] is not None:
        if type(task['lineage']) is not dict:
            return None
        if task['lineage'].get('kind') in ('child', 'replan'):
            has_child_lineage = True
    if not has_continues and not has_child_lineage:
        return []
    if store is None:
        return None
    records = lineage_counts.chain_records(store, task)
    if records is None:
        return None
    earlier = list(records[1:])
    seen_ids = {record.get('task_id') for record in records}
    oldest = records[-1]
    if 'lineage' in oldest and oldest['lineage'] is not None:
        line = oldest['lineage']
        if type(line) is not dict:
            return None
        if line.get('kind') in ('child', 'replan'):
            root_id = line.get('lineage_id')
            if not lineage_counts._hex32(root_id) or root_id in seen_ids:
                return None
            try:
                root = store.get(root_id)
            except Exception:
                return None
            if (type(root) is not dict or root.get('task_id') != root_id or
                    type(root.get('lineage')) is not dict or
                    root['lineage'].get('kind') != 'root'):
                return None
            root_chain = lineage_counts.chain_records(store, root)
            if root_chain is None:
                return None
            for member in root_chain:
                member_id = member.get('task_id')
                if member_id in seen_ids:
                    return None
                seen_ids.add(member_id)
            earlier.extend(root_chain)
    return earlier


def _task_recorded_result(record):
    """Return True if record recorded a Developer result, False if not, None in doubt."""
    heads = lineage_counts.recorded_result_heads(record)
    if heads is None:
        return None
    if heads:
        return True
    dev = record.get('developer')
    if type(dev) is dict and dev.get('state') == 'DEVELOPER_RESPONDED':
        completion = record.get('completion')
        evidence = completion.get('evidence') if type(completion) is dict else None
        if type(evidence) is not dict:
            return True
        if (evidence.get('result_head') is None or
                evidence.get('result_head') != evidence.get('source_sha')):
            return True
    return False


def _add_task_families(families, task, store):
    """Add task's author and verified handoff families to families; return False in doubt."""
    family = task_completion._reviewer_author_family(task.get('developer'))
    if family is None:
        return False
    families.add(family)
    for successor_dev in _verified_handoff_developers(task, store):
        successor_family = task_completion._reviewer_author_family(successor_dev)
        if successor_family is None:
            return False
        families.add(successor_family)
    return True


def head_writer_families(task, store):
    """Return the frozenset of writer families for a reviewed head, or None.

    Includes the root author's family, that of every successor recorded by
    a verified direct handoff, and that of every Developer of an earlier Task
    in the same lineage (continuation chain and, for a split child/replan, its
    ROOT and that ROOT's chain) that recorded a result, each derived via
    ``task_completion._reviewer_author_family``. Returns ``None`` when any
    writer's family or lineage record cannot be established (never an empty set
    or ``'other'``). Unverified handoffs contribute nothing and never raise.
    """
    if type(task) is not dict:
        return None
    earlier = _lineage_earlier_tasks(task, store)
    if earlier is None:
        return None
    families = set()
    if not _add_task_families(families, task, store):
        return None
    for earlier_task in earlier:
        recorded = _task_recorded_result(earlier_task)
        if recorded is None:
            return None
        if not recorded:
            continue
        if not _add_task_families(families, earlier_task, store):
            return None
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
