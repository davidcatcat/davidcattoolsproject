"""#2281 L0b: policy.json keys for limit-table rows 2, 10, 12, 13, 14, 15, 16 and 18.

A1: the repository policy.json has one key per limit at the value recorded in
    the #2281 limit table, and load_policy accepts them. Row 18 is omitted
    from the repository policy.json; its keys are optional, and load_policy
    accepts a policy that sets one to a positive whole number.
A2: a present key of the wrong type, zero or negative refuses POLICY_INVALID;
    nothing falls back silently.
A3: an absent key keeps the caller default; the row 18 defaults (the Developer
    assignment wait and the assignment expiry) equal
    developer_assignment_inbox.DEFAULT_WAIT_SECONDS and
    DEFAULT_EXPIRY_SECONDS at their point of use; existing keys and
    repair_policy behaviour are unchanged.
"""

import json
import os
import tempfile
import unittest

from llmtool import repair_policy as rp
from llmtool.errors import LLMToolError

# The repository limits before #2281 L0b (#2367 values).
BASE = {'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 1,
        'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
        'test_fail_max': 5, 'review_fail_max': 6,
        'waiting_notify_after_hours': 24}
# #2281 limit table: row 2 (2000 lines), row 15 (6 members, 100 files per PR),
# row 16 (5 PRs). Config home policy.json for all three.
LIMITS = {'spec_preflight_large_file_lines': 2000, 'merge_train_members_max': 6,
          'merge_train_files_per_pr_max': 100, 'revert_scope_prs_max': 5}
# #2281 L7: row 17 (D6 writer lease, 24 hours) joins the same optional positive
# keys; its own behaviour is pinned in test_policy_d6_lease_2281.
LATER_LIMITS = {'d6_writer_lease_hours': 24}
# #2281 row 18 (basis #819): Developer assignment wait in seconds.
ROW18_KEY = 'developer_assignment_wait_seconds'
# #2281 row 18 (basis #819): Developer assignment expiry in seconds (how long
# an assignment stays valid); a further limit of the same row.
EXPIRY_ROW18_KEY = 'developer_assignment_expiry_seconds'
# #2281 row 12 (basis #131, #165): Claude review envelope size limit in bytes.
# Row 12 is omitted from the repository policy.json, like row 18.
ROW12_KEY = 'claude_review_envelope_limit_bytes'
# #2281 row 12, first part (basis #131, #165): review packet size limit in
# bytes; the row 12 limit at its point of use
# (llmtool.task_review.PACKET_LIMIT). Row 12's packet key, like the envelope
# key, is omitted from the repository policy.json.
PACKET_ROW12_KEY = 'review_packet_limit_bytes'
# #2281 row 12 (basis #131, #165): review source size limit in bytes; the
# row 12 limit at its point of use (llmtool.task_review.SOURCE_LIMIT).
# Like the packet key and the envelope key, it is omitted from the
# repository policy.json.
SOURCE_ROW12_KEY = 'review_source_limit_bytes'
# #2281 row 13 (first part, basis #2188): the per-Task start-failure limit;
# the row 13 limit at its point of use (llmtool.task_store.MAX_START_FAILURES).
# Like the row 12 and row 18 keys, it is omitted from the repository
# policy.json.
ROW13_KEY = 'start_failures_max'
# #2281 row 13 (second part, basis #2188): the per-Task start retry limit;
# the row 13 limit at its point of use
# (llmtool.worker_dispatch.MAX_START_RETRIES_PER_TASK). Like the row 12 and
# row 18 keys and the start-failure key, it is omitted from the repository
# policy.json.
ROW13_RETRY_KEY = 'start_retries_max'
# #2281 row 14 (basis #1148): the committed-result carries per Developer
# assignment; the row 14 limit at its point of use
# (llmtool.worker_dispatch.MAX_COMMITTED_CARRIES). Like the row 12 and
# row 13 keys, it is omitted from the repository policy.json.
ROW14_KEY = 'committed_result_carries_max'
# #2281 row 19 (second part, basis #2188 and #1502 D11): the AI Debug excerpt
# size limit in characters; omitted from the repository policy.json like the
# row 12, 13 and 14 keys.
ROW19_KEY = 'ai_debug_excerpt_max_chars'
# #2537: the per-Task gw-agent turn cap; omitted from the repository
# policy.json (default repair_policy.GW_AGENT_MAX_TURNS).
TURN_CAP_KEY = 'gw_agent_max_turns'
# #2622 (Owner decision relayed in the issue): consecutive route failures after
# which a Developer route pauses; set in the repository policy.json.
ROUTE_FAILURE_KEY = 'route_failure_pause_after'
# #3280: the skipped-Mac labeller wait in seconds; set in the repository
# policy.json and kept in repair_policy.OPTIONAL_WAIT_POLICY_KEYS.
MAC_LABEL_WAIT_KEY = 'mac_ci_label_no_run_wait_seconds'
# #289: optional formal Reviewer preference order; set in the repository
# policy.json to Codex Reviewer then Claude Reviewer.
FORMAL_REVIEWER_ORDER_KEY = 'formal_reviewer_order'
FORMAL_REVIEWER_ORDER = ['codex-reviewer', 'claude-reviewer']
# #2281 row 10 (basis #1703): the per-module timeout of the task complete
# local test run; omitted from the repository policy.json (default
# repair_policy.LOCAL_TEST_TIMEOUT_SECONDS and task_completion._TEST_TIMEOUT).
ROW10_KEY = 'local_test_timeout_seconds'


class PolicyLimitKeysTests(unittest.TestCase):
    def _write(self, value):
        handle, path = tempfile.mkstemp(suffix='.json')
        with os.fdopen(handle, 'w') as stream:
            stream.write(value if type(value) is str else json.dumps(value))
        self.addCleanup(os.unlink, path)
        return path

    def _refuses(self, value):
        with self.assertRaises(LLMToolError) as caught:
            rp.load_policy(self._write(value))
        self.assertEqual(str(caught.exception), 'POLICY_INVALID')

    # A1
    def test_keys_are_the_optional_positive_keys(self):
        self.assertEqual(set(rp.OPTIONAL_POSITIVE_POLICY_KEYS),
                         {*LIMITS, *LATER_LIMITS, ROW18_KEY, EXPIRY_ROW18_KEY,
                          PACKET_ROW12_KEY, SOURCE_ROW12_KEY, ROW12_KEY,
                          ROW13_KEY, ROW13_RETRY_KEY, ROW14_KEY, ROW19_KEY,
                          TURN_CAP_KEY, ROUTE_FAILURE_KEY, ROW10_KEY,
                          # #2281 rows 9, 19 and 20.
                          'remote_test_module_timeout_seconds',
                          'remote_test_total_timeout_seconds',
                          'reviewer_excerpt_max_chars', 'ci_excerpt_max_lines',
                          'monitor_ec2_busy_window_seconds'})
        # Optional: none of them is required by the loader.
        self.assertFalse(set(LIMITS) & set(rp.POLICY_KEYS))
        self.assertFalse(set(LIMITS) & set(rp.OPTIONAL_POLICY_LIMITS))
        for key in (ROW18_KEY, EXPIRY_ROW18_KEY):
            with self.subTest(key=key):
                self.assertNotIn(key, rp.POLICY_KEYS)
                self.assertNotIn(key, rp.OPTIONAL_POLICY_LIMITS)

    def test_repository_policy_has_each_limit_at_its_table_value(self):
        policy = rp.load_policy()
        for key, value in LIMITS.items():
            with self.subTest(key=key):
                self.assertIs(type(policy[key]), int)
                self.assertEqual(policy[key], value)
        # #2622 (Owner decision relayed in the issue): the route-failure pause
        # count is recorded in the repository policy.json.
        self.assertEqual(policy[ROUTE_FAILURE_KEY], 3)
        # #289: the repository policy sets the formal Reviewer preference order.
        self.assertEqual(policy[FORMAL_REVIEWER_ORDER_KEY], FORMAL_REVIEWER_ORDER)
        # Row 18 is not in the repository policy.json; the repository file is
        # still accepted because the keys are optional.
        for key in (ROW18_KEY, EXPIRY_ROW18_KEY, PACKET_ROW12_KEY,
                    SOURCE_ROW12_KEY, ROW12_KEY, ROW13_KEY, ROW13_RETRY_KEY,
                    ROW14_KEY):
            with self.subTest(key=key):
                self.assertNotIn(key, policy)

    def test_loader_accepts_the_keys(self):
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **LIMITS))), dict(BASE, **LIMITS))
        for key in LIMITS:
            with self.subTest(key=key):
                self.assertEqual(rp.load_policy(self._write(dict(BASE, **{key: 1})))[key], 1)
        # Row 18 is optional: a policy setting it to a positive whole number is
        # accepted, as is one omitting it.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{ROW18_KEY: 540}))),
            dict(BASE, **{ROW18_KEY: 540}))
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **{ROW18_KEY: 1}))),
                         dict(BASE, **{ROW18_KEY: 1}))
        # The expiry is a further limit of the same row 18.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{EXPIRY_ROW18_KEY: 600}))),
            dict(BASE, **{EXPIRY_ROW18_KEY: 600}))
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{EXPIRY_ROW18_KEY: 1}))),
            dict(BASE, **{EXPIRY_ROW18_KEY: 1}))
        # Row 12 (first part, the review packet) is optional: a policy setting
        # it to a positive whole number is accepted, as is one omitting it.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{PACKET_ROW12_KEY: 256 * 1024}))),
            dict(BASE, **{PACKET_ROW12_KEY: 256 * 1024}))
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **{PACKET_ROW12_KEY: 1}))),
                         dict(BASE, **{PACKET_ROW12_KEY: 1}))
        # Row 12 (the Claude review envelope) is optional: a policy setting it
        # to a positive whole number is accepted, as is one omitting it.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{ROW12_KEY: 128 * 1024}))),
            dict(BASE, **{ROW12_KEY: 128 * 1024}))
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **{ROW12_KEY: 1}))),
                         dict(BASE, **{ROW12_KEY: 1}))
        # Row 12 (the review source) is optional: a policy setting it to a
        # positive whole number is accepted, as is one omitting it.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{SOURCE_ROW12_KEY: 128 * 1024}))),
            dict(BASE, **{SOURCE_ROW12_KEY: 128 * 1024}))
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **{SOURCE_ROW12_KEY: 1}))),
                         dict(BASE, **{SOURCE_ROW12_KEY: 1}))
        # Row 13 (first part, the per-Task start-failure limit) is optional:
        # a policy setting it to a positive whole number is accepted, as is
        # one omitting it.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{ROW13_KEY: 2}))),
            dict(BASE, **{ROW13_KEY: 2}))
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **{ROW13_KEY: 1}))),
                         dict(BASE, **{ROW13_KEY: 1}))
        # Row 13 (second part, the per-Task start retry limit) is optional:
        # a policy setting it to a positive whole number is accepted, as is
        # one omitting it.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{ROW13_RETRY_KEY: 2}))),
            dict(BASE, **{ROW13_RETRY_KEY: 2}))
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **{ROW13_RETRY_KEY: 1}))),
                         dict(BASE, **{ROW13_RETRY_KEY: 1}))
        # Row 14 (the committed-result carries per Developer assignment) is
        # optional: a policy setting it to a positive whole number is
        # accepted, as is one omitting it.
        self.assertEqual(
            rp.load_policy(self._write(dict(BASE, **{ROW14_KEY: 3}))),
            dict(BASE, **{ROW14_KEY: 3}))
        self.assertEqual(rp.load_policy(self._write(dict(BASE, **{ROW14_KEY: 1}))),
                         dict(BASE, **{ROW14_KEY: 1}))

    def test_no_upper_validation_bound(self):
        for key in (*LIMITS, ROW18_KEY, EXPIRY_ROW18_KEY, PACKET_ROW12_KEY,
                    SOURCE_ROW12_KEY, ROW12_KEY, ROW13_KEY, ROW13_RETRY_KEY,
                    ROW14_KEY, ROUTE_FAILURE_KEY):
            for value in (1001, 10 ** 9):
                with self.subTest(key=key, value=value):
                    self.assertEqual(
                        rp.load_policy(self._write(dict(BASE, **{key: value})))[key], value)

    # A2
    def test_invalid_value_refuses_policy_invalid(self):
        for key in (*LIMITS, ROW18_KEY, EXPIRY_ROW18_KEY, PACKET_ROW12_KEY,
                    SOURCE_ROW12_KEY, ROW12_KEY, ROW13_KEY, ROW13_RETRY_KEY,
                    ROW14_KEY, ROUTE_FAILURE_KEY):
            for value in (0, -1, -2000, '5', True, False, 2.5, None, [5], {'value': 5}):
                with self.subTest(key=key, value=value):
                    self._refuses({**BASE, **LIMITS, key: value})

    def test_invalid_value_gives_no_fallback_through_repair_attempts_max(self):
        # A policy refused for a bad new key admits no repair (fail closed),
        # exactly like any other invalid policy; it is never read partially.
        path = self._write(dict(BASE, merge_train_members_max=0))
        self.assertEqual(rp.repair_attempts_max(path), 0)

    # A3
    def test_absent_keys_keep_the_caller_default(self):
        policy = rp.load_policy(self._write(BASE))
        self.assertEqual(policy, BASE)
        for key in LIMITS:
            with self.subTest(key=key):
                self.assertNotIn(key, policy)
                self.assertEqual(policy.get(key, 'caller-default'), 'caller-default')
        # One key present, the others absent.
        partial = rp.load_policy(self._write(dict(BASE, revert_scope_prs_max=7)))
        self.assertEqual(partial['revert_scope_prs_max'], 7)
        self.assertNotIn('merge_train_members_max', partial)
        self.assertNotIn(ROW18_KEY, partial)
        self.assertNotIn(EXPIRY_ROW18_KEY, partial)
        self.assertNotIn(PACKET_ROW12_KEY, partial)
        self.assertNotIn(SOURCE_ROW12_KEY, partial)
        self.assertNotIn(ROW12_KEY, partial)
        self.assertNotIn(ROW13_KEY, partial)
        self.assertNotIn(ROW13_RETRY_KEY, partial)
        self.assertNotIn(ROW14_KEY, partial)

    def test_absent_row18_key_keeps_the_current_hard_coded_wait(self):
        # The row 18 default equals the Developer assignment wait at its
        # point of use, so callers wired later see the unchanged value.
        from llmtool.developer_assignment_inbox import DEFAULT_WAIT_SECONDS
        self.assertEqual(rp.DEVELOPER_ASSIGNMENT_WAIT_SECONDS, DEFAULT_WAIT_SECONDS)
        self.assertEqual(rp.assignment_wait_seconds(self._write(BASE)),
                         DEFAULT_WAIT_SECONDS)
        # The repository policy.json omits the key: the reported value is the
        # caller default.
        self.assertEqual(rp.assignment_wait_seconds(), DEFAULT_WAIT_SECONDS)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.assignment_wait_seconds(self._write(dict(BASE, **{ROW18_KEY: 600}))),
            600)

    def test_absent_row18_key_keeps_the_current_hard_coded_expiry(self):
        # The expiry default equals the Developer assignment expiry at its
        # point of use, so callers wired later see the unchanged value.
        from llmtool.developer_assignment_inbox import (
            DEFAULT_EXPIRY_SECONDS, DEFAULT_WAIT_SECONDS)
        self.assertEqual(rp.DEVELOPER_ASSIGNMENT_EXPIRY_SECONDS, DEFAULT_EXPIRY_SECONDS)
        # The expiry bound in the inbox (ASSIGNMENT_EXPIRY_MAX_SECONDS) is a
        # separate maximum and is untouched by the policy key.
        self.assertEqual(rp.assignment_expiry_seconds(self._write(BASE)),
                         DEFAULT_EXPIRY_SECONDS)
        # The repository policy.json omits the key: the reported value is the
        # caller default.
        self.assertEqual(rp.assignment_expiry_seconds(), DEFAULT_EXPIRY_SECONDS)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.assignment_expiry_seconds(self._write(dict(BASE, **{EXPIRY_ROW18_KEY: 900}))),
            900)
        # The assignment wait piece from PR #2478 is unchanged.
        self.assertEqual(rp.DEVELOPER_ASSIGNMENT_WAIT_SECONDS, DEFAULT_WAIT_SECONDS)
        self.assertEqual(rp.assignment_wait_seconds(self._write(BASE)),
                         DEFAULT_WAIT_SECONDS)
        self.assertEqual(rp.assignment_wait_seconds(), DEFAULT_WAIT_SECONDS)

    def test_absent_row12_key_keeps_the_current_hard_coded_envelope_limit(self):
        # The row 12 default equals the Claude review envelope limit at its
        # point of use, so callers wired later see the unchanged value.
        from llmtool.providers.claude_cli import REVIEW_ENVELOPE_LIMIT
        self.assertEqual(rp.CLAUDE_REVIEW_ENVELOPE_LIMIT_BYTES, REVIEW_ENVELOPE_LIMIT)
        self.assertEqual(rp.claude_review_envelope_limit_bytes(self._write(BASE)),
                         REVIEW_ENVELOPE_LIMIT)
        # The repository policy.json omits the key: the reported value is the
        # caller default.
        self.assertEqual(rp.claude_review_envelope_limit_bytes(),
                         REVIEW_ENVELOPE_LIMIT)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.claude_review_envelope_limit_bytes(
                self._write(dict(BASE, **{ROW12_KEY: 900}))),
            900)

    def test_absent_row12_key_keeps_the_current_hard_coded_packet_limit(self):
        # The row 12 (first part) default equals the review packet limit at
        # its point of use, so callers wired later see the unchanged value.
        from llmtool.task_review import PACKET_LIMIT
        self.assertEqual(rp.REVIEW_PACKET_LIMIT_BYTES, PACKET_LIMIT)
        self.assertEqual(rp.review_packet_limit_bytes(self._write(BASE)),
                         PACKET_LIMIT)
        # The repository policy.json omits the key: the reported value is the
        # caller default.
        self.assertEqual(rp.review_packet_limit_bytes(), PACKET_LIMIT)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.review_packet_limit_bytes(
                self._write(dict(BASE, **{PACKET_ROW12_KEY: 900}))),
            900)

    def test_absent_row12_key_keeps_the_current_hard_coded_source_limit(self):
        # The row 12 default equals the review source size limit at its
        # point of use, so callers wired later see the unchanged value.
        from llmtool.task_review import SOURCE_LIMIT
        self.assertEqual(rp.REVIEW_SOURCE_LIMIT_BYTES, SOURCE_LIMIT)
        self.assertEqual(rp.review_source_limit_bytes(self._write(BASE)),
                         SOURCE_LIMIT)
        # The repository policy.json omits the key: the reported value is the
        # caller default.
        self.assertEqual(rp.review_source_limit_bytes(), SOURCE_LIMIT)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.review_source_limit_bytes(
                self._write(dict(BASE, **{SOURCE_ROW12_KEY: 900}))),
            900)

    def test_absent_row13_key_keeps_the_current_hard_coded_start_failure_limit(self):
        # The row 13 (first part) default equals the per-Task start-failure
        # limit at its point of use, so callers wired later see the
        # unchanged value.
        from llmtool.task_store import MAX_START_FAILURES
        self.assertEqual(rp.START_FAILURES_MAX, MAX_START_FAILURES)
        self.assertEqual(rp.start_failures_max(self._write(BASE)),
                         MAX_START_FAILURES)
        # The repository policy.json omits the key: the reported value is
        # the caller default.
        self.assertEqual(rp.start_failures_max(), MAX_START_FAILURES)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.start_failures_max(
                self._write(dict(BASE, **{ROW13_KEY: 3}))),
            3)

    def test_absent_row13_retry_key_keeps_the_current_hard_coded_start_retry_limit(self):
        # The row 13 (second part) default equals the per-Task start retry
        # limit at its point of use, so callers wired later see the
        # unchanged value.
        from llmtool.worker_dispatch import MAX_START_RETRIES_PER_TASK
        self.assertEqual(rp.START_RETRIES_MAX, MAX_START_RETRIES_PER_TASK)
        self.assertEqual(rp.start_retries_max(self._write(BASE)),
                         MAX_START_RETRIES_PER_TASK)
        # The repository policy.json omits the key: the reported value is
        # the caller default.
        self.assertEqual(rp.start_retries_max(), MAX_START_RETRIES_PER_TASK)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.start_retries_max(
                self._write(dict(BASE, **{ROW13_RETRY_KEY: 3}))),
            3)

    def test_absent_row14_key_keeps_the_current_hard_coded_carry_limit(self):
        # The row 14 default equals the committed-result carry limit at its
        # point of use, so callers wired later see the unchanged value.
        from llmtool.worker_dispatch import MAX_COMMITTED_CARRIES
        self.assertEqual(rp.COMMITTED_RESULT_CARRIES_MAX, MAX_COMMITTED_CARRIES)
        self.assertEqual(rp.committed_result_carries_max(self._write(BASE)),
                         MAX_COMMITTED_CARRIES)
        # The repository policy.json omits the key: the reported value is the
        # caller default.
        self.assertEqual(rp.committed_result_carries_max(), MAX_COMMITTED_CARRIES)
        # A policy setting the key wins over the default.
        self.assertEqual(
            rp.committed_result_carries_max(
                self._write(dict(BASE, **{ROW14_KEY: 3}))),
            3)

    def test_existing_keys_and_behaviour_are_unchanged(self):
        self.assertEqual(rp.POLICY_KEYS, (
            'repair_max', 'parent_debug_max', 'group_debug_max', 'child_max',
            'replan_max', 'test_fail_max', 'review_fail_max', 'waiting_notify_after_hours'))
        self.assertEqual(rp.OPTIONAL_POLICY_LIMITS, {'timeout_continuation_max': (0, 3)})
        policy = rp.load_policy()
        self.assertEqual({key: policy[key] for key in BASE}, dict(BASE, parent_debug_max=3))
        self.assertEqual(policy['timeout_continuation_max'], 1)
        # Row 12 (and row 18) are omitted from the repository policy.json;
        # #2622 adds route_failure_pause_after at its Owner value, 3.
        # #3280 adds mac_ci_label_no_run_wait_seconds, 1800.
        self.assertEqual(set(policy), {*BASE, 'timeout_continuation_max', *LIMITS,
                                       *LATER_LIMITS, ROUTE_FAILURE_KEY,
                                       MAC_LABEL_WAIT_KEY,
                                       FORMAL_REVIEWER_ORDER_KEY,
                                       # #4052: the EC2 run limits.
                                       'remote_test_module_timeout_seconds',
                                       'remote_test_total_timeout_seconds',
                                       'remote_test_call_margin_seconds',
                                       'remote_test_work_reserve_seconds',
                                       # #1019: the author route to Reviewer map.
                                       'formal_reviewer_by_author_route'})
        self.assertEqual(policy[ROUTE_FAILURE_KEY], 3)
        self.assertEqual(policy[MAC_LABEL_WAIT_KEY], 1800)
        self.assertEqual(policy[FORMAL_REVIEWER_ORDER_KEY], FORMAL_REVIEWER_ORDER)
        self.assertNotIn(PACKET_ROW12_KEY, policy)
        self.assertNotIn(SOURCE_ROW12_KEY, policy)
        self.assertNotIn(ROW12_KEY, policy)
        self.assertNotIn(ROW13_KEY, policy)
        self.assertNotIn(ROW13_RETRY_KEY, policy)
        self.assertNotIn(ROW14_KEY, policy)
        for key, value in LATER_LIMITS.items():
            with self.subTest(key=key):
                self.assertEqual(policy[key], value)
        self.assertEqual(rp.repair_attempts_max(), 5)
        # The existing refusals still hold with the new keys present.
        for bad in (dict(BASE, repair_max=-1), dict(BASE, timeout_continuation_max=4),
                    dict(BASE, extra=1), dict(BASE, schema_version=2),
                    {key: value for key, value in BASE.items() if key != 'repair_max'}):
            with self.subTest(bad=str(bad)[:60]):
                self._refuses(dict(bad, **LIMITS))
        # The decision functions read only their own keys.
        with_limits = dict(BASE, **LIMITS)
        for policy in (BASE, with_limits):
            with self.subTest(limits=policy is with_limits):
                self.assertEqual(rp.review_action(kind='root', fail_count=1, policy=policy),
                                 'REPAIR')
                self.assertEqual(rp.admit_repair(repair_count=5, rca_confirmed=True,
                                                 policy=policy), 'REPAIR_LIMIT_REACHED')
                self.assertEqual(rp.test_failure_action(test_fail_count=4, policy=policy),
                                 'REPAIR')
                self.assertEqual(rp.admit_split(kind='root', child_count=0, new_children=3,
                                                policy=policy), None)


if __name__ == '__main__':
    unittest.main()
