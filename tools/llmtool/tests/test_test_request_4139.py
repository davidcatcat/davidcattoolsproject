"""#4139: answer how one run may test its own work.

The module is standalone: it uses no other ``llmtool`` module, and only
``developer_place_selection`` uses it (#4199).
"""

from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest

from llmtool import test_request as tr

PACKAGE = Path(__file__).resolve().parents[1] / 'llmtool'
MODULE = PACKAGE / 'test_request.py'


class AnswerTests(unittest.TestCase):
    def test_commands_on_and_place_listed_tests_in_the_run_directory(self):
        for allowed in (['run-1'], ('run-1', 'build-2')):
            with self.subTest(kind=type(allowed).__name__):
                self.assertEqual(
                    tr.resolve_test_route(True, 'run-1', allowed),
                    tr.TESTS_IN_RUN_DIRECTORY)

    def test_commands_on_and_place_not_listed_asks_for_a_test_request(self):
        cases = [
            ('another place listed', ['build-2']),
            ('empty list', []),
            ('empty tuple', ()),
        ]
        for name, allowed in cases:
            with self.subTest(name):
                self.assertEqual(
                    tr.resolve_test_route(True, 'run-1', allowed),
                    tr.TEST_REQUEST)

    def test_the_empty_list_is_the_default(self):
        self.assertEqual(tr.resolve_test_route(True, 'run-1'), tr.TEST_REQUEST)
        self.assertEqual(tr.DEFAULT_IN_RUN_PLACE_IDS, ())

    def test_commands_off_answers_no_tests_whatever_the_list(self):
        for allowed in (['run-1'], ['build-2'], [], ()):
            with self.subTest(allowed=allowed):
                self.assertEqual(
                    tr.resolve_test_route(False, 'run-1', allowed),
                    tr.NO_TESTS)

    def test_each_answer_is_a_named_value_of_the_module(self):
        answers = {
            tr.TESTS_IN_RUN_DIRECTORY, tr.TEST_REQUEST, tr.NO_TESTS,
        }
        self.assertEqual(len(answers), 3)
        self.assertNotIn(tr.INVALID, answers)


class RefusalTests(unittest.TestCase):
    def refused(self, commands_on, place_id, allowed):
        with self.assertRaises(tr.TestRequestError) as caught:
            tr.resolve_test_route(commands_on, place_id, allowed)
        error = caught.exception
        self.assertEqual(error.code, tr.INVALID)
        self.assertEqual(str(error), tr.INVALID)
        return str(error)

    def test_commands_value_that_is_not_exactly_true_or_false_is_refused(self):
        for value in (1, 0, 'true', 'false', None, [], 1.0):
            with self.subTest(value=repr(value)):
                message = self.refused(value, 'run-1', [])
                self.assertNotIn(repr(value), message)

    def test_place_id_outside_the_catalogue_form_is_refused(self):
        cases = [
            ('not text', 7),
            ('not text none', None),
            ('empty', ''),
            ('uppercase', 'Run-1'),
            ('underscore', 'run_1'),
            ('space', 'run 1'),
            ('leading digit', '1run'),
            ('leading hyphen', '-run'),
            ('dot', 'run.1'),
            ('too long', 'a' * 33),
        ]
        for name, value in cases:
            with self.subTest(name):
                message = self.refused(True, value, [])
                if isinstance(value, str) and value:
                    self.assertNotIn(value, message)

    def test_place_id_at_the_form_boundaries_is_accepted(self):
        for value in ('a', 'a1', 'run-1', 'a' + 'b' * 31):
            with self.subTest(value=value):
                self.assertEqual(
                    tr.resolve_test_route(True, value, [value]),
                    tr.TESTS_IN_RUN_DIRECTORY)

    def test_places_that_are_not_a_list_or_tuple_are_refused(self):
        for value in ('run-1', {'run-1'}, {'run-1': True}, None,
                      iter(['run-1'])):
            with self.subTest(kind=type(value).__name__):
                self.refused(True, 'run-1', value)

    def test_an_entry_that_is_not_a_catalogue_id_is_refused(self):
        for value in (['run-1', 'Bad'], [7], [None], [''], ['run_1'],
                      [['run-1']], [True]):
            with self.subTest(value=repr(value)):
                message = self.refused(True, 'run-1', value)
                if value == ['Bad']:
                    self.assertNotIn('Bad', message)


class StandaloneTests(unittest.TestCase):
    def test_module_uses_no_other_llmtool_module(self):
        source = MODULE.read_text(encoding='utf-8')
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(
                        alias.name == 'llmtool' or
                        alias.name.startswith('llmtool.'))
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertNotEqual((node.module or '').split('.')[0], 'llmtool')

    def test_only_the_place_selection_uses_it(self):
        # #4199: the Developer place selection answers the prompts' test line
        # with it; no other module of llmtool names it.
        users = sorted(
            path.relative_to(PACKAGE).as_posix()
            for path in PACKAGE.rglob('*.py')
            if path != MODULE and
            re.search(r'\btest_request\b', path.read_text(encoding='utf-8'))
        )
        self.assertEqual(users, ['developer_place_selection.py'])


class TestPlaceForRequestTests(unittest.TestCase):
    def test_a_first_ssh_place_gives_just_its_three_values(self):
        places = {'dev-1': {'kind': 'ssh', 'user': 'tester',
                            'host': 'box.example.test',
                            'repo_path': '/srv/git/project'}}
        self.assertEqual(
            tr.test_place_for_request(['dev-1'], places),
            {'user': 'tester', 'host': 'box.example.test',
             'repo_path': '/srv/git/project'})
        # The same answer when the ids come as a tuple.
        self.assertEqual(
            tr.test_place_for_request(('dev-1',), places),
            {'user': 'tester', 'host': 'box.example.test',
             'repo_path': '/srv/git/project'})

    def test_only_the_first_place_counts(self):
        places = {
            'web-1': {'kind': 'web', 'url': 'https://box.example.test'},
            'dev-1': {'kind': 'ssh', 'user': 'tester',
                      'host': 'box.example.test',
                      'repo_path': '/srv/git/project'},
        }
        self.assertIsNone(
            tr.test_place_for_request(['web-1', 'dev-1'], places))

    def test_every_other_case_gives_none(self):
        places = {'dev-1': {'kind': 'ssh', 'user': 'tester',
                            'host': 'box.example.test',
                            'repo_path': '/srv/git/project'}}
        missing_repo = {'dev-1': {'kind': 'ssh', 'user': 'tester',
                                  'host': 'box.example.test'}}
        cases = [
            ('an empty list', [], places),
            ('a first place of another kind', ['web-1'], places),
            ('an id the places do not hold', ['gone-1'], places),
            ('a place without repo_path', ['dev-1'], missing_repo),
            ('an id that is not text', [7], places),
        ]
        for name, head, mapping in cases:
            with self.subTest(name=name):
                self.assertIsNone(tr.test_place_for_request(head, mapping))

    def test_arguments_of_the_wrong_kind_give_none(self):
        places = {'dev-1': {'kind': 'ssh', 'user': 'tester',
                            'host': 'box.example.test',
                            'repo_path': '/srv/git/project'}}
        for head in ('dev-1', {'dev-1'}, {'dev-1': True}, None,
                     iter(['dev-1']), 7):
            with self.subTest(kind=type(head).__name__):
                self.assertIsNone(tr.test_place_for_request(head, places))
        for mapping in ({'dev-1'}, ('dev-1',), None):
            with self.subTest(kind=type(mapping).__name__):
                self.assertIsNone(tr.test_place_for_request(['dev-1'], mapping))

    def test_the_arguments_are_equal_before_and_after(self):
        head = ['dev-1', 'web-1']
        places = {
            'dev-1': {'kind': 'ssh', 'user': 'tester',
                      'host': 'box.example.test',
                      'repo_path': '/srv/git/project',
                      'note': 'kept out of the answer'},
            'web-1': {'kind': 'web', 'url': 'https://box.example.test'},
        }
        self.assertEqual(
            tr.test_place_for_request(head, places),
            {'user': 'tester', 'host': 'box.example.test',
             'repo_path': '/srv/git/project'})
        self.assertEqual(head, ['dev-1', 'web-1'])
        self.assertEqual(places, {
            'dev-1': {'kind': 'ssh', 'user': 'tester',
                      'host': 'box.example.test',
                      'repo_path': '/srv/git/project',
                      'note': 'kept out of the answer'},
            'web-1': {'kind': 'web', 'url': 'https://box.example.test'},
        })
        # The None answers leave their arguments unchanged too.
        self.assertIsNone(tr.test_place_for_request([], {}))
        self.assertEqual([], [])
        self.assertEqual({}, {})
        refused_head = 'dev-1'
        self.assertIsNone(tr.test_place_for_request(refused_head, places))
        self.assertEqual(refused_head, 'dev-1')


if __name__ == '__main__':
    unittest.main()
