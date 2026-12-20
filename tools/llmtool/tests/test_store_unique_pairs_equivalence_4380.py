"""#4380: TaskStore._unique_pairs gives the same result as on main.

The hook in llmtool/task_store.py TaskStore._unique_pairs now builds the dict
in one step and compares its size with the pair count. These tests pin that it
returns the same dict (keys, values, key order) as main's per-key loop, and the
same TASK_STORE_INVALID refusal on any repeated key. No timing assertion.
"""
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore


class _MainRefusal(Exception):
    pass


def _main_unique_pairs(pairs):
    """Reference copy of the hook as on main 1af680a7 (refusal stubbed)."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise _MainRefusal()
        result[key] = value
    return result


def _parse(hook, text):
    return json.loads(text, object_pairs_hook=hook)


class UniquePairsEquivalenceTests(unittest.TestCase):
    def assert_same_dict(self, text):
        expected = _parse(_main_unique_pairs, text)
        actual = _parse(TaskStore._unique_pairs, text)
        self.assertEqual(actual, expected)
        self.assertEqual(list(actual), list(expected))
        return actual

    def assert_same_refusal(self, text):
        with self.assertRaises(_MainRefusal):
            _parse(_main_unique_pairs, text)
        with self.assertRaises(LLMToolError) as caught:
            _parse(TaskStore._unique_pairs, text)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_STORE_INVALID')

    def test_empty_object(self):
        self.assertEqual(self.assert_same_dict('{}'), {})
        self.assertEqual(TaskStore._unique_pairs([]), {})

    def test_one_key(self):
        self.assertEqual(self.assert_same_dict('{"alpha": 1}'), {'alpha': 1})

    def test_many_keys_keep_given_order(self):
        keys = ['zeta', 'alpha', 'mid', 'beta', 'omega', 'a1', 'a0']
        text = '{' + ', '.join(
            '"%s": %d' % (key, index) for index, key in enumerate(keys)) + '}'
        actual = self.assert_same_dict(text)
        self.assertEqual(list(actual), keys)
        self.assertEqual([actual[key] for key in keys], list(range(len(keys))))

    def test_nested_objects_without_repeat_match(self):
        self.assert_same_dict(
            '{"outer": {"b": [1, {"y": null, "x": true}], "a": "text"}, "n": 2}')

    def test_repeated_key_with_equal_value_refused(self):
        self.assert_same_refusal('{"alpha": 1, "beta": 2, "alpha": 1}')

    def test_repeated_key_with_different_value_refused(self):
        self.assert_same_refusal('{"alpha": 1, "alpha": 2}')

    def test_repeated_key_in_nested_object_refused(self):
        self.assert_same_refusal('{"outer": {"inner": 1, "inner": 1}}')


class UniquePairsThroughStoreTests(unittest.TestCase):
    """A record read through TaskStore._read_raw_at uses the same hook."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.directory = self.store._dirfd(True)
        self.addCleanup(os.close, self.directory)
        self.task_id = uuid.uuid4().hex

    def _write(self, text):
        fd = os.open(self.task_id + '.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     0o600, dir_fd=self.directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(text.encode('utf-8'))

    def test_nested_record_without_repeat_reads_same_dict(self):
        text = ('{"task_id": "%s", "outer": {"second": 2, "first": {"k": 1}}}'
                % self.task_id)
        self._write(text)
        value, raw = self.store._read_raw_at(self.directory, self.task_id)
        expected = _parse(_main_unique_pairs, text)
        self.assertEqual(value, expected)
        self.assertEqual(list(value['outer']), ['second', 'first'])
        self.assertEqual(raw, text.encode('utf-8'))

    def test_repeat_in_nested_object_refused_through_store(self):
        text = ('{"task_id": "%s", "outer": {"inner": 1, "inner": 1}}'
                % self.task_id)
        self._write(text)
        with self.assertRaises(LLMToolError) as caught:
            self.store._read_raw_at(self.directory, self.task_id)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_STORE_INVALID')


if __name__ == '__main__':
    unittest.main()
