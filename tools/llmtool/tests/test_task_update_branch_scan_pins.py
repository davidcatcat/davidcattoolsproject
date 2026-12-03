"""#3377: direct unit pins for ``scan_pr_tasks``, ``live_claims`` and ``owner_refusal_code``.

What runs for real: ``task_update_branch.scan_pr_tasks``,
``task_update_branch.live_claims``, ``task_update_branch.owner_refusal_code``
and ``review_repair._LIVE_CLAIM_STATES``. What is injected: a minimal read-only
stub store. No ``gh`` calls, no Git calls, no network, no real Task store.

Test data (Owner #763 A): synthetic identifiers only. No credential-shaped
strings.
"""

import copy
import unittest

from llmtool import pm_caller
from llmtool import review_repair
from llmtool import task_update_branch
from llmtool.errors import LLMToolError

PR = 3377
OTHER_PR = 3378
CALLER = 'pm-scan-pins-caller'
OTHER_CALLER = 'pm-scan-pins-other'
TASK_A = 'a' * 32
TASK_B = 'b' * 32
TASK_C = 'c' * 32
REPAIR_A = 'd' * 32
REPAIR_B = 'e' * 32
REPAIR_C = 'f' * 32


def _claim(pr, state, repair_task_id=REPAIR_A):
    return {
        'pr': pr,
        'state': state,
        'repair_task_id': repair_task_id,
    }


class StubStore:
    """Minimal read-only stub store for ``scan_pr_tasks`` and ``live_claims``."""

    def __init__(self, records, *, ids_order=None, ids_error=None, get_errors=None):
        self._records = copy.deepcopy(records)
        self._ids_order = list(records) if ids_order is None else list(ids_order)
        self._ids_error = ids_error
        self._get_errors = dict(get_errors or {})

    def task_ids(self):
        if self._ids_error is not None:
            raise self._ids_error
        return list(self._ids_order)

    def get(self, task_id):
        if task_id in self._get_errors:
            raise self._get_errors[task_id]
        return copy.deepcopy(self._records[task_id])


class ScanPrTasksRelatedAndLiveTests(unittest.TestCase):
    def test_published_pr_ties_task_to_pr_with_or_without_owner(self):
        store = StubStore({
            TASK_A: {
                'task_id': TASK_A,
                'pm_session_id': CALLER,
                'published_pr': {'pr': PR},
            },
            TASK_B: {
                'task_id': TASK_B,
                'published_pr': {'pr': PR},
            },
            TASK_C: {
                'task_id': TASK_C,
                'pm_session_id': OTHER_CALLER,
                'published_pr': {'pr': OTHER_PR},
            },
        })
        live, related = task_update_branch.scan_pr_tasks(store, PR)
        self.assertEqual(live, [])
        self.assertEqual(related, {TASK_A: CALLER, TASK_B: None})

    def test_any_claim_on_pr_ties_task_to_pr_even_in_terminal_state(self):
        store = StubStore({
            TASK_A: {
                'task_id': TASK_A,
                'pm_session_id': OTHER_CALLER,
                'review_repair_claims': [_claim(PR, 'COMPLETED', REPAIR_A)],
            },
            TASK_B: {
                'task_id': TASK_B,
                'published_pr': None,
                'review_repair_claims': [_claim(PR, 'FAILED', REPAIR_B)],
            },
        })
        live, related = task_update_branch.scan_pr_tasks(store, PR)
        self.assertEqual(live, [])
        self.assertEqual(related, {TASK_A: OTHER_CALLER, TASK_B: None})

    def test_claims_on_other_pr_do_not_tie_task_or_count_as_live(self):
        store = StubStore({
            TASK_A: {
                'task_id': TASK_A,
                'pm_session_id': OTHER_CALLER,
                'published_pr': {'pr': OTHER_PR},
                'review_repair_claims': [_claim(OTHER_PR, 'CLAIMED', REPAIR_A)],
            },
        })
        live, related = task_update_branch.scan_pr_tasks(store, PR)
        self.assertEqual(live, [])
        self.assertEqual(related, {})

    def test_each_live_claim_state_counts_as_live(self):
        for state in review_repair._LIVE_CLAIM_STATES:
            with self.subTest(state=state):
                store = StubStore({
                    TASK_A: {
                        'task_id': TASK_A,
                        'pm_session_id': CALLER,
                        'review_repair_claims': [_claim(PR, state, REPAIR_A)],
                    },
                })
                live, related = task_update_branch.scan_pr_tasks(store, PR)
                self.assertEqual(
                    live,
                    [{'task_id': TASK_A, 'repair_task_id': REPAIR_A, 'state': state}],
                )
                self.assertEqual(related, {TASK_A: CALLER})

    def test_non_live_claim_states_are_excluded_from_live(self):
        store = StubStore({
            TASK_A: {
                'task_id': TASK_A,
                'pm_session_id': CALLER,
                'review_repair_claims': [
                    _claim(PR, 'COMPLETED', REPAIR_A),
                    _claim(PR, 'FAILED', REPAIR_B),
                    _claim(PR, 'UNKNOWN_OTHER_TERMINAL', REPAIR_C),
                ],
            },
        })
        live, related = task_update_branch.scan_pr_tasks(store, PR)
        self.assertEqual(live, [])
        self.assertEqual(related, {TASK_A: CALLER})

    def test_live_claims_are_sorted_by_task_id_repair_task_id_and_state(self):
        store = StubStore(
            {
                TASK_B: {
                    'task_id': TASK_B,
                    'pm_session_id': CALLER,
                    'review_repair_claims': [
                        _claim(PR, 'CLAIMED', REPAIR_B),
                    ],
                },
                TASK_A: {
                    'task_id': TASK_A,
                    'pm_session_id': CALLER,
                    'review_repair_claims': [
                        _claim(PR, 'CLAIMED', REPAIR_B),
                        _claim(PR, 'UNKNOWN', REPAIR_A),
                        _claim(PR, 'DISPATCHED', REPAIR_A),
                        _claim(PR, 'CLAIMED', REPAIR_A),
                    ],
                },
            },
            ids_order=[TASK_B, TASK_A],
        )
        live, _related = task_update_branch.scan_pr_tasks(store, PR)
        self.assertEqual(
            live,
            [
                {'task_id': TASK_A, 'repair_task_id': REPAIR_A, 'state': 'CLAIMED'},
                {'task_id': TASK_A, 'repair_task_id': REPAIR_A, 'state': 'DISPATCHED'},
                {'task_id': TASK_A, 'repair_task_id': REPAIR_A, 'state': 'UNKNOWN'},
                {'task_id': TASK_A, 'repair_task_id': REPAIR_B, 'state': 'CLAIMED'},
                {'task_id': TASK_B, 'repair_task_id': REPAIR_B, 'state': 'CLAIMED'},
            ],
        )


class ScanPrTasksRefusalTests(unittest.TestCase):
    def test_store_task_ids_failure_raises_task_unreadable(self):
        store = StubStore({}, ids_error=LLMToolError('store unavailable'))
        with self.assertRaises(task_update_branch._TaskUnreadable):
            task_update_branch.scan_pr_tasks(store, PR)

    def test_store_get_failure_raises_task_unreadable(self):
        store = StubStore(
            {TASK_A: {'task_id': TASK_A}},
            get_errors={TASK_A: LLMToolError('record unreadable')},
        )
        with self.assertRaises(task_update_branch._TaskUnreadable):
            task_update_branch.scan_pr_tasks(store, PR)

    def test_non_dict_record_raises_task_unreadable(self):
        for bad_record in (None, ['not-a-dict'], 'not-a-dict', 42):
            with self.subTest(bad_record=bad_record):
                store = StubStore({TASK_A: bad_record})
                with self.assertRaises(task_update_branch._TaskUnreadable):
                    task_update_branch.scan_pr_tasks(store, PR)

    def test_non_list_claims_raises_task_unreadable(self):
        for bad_claims in ('not-a-list', {'pr': PR}, 123, ()):
            with self.subTest(bad_claims=bad_claims):
                store = StubStore({
                    TASK_A: {'task_id': TASK_A, 'review_repair_claims': bad_claims},
                })
                with self.assertRaises(task_update_branch._TaskUnreadable):
                    task_update_branch.scan_pr_tasks(store, PR)

    def test_non_dict_claim_entry_raises_task_unreadable(self):
        for bad_claim in (None, 'not-a-dict', ['CLAIMED'], 99):
            with self.subTest(bad_claim=bad_claim):
                store = StubStore({
                    TASK_A: {'task_id': TASK_A, 'review_repair_claims': [bad_claim]},
                })
                with self.assertRaises(task_update_branch._TaskUnreadable):
                    task_update_branch.scan_pr_tasks(store, PR)

    def test_malformed_claim_pr_raises_task_unreadable(self):
        for bad_pr in (None, str(PR), True):
            with self.subTest(bad_pr=bad_pr):
                store = StubStore({
                    TASK_A: {
                        'task_id': TASK_A,
                        'review_repair_claims': [{'pr': bad_pr, 'state': 'CLAIMED'}],
                    },
                })
                with self.assertRaises(task_update_branch._TaskUnreadable):
                    task_update_branch.scan_pr_tasks(store, PR)

    def test_malformed_claim_state_raises_task_unreadable(self):
        for bad_state in (None, 1, ['CLAIMED']):
            with self.subTest(bad_state=bad_state):
                store = StubStore({
                    TASK_A: {
                        'task_id': TASK_A,
                        'review_repair_claims': [{'pr': PR, 'state': bad_state}],
                    },
                })
                with self.assertRaises(task_update_branch._TaskUnreadable):
                    task_update_branch.scan_pr_tasks(store, PR)

    def test_live_claim_without_valid_repair_task_id_raises_task_unreadable(self):
        for bad_repair_id in (None, '', 7, ['id']):
            with self.subTest(bad_repair_id=bad_repair_id):
                claim = {'pr': PR, 'state': 'CLAIMED'}
                if bad_repair_id is not None:
                    claim['repair_task_id'] = bad_repair_id
                store = StubStore({
                    TASK_A: {
                        'task_id': TASK_A,
                        'pm_session_id': CALLER,
                        'review_repair_claims': [claim],
                    },
                })
                with self.assertRaises(task_update_branch._TaskUnreadable):
                    task_update_branch.scan_pr_tasks(store, PR)


class LiveClaimsTests(unittest.TestCase):
    def test_live_claims_returns_same_list_as_scan_pr_tasks(self):
        populated = StubStore(
            {
                TASK_B: {
                    'task_id': TASK_B,
                    'pm_session_id': CALLER,
                    'review_repair_claims': [
                        _claim(PR, 'DISPATCHED', REPAIR_B),
                        _claim(PR, 'COMPLETED', REPAIR_C),
                    ],
                },
                TASK_A: {
                    'task_id': TASK_A,
                    'pm_session_id': OTHER_CALLER,
                    'review_repair_claims': [_claim(PR, 'CLAIMED', REPAIR_A)],
                },
            },
            ids_order=[TASK_B, TASK_A],
        )
        expected_live, _related = task_update_branch.scan_pr_tasks(populated, PR)
        self.assertEqual(task_update_branch.live_claims(populated, PR), expected_live)

        empty = StubStore({
            TASK_A: {'task_id': TASK_A, 'pm_session_id': CALLER, 'published_pr': {'pr': PR}},
        })
        expected_empty, _related_empty = task_update_branch.scan_pr_tasks(empty, PR)
        self.assertEqual(task_update_branch.live_claims(empty, PR), expected_empty)
        self.assertEqual(expected_empty, [])

    def test_live_claims_propagates_task_unreadable(self):
        store = StubStore({}, ids_error=LLMToolError('store unavailable'))
        with self.assertRaises(task_update_branch._TaskUnreadable):
            task_update_branch.live_claims(store, PR)


class OwnerRefusalCodeTests(unittest.TestCase):
    def test_empty_related_returns_pr_owner_unknown(self):
        self.assertEqual(
            task_update_branch.owner_refusal_code({}, CALLER),
            task_update_branch.PR_OWNER_UNKNOWN,
        )

    def test_missing_none_owner_returns_not_task_owner(self):
        self.assertEqual(
            task_update_branch.owner_refusal_code({TASK_A: None}, CALLER),
            pm_caller.NOT_TASK_OWNER,
        )

    def test_empty_owner_returns_not_task_owner(self):
        self.assertEqual(
            task_update_branch.owner_refusal_code({TASK_A: ''}, CALLER),
            pm_caller.NOT_TASK_OWNER,
        )

    def test_non_str_owner_returns_not_task_owner(self):
        for bad_owner in (123, True, [CALLER]):
            with self.subTest(bad_owner=bad_owner):
                self.assertEqual(
                    task_update_branch.owner_refusal_code({TASK_A: bad_owner}, CALLER),
                    pm_caller.NOT_TASK_OWNER,
                )

    def test_foreign_owner_returns_not_task_owner(self):
        for related in (
            {TASK_A: OTHER_CALLER},
            {TASK_A: CALLER, TASK_B: OTHER_CALLER},
        ):
            with self.subTest(related=related):
                self.assertEqual(
                    task_update_branch.owner_refusal_code(related, CALLER),
                    pm_caller.NOT_TASK_OWNER,
                )

    def test_all_owned_returns_none(self):
        for related in (
            {TASK_A: CALLER},
            {TASK_A: CALLER, TASK_B: CALLER},
        ):
            with self.subTest(related=related):
                self.assertIsNone(
                    task_update_branch.owner_refusal_code(related, CALLER),
                )


if __name__ == '__main__':
    unittest.main()
