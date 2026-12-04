"""#2793: the repair_policy split keeps its size bound, names and patch points."""

import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from llmtool import repair_policy
from llmtool import repair_policy_limits
from llmtool import repair_policy_lineage


MODULE_DIR = Path(__file__).resolve().parent.parent / 'llmtool'
MODULE_LIMIT = 16384
SPLIT_MODULES = ('repair_policy.py', 'repair_policy_limits.py',
                 'repair_policy_lineage.py')

# Every name the module offered at module level before the split: its own
# definitions, private helpers and imports.
ORIGINAL_NAMES = (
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
    'repair_attempts_max', 'assignment_wait_seconds',
    'assignment_expiry_seconds', 'review_packet_limit_bytes',
    'claude_review_envelope_limit_bytes', 'review_source_limit_bytes',
    'start_failures_max', 'start_retries_max', 'committed_result_carries_max',
    'ai_debug_excerpt_max_chars', 'gw_agent_max_turns',
    'route_failure_pause_after', 'mac_ci_label_no_run_wait_seconds',
    'disk_cleanup_used_percent', 'disk_cleanup_due',
    'local_test_timeout_seconds', 'remote_test_module_timeout_seconds',
    'remote_test_total_timeout_seconds', 'reviewer_excerpt_max_chars',
    'ci_excerpt_max_lines', 'monitor_ec2_busy_window_seconds',
    'KINDS', '_ESCALATION', '_FAIL_OUTCOMES', '_used', 'review_fail_count',
    'REVIEW_REPAIRS_WITHOUT_DEBUG', 'review_action', 'admit_repair',
    'admit_debug', 'test_failure_action', 'TERMINAL_STATES',
    'OWNER_NOTICE_STATES', 'WAITING_REASONS', 'admit_split', 'admit_replan',
    'admit_drop', 'owner_notice', 'root_outcome', 'waiting_notice_due',
)

# The names the existing tests replace on the repair_policy module object.
PATCHED_NAMES = (
    'load_policy', 'policy_path', 'formal_reviewer_order',
    'formal_reviewer_by_author_route', 'gw_agent_max_turns',
    'claude_review_envelope_limit_bytes',
)

POLICY = {
    'schema_version': 1, 'repair_max': 2, 'parent_debug_max': 1,
    'group_debug_max': 1, 'child_max': 3, 'replan_max': 1,
    'test_fail_max': 4, 'review_fail_max': 3,
    'waiting_notify_after_hours': 24, 'gw_agent_max_turns': 9,
    'claude_review_envelope_limit_bytes': 1234,
    'formal_reviewer_order': ['codex-reviewer'],
    'formal_reviewer_by_author_route': {'agy': 'claude-reviewer'},
}


# Consumers in this module: they look each name up on the repair_policy module
# object at call time, as the existing importers do, so a replacement on that
# module object has to cross a module boundary to be observed here.
def _first_reviewer():
    order = repair_policy.formal_reviewer_order()
    return order[0] if order else None


def _reviewer_for_route(route):
    return repair_policy.formal_reviewer_by_author_route().get(route)


def _bounded_turn_cap(route_max_turns):
    return min(route_max_turns, repair_policy.gw_agent_max_turns())


def _within_envelope(size_bytes):
    return size_bytes <= repair_policy.claude_review_envelope_limit_bytes()


class RepairPolicySplitTests(unittest.TestCase):
    def test_each_split_module_is_within_the_size_bound(self):
        for name in SPLIT_MODULES:
            with self.subTest(module=name):
                path = MODULE_DIR / name
                self.assertTrue(path.is_file())
                self.assertLessEqual(path.stat().st_size, MODULE_LIMIT)

    def test_every_original_module_level_name_is_reachable(self):
        for name in ORIGINAL_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(repair_policy, name), name)

    def test_the_reader_moved_to_the_lineage_module(self):
        self.assertIs(repair_policy.review_fail_count,
                      repair_policy_lineage.review_fail_count)
        self.assertEqual(repair_policy.review_fail_count({'a' * 40: 'FAIL'}), 1)

    def test_load_policy_replacement_is_seen_by_functions_that_moved(self):
        with patch.object(repair_policy, 'load_policy', return_value=POLICY):
            self.assertEqual(repair_policy_limits.repair_attempts_max(), 4)
            self.assertEqual(repair_policy_limits.formal_reviewer_order(),
                             ['codex-reviewer'])
            self.assertEqual(
                repair_policy_limits.formal_reviewer_by_author_route(),
                {'agy': 'claude-reviewer'})
            self.assertEqual(repair_policy_limits.gw_agent_max_turns(), 9)
            self.assertEqual(
                repair_policy_limits.claude_review_envelope_limit_bytes(), 1234)

    def test_policy_path_replacement_is_seen_by_a_function_that_moved(self):
        handle, path = tempfile.mkstemp(suffix='.json')
        with open(handle, 'w') as stream:
            stream.write(json.dumps(POLICY))
        self.addCleanup(Path(path).unlink)
        with patch.object(repair_policy, 'policy_path', return_value=Path(path)):
            self.assertEqual(repair_policy_limits.repair_attempts_max(), 4)
            self.assertEqual(repair_policy.load_policy(), POLICY)

    def test_each_patched_name_is_seen_by_a_consumer_in_another_module(self):
        # Each name now lives in repair_policy_limits. These consumers live in
        # this test module and read repair_policy.<name> when they run, so each
        # assertion shows the replacement reaching a different module.
        cases = (
            ('formal_reviewer_order', ['replacement-reviewer'],
             _first_reviewer, 'replacement-reviewer'),
            ('formal_reviewer_by_author_route', {'agy': 'replacement-reviewer'},
             lambda: _reviewer_for_route('agy'), 'replacement-reviewer'),
            ('gw_agent_max_turns', 7, lambda: _bounded_turn_cap(100), 7),
            ('claude_review_envelope_limit_bytes', 1024,
             lambda: _within_envelope(2048), False),
        )
        # load_policy and policy_path have their own consumer tests above.
        self.assertEqual({case[0] for case in cases},
                         set(PATCHED_NAMES) - {'load_policy', 'policy_path'})
        for name, value, consume, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(getattr(repair_policy, name).__module__,
                                 'llmtool.repair_policy_limits')
                with patch.object(repair_policy, name, return_value=value) as replaced:
                    self.assertEqual(consume(), expected)
                    replaced.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
