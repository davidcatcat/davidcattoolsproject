"""Lineage decisions and resource limit getters for repair_policy (#2793).

This module holds the lineage section of the old repair_policy module and the
disk/test/excerpt limit getters. The key schema and the default limit values
stay in repair_policy; the loader and the remaining limit getters live in
repair_policy_limits.

Refusals go through the repair_policy module object so a replacement there
still takes effect, as it did before the split.
"""

import sys

_m = sys.modules[__package__ + '.repair_policy']

UNKNOWN = 'UNKNOWN'
KINDS = ('root', 'child', 'replan')
# Where a Task goes when its review route is used up (spec section 3-2).
_ESCALATION = {'root': 'SPLIT', 'child': 'PM_DECIDE', 'replan': 'FAILED_FINAL'}
_FAIL_OUTCOMES = ('PASS', 'FAIL', 'FAIL_NO_BLOCKING')


def _used(value, limit):
    """A known count as is; UNKNOWN or anything malformed counts as the limit."""
    return value if type(value) is int and value >= 0 else limit


def review_fail_count(heads):
    """Count valid review FAILs, at most one per reviewed HEAD (spec section 3-3).

    heads maps each reviewed HEAD to the outcome of its latest formal verdict:
    PASS, FAIL (at least one blocking finding not withdrawn by a dispute) or
    FAIL_NO_BLOCKING. Re-reviews and new versions of one HEAD never add a count.
    Any other value makes the whole count UNKNOWN.
    """
    if type(heads) is not dict:
        return UNKNOWN
    if any(type(head) is not str or outcome not in _FAIL_OUTCOMES
           for head, outcome in heads.items()):
        return UNKNOWN
    return sum(outcome == 'FAIL' for outcome in heads.values())


REVIEW_REPAIRS_WITHOUT_DEBUG = 3


def review_action(*, kind, fail_count, debug_status=None, group_debug_used=0,
                  repair_count=None, policy):
    """Select the action after a formal review FAIL."""
    if kind not in KINDS:
        _m._refuse('LINEAGE_KIND_INVALID')
    escalate = _ESCALATION[kind]
    fails = _used(fail_count, policy['review_fail_max'])
    if fails < 1:
        _m._refuse('REVIEW_FAIL_COUNT_INVALID')
    if fails >= policy['review_fail_max']:
        return escalate
    done = fails - 1 if repair_count is None else _used(repair_count, policy['repair_max'])
    if done < REVIEW_REPAIRS_WITHOUT_DEBUG or debug_status == 'RCA_CONFIRMED':
        return 'REPAIR'
    if admit_debug(kind=kind, group_debug_used=group_debug_used, policy=policy) is not None:
        return escalate
    return 'DEBUG'


def admit_repair(*, repair_count, rca_confirmed, policy):
    """Admit an effective review repair within the cap and RCA threshold."""
    done = _used(repair_count, policy['repair_max'])
    if done >= policy['repair_max']:
        return 'REPAIR_LIMIT_REACHED'
    if done >= REVIEW_REPAIRS_WITHOUT_DEBUG and rca_confirmed is not True:
        return 'REPAIR_DEBUG_REQUIRED'
    return None


def admit_debug(*, kind, parent_debug_used=0, group_debug_used=0, policy):
    """Apply one shared Debug budget to the entire original work."""
    if kind not in KINDS:
        _m._refuse('LINEAGE_KIND_INVALID')
    limit = min(policy['parent_debug_max'], policy['group_debug_max'])
    used = max(_used(parent_debug_used, limit), _used(group_debug_used, limit))
    if used < limit:
        return None
    return 'DEBUG_GROUP_USED' if kind == 'child' else 'DEBUG_PARENT_USED'


def test_failure_action(*, test_fail_count, policy):
    """After an EC2, Linux CI or Mac CI failure caused by the code: REPAIR or STOPPED."""
    done = _used(test_fail_count, policy['test_fail_max'])
    return 'REPAIR' if done < policy['test_fail_max'] else 'STOPPED'


TERMINAL_STATES = ('CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL')
# D4: every Task that does not end in success notifies the Owner; CLOSED does not.
OWNER_NOTICE_STATES = ('DROPPED', 'STOPPED', 'FAILED_FINAL')
WAITING_REASONS = ('AUTH', 'QUOTA', 'ROUTE_UNAVAILABLE', 'NO_REVIEWER', 'DISPUTE', 'ENV')


def admit_split(*, kind, child_count, new_children, policy):
    """None admits a SPLIT of new_children child Tasks; only a ROOT splits."""
    if kind != 'root':
        return 'SPLIT_NOT_ROOT'
    if type(new_children) is not int or new_children < 1:
        return 'SPLIT_CHILDREN_INVALID'
    if _used(child_count, policy['child_max']) + new_children > policy['child_max']:
        return 'SPLIT_CHILD_LIMIT'
    return None


def admit_replan(*, kind, replan_used, replaces, policy):
    """None admits the lineage's one REPLAN, chosen at PM_DECIDE of a child Task."""
    if kind != 'child':
        return 'REPLAN_NOT_CHILD'
    if (type(replaces) is not list or not replaces or len(set(replaces)) != len(replaces) or
            any(type(item) is not str or not item for item in replaces)):
        return 'REPLAN_REPLACES_INVALID'
    if _used(replan_used, policy['replan_max']) >= policy['replan_max']:
        return 'REPLAN_USED'
    return None


def admit_drop(*, reason):
    """None admits a DROP; a DROP must record why the original function is not affected."""
    if type(reason) is not str or not reason.strip() or len(reason) > 500:
        return 'DROP_REASON_REQUIRED'
    return None


def owner_notice(state):
    """True when a Task in this end state notifies the Owner (D4)."""
    return state in OWNER_NOTICE_STATES


def root_outcome(tasks):
    """OPEN, CLOSED or FAILED for a split ROOT from its child and REPLAN Tasks.

    tasks: dicts with id, kind ('child' or 'replan'), state and, for a REPLAN or
    split child, replaces (the child ids whose obligation it takes over). A child
    replaced by a CLOSED REPLAN or split child has met its obligation. The ROOT
    result never notifies the Owner again: each non-successful Task already did (D4).
    """
    if type(tasks) is not list or not tasks or any(type(task) is not dict for task in tasks):
        return 'OPEN'
    if any(task.get('state') not in TERMINAL_STATES for task in tasks):
        return 'OPEN'
    covered = set()
    for task in tasks:
        if task.get('state') == 'CLOSED':
            covered.update(task.get('replaces') or ())
    for task in tasks:
        if task.get('state') == 'CLOSED':
            continue
        if task.get('id') in covered:
            continue
        return 'FAILED'
    return 'CLOSED'


def waiting_notice_due(*, reason, waiting_since, now, policy):
    """E5: AUTH notifies at once; any other WAITING after waiting_notify_after_hours.

    WAITING has no time limit of its own; only the notice is timed. A malformed
    reason or time notifies at once.
    """
    from datetime import datetime, timedelta
    if reason == 'AUTH' or reason not in WAITING_REASONS:
        return True
    try:
        since = datetime.strptime(waiting_since, '%Y-%m-%dT%H:%M:%SZ')
        current = datetime.strptime(now, '%Y-%m-%dT%H:%M:%SZ')
    except (TypeError, ValueError):
        return True
    return current - since >= timedelta(hours=policy['waiting_notify_after_hours'])


def disk_cleanup_used_percent(path=None):
    """#3364 goal 3: the disk used-percent above which cleanup is due, or None.

    The key is optional; an absent key means no threshold (None).
    """
    return _m.load_policy(path).get('disk_cleanup_used_percent')


def disk_cleanup_due(threshold, used_percent):
    """#3364 goal 3: True when the measured used-percent is above the threshold.

    Pure: the caller passes the policy threshold (None when the key is absent)
    and the measured percent. No threshold means cleanup is not due. Equal to
    the threshold is not above it. A threshold or measurement that is not a
    real number (a bool, NaN, a string, None) or a measurement outside 0..100
    is not due: cleanup deletes data, so doubt never starts one.
    """
    def _number(value):
        return type(value) in (int, float) and value == value

    if not _number(threshold) or not _number(used_percent):
        return False
    if threshold < 1 or not 0 <= used_percent <= 100:
        return False
    return used_percent > threshold


def local_test_timeout_seconds(path=None, default=_m.LOCAL_TEST_TIMEOUT_SECONDS):
    """#2281 row 10 (basis #1703): the per-module local test timeout, in seconds.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded limit at its point of use (llmtool.task_completion,
    _TEST_TIMEOUT). The task complete run keeps its whole-run bound at three
    times this value.
    """
    policy = _m.load_policy(path)
    return policy.get('local_test_timeout_seconds', default)


def remote_test_module_timeout_seconds(path=None,
                                       default=_m.REMOTE_TEST_MODULE_TIMEOUT_SECONDS):
    """#2281 row 9: the per-module EC2 remote test timeout, in seconds.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded per-module remote test timeout.
    """
    policy = _m.load_policy(path)
    return policy.get('remote_test_module_timeout_seconds', default)


def remote_test_total_timeout_seconds(path=None,
                                      default=_m.REMOTE_TEST_TOTAL_TIMEOUT_SECONDS):
    """#2281 row 9: the whole EC2 remote test run timeout, in seconds.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded whole-run remote test timeout.
    """
    policy = _m.load_policy(path)
    return policy.get('remote_test_total_timeout_seconds', default)


def reviewer_excerpt_max_chars(path=None, default=_m.REVIEWER_EXCERPT_MAX_CHARS):
    """#2281 row 19: the reviewer excerpt size limit, in characters.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded reviewer excerpt limit.
    """
    policy = _m.load_policy(path)
    return policy.get('reviewer_excerpt_max_chars', default)


def ci_excerpt_max_lines(path=None, default=_m.CI_EXCERPT_MAX_LINES):
    """#2281 row 19: the CI excerpt size limit, in lines.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded CI excerpt limit.
    """
    policy = _m.load_policy(path)
    return policy.get('ci_excerpt_max_lines', default)


def monitor_ec2_busy_window_seconds(path=None,
                                    default=_m.MONITOR_EC2_BUSY_WINDOW_SECONDS):
    """#2281 row 20: the EC2 busy window, in seconds (not a stuck threshold).

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded EC2 busy window.
    """
    policy = _m.load_policy(path)
    return policy.get('monitor_ec2_busy_window_seconds', default)


__all__ = (
    'UNKNOWN', 'KINDS', '_ESCALATION', '_FAIL_OUTCOMES', '_used', 'review_fail_count',
    'REVIEW_REPAIRS_WITHOUT_DEBUG', 'review_action', 'admit_repair', 'admit_debug',
    'test_failure_action', 'TERMINAL_STATES', 'OWNER_NOTICE_STATES',
    'WAITING_REASONS', 'admit_split', 'admit_replan', 'admit_drop', 'owner_notice',
    'root_outcome', 'waiting_notice_due', 'disk_cleanup_used_percent',
    'disk_cleanup_due', 'local_test_timeout_seconds',
    'remote_test_module_timeout_seconds', 'remote_test_total_timeout_seconds',
    'reviewer_excerpt_max_chars', 'ci_excerpt_max_lines',
    'monitor_ec2_busy_window_seconds',
)
