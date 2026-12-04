"""#1502 WP-D: limits for review repair, AI Debug, split, REPLAN and test failures.

#2281 row 18 limits (basis #819): Developer assignment wait and expiry.

The numbers live only in tools/llmtool/policy.json (spec section 5); no caller
overrides them. The functions here are pure: callers pass counts derived from
their own Task records. A count that cannot be derived is UNKNOWN, and UNKNOWN
counts as used up (spec section 7).

#2367 (Owner 2026-11-19): a work item has repair_max effective review repairs
and test_fail_max effective EC2/CI test repairs (5 each). The fourth review
repair is the first to require a confirmed RCA. review_fail_max is the FAIL
after the last repair (repair_max + 1), where the Task escalates by its kind.
ROOT, CHILD, REPLAN and continued Tasks share one Debug budget.
Every other module takes these numbers from here (repair_attempts_max for the
stored claim and run budget bounds); none keeps its own copy.

#2793: this module keeps the policy key schema and the default limit values,
and still exposes every public and private name it exposed before the split.
The loader and some limit getters now live in repair_policy_limits; the lineage
decisions and the remaining resource getters live in repair_policy_lineage.
"""

import json
import os
import sysconfig
from pathlib import Path

from .errors import LLMToolError

POLICY_KEYS = ('repair_max', 'parent_debug_max', 'group_debug_max', 'child_max',
               'replan_max', 'test_fail_max', 'review_fail_max',
               'waiting_notify_after_hours')
# #289: the optional formal Reviewer preference order. Every entry is one known
# formal Reviewer key, the list is non-empty, and no key repeats.
# #1019: agy-reviewer is a known key, so a later Owner decision may order it;
# this file's policy.json keeps its current order unchanged.
FORMAL_REVIEWER_KEYS = ('claude-reviewer', 'codex-reviewer', 'agy-reviewer')
# #1019 (Owner decision, comment 7289909251): the optional
# formal_reviewer_by_author_route key maps a Developer route to the formal
# Reviewer tried first for its Tasks. Both sides are closed lists. Only the
# claude and codex routes name one model family, so only their same-family
# pairs can be refused here; selection checks the actual author family of every
# route again (llmtool.review_dispatch._select_reviewer).
AUTHOR_ROUTE_NAMES = ('claude', 'codex', 'agy', 'opencode', 'company-gw', 'gw-agent')
SAME_FAMILY_ROUTE_REVIEWERS = frozenset((
    ('claude', 'claude-reviewer'), ('claude', 'agy-reviewer'),
    ('codex', 'codex-reviewer')))
# #1815 T3: optional limits as key -> (min, max); an absent key keeps its caller default.
OPTIONAL_POLICY_LIMITS = {'timeout_continuation_max': (0, 3)}
# #2281 L0b: optional AI-set limits from the #2281 limit table, each a positive
# integer (>= 1) with no upper validation bound. An absent key keeps its caller
# default; a present key of the wrong type, zero or negative refuses
# POLICY_INVALID. Callers are wired in later pieces.
#   row 2:  spec_preflight_large_file_lines (gw-agent edit large-file threshold)
#   row 10: local_test_timeout_seconds (#2281 row 10, basis #1703: the
#           per-module timeout of the task complete local test run, in seconds;
#           caller default llmtool.task_completion._TEST_TIMEOUT, and the
#           whole-run bound stays three times this value)
#   row 15: merge_train_members_max, merge_train_files_per_pr_max
#   row 16: revert_scope_prs_max
#   row 17: d6_writer_lease_hours (#2281 L7: D6 writer lease length in hours,
#           read by scripts/d6_worktree_lifecycle.py, which has no default)
#   row 12: review_packet_limit_bytes (#2281 row 12, first part, basis #131
#           and #165: review packet size limit in bytes; caller default
#           llmtool.task_review.PACKET_LIMIT)
#   row 12: review_source_limit_bytes (#2281 row 12, basis #131 and
#           #165: review source size limit in bytes; caller default
#           llmtool.task_review.SOURCE_LIMIT)
#   row 12: claude_review_envelope_limit_bytes (#2281 row 12, basis #131 and
#           #165: Claude review envelope size limit in bytes; caller default
#           llmtool.providers.claude_cli.REVIEW_ENVELOPE_LIMIT)
#   row 13: start_failures_max (#2281 row 13, first part, basis #2188: the
#           per-Task start-failure limit; caller default
#           llmtool.task_store.MAX_START_FAILURES)
#   row 13: start_retries_max (#2281 row 13, second part, basis #2188: the
#           per-Task start retry limit; caller default
#           llmtool.worker_dispatch.MAX_START_RETRIES_PER_TASK)
#   row 14: committed_result_carries_max (#2281 row 14, basis #1148: the
#           committed-result carries per Developer assignment; caller default
#           llmtool.worker_dispatch.MAX_COMMITTED_CARRIES)
#   row 18: developer_assignment_wait_seconds (#819: Developer assignment wait;
#           caller default llmtool.developer_assignment_inbox.DEFAULT_WAIT_SECONDS)
#           and developer_assignment_expiry_seconds (#819: Developer
#           assignment expiry, how long an assignment stays valid; caller
#           default llmtool.developer_assignment_inbox.DEFAULT_EXPIRY_SECONDS)
#   row 19: ai_debug_excerpt_max_chars (#2281 row 19, second part, basis #2188
#           and #1502 D11: the AI Debug excerpt size limit in characters;
#           caller default llmtool.start_failure.HIGH_DEBUG_EXCERPT_MAX_CHARS)
#   row 9:  remote_test_module_timeout_seconds (the per-module EC2 remote test
#           timeout in seconds; caller default REMOTE_TEST_MODULE_TIMEOUT_SECONDS)
#           and remote_test_total_timeout_seconds (the whole remote test run in
#           seconds; caller default REMOTE_TEST_TOTAL_TIMEOUT_SECONDS)
#   row 19: reviewer_excerpt_max_chars (the reviewer excerpt size limit in
#           characters; caller default REVIEWER_EXCERPT_MAX_CHARS) and
#           ci_excerpt_max_lines (the CI excerpt size limit in lines; caller
#           default CI_EXCERPT_MAX_LINES)
#   row 20: monitor_ec2_busy_window_seconds (the EC2 busy window in seconds,
#           not a stuck threshold; caller default MONITOR_EC2_BUSY_WINDOW_SECONDS)
#   #2537:  gw_agent_max_turns (the per-Task gw-agent turn cap; caller default
#           GW_AGENT_MAX_TURNS below)
#   #2622 (Owner decision relayed in the issue): route_failure_pause_after (the
#           number of consecutive route failures after which a Developer route
#           pauses; the Owner decision is 3, set in policy.json; caller default
#           ROUTE_FAILURE_PAUSE_AFTER below)
OPTIONAL_POSITIVE_POLICY_KEYS = ('spec_preflight_large_file_lines', 'merge_train_members_max',
                                 'merge_train_files_per_pr_max', 'revert_scope_prs_max',
                                 'd6_writer_lease_hours', 'developer_assignment_wait_seconds',
                                 'developer_assignment_expiry_seconds',
                                 'review_packet_limit_bytes',
                                 'claude_review_envelope_limit_bytes',
                                 'review_source_limit_bytes', 'start_failures_max',
                                 'start_retries_max', 'committed_result_carries_max',
                                 'ai_debug_excerpt_max_chars', 'gw_agent_max_turns',
                                 'route_failure_pause_after',
                                 'local_test_timeout_seconds',
                                 # #2281 rows 9, 19 and 20: remote test timeouts,
                                 # reviewer/CI excerpt bounds and the EC2 busy
                                 # window; the same optional positive-integer
                                 # rule as every key above.
                                 'remote_test_module_timeout_seconds',
                                 'remote_test_total_timeout_seconds',
                                 'reviewer_excerpt_max_chars', 'ci_excerpt_max_lines',
                                 'monitor_ec2_busy_window_seconds')
# #3280: the optional wait keys of the skipped-Mac labeller. Same type rule as
# OPTIONAL_POSITIVE_POLICY_KEYS (an integer >= 1, no upper bound), kept in its
# own tuple so the existing key-set locks of that tuple stay as they are.
#   mac_ci_label_no_run_wait_seconds: how long a PR that already carries the
#           mac-ci label may wait for its Mac CI run before advance stops
#           with MAC_CI_LABEL_NO_RUN; caller default
#           MAC_CI_LABEL_NO_RUN_WAIT_SECONDS below
OPTIONAL_WAIT_POLICY_KEYS = ('mac_ci_label_no_run_wait_seconds',)
# #3364 goal 3 (first half): the optional disk threshold. Same type rule as
# OPTIONAL_POSITIVE_POLICY_KEYS (an integer >= 1, no upper bound), kept in its
# own tuple so the existing key-set locks of that tuple stay as they are.
#   disk_cleanup_used_percent: the disk used-percent above which cleanup is due;
#           an absent key means no threshold, so cleanup is never due by disk use
OPTIONAL_DISK_POLICY_KEYS = ('disk_cleanup_used_percent',)
# #3280: how long (seconds) after the latest mac-ci labeled event a head with no
# Mac CI run created at or after it keeps waiting. The key above is optional; a
# policy that omits it keeps this value, and tools/llmtool/policy.json records it.
MAC_CI_LABEL_NO_RUN_WAIT_SECONDS = 1800
# #2281 row 18 (basis #819): Developer assignment wait. The key above is
# optional; a policy that omits it keeps the caller default, the hard-coded
# wait at its point of use (llmtool.developer_assignment_inbox).
DEVELOPER_ASSIGNMENT_WAIT_SECONDS = 540
# #2281 row 18 (basis #819): Developer assignment expiry. The key above is
# optional; a policy that omits it keeps the caller default, the hard-coded
# expiry at its point of use (llmtool.developer_assignment_inbox).
DEVELOPER_ASSIGNMENT_EXPIRY_SECONDS = 600
# #2281 row 12 (first part, basis #131, #165): review packet size limit in
# bytes. The key above is optional; a policy that omits it keeps the caller
# default, the hard-coded limit at its point of use (llmtool.task_review,
# PACKET_LIMIT).
REVIEW_PACKET_LIMIT_BYTES = 256 * 1024
# #2281 row 12 (basis #131, #165): Claude review envelope size limit in bytes.
# The key above is optional; a policy that omits it keeps the caller default,
# the hard-coded limit at its point of use
# (llmtool.providers.claude_cli.REVIEW_ENVELOPE_LIMIT).
CLAUDE_REVIEW_ENVELOPE_LIMIT_BYTES = 128 * 1024
# #2281 row 12 (basis #131, #165): review source size limit in bytes.
# The key above is optional; a policy that omits it keeps the caller
# default, the hard-coded limit at its point of use (llmtool.task_review,
# SOURCE_LIMIT).
REVIEW_SOURCE_LIMIT_BYTES = 128 * 1024
# #2281 row 13 (first part, basis #2188): the per-Task start-failure limit.
# The key above is optional; a policy that omits it keeps the caller
# default, the hard-coded limit at its point of use (llmtool.task_store,
# MAX_START_FAILURES).
START_FAILURES_MAX = 2
# #2281 row 13 (second part, basis #2188): the per-Task start retry limit.
# The key above is optional; a policy that omits it keeps the caller
# default, the hard-coded limit at its point of use
# (llmtool.worker_dispatch, MAX_START_RETRIES_PER_TASK).
START_RETRIES_MAX = 2
# #2281 row 14 (basis #1148): the committed-result carries per Developer
# assignment. The key above is optional; a policy that omits it keeps the
# caller default, the hard-coded limit at its point of use
# (llmtool.worker_dispatch, MAX_COMMITTED_CARRIES).
COMMITTED_RESULT_CARRIES_MAX = 1
# #2281 row 19 (second part, basis #2188 and #1502 D11): the AI Debug excerpt
# size limit, in characters. The key above is optional; a policy that omits it
# keeps the caller default, the hard-coded limit at its point of use
# (llmtool.start_failure, HIGH_DEBUG_EXCERPT_MAX_CHARS).
AI_DEBUG_EXCERPT_MAX_CHARS = 6000
# #2537: the per-Task gw-agent turn cap. llmtool passes the gateway
# min(route max_turns, this cap), so a looping run ends with the definite
# BUDGET_EXCEEDED / TURN_BUDGET_EXCEEDED result instead of running to the
# wall timeout. Basis (299 local gw-agent session records, 2026-11-22):
# successful single runs used at most 37 turns (recent successes above 16
# turns used 17-37); looping runs reached 137 (#2537) and 274 turns.
# 64 leaves about 1.7x headroom over the largest success and stops a loop at
# under half the smallest one. The key above is optional; a policy that omits
# it keeps this value.
GW_AGENT_MAX_TURNS = 64
# #2622 (Owner decision relayed in the issue): a Developer route pauses after
# this many consecutive route failures. The key above is optional; a policy
# that omits it keeps this value, and tools/llmtool/policy.json records 3.
ROUTE_FAILURE_PAUSE_AFTER = 3
# #2281 row 10 (basis #1703): the per-module timeout of the task complete
# local test run, in seconds. The key above is optional; a policy that omits
# it keeps the caller default, the hard-coded limit at its point of use
# (llmtool.task_completion, _TEST_TIMEOUT).
LOCAL_TEST_TIMEOUT_SECONDS = 600
# #2281 row 9: the per-module EC2 remote test timeout, in seconds. The key above
# is optional; a policy that omits it keeps this value.
REMOTE_TEST_MODULE_TIMEOUT_SECONDS = 180
# #2281 row 9: the whole EC2 remote test run timeout, in seconds. The key above
# is optional; a policy that omits it keeps this value.
REMOTE_TEST_TOTAL_TIMEOUT_SECONDS = 540
# #2281 row 19: the reviewer excerpt size limit, in characters. The key above
# is optional; a policy that omits it keeps this value.
REVIEWER_EXCERPT_MAX_CHARS = 2000
# #2281 row 19: the CI excerpt size limit, in lines. The key above is optional;
# a policy that omits it keeps this value.
CI_EXCERPT_MAX_LINES = 40
# #2281 row 20: the EC2 busy window, in seconds (not a stuck threshold). The key
# above is optional; a policy that omits it keeps this value.
MONITOR_EC2_BUSY_WINDOW_SECONDS = 1800
# #2281 L0a (design rule 3): the bound is a real technical limit, not an
# arbitrary cap. policy.json is untrusted input, so load_policy reads at most
# _MAX_BYTES + 1 bytes in one bounded buffer instead of the whole file. The
# bound must stay above the largest possible valid policy.json (schema_version,
# the POLICY_KEYS and the optional keys as ints: a few hundred bytes), so it
# can never refuse a valid policy; 16 KiB keeps the read buffer bounded while
# leaving room for those keys.
_MAX_BYTES = 16 * 1024

# The loader and some limit getters; the lineage decisions and the remaining
# resource getters.
from .repair_policy_limits import *  # noqa: E402,F401,F403
from .repair_policy_lineage import *  # noqa: E402,F401,F403
