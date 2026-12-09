"""#3951: with a PR, a Task with no repair claims of its own accepts only the
families its repair gates read ('pr-<N>' for review, 'pr-<N>-ec2' for EC2)."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import high_debug
from llmtool.errors import LLMToolError

TASK = 'a' * 32
PR = 17


class _NoClaimsStore:
    """A continuation-shaped Task record that holds no repair claims of its own."""

    def __init__(self):
        self.append_high_debug = Mock()
        self.finalize_high_debug = Mock()

    def get(self, task_id):
        return {'task_id': task_id, 'run_id': 'b' * 32, 'continues': 'c' * 32,
                'review_repair_claims': [], 'high_debug': []}


class NoOwnClaimsFamilyTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        patcher = patch.object(high_debug.task_store, 'default_root',
                               return_value=Path(root.name) / 'tasks')
        patcher.start()
        self.addCleanup(patcher.stop)

    def invoke(self, family):
        """Run with dispatch denied, so passing the family check ends at dispatch."""
        store, runner, create = _NoClaimsStore(), Mock(), Mock()
        with patch.object(high_debug.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=False)) as gate:
            with self.assertRaises(LLMToolError) as caught:
                high_debug.run_high_debug(
                    store=store, task_id=TASK, executor_task='executor',
                    pr_number=PR, family=family, early_reason='early',
                    runner=runner, create_d6=create)
        runner.assert_not_called()
        create.assert_not_called()
        store.append_high_debug.assert_not_called()
        store.finalize_high_debug.assert_not_called()
        return caught.exception, gate

    def test_family_no_repair_gate_reads_is_refused_before_any_run_or_count(self):
        cases = (('family', 'expected=pr-17'),
                 ('pr-9', 'expected=pr-17'),
                 ('pr-9-ec2', 'expected=pr-17-ec2'))
        for family, detail in cases:
            with self.subTest(family=family):
                error, gate = self.invoke(family)
                self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_FAMILY_MISMATCH')
                self.assertEqual(error.high_debug_detail, detail)
                gate.assert_not_called()

    def test_review_repair_gate_family_is_accepted(self):
        error, gate = self.invoke('pr-17')
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_DISPATCH_REFUSED')
        gate.assert_called_once()

    def test_ec2_test_repair_gate_family_is_accepted(self):
        error, gate = self.invoke('pr-17-ec2')
        self.assertEqual(error.high_debug_code, 'HIGH_DEBUG_DISPATCH_REFUSED')
        gate.assert_called_once()


if __name__ == '__main__':
    unittest.main()
