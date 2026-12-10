"""Issue #3989: treeguard_answer.classify reads one TreeGuard answer.

A done and a refused answer are read with their code and their other
fields; a missing line, a malformed line and a kind that does not
match the status are not trusted. The tests exercise the pure
function only: no command is run and no file is read.
"""

import json
import unittest

from llmtool import treeguard_answer


def answer_line(kind, code, **fields):
    payload = {'kind': kind, 'code': code}
    payload.update(fields)
    return json.dumps(payload)


def not_trusted(reason):
    return treeguard_answer.Result('not_trusted', None, {}, reason)


class DoneTests(unittest.TestCase):
    def test_ok_with_status_zero_is_done_with_code_and_fields(self):
        answer = answer_line('ok', 'ok-1', path='a/b.py', count=3)
        result = treeguard_answer.classify(answer, 0)
        self.assertEqual(
            result,
            treeguard_answer.Result(
                'done', 'ok-1', {'path': 'a/b.py', 'count': 3}, None))


class RefusedTests(unittest.TestCase):
    def test_refused_with_status_one_is_refused_with_code_and_fields(self):
        answer = answer_line('refused', 'refused-2', note='no write allowed')
        result = treeguard_answer.classify(answer, 1)
        self.assertEqual(
            result,
            treeguard_answer.Result(
                'refused', 'refused-2', {'note': 'no write allowed'}, None))


class NotTrustedTests(unittest.TestCase):
    def test_missing_line_is_not_trusted(self):
        self.assertEqual(
            treeguard_answer.classify(None, 0),
            not_trusted('missing line'))

    def test_blank_line_is_not_trusted(self):
        self.assertEqual(
            treeguard_answer.classify('  \n', 0),
            not_trusted('missing line'))

    def test_malformed_line_is_not_trusted(self):
        for line in ('{not json', '[1, 2]', '"ok"', '123'):
            self.assertEqual(
                treeguard_answer.classify(line, 0),
                not_trusted('malformed line'),
                line)

    def test_kind_that_does_not_match_the_status_is_not_trusted(self):
        self.assertEqual(
            treeguard_answer.classify(answer_line('ok', 'ok-1'), 1),
            not_trusted('kind and status do not match'))
        self.assertEqual(
            treeguard_answer.classify(answer_line('refused', 'refused-2'), 0),
            not_trusted('kind and status do not match'))

    def test_unrecognized_kind_is_not_trusted(self):
        self.assertEqual(
            treeguard_answer.classify(answer_line('warn', 'warn-1'), 0),
            not_trusted('unrecognized kind'))
        self.assertEqual(
            treeguard_answer.classify('{"code": "ok-1"}', 0),
            not_trusted('unrecognized kind'))


if __name__ == '__main__':
    unittest.main()
