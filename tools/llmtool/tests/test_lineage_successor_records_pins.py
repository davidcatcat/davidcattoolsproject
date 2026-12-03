"""#3385: pin the docstring contract of lineage_counts.successor_records."""
import unittest

from llmtool import lineage_counts


def tid(number):
    return f'{number:032x}'


class StubStore:
    """Minimal read-only store stub that records get() calls."""

    def __init__(self, records, *, ids_error=False, broken=()):
        self.records = dict(records)
        self.ids_error = ids_error
        self.broken = set(broken)
        self.get_calls = []

    def task_ids(self):
        if self.ids_error:
            raise OSError('synthetic task_ids failure')
        return list(self.records)

    def get(self, task_id):
        self.get_calls.append(task_id)
        if task_id in self.broken:
            raise OSError('synthetic get failure')
        return self.records[task_id]


class SuccessorRecordsPinsTests(unittest.TestCase):
    def test_successors_are_returned_nearest_first(self):
        pred = {'task_id': tid(1)}
        task = {'task_id': tid(2), 'continues': tid(1)}
        first = {'task_id': tid(3), 'continues': tid(2)}
        second = {'task_id': tid(4), 'continues': tid(3)}
        third = {'task_id': tid(5), 'continues': tid(4)}
        unrelated = {'task_id': tid(99)}
        # Store order is reversed relative to the chain to prove link order.
        store = StubStore({
            tid(99): unrelated,
            tid(5): third,
            tid(4): second,
            tid(3): first,
            tid(2): task,
            tid(1): pred,
        })
        result = lineage_counts.successor_records(store, task, {tid(1), tid(2)})
        self.assertEqual(result, [first, second, third])

    def test_member_records_are_not_reread(self):
        pred = {'task_id': tid(1)}
        task = {'task_id': tid(2), 'continues': tid(1)}
        successor = {'task_id': tid(3), 'continues': tid(2)}
        members = {tid(1), tid(2)}
        store = StubStore({tid(1): pred, tid(2): task, tid(3): successor},
                          broken=members)
        result = lineage_counts.successor_records(store, task, members)
        self.assertEqual(result, [successor])
        self.assertEqual(store.get_calls, [tid(3)])

    def test_fork_at_predecessor_returns_none(self):
        pred = {'task_id': tid(1)}
        task = {'task_id': tid(2), 'continues': tid(1)}
        off_path = {'task_id': tid(3), 'continues': tid(1)}
        store = StubStore({tid(1): pred, tid(2): task, tid(3): off_path})
        self.assertIsNone(
            lineage_counts.successor_records(store, task, {tid(1), tid(2)}))

    def test_fork_at_task_returns_none(self):
        task = {'task_id': tid(1)}
        branch_a = {'task_id': tid(2), 'continues': tid(1)}
        branch_b = {'task_id': tid(3), 'continues': tid(1)}
        store = StubStore({tid(1): task, tid(2): branch_a, tid(3): branch_b})
        self.assertIsNone(
            lineage_counts.successor_records(store, task, {tid(1)}))

    def test_fork_at_later_task_returns_none(self):
        task = {'task_id': tid(1)}
        middle = {'task_id': tid(2), 'continues': tid(1)}
        branch_a = {'task_id': tid(3), 'continues': tid(2)}
        branch_b = {'task_id': tid(4), 'continues': tid(2)}
        store = StubStore({
            tid(1): task,
            tid(2): middle,
            tid(3): branch_a,
            tid(4): branch_b,
        })
        self.assertIsNone(
            lineage_counts.successor_records(store, task, {tid(1)}))

    def test_cycle_returns_none(self):
        task = {'task_id': tid(1)}
        first = {'task_id': tid(2), 'continues': tid(1)}
        second = {'task_id': tid(3), 'continues': tid(2)}
        loop = {'task_id': tid(2), 'continues': tid(3)}
        store = StubStore({
            tid(1): task,
            tid(2): first,
            tid(3): second,
            tid(4): loop,
        })
        self.assertIsNone(
            lineage_counts.successor_records(store, task, {tid(1)}))

    def test_chain_over_max_chain_returns_none(self):
        limit = lineage_counts.MAX_CHAIN
        records = {tid(1): {'task_id': tid(1)}}
        for number in range(2, limit + 1):
            records[tid(number)] = {'task_id': tid(number), 'continues': tid(number - 1)}
        store_at_limit = StubStore(records)
        self.assertEqual(
            len(lineage_counts.successor_records(store_at_limit, records[tid(1)], {tid(1)})),
            limit - 1)
        records[tid(limit + 1)] = {'task_id': tid(limit + 1), 'continues': tid(limit)}
        store_over_limit = StubStore(records)
        self.assertIsNone(
            lineage_counts.successor_records(store_over_limit, records[tid(1)], {tid(1)}))

    def test_store_task_ids_failure_returns_none(self):
        task = {'task_id': tid(1)}
        store = StubStore({tid(1): task}, ids_error=True)
        self.assertIsNone(
            lineage_counts.successor_records(store, task, {tid(1)}))

    def test_store_get_failure_returns_none(self):
        task = {'task_id': tid(1)}
        successor = {'task_id': tid(2), 'continues': tid(1)}
        store = StubStore({tid(1): task, tid(2): successor}, broken={tid(2)})
        self.assertIsNone(
            lineage_counts.successor_records(store, task, {tid(1)}))

    def test_non_dict_record_returns_none(self):
        task = {'task_id': tid(1)}
        store = StubStore({tid(1): task, tid(2): ['not', 'a', 'dict']})
        self.assertIsNone(
            lineage_counts.successor_records(store, task, {tid(1)}))

    def test_task_with_no_successor_returns_empty_list(self):
        task = {'task_id': tid(1)}
        unrelated = {'task_id': tid(2)}
        store = StubStore({tid(1): task, tid(2): unrelated})
        self.assertEqual(
            lineage_counts.successor_records(store, task, {tid(1)}), [])


if __name__ == '__main__':
    unittest.main()
