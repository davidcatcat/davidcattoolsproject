"""Policy loading and limit getters split out of repair_policy (#2793).

Holds the old repair_policy section from ``_refuse`` and ``policy_path`` through
``load_policy`` and every policy.json limit getter up to
``monitor_ec2_busy_window_seconds``. The schema constants stay in
``repair_policy``; every function reads them, and every patched name, through the
``repair_policy`` module object at call time.
"""

import sys

_m = sys.modules[__package__ + '.repair_policy']

# A moved getter must still observe a replacement made on the public
# repair_policy name, like a direct call through that module did before the
# split (#2793).
_NOT_REPLACED = object()


def _replacement(name, original, path):
    public = getattr(_m, name)
    if public is original:
        return _NOT_REPLACED
    return public() if path is None else public(path)


# #3830 T1 (design note docs/design/single-ai-mode-3830.md section 2): the one
# optional value that turns single-AI mode on. When present it must be exactly
# JSON true or false; any other value refuses POLICY_INVALID like any bad
# policy value. Absent means off. It is read only by llmtool.single_ai_mode.
SINGLE_AI_MODE_KEY = 'single_ai_mode'

# #4139 (Owner 2026-12-12, decision 3): the optional value that says whether a
# formal review PASS is required. When present it must be exactly JSON true or
# false; any other value refuses POLICY_INVALID. It is read only by
# llmtool.formal_review_setting; absent (the shipped policy) means off.
FORMAL_REVIEW_REQUIRED_KEY = 'formal_review_required'
_BOOL_POLICY_KEYS = (SINGLE_AI_MODE_KEY, FORMAL_REVIEW_REQUIRED_KEY)


def _refuse(code):
    raise _m.LLMToolError(code) from None


def policy_path():
    """The source policy.json, else a packaged or installed copy, in that order."""
    module = _m.Path(__file__).resolve()
    candidates = (module.parent.parent / 'policy.json', module.parent / 'policy.json',
                  _m.Path(_m.sysconfig.get_path('data')) / 'llmtool' / 'policy.json')
    for candidate in candidates:
        if _m.os.path.lexists(candidate):
            return _m.Path(_m.os.path.abspath(candidate))
    return _m.Path(_m.os.path.abspath(candidates[0]))


def _author_route_map_ok(value):
    """True for a non-empty map of known routes to cross-family Reviewer keys."""
    return (type(value) is dict and bool(value) and
            all(route in _m.AUTHOR_ROUTE_NAMES and type(key) is str and
                key in _m.FORMAL_REVIEWER_KEYS and
                (route, key) not in _m.SAME_FAMILY_ROUTE_REVIEWERS
                for route, key in value.items()))


def load_policy(path=None):
    """Read and strictly check policy.json; any doubt refuses POLICY_INVALID."""
    try:
        with open(_m.policy_path() if path is None else path, 'rb') as stream:
            raw = stream.read(_m._MAX_BYTES + 1)
        if len(raw) > _m._MAX_BYTES:
            raise ValueError
        data = _m.json.loads(raw.decode('utf-8'))
    except (OSError, ValueError, UnicodeError):
        _m._refuse('POLICY_INVALID')
    allowed = {'schema_version', *_m.POLICY_KEYS, *_m.OPTIONAL_POLICY_LIMITS,
               *_m.OPTIONAL_POSITIVE_POLICY_KEYS, *_m.OPTIONAL_WAIT_POLICY_KEYS,
               'formal_reviewer_order', 'formal_reviewer_by_author_route',
               *_BOOL_POLICY_KEYS}
    if (type(data) is not dict or not {'schema_version', *_m.POLICY_KEYS} <= set(data) <= allowed or
            any(key in data and type(data[key]) is not bool for key in _BOOL_POLICY_KEYS) or
            any(key in data and (type(data[key]) is not int or not low <= data[key] <= high)
                for key, (low, high) in _m.OPTIONAL_POLICY_LIMITS.items()) or
            any(key in data and (type(data[key]) is not int or data[key] < 1)
                for key in (*_m.OPTIONAL_POSITIVE_POLICY_KEYS, *_m.OPTIONAL_WAIT_POLICY_KEYS)) or
            ('formal_reviewer_order' in data and
             (type(data['formal_reviewer_order']) is not list or
              not data['formal_reviewer_order'] or
              any(type(key) is not str or key not in _m.FORMAL_REVIEWER_KEYS
                  for key in data['formal_reviewer_order']) or
              len(set(data['formal_reviewer_order'])) !=
              len(data['formal_reviewer_order']))) or
            ('formal_reviewer_by_author_route' in data and
             not _m._author_route_map_ok(data['formal_reviewer_by_author_route'])) or
            type(data['schema_version']) is not int or data['schema_version'] != 1 or
            any(type(data[key]) is not int or not 0 <= data[key] <= 1000
                for key in _m.POLICY_KEYS)):
        _m._refuse('POLICY_INVALID')
    return dict(data)


def formal_reviewer_order(path=None):
    """#289: the optional formal Reviewer preference order, or None when absent."""
    replacement = _replacement('formal_reviewer_order', formal_reviewer_order, path)
    if replacement is not _NOT_REPLACED:
        return replacement
    policy = _m.load_policy(path)
    if 'formal_reviewer_order' not in policy:
        return None
    return list(policy['formal_reviewer_order'])


def formal_reviewer_by_author_route(path=None):
    """#1019: the optional Developer route to formal Reviewer map."""
    replacement = _replacement(
        'formal_reviewer_by_author_route',
        formal_reviewer_by_author_route, path)
    if replacement is not _NOT_REPLACED:
        return replacement
    return dict(_m.load_policy(path).get('formal_reviewer_by_author_route', {}))


def repair_attempts_max(path=None):
    """The most effective repairs (review or test) one work item may use."""
    try:
        policy = _m.load_policy(path)
    except _m.LLMToolError:
        return 0
    return max(policy['repair_max'], policy['test_fail_max'])


def assignment_wait_seconds(path=None):
    """#2281 row 18: the Developer assignment wait, in seconds."""
    policy = _m.load_policy(path)
    return policy.get('developer_assignment_wait_seconds',
                      _m.DEVELOPER_ASSIGNMENT_WAIT_SECONDS)


def assignment_expiry_seconds(path=None):
    """#2281 row 18: the Developer assignment expiry, in seconds."""
    policy = _m.load_policy(path)
    return policy.get('developer_assignment_expiry_seconds',
                      _m.DEVELOPER_ASSIGNMENT_EXPIRY_SECONDS)


def review_packet_limit_bytes(path=None):
    """#2281 row 12: the review packet size limit, in bytes."""
    policy = _m.load_policy(path)
    return policy.get('review_packet_limit_bytes',
                      _m.REVIEW_PACKET_LIMIT_BYTES)


def claude_review_envelope_limit_bytes(path=None):
    """#2281 row 12: the Claude review envelope size limit, in bytes."""
    replacement = _replacement(
        'claude_review_envelope_limit_bytes',
        claude_review_envelope_limit_bytes, path)
    if replacement is not _NOT_REPLACED:
        return replacement
    policy = _m.load_policy(path)
    return policy.get('claude_review_envelope_limit_bytes',
                      _m.CLAUDE_REVIEW_ENVELOPE_LIMIT_BYTES)


def review_source_limit_bytes(path=None):
    """#2281 row 12: the review source size limit, in bytes."""
    policy = _m.load_policy(path)
    return policy.get('review_source_limit_bytes',
                      _m.REVIEW_SOURCE_LIMIT_BYTES)


def start_failures_max(path=None):
    """#2281 row 13: the per-Task start-failure limit."""
    policy = _m.load_policy(path)
    return policy.get('start_failures_max',
                      _m.START_FAILURES_MAX)


def start_retries_max(path=None):
    """#2281 row 13: the per-Task start retry limit."""
    policy = _m.load_policy(path)
    return policy.get('start_retries_max',
                      _m.START_RETRIES_MAX)


def committed_result_carries_max(path=None):
    """#2281 row 14: the committed-result carries per Developer assignment."""
    policy = _m.load_policy(path)
    return policy.get('committed_result_carries_max',
                      _m.COMMITTED_RESULT_CARRIES_MAX)


def ai_debug_excerpt_max_chars(path=None):
    """#2281 row 19: the AI Debug excerpt size limit, in characters."""
    policy = _m.load_policy(path)
    return policy.get('ai_debug_excerpt_max_chars',
                      _m.AI_DEBUG_EXCERPT_MAX_CHARS)


def gw_agent_max_turns(path=None):
    """#2537: the per-Task gw-agent turn cap."""
    replacement = _replacement('gw_agent_max_turns', gw_agent_max_turns, path)
    if replacement is not _NOT_REPLACED:
        return replacement
    policy = _m.load_policy(path)
    return policy.get('gw_agent_max_turns', _m.GW_AGENT_MAX_TURNS)


def route_failure_pause_after(path=None):
    """#2622: the consecutive route failures after which a Developer route pauses."""
    policy = _m.load_policy(path)
    return policy.get('route_failure_pause_after', _m.ROUTE_FAILURE_PAUSE_AFTER)


def mac_ci_label_no_run_wait_seconds(path=None):
    """#3280: the seconds a mac-ci labelled PR waits for its Mac CI run."""
    policy = _m.load_policy(path)
    return policy.get('mac_ci_label_no_run_wait_seconds',
                      _m.MAC_CI_LABEL_NO_RUN_WAIT_SECONDS)


def local_test_timeout_seconds(path=None, default=_m.LOCAL_TEST_TIMEOUT_SECONDS):
    """#2281 row 10: the per-module local test timeout, in seconds."""
    policy = _m.load_policy(path)
    return policy.get('local_test_timeout_seconds', default)


def remote_test_module_timeout_seconds(
        path=None, default=_m.REMOTE_TEST_MODULE_TIMEOUT_SECONDS):
    """#2281 row 9: the per-module EC2 remote test timeout, in seconds."""
    policy = _m.load_policy(path)
    return policy.get('remote_test_module_timeout_seconds', default)


def remote_test_total_timeout_seconds(
        path=None, default=_m.REMOTE_TEST_TOTAL_TIMEOUT_SECONDS):
    """#2281 row 9: the whole EC2 remote test run timeout, in seconds."""
    policy = _m.load_policy(path)
    return policy.get('remote_test_total_timeout_seconds', default)


def reviewer_excerpt_max_chars(path=None, default=_m.REVIEWER_EXCERPT_MAX_CHARS):
    """#2281 row 19: the reviewer excerpt size limit, in characters."""
    policy = _m.load_policy(path)
    return policy.get('reviewer_excerpt_max_chars', default)


def ci_excerpt_max_lines(path=None, default=_m.CI_EXCERPT_MAX_LINES):
    """#2281 row 19: the CI excerpt size limit, in lines."""
    policy = _m.load_policy(path)
    return policy.get('ci_excerpt_max_lines', default)


def monitor_ec2_busy_window_seconds(
        path=None, default=_m.MONITOR_EC2_BUSY_WINDOW_SECONDS):
    """#2281 row 20: the EC2 busy window, in seconds (not a stuck threshold)."""
    policy = _m.load_policy(path)
    return policy.get('monitor_ec2_busy_window_seconds', default)
