"""#3989: TreeGuard reconcile findings are trusted only in one exact shape."""

import copy
import json
import unittest

from llmtool import treeguard_findings as f


def _encoded(**value):
    return json.dumps(value)


class ParseFindingsTests(unittest.TestCase):
    def test_consistent_with_an_empty_list_is_trusted_and_returns_nothing(self):
        fields = {'findings': []}
        self.assertEqual(f.parse_findings(f.CONSISTENT, fields), [])

    def test_disagreements_return_each_item_and_reasons_in_the_given_order(self):
        fields = {'findings': [
            _encoded(item='second', reasons=['r2', 'r3']),
            _encoded(item='first', reasons=['r1']),
        ]}
        self.assertEqual(
            f.parse_findings(f.DISAGREEMENTS_FOUND, fields),
            [{'item': 'second', 'reasons': ['r2', 'r3']},
             {'item': 'first', 'reasons': ['r1']}],
        )

    def test_another_code_is_not_trusted(self):
        for code in ('UNKNOWN', '', None, 7):
            with self.subTest(code=code):
                self.assertIsNone(f.parse_findings(code, {'findings': []}))

    def test_a_missing_or_wrongly_typed_field_is_not_trusted(self):
        good = _encoded(item='thing', reasons=['why'])
        cases = {
            'missing findings': {},
            'findings not a list': {'findings': good},
            'findings none': {'findings': None},
            'extra field': {'findings': [], 'other': []},
            'fields not an object': [('findings', [])],
        }
        for label, fields in cases.items():
            with self.subTest(label=label):
                self.assertIsNone(f.parse_findings(f.CONSISTENT, fields))

    def test_a_string_that_is_not_one_json_object_is_not_trusted(self):
        good = _encoded(item='thing', reasons=[])
        cases = {
            'not json': 'not json',
            'an array': '[]',
            'null': 'null',
            'a number': '0',
            'a plain string': '"text"',
            'two objects': good + good,
            'trailing text': good + 'x',
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self.assertIsNone(f.parse_findings(
                    f.DISAGREEMENTS_FOUND, {'findings': [text]}))

    def test_an_object_with_a_missing_extra_or_wrongly_typed_field_is_not_trusted(self):
        cases = {
            'missing item': _encoded(reasons=[]),
            'missing reasons': _encoded(item='thing'),
            'extra field': _encoded(item='thing', reasons=[], extra=1),
            'item not a string': _encoded(item=1, reasons=[]),
            'item empty': _encoded(item='', reasons=[]),
            'reasons not a list': _encoded(item='thing', reasons='why'),
            'reason not a string': _encoded(item='thing', reasons=[1]),
            'duplicate key': '{"item": "thing", "item": "other", "reasons": []}',
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self.assertIsNone(f.parse_findings(
                    f.DISAGREEMENTS_FOUND, {'findings': [text]}))

    def test_consistent_with_findings_is_not_trusted(self):
        good = _encoded(item='thing', reasons=['why'])
        self.assertIsNone(f.parse_findings(f.CONSISTENT, {'findings': [good]}))

    def test_disagreements_with_none_is_not_trusted(self):
        self.assertIsNone(f.parse_findings(
            f.DISAGREEMENTS_FOUND, {'findings': []}))

    def test_one_bad_finding_untrusts_the_whole_answer(self):
        good = _encoded(item='thing', reasons=['why'])
        self.assertIsNone(f.parse_findings(f.DISAGREEMENTS_FOUND, {
            'findings': [good, _encoded(item='', reasons=[])]}))

    def test_the_input_is_never_changed(self):
        findings = [_encoded(item='thing', reasons=['why'])]
        fields = {'findings': findings}
        snapshot = copy.deepcopy(fields)
        result = f.parse_findings(f.DISAGREEMENTS_FOUND, fields)
        self.assertIsNot(result, findings)
        self.assertEqual(result, [{'item': 'thing', 'reasons': ['why']}])
        self.assertEqual(fields, snapshot)

        for code, untrusted in ((f.CONSISTENT, {'findings': [findings[0]]}),
                                ('UNKNOWN', {'findings': findings})):
            with self.subTest(code=code):
                before = copy.deepcopy(untrusted)
                self.assertIsNone(f.parse_findings(code, untrusted))
                self.assertEqual(untrusted, before)


class CodeForItemTests(unittest.TestCase):
    def test_a_worktree_reads_only_its_own_findings(self):
        self.assertEqual(f.code_for_item([]), f.CONSISTENT)
        self.assertEqual(f.code_for_item([{'item': 'thing', 'reasons': ['why']}]),
                         f.DISAGREEMENTS_FOUND)


if __name__ == '__main__':
    unittest.main()
