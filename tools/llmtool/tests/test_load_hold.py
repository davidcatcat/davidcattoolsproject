"""Owner rule: load 50 or more holds new dispatches until below 20.

Hold figure 50 per Owner 2026-12-08 (#289 c7506521945); release figure 20 and
the rest of the rule per Owner 2026-12-07.
"""

import argparse
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from llmtool import load_hold
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError


class DecideTest(unittest.TestCase):
    def test_hold_begins_at_fifty(self):
        self.assertFalse(load_hold.decide(False, 49.99))
        self.assertTrue(load_hold.decide(False, 50.0))
        self.assertTrue(load_hold.decide(False, 477.0))

    def test_sixty_is_no_longer_the_hold_figure(self):
        for load in (50.0, 55.0, 59.99):
            with self.subTest(load=load):
                self.assertTrue(load_hold.decide(False, load))

    def test_hold_ends_only_below_twenty(self):
        self.assertTrue(load_hold.decide(True, 49.0))
        self.assertTrue(load_hold.decide(True, 20.0))
        self.assertFalse(load_hold.decide(True, 19.99))

    def test_between_the_figures_the_state_stays(self):
        for load in (20.0, 35.0, 49.99):
            with self.subTest(load=load):
                self.assertFalse(load_hold.decide(False, load))
                self.assertTrue(load_hold.decide(True, load))

    def test_owner_figures(self):
        self.assertEqual(load_hold.HOLD_AT, 50.0)
        self.assertEqual(load_hold.RELEASE_BELOW, 20.0)


class RefusalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        (base / 'tasks').mkdir()
        self.store = SimpleNamespace(root=base / 'tasks')
        self.state = base / load_hold.STATE_NAME

    def test_sequence_follows_the_two_figures(self):
        readings = ((45.0, False), (50.0, True), (35.0, True), (20.0, True),
                    (19.9, False), (35.0, False), (49.9, False), (51.0, True))
        for load, held in readings:
            with self.subTest(load=load):
                answer = load_hold.refusal(self.store, load=load)
                self.assertEqual(answer is not None, held)
                self.assertEqual(self.state.exists(), held)

    def test_refusal_text_names_the_code_and_the_load(self):
        answer = load_hold.refusal(self.store, load=72.5)
        self.assertTrue(answer.startswith(load_hold.REFUSAL + ': '))
        self.assertIn('72.50', answer)
        self.assertIn('from 50 until the load reads below 20', answer)
        self.assertIn('no Task or D6 write was made', answer)

    def test_state_is_shared_between_callers_of_one_store(self):
        self.assertIsNotNone(load_hold.refusal(self.store, load=50.0))
        other = SimpleNamespace(root=self.store.root)
        self.assertIsNotNone(load_hold.refusal(other, load=30.0))
        self.assertIsNone(load_hold.refusal(other, load=5.0))
        self.assertIsNone(load_hold.refusal(self.store, load=30.0))

    def test_low_load_writes_nothing(self):
        self.assertIsNone(load_hold.refusal(self.store, load=3.0))
        self.assertEqual(sorted(p.name for p in self.state.parent.iterdir()), ['tasks'])

    def test_unreadable_load_never_refuses(self):
        self.assertIsNotNone(load_hold.refusal(self.store, load=50.0))
        with patch.object(load_hold.os, 'getloadavg', side_effect=OSError('no load')):
            self.assertIsNone(load_hold.refusal(self.store))
        self.assertTrue(self.state.exists())

    def test_system_load_is_the_first_figure(self):
        with patch.object(load_hold.os, 'getloadavg', return_value=(51.0, 5.0, 1.0)):
            self.assertIsNotNone(load_hold.refusal(self.store))
        with patch.object(load_hold.os, 'getloadavg', return_value=(19.0, 80.0, 150.0)):
            self.assertIsNone(load_hold.refusal(self.store))

    def test_unreadable_state_counts_as_not_held(self):
        self.state.mkdir()
        self.assertIsNone(load_hold.refusal(self.store, load=30.0))
        self.assertIsNotNone(load_hold.refusal(self.store, load=50.0))
        self.assertEqual(sorted(p.name for p in self.state.parent.iterdir()),
                         [load_hold.STATE_NAME, 'tasks'])

    def test_relative_store_location_is_never_written(self):
        store = SimpleNamespace(root=Path('relative') / 'tasks')
        self.assertIsNone(load_hold.state_path(store))
        self.assertIsNotNone(load_hold.refusal(store, load=50.0))
        self.assertFalse(Path('relative').exists())

    def test_store_without_a_location(self):
        for store in (SimpleNamespace(), SimpleNamespace(root=None), MagicMock()):
            with self.subTest(store=type(store).__name__):
                self.assertIsNone(load_hold.refusal(store, load=30.0))
                self.assertIsNotNone(load_hold.refusal(store, load=50.0))
                self.assertIsNone(load_hold.refusal(store, load=30.0))


class DelegateEntryTest(unittest.TestCase):
    def _args(self):
        return argparse.Namespace(task_id='0' * 32, pm_session=None, provider='agy')

    def test_held_delegate_is_refused_before_any_other_step(self):
        store = MagicMock()
        with patch('llmtool.pm_caller.check_caller', return_value=None), \
                patch.object(load_hold, 'refusal',
                             return_value=load_hold.REFUSAL + ': held') as asked, \
                patch.object(submission_cli, '_auto_direct_replacement') as replaced, \
                patch.object(submission_cli, '_quota_gate') as quota, \
                patch.object(submission_cli, 'run_task_delegate') as delegate:
            with self.assertRaisesRegex(LLMToolError, '^' + load_hold.REFUSAL + ': held$'):
                submission_cli.run_task_delegate_checked(self._args(), store=store)
        asked.assert_called_once_with(store)
        replaced.assert_not_called()
        quota.assert_not_called()
        delegate.assert_not_called()
        store.assert_not_called()
        self.assertEqual(store.method_calls, [])

    def test_open_delegate_goes_on_to_the_next_step(self):
        store = MagicMock()
        reached = RuntimeError('next step reached')
        with patch('llmtool.pm_caller.check_caller', return_value=None), \
                patch.object(load_hold, 'refusal', return_value=None), \
                patch.object(submission_cli, '_auto_direct_replacement',
                             side_effect=reached):
            with self.assertRaises(RuntimeError) as caught:
                submission_cli.run_task_delegate_checked(self._args(), store=store)
        self.assertIs(caught.exception, reached)

    def test_repair_delegate_is_not_held(self):
        # review_repair calls run_task_delegate directly; that function never asks.
        import inspect
        self.assertNotIn('load_hold', inspect.getsource(submission_cli.run_task_delegate))


class DelegateLoadFigureTest(unittest.TestCase):
    """task delegate with the real hold decision and a mocked system load."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        (base / 'tasks').mkdir()
        self.store = SimpleNamespace(root=base / 'tasks')
        self.state = base / load_hold.STATE_NAME
        self.reached = RuntimeError('next step reached')

    def _delegate(self, load):
        args = argparse.Namespace(task_id='0' * 32, pm_session=None, provider='agy')
        with patch('llmtool.pm_caller.check_caller', return_value=None), \
                patch.object(load_hold.os, 'getloadavg', return_value=(load, 1.0, 1.0)), \
                patch.object(submission_cli, '_auto_direct_replacement',
                             side_effect=self.reached) as replaced:
            try:
                submission_cli.run_task_delegate_checked(args, store=self.store)
            except LLMToolError as exc:
                replaced.assert_not_called()
                return str(exc)
            except RuntimeError as exc:
                self.assertIs(exc, self.reached)
                return None
        self.fail('run_task_delegate_checked returned without reaching a step')

    def test_load_fifty_without_hold_is_refused(self):
        self.assertFalse(self.state.exists())
        answer = self._delegate(50.0)
        self.assertIsNotNone(answer)
        self.assertTrue(answer.startswith(load_hold.REFUSAL + ': '))
        self.assertTrue(self.state.exists())

    def test_load_just_below_fifty_without_hold_is_not_held(self):
        self.assertIsNone(self._delegate(49.99))
        self.assertFalse(self.state.exists())

    def test_active_hold_stays_until_below_twenty_then_releases(self):
        self.assertIsNotNone(self._delegate(50.0))
        for load in (49.99, 35.0, 20.0):
            with self.subTest(load=load):
                answer = self._delegate(load)
                self.assertIsNotNone(answer)
                self.assertTrue(answer.startswith(load_hold.REFUSAL + ': '))
                self.assertTrue(self.state.exists())
        self.assertIsNone(self._delegate(19.99))
        self.assertFalse(self.state.exists())


if __name__ == '__main__':
    unittest.main()
