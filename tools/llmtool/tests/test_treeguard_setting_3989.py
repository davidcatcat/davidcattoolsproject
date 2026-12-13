"""#3989: which of the four worktree operations TreeGuard does.

Pins the module contract of ``llmtool/treeguard_setting.py``:

* without a setting all four operations are enabled for TreeGuard;
* a valid setting hands over exactly the operations it names, one at a
  time;
* a malformed setting, or one naming anything unknown, is refused with
  the stable reason TREEGUARD_SETTING_INVALID and hands nothing over.

The module under test is a pure function of the setting text it is
given; the test therefore checks the real behaviour directly and needs
no mocking. The module is located from this test file, never from the
cwd or HOME. The test data is plain settings text only: it contains no
password-, API-key-, token- or other credential-shaped strings, so no
#981 synthetic-data exception is needed.
"""

import importlib.util
import json
import unittest
from pathlib import Path


def _load_module():
    path = (Path(__file__).resolve().parent.parent
            / 'llmtool' / 'treeguard_setting.py')
    spec = importlib.util.spec_from_file_location('treeguard_setting', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


treeguard_setting = _load_module()

ALL_FALSE = dict.fromkeys(treeguard_setting.OPERATIONS, False)
STABLE_REASON = 'TREEGUARD_SETTING_INVALID'


def setting_json(operations):
    return json.dumps({'schema_version': 1, 'operations': list(operations)})


class NoSettingTests(unittest.TestCase):
    def test_without_a_setting_every_operation_is_enabled(self):
        for call in (lambda: treeguard_setting.operations(),
                     lambda: treeguard_setting.operations(None)):
            with self.subTest(call=call):
                self.assertEqual(call(), dict.fromkeys(treeguard_setting.OPERATIONS, True))

    def test_the_four_operations_are_the_worktree_operations(self):
        self.assertEqual(treeguard_setting.OPERATIONS,
                         ('create', 'retire', 'rebind', 'reconcile'))
        self.assertEqual(set(treeguard_setting.OPERATIONS),
                         set(ALL_FALSE))


class ValidSettingTests(unittest.TestCase):
    def test_empty_list_disables_all_four(self):
        self.assertEqual(treeguard_setting.operations(setting_json([])), ALL_FALSE)

    def test_the_setting_hands_over_exactly_create(self):
        self.assertEqual(
            treeguard_setting.operations(setting_json(['create'])),
            {'create': True, 'retire': False,
             'rebind': False, 'reconcile': False})

    def test_the_setting_hands_over_exactly_retire(self):
        self.assertEqual(
            treeguard_setting.operations(setting_json(['retire'])),
            {'create': False, 'retire': True,
             'rebind': False, 'reconcile': False})

    def test_the_setting_hands_over_exactly_rebind(self):
        self.assertEqual(
            treeguard_setting.operations(setting_json(['rebind'])),
            {'create': False, 'retire': False,
             'rebind': True, 'reconcile': False})

    def test_the_setting_hands_over_exactly_reconcile(self):
        self.assertEqual(
            treeguard_setting.operations(setting_json(['reconcile'])),
            {'create': False, 'retire': False,
             'rebind': False, 'reconcile': True})

    def test_the_setting_hands_over_a_subset_in_any_order(self):
        self.assertEqual(
            treeguard_setting.operations(setting_json(['reconcile', 'create'])),
            {'create': True, 'retire': False,
             'rebind': False, 'reconcile': True})

    def test_the_setting_hands_over_all_four(self):
        self.assertEqual(
            treeguard_setting.operations(setting_json(
                ['create', 'retire', 'rebind', 'reconcile'])),
            {'create': True, 'retire': True,
             'rebind': True, 'reconcile': True})

    def test_the_answers_come_back_per_operation_in_fixed_order(self):
        result = treeguard_setting.operations(setting_json(['retire']))
        self.assertEqual(tuple(result), treeguard_setting.OPERATIONS)
        self.assertTrue(all(type(answer) is bool
                            for answer in result.values()))


class RefusalTests(unittest.TestCase):
    def assertRefused(self, setting_text):
        """The text is refused, with the stable reason, and hands nothing over."""
        with self.assertRaises(treeguard_setting.TreeGuardSettingRefused) as caught:
            treeguard_setting.operations(setting_text)
        self.assertEqual(caught.exception.reason,
                         treeguard_setting.SETTING_INVALID, setting_text)
        self.assertEqual(caught.exception.reason, STABLE_REASON)

    def test_malformed_setting_is_refused(self):
        malformed = (
            '',                                    # empty
            'not json at all',                     # not JSON
            'null',                                # JSON, not the shape
            '[]',                                  # JSON array
            '42',                                  # JSON number
            '"create"',                            # JSON string
            '{"schema_version": 1, "operations": ["create"]',  # truncated
            '{"schema_version": 1, "schema_version": 2, '
            '"operations": ["create"]}',           # duplicate key
            '{"schema_version": 1, "operations": {}}',         # wrong type
            '{"schema_version": 1, "operations": ["create"], '
            '"extra": true}',                      # unknown top-level key
            '{"schema_version": 2, "operations": ["create"]}',
            '{"schema_version": 1, "operations": ["create", "create"]}',
            '{"schema_version": 1, "operations": [42]}',
            '{"schema_version": 1, "operations": [null]}',
        )
        for text in malformed:
            with self.subTest(setting=text):
                self.assertRefused(text)

    def test_unknown_operation_name_is_refused(self):
        for name in ('drop', 'merge', 'CREATE', ' create', 'create ',
                     'worktree-create'):
            self.assertRefused(setting_json([name]))

    def test_an_overlong_setting_is_refused(self):
        base = setting_json(['create'])
        self.assertRefused(base + ' ' * (treeguard_setting.MAX_CHARS
                                         - len(base) + 1))
        # Padding to exactly MAX_CHARS is still valid JSON and is kept.
        padded = base + ' ' * (treeguard_setting.MAX_CHARS - len(base))
        self.assertEqual(len(padded), treeguard_setting.MAX_CHARS)
        self.assertEqual(
            treeguard_setting.operations(padded)['create'], True)

    def test_non_text_setting_is_refused(self):
        for value in (42, b'{}', {'schema_version': 1}):
            self.assertRefused(value)


if __name__ == '__main__':
    unittest.main()
