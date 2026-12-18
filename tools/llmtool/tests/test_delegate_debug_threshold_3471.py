"""#3471: the Debug threshold of the delegate gate counts the runs its repair cap counts.

PM_SPEC_CORRECTION (PSC) originals are not repairs: #3441 took them out of the
repair cap, and they must not count toward the root-cause (High Debug)
threshold of the delegate gate either, in the per-D6 path and in the chain
path. Real repair runs count as before. Each case below is checked in both
paths over the same records. All data is synthetic.
"""
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import task_submission_cli
from llmtool.task_store import LLMToolError
from test_delegate_cap_psc_original_3277 import (
    _make_run, _make_store, _pm_response, patch_own_task_binding)

_POLICY = {'repair_max': 5, 'test_fail_max': 5}
_REQUIRED = 'DELEGATE_HIGH_DEBUG_TASK_REQUIRED'


def _minute(index):
    return f'2026-12-01T00:{index:02d}:00Z'


def _psc(name, continues, index):
    return _make_run(name, continues=continues, created_at=_minute(index),
                     response=_pm_response())


def _repairs(first_index, previous, count):
    """``count`` real repair runs: no response, no repair claim by shape."""
    runs = []
    for number in range(count):
        name = f'r{number + 1}'
        runs.append(_make_run(name, continues=previous, created_at=_minute(first_index + number)))
        previous = name
    return runs


class DelegateDebugThresholdPscTests(unittest.TestCase):
    def setUp(self):
        # Own-mode Tasks the store does not hold: the binding reads an own Task (#4478 v92).
        patch_own_task_binding(self)

    def _per_d6_root_cause_required(self, records, task_id='cur'):
        """True when the per-D6 gate asks for a root cause; False when it admits the run."""
        store = _make_store(records)
        args = SimpleNamespace(task_id=task_id, executor_task='ex1')
        with mock.patch.object(task_submission_cli.repair_policy, 'load_policy',
                               return_value=_POLICY):
            try:
                task_submission_cli._check_delegate_repair_cap(args, store)
            except LLMToolError as error:
                self.assertIn(_REQUIRED, str(error))
                return True
        return False

    def _chain_root_cause_required(self, records, task_id='cur'):
        """The same question for the chain gate, over the same records."""
        store = _make_store(records)
        args = SimpleNamespace(task_id=task_id, executor_task='ex1')
        view = {'keys': ['chain-1'], 'members': {r['task_id']: r for r in records}}
        try:
            task_submission_cli._check_chain_repair_count(args, store, None, _POLICY, view)
        except LLMToolError as error:
            self.assertIn(_REQUIRED, str(error))
            return True
        return False

    def _root_cause_required(self, records, task_id='cur'):
        """Both gates must agree: per-D6 and chain."""
        per_d6 = self._per_d6_root_cause_required(records, task_id)
        chain = self._chain_root_cause_required(records, task_id)
        self.assertEqual(per_d6, chain)
        return per_d6

    def test_original_and_several_psc_originals_without_repair_need_no_root_cause(self):
        # The #3471 lineage: the original and three PSC originals, no repair.
        records = [_make_run('root', created_at=_minute(0)),
                   _psc('psc1', 'root', 1), _psc('psc2', 'psc1', 2), _psc('psc3', 'psc2', 3)]
        self.assertFalse(self._root_cause_required(records))
        # More PSC originals change nothing: none of them is a repair.
        records += [_psc('psc4', 'psc3', 4), _psc('psc5', 'psc4', 5)]
        self.assertFalse(self._root_cause_required(records))

    def test_chain_path_asks_no_root_cause_for_psc_originals_alone(self):
        records = [_make_run('root', created_at=_minute(0)),
                   _psc('psc1', 'root', 1), _psc('psc2', 'psc1', 2), _psc('psc3', 'psc2', 3)]
        self.assertFalse(self._chain_root_cause_required(records))

    def test_chain_path_asks_a_root_cause_for_real_repairs_past_the_threshold(self):
        records = ([_make_run('root', created_at=_minute(0)), _psc('psc1', 'root', 1)]
                   + _repairs(2, 'psc1', 3))
        self.assertTrue(self._chain_root_cause_required(records))
        self.assertFalse(self._chain_root_cause_required(records[:-1]))

    def test_real_repair_runs_reaching_the_threshold_still_need_a_root_cause(self):
        # As on main: the original and three real repairs, the fourth repair needs it.
        three = [_make_run('root', created_at=_minute(0))] + _repairs(1, 'root', 3)
        self.assertTrue(self._root_cause_required(three))
        # Two real repairs are below the threshold.
        two = [_make_run('root', created_at=_minute(0))] + _repairs(1, 'root', 2)
        self.assertFalse(self._root_cause_required(two))

    def test_psc_originals_do_not_lower_the_threshold_for_real_repairs(self):
        base = [_make_run('root', created_at=_minute(0)),
                _psc('psc1', 'root', 1), _psc('psc2', 'psc1', 2)]
        # Two PSC originals and two real repairs: only two repairs, still admitted.
        self.assertFalse(self._root_cause_required(base + _repairs(3, 'psc2', 2)))
        # Two PSC originals and three real repairs: the threshold is reached.
        self.assertTrue(self._root_cause_required(base + _repairs(3, 'psc2', 3)))

    def test_first_run_that_is_a_psc_original_holds_no_second_original_slot(self):
        # The ROOT never launched a Developer: the first counted run is a PSC original.
        def records(repair_count):
            return ([_make_run('root', created_at=_minute(0), developer=False),
                     _psc('cont', 'root', 1), _psc('psc1', 'cont', 2)]
                    + _repairs(3, 'psc1', repair_count))

        self.assertFalse(self._root_cause_required(records(0)))
        self.assertFalse(self._root_cause_required(records(2)))
        self.assertTrue(self._root_cause_required(records(3)))

    def test_a_continuation_that_fails_the_psc_shape_still_counts_toward_the_threshold(self):
        # Plain-text response: not an established PSC original, so it is a repair.
        records = [_make_run('root', created_at=_minute(0)),
                   _make_run('c1', continues='root', created_at=_minute(1),
                             response='PM_SPEC_CORRECTION'),
                   _make_run('c2', continues='c1', created_at=_minute(2),
                             response='PM_SPEC_CORRECTION'),
                   _make_run('c3', continues='c2', created_at=_minute(3),
                             response='PM_SPEC_CORRECTION')]
        self.assertTrue(self._root_cause_required(records))


if __name__ == '__main__':
    unittest.main()
