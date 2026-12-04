"""#3364 goal 3 (first half): the optional disk cleanup threshold.

A1: disk_cleanup_used_percent is optional and validated like the other optional
    positive keys: absent means no threshold, a malformed value refuses
    POLICY_INVALID.
A2: the policy.json schema of the guidance drift check lists the key.
A3: disk_cleanup_due is pure, takes the measured percent as an argument and
    answers from the threshold and the measurement (table tests).
A4: the repository policy.json does not set the key.
"""

import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from llmtool import repair_policy as rp
from llmtool.errors import LLMToolError

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guidance_drift_check.py"
_SPEC = importlib.util.spec_from_file_location("guidance_drift_check_3364", _SCRIPT)
drift = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(drift)

KEY = 'disk_cleanup_used_percent'
POLICY_LABEL = "tools/llmtool/policy.json"
BASE = {'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 1,
        'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
        'test_fail_max': 5, 'review_fail_max': 6,
        'waiting_notify_after_hours': 24}


class DiskThresholdPolicyTests(unittest.TestCase):
    def _write(self, value):
        handle, path = tempfile.mkstemp(suffix='.json')
        with os.fdopen(handle, 'w') as stream:
            stream.write(value if type(value) is str else json.dumps(value))
        self.addCleanup(os.unlink, path)
        return path

    # A1
    def test_key_is_optional_and_not_a_required_or_ranged_key(self):
        self.assertIn(KEY, rp.OPTIONAL_DISK_POLICY_KEYS)
        self.assertNotIn(KEY, rp.POLICY_KEYS)
        self.assertNotIn(KEY, rp.OPTIONAL_POLICY_LIMITS)

    def test_absent_key_means_no_threshold(self):
        path = self._write(BASE)
        self.assertEqual(rp.load_policy(path), BASE)
        self.assertIsNone(rp.disk_cleanup_used_percent(path))

    def test_positive_integers_are_accepted(self):
        for value in (1, 80, 100, 101, 5000):
            with self.subTest(value=value):
                path = self._write(dict(BASE, **{KEY: value}))
                self.assertEqual(rp.load_policy(path), dict(BASE, **{KEY: value}))
                self.assertEqual(rp.disk_cleanup_used_percent(path), value)

    def test_malformed_values_refuse_like_the_other_positive_keys(self):
        for value in (0, -1, True, False, 80.5, '80', None, [80], {'a': 1}):
            with self.subTest(value=value):
                with self.assertRaises(LLMToolError) as caught:
                    rp.load_policy(self._write(dict(BASE, **{KEY: value})))
                self.assertEqual(str(caught.exception), 'POLICY_INVALID')

    def test_a_key_of_another_name_is_still_unknown(self):
        with self.assertRaises(LLMToolError) as caught:
            rp.load_policy(self._write(dict(BASE, disk_cleanup_percent=80)))
        self.assertEqual(str(caught.exception), 'POLICY_INVALID')

    # A4
    def test_repository_policy_does_not_set_the_key(self):
        repository = Path(__file__).resolve().parents[1] / "policy.json"
        self.assertNotIn(KEY, json.loads(repository.read_text(encoding="utf-8")))
        self.assertIsNone(rp.disk_cleanup_used_percent())


class DiskThresholdDriftSchemaTests(unittest.TestCase):
    def _findings(self, policy):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        rule_dir = root / "tools" / "llmtool"
        rule_dir.mkdir(parents=True)
        (rule_dir / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
        return drift.check_rule_files(root)

    # A2
    def test_schema_lists_the_key(self):
        self.assertEqual(self._findings(dict(BASE)), [])
        for value in (1, 80, 100):
            with self.subTest(value=value):
                self.assertEqual(self._findings(dict(BASE, **{KEY: value})), [])

    def test_schema_refuses_malformed_values_with_the_range_finding(self):
        expected = [f"{POLICY_LABEL}: RULE_SCHEMA $.{KEY} must be an integer >= 1"]
        for value in (0, -1, True, "80"):
            with self.subTest(value=value):
                self.assertEqual(self._findings(dict(BASE, **{KEY: value})), expected)


class DiskCleanupDueTests(unittest.TestCase):
    # A3
    def test_table(self):
        table = (
            # threshold, measured percent, due
            (None, 99, False),      # absent key: no threshold
            (None, 0, False),
            (80, 79, False),
            (80, 79.9, False),
            (80, 80, False),        # boundary: equal is not above
            (80.0, 80, False),
            (80, 80.1, True),
            (80, 81, True),
            (80, 100, True),
            (80, 0, False),
            (1, 1, False),
            (1, 2, True),
            (100, 100, False),
            (100, 99, False),
            (150, 100, False),      # a threshold above 100 never fires
        )
        for threshold, used, due in table:
            with self.subTest(threshold=threshold, used=used):
                self.assertIs(rp.disk_cleanup_due(threshold, used), due)

    def test_doubtful_measurement_is_not_due(self):
        for used in (None, 'UNKNOWN', '90', True, float('nan'), float('inf'),
                     -1, 100.5, 101, [90]):
            with self.subTest(used=used):
                self.assertIs(rp.disk_cleanup_due(80, used), False)

    def test_doubtful_threshold_is_not_due(self):
        for threshold in (True, '80', float('nan'), 0, -5, [80]):
            with self.subTest(threshold=threshold):
                self.assertIs(rp.disk_cleanup_due(threshold, 99), False)

    def test_pure_and_independent_of_the_policy_file(self):
        calls = []
        original = rp.load_policy
        rp.load_policy = lambda *args, **kwargs: calls.append(args) or {}
        try:
            self.assertIs(rp.disk_cleanup_due(50, 60), True)
            self.assertIs(rp.disk_cleanup_due(None, 60), False)
        finally:
            rp.load_policy = original
        self.assertEqual(calls, [])
        # The arguments are not changed and the answer repeats.
        self.assertEqual([rp.disk_cleanup_due(50, 60) for _ in range(3)], [True] * 3)


if __name__ == "__main__":
    unittest.main()
