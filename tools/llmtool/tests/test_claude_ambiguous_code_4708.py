"""#4708: ambiguous Claude DISPATCHING refusal carries a fixed code.

Pins, through task_submission_cli.run_task_claude_delegate with a real
TaskStore, that an ambiguous Claude record (no boundary, or STARTING without
launch facts) is refused with code CLAUDE_DISPATCH_OUTCOME_AMBIGUOUS, the
unchanged message, no pre-launch marker, and the record unchanged.

No timing assertion. Every value is a fixed, non-secret placeholder (Owner #763 A).
"""
from argparse import Namespace
import unittest
from unittest import mock

from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError

import test_claude_launch_recovery_4597 as launch


setUpModule = launch.setUpModule
tearDownModule = launch.tearDownModule

AMBIGUOUS = 'Claude outcome is ambiguous; replay refused'
CODE = 'CLAUDE_DISPATCH_OUTCOME_AMBIGUOUS'


class ClaudeAmbiguousCodeTests(unittest.TestCase):
    setUp = launch.ClaudeLaunchRecoveryTests.setUp
    _claude = launch.ClaudeLaunchRecoveryTests._claude

    def _refusal(self, task_id):
        args = Namespace(
            task_id=task_id, provider='claude', mode='direct', selection_source='PM',
            executor_task=None, read_path=['src.py'], write_path=['src.py'],
            acceptance=['the proposal is recorded'],
            egress_basis='Approved non-sensitive test context.', owner_ref=None,
            repair_packet=None, context_stdin=False, timeout=None)
        with self.assertRaises(LLMToolError) as caught:
            cli.run_task_claude_delegate(args, store=self.store)
        return caught.exception

    def test_ambiguous_dispatching_refusal_carries_fixed_code(self):
        for boundary in (None, 'STARTING'):
            with self.subTest(boundary=boundary):
                task_id, _registration, _snapshot = self._claude(boundary, launched=False)
                before = self.store.get(task_id)
                error = self._refusal(task_id)
                self.assertEqual(str(error), AMBIGUOUS)
                self.assertEqual(getattr(error, 'code', None), CODE)
                self.assertFalse(getattr(error, 'prelaunch_refusal', False))
                self.assertEqual(self.store.get(task_id), before)


if __name__ == '__main__':
    unittest.main()
