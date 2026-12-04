"""Policy loading and policy-backed limit getters for repair_policy (#2793).

This module holds the loader half of the old repair_policy module: the policy
file path, the strict loader, the formal Reviewer selectors and the
review/test/split limit getters that read policy.json directly. The key schema
and the default limit values stay in repair_policy; the remaining resource
getters and the lineage decisions live in repair_policy_lineage.

Cross-module names are looked up on the repair_policy module object at call
time, so replacing a name there still takes effect as it did before the split.
"""

import json
import os
import sysconfig
import sys
from pathlib import Path

from .errors import LLMToolError

_m = sys.modules[__package__ + '.repair_policy']


def _live(function):
    """Delegate to a replacement made on the repair_policy module object.

    Before #2793 this function lived in repair_policy, so replacing its name
    there replaced the only function object. Keep that behaviour after the
    split: when repair_policy no longer holds this wrapper, call its value.
    """
    name = function.__name__

    def live(*args, **kwargs):
        replacement = getattr(_m, name, None)
        if replacement is None or replacement is live:
            return function(*args, **kwargs)
        return replacement(*args, **kwargs)

    live.__name__ = name
    live.__qualname__ = name
    live.__doc__ = function.__doc__
    return live


def _refuse(code):
    raise LLMToolError(code) from None


@_live
def policy_path():
    """The source policy.json, else a packaged or installed copy, in that order."""
    module = Path(__file__).resolve()
    candidates = (module.parent.parent / 'policy.json', module.parent / 'policy.json',
                  Path(sysconfig.get_path('data')) / 'llmtool' / 'policy.json')
    for candidate in candidates:
        if os.path.lexists(candidate):
            return Path(os.path.abspath(candidate))
    return Path(os.path.abspath(candidates[0]))


def _author_route_map_ok(value):
    """True for a non-empty map of known routes to cross-family Reviewer keys."""
    return (type(value) is dict and bool(value) and
            all(route in _m.AUTHOR_ROUTE_NAMES and type(key) is str and
                key in _m.FORMAL_REVIEWER_KEYS and
                (route, key) not in _m.SAME_FAMILY_ROUTE_REVIEWERS
                for route, key in value.items()))


@_live
def load_policy(path=None):
    """Read and strictly check policy.json; any doubt refuses POLICY_INVALID."""
    try:
        with open(_m.policy_path() if path is None else path, 'rb') as stream:
            raw = stream.read(_m._MAX_BYTES + 1)
        if len(raw) > _m._MAX_BYTES:
            raise ValueError
        data = json.loads(raw.decode('utf-8'))
    except (OSError, ValueError, UnicodeError):
        _refuse('POLICY_INVALID')
    allowed = {'schema_version', *_m.POLICY_KEYS, *_m.OPTIONAL_POLICY_LIMITS,
               *_m.OPTIONAL_POSITIVE_POLICY_KEYS, *_m.OPTIONAL_WAIT_POLICY_KEYS,
               *_m.OPTIONAL_DISK_POLICY_KEYS,
               'formal_reviewer_order', 'formal_reviewer_by_author_route'}
    if (type(data) is not dict or not {'schema_version', *_m.POLICY_KEYS} <= set(data) <= allowed or
            any(key in data and (type(data[key]) is not int or not low <= data[key] <= high)
                for key, (low, high) in _m.OPTIONAL_POLICY_LIMITS.items()) or
            any(key in data and (type(data[key]) is not int or data[key] < 1)
                for key in (*_m.OPTIONAL_POSITIVE_POLICY_KEYS, *_m.OPTIONAL_WAIT_POLICY_KEYS,
                            *_m.OPTIONAL_DISK_POLICY_KEYS)) or
            ('formal_reviewer_order' in data and
             (type(data['formal_reviewer_order']) is not list or
              not data['formal_reviewer_order'] or
              any(type(key) is not str or key not in _m.FORMAL_REVIEWER_KEYS
                  for key in data['formal_reviewer_order']) or
              len(set(data['formal_reviewer_order'])) !=
              len(data['formal_reviewer_order']))) or
            ('formal_reviewer_by_author_route' in data and
             not _author_route_map_ok(data['formal_reviewer_by_author_route'])) or
            type(data['schema_version']) is not int or data['schema_version'] != 1 or
            any(type(data[key]) is not int or not 0 <= data[key] <= 1000
                for key in _m.POLICY_KEYS)):
        _refuse('POLICY_INVALID')
    return dict(data)


@_live
def formal_reviewer_order(path=None):
    """#289: the optional formal Reviewer preference order, or None when absent.

    The loader validates each entry as one known formal Reviewer key, with no
    repeats; an absent key keeps the caller's legacy default.
    """
    policy = _m.load_policy(path)
    if 'formal_reviewer_order' not in policy:
        return None
    return list(policy['formal_reviewer_order'])


@_live
def formal_reviewer_by_author_route(path=None):
    """#1019: the optional Developer route to formal Reviewer map.

    The loader validates every route and Reviewer key and refuses a same-family
    pair; an absent key gives an empty map.
    """
    return dict(_m.load_policy(path).get('formal_reviewer_by_author_route', {}))


def repair_attempts_max(path=None):
    """The most effective repairs (review or test) one work item may use.

    #2367: the single source for the stored repair-claim attempt range and the
    run budget repair bound, read from policy.json like every other limit. A
    policy that cannot be read gives 0, which admits no repair (fail closed).
    """
    try:
        policy = _m.load_policy(path)
    except LLMToolError:
        return 0
    return max(policy['repair_max'], policy['test_fail_max'])


def assignment_wait_seconds(path=None):
    """#2281 row 18 (basis #819): the Developer assignment wait, in seconds.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded wait at its point of use (llmtool.developer_assignment_inbox).
    """
    policy = _m.load_policy(path)
    return policy.get('developer_assignment_wait_seconds',
                      _m.DEVELOPER_ASSIGNMENT_WAIT_SECONDS)


def assignment_expiry_seconds(path=None):
    """#2281 row 18 (basis #819): the Developer assignment expiry, in seconds.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded expiry at its point of use (llmtool.developer_assignment_inbox).
    """
    policy = _m.load_policy(path)
    return policy.get('developer_assignment_expiry_seconds',
                      _m.DEVELOPER_ASSIGNMENT_EXPIRY_SECONDS)


def review_packet_limit_bytes(path=None):
    """#2281 row 12 (first part, basis #131, #165): the review packet size
    limit, in bytes.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded limit at its point of use (llmtool.task_review, PACKET_LIMIT).
    """
    policy = _m.load_policy(path)
    return policy.get('review_packet_limit_bytes',
                      _m.REVIEW_PACKET_LIMIT_BYTES)


@_live
def claude_review_envelope_limit_bytes(path=None):
    """#2281 row 12 (basis #131, #165): the Claude review envelope size limit,
    in bytes.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded limit at its point of use (llmtool.providers.claude_cli,
    REVIEW_ENVELOPE_LIMIT).
    """
    policy = _m.load_policy(path)
    return policy.get('claude_review_envelope_limit_bytes',
                      _m.CLAUDE_REVIEW_ENVELOPE_LIMIT_BYTES)


def review_source_limit_bytes(path=None):
    """#2281 row 12 (basis #131, #165): the review source size limit, in
    bytes.

    The key is optional; a policy that omits it keeps the caller default,
    the hard-coded limit at its point of use (llmtool.task_review,
    SOURCE_LIMIT).
    """
    policy = _m.load_policy(path)
    return policy.get('review_source_limit_bytes',
                      _m.REVIEW_SOURCE_LIMIT_BYTES)


def start_failures_max(path=None):
    """#2281 row 13 (first part, basis #2188): the per-Task start-failure
    limit.

    The key is optional; a policy that omits it keeps the caller default,
    the hard-coded limit at its point of use (llmtool.task_store,
    MAX_START_FAILURES).
    """
    policy = _m.load_policy(path)
    return policy.get('start_failures_max',
                      _m.START_FAILURES_MAX)


def start_retries_max(path=None):
    """#2281 row 13 (second part, basis #2188): the per-Task start retry
    limit.

    The key is optional; a policy that omits it keeps the caller default,
    the hard-coded limit at its point of use (llmtool.worker_dispatch,
    MAX_START_RETRIES_PER_TASK).
    """
    policy = _m.load_policy(path)
    return policy.get('start_retries_max',
                      _m.START_RETRIES_MAX)


def committed_result_carries_max(path=None):
    """#2281 row 14 (basis #1148): the committed-result carries per
    Developer assignment.

    The key is optional; a policy that omits it keeps the caller default,
    the hard-coded limit at its point of use (llmtool.worker_dispatch,
    MAX_COMMITTED_CARRIES).
    """
    policy = _m.load_policy(path)
    return policy.get('committed_result_carries_max',
                      _m.COMMITTED_RESULT_CARRIES_MAX)


def ai_debug_excerpt_max_chars(path=None):
    """#2281 row 19 (second part, basis #2188 and #1502 D11): the AI Debug
    excerpt size limit, in characters.

    The key is optional; a policy that omits it keeps the caller default, the
    hard-coded limit at its point of use (llmtool.start_failure,
    HIGH_DEBUG_EXCERPT_MAX_CHARS).
    """
    policy = _m.load_policy(path)
    return policy.get('ai_debug_excerpt_max_chars',
                      _m.AI_DEBUG_EXCERPT_MAX_CHARS)


@_live
def gw_agent_max_turns(path=None):
    """#2537: the per-Task gw-agent turn cap (optional key, default
    GW_AGENT_MAX_TURNS)."""
    policy = _m.load_policy(path)
    return policy.get('gw_agent_max_turns', _m.GW_AGENT_MAX_TURNS)


def route_failure_pause_after(path=None):
    """#2622: the consecutive route failures after which a Developer route pauses.

    The key is optional; a policy that omits it keeps the Owner's value, 3.
    """
    policy = _m.load_policy(path)
    return policy.get('route_failure_pause_after', _m.ROUTE_FAILURE_PAUSE_AFTER)


def mac_ci_label_no_run_wait_seconds(path=None):
    """#3280: the seconds a mac-ci labelled PR waits for its Mac CI run.

    The key is optional; a policy that omits it keeps
    MAC_CI_LABEL_NO_RUN_WAIT_SECONDS.
    """
    policy = _m.load_policy(path)
    return policy.get('mac_ci_label_no_run_wait_seconds',
                      _m.MAC_CI_LABEL_NO_RUN_WAIT_SECONDS)


__all__ = (
    '_refuse', 'policy_path', '_author_route_map_ok', 'load_policy',
    'formal_reviewer_order', 'formal_reviewer_by_author_route',
    'repair_attempts_max', 'assignment_wait_seconds', 'assignment_expiry_seconds',
    'review_packet_limit_bytes', 'claude_review_envelope_limit_bytes',
    'review_source_limit_bytes', 'start_failures_max', 'start_retries_max',
    'committed_result_carries_max', 'ai_debug_excerpt_max_chars',
    'gw_agent_max_turns', 'route_failure_pause_after',
    'mac_ci_label_no_run_wait_seconds',
)
