"""#2793: repair_policy module split size, names and replacement behaviour."""

from pathlib import Path
import unittest
from unittest import mock

from llmtool import repair_policy as rp
from llmtool import repair_policy_limits as limits

MODULE_DIR = Path(__file__).resolve().parents[1] / 'llmtool'
MODULE_LIMIT = 16384
SPLIT_MODULES = (
    'repair_policy.py',
    'repair_policy_limits.py',
    'repair_policy_lineage.py',
)

# Every module-level name the old repair_policy offered; imports included.
OLD_NAMES = (
    'json', 'os', 'sysconfig', 'Path', 'LLMToolError',
    'UNKNOWN', 'POLICY_KEYS', 'FORMAL_REVIEWER_KEYS', 'AUTHOR_ROUTE_NAMES',
    'SAME_FAMILY_ROUTE_REVIEWERS', 'OPTIONAL_POLICY_LIMITS',
    'OPTIONAL_POSITIVE_POLICY_KEYS', 'OPTIONAL_WAIT_POLICY_KEYS',
    'OPTIONAL_DISK_POLICY_KEYS', 'MAC_CI_LABEL_NO_RUN_WAIT_SECONDS',
    'DEVELOPER_ASSIGNMENT_WAIT_SECONDS', 'DEVELOPER_ASSIGNMENT_EXPIRY_SECONDS',
    'REVIEW_PACKET_LIMIT_BYTES', 'CLAUDE_REVIEW_ENVELOPE_LIMIT_BYTES',
    'REVIEW_SOURCE_LIMIT_BYTES', 'START_FAILURES_MAX', 'START_RETRIES_MAX',
    'COMMITTED_RESULT_CARRIES_MAX', 'AI_DEBUG_EXCERPT_MAX_CHARS',
    'GW_AGENT_MAX_TURNS', 'ROUTE_FAILURE_PAUSE_AFTER',
    'LOCAL_TEST_TIMEOUT_SECONDS', 'REMOTE_TEST_MODULE_TIMEOUT_SECONDS',
    'REMOTE_TEST_TOTAL_TIMEOUT_SECONDS', 'REVIEWER_EXCERPT_MAX_CHARS',
    'CI_EXCERPT_MAX_LINES', 'MONITOR_EC2_BUSY_WINDOW_SECONDS', '_MAX_BYTES',
    '_refuse', 'policy_path', '_author_route_map_ok', 'load_policy',
    'formal_reviewer_order', 'formal_reviewer_by_author_route',
    'repair_attempts_max', 'assignment_wait_seconds', 'assignment_expiry_seconds',
    'review_packet_limit_bytes', 'claude_review_envelope_limit_bytes',
    'review_source_limit_bytes', 'start_failures_max', 'start_retries_max',
    'committed_result_carries_max', 'ai_debug_excerpt_max_chars',
    'gw_agent_max_turns', 'route_failure_pause_after',
    'mac_ci_label_no_run_wait_seconds', 'disk_cleanup_used_percent',
    'disk_cleanup_due', 'local_test_timeout_seconds',
    'remote_test_module_timeout_seconds', 'remote_test_total_timeout_seconds',
    'reviewer_excerpt_max_chars', 'ci_excerpt_max_lines',
    'monitor_ec2_busy_window_seconds', 'KINDS', '_ESCALATION', '_FAIL_OUTCOMES',
    '_used', 'review_fail_count', 'REVIEW_REPAIRS_WITHOUT_DEBUG', 'review_action',
    'admit_repair', 'admit_debug', 'test_failure_action', 'TERMINAL_STATES',
    'OWNER_NOTICE_STATES', 'WAITING_REASONS', 'admit_split', 'admit_replan',
    'admit_drop', 'owner_notice', 'root_outcome', 'waiting_notice_due',
)

# Names the existing tests replace on the repair_policy module object.
PATCH_NAMES = (
    'load_policy', 'policy_path', 'formal_reviewer_order',
    'formal_reviewer_by_author_route', 'gw_agent_max_turns',
    'claude_review_envelope_limit_bytes',
)


class RepairPolicySplitTests(unittest.TestCase):
    def test_each_split_module_is_at_most_the_limit(self):
        for name in SPLIT_MODULES:
            with self.subTest(module=name):
                path = MODULE_DIR / name
                self.assertTrue(path.is_file())
                self.assertLessEqual(path.stat().st_size, MODULE_LIMIT)

    def test_every_old_module_level_name_is_reachable(self):
        for name in OLD_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(rp, name), name)

    def test_replacement_on_repair_policy_is_seen_in_the_split_module(self):
        sentinel = object()
        for name in PATCH_NAMES:
            with self.subTest(name=name):
                replacement = mock.Mock(return_value=sentinel)
                with mock.patch.object(rp, name, replacement):
                    function = getattr(limits, name)
                    self.assertIs(function(), sentinel)
                self.assertTrue(replacement.called, name)


if __name__ == '__main__':
    unittest.main()
