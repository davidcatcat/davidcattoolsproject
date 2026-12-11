"""#3830 T2: the one shared same-family reading (llmtool.same_family_verdict).

Design note docs/design/single-ai-mode-3830.md sections 3.2, 4.3 and 4.5.
Tests set the mode by replacing the policy reader
(``repair_policy.load_policy``), never by editing the repository policy.json.
No credential-shaped string is used. No subprocess, no network.
"""

import ast
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from llmtool import repair_policy, review_classify, same_family_verdict


_PACKAGE = Path(__file__).resolve().parent.parent / 'llmtool'
BASE = {
    'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 3,
    'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
    'test_fail_max': 5, 'review_fail_max': 6,
    'waiting_notify_after_hours': 24,
}
CLAUDE = frozenset({'claude'})
FOUND = {'author': 'claude', 'reviewer': 'claude'}
PASS = review_classify.WORD_PASS
FAIL = review_classify.WORD_FAIL


def _label(author='claude', reviewer='claude'):
    return f'LLMTOOL-SAME-FAMILY-REVIEW v1 author={author} reviewer={reviewer}'


def _pass(label=None):
    """Label, when given, is line 5 (after marker, Verdict, ACCEPT and binding)."""
    lines = ['marker placeholder', 'Verdict: PASS placeholder', 'ACCEPT placeholder',
             'LLMTOOL-REVIEW-BINDING placeholder']
    return '\n'.join(lines + ([label] if label else []) + ['Evidence: e'])


def _fail(label=None):
    """Label, when given, is line 4 (after marker, Verdict and binding)."""
    lines = ['marker placeholder', 'Verdict: FAIL placeholder',
             'LLMTOOL-REVIEW-BINDING placeholder']
    return '\n'.join(lines + ([label] if label else []) + ['Finding F1: f'])


def _mode(on):
    policy = dict(BASE) if on is None else dict(BASE, single_ai_mode=on)
    return patch.object(repair_policy, 'load_policy', return_value=policy)


class AcceptedLabelTests(unittest.TestCase):
    def ask(self, body, word, *, mode=True, families=CLAUDE, key='claude-reviewer'):
        with _mode(mode):
            return same_family_verdict.accepted_label(families, key, body, word)

    def test_a_labelled_same_family_pass_and_fail_give_the_field(self):
        self.assertEqual(self.ask(_pass(_label()), PASS), FOUND)
        self.assertEqual(self.ask(_fail(_label()), FAIL), FOUND)
        self.assertEqual(self.ask(_fail(_label()), FAIL, key='agy-reviewer'), FOUND)

    def test_every_other_case_is_no_field(self):
        cases = (
            ('mode off', _pass(_label()), PASS, {'mode': False}),
            ('mode absent', _pass(_label()), PASS, {'mode': None}),
            ('no label', _pass(), PASS, {}),
            ('PASS label read for a FAIL', _pass(_label()), FAIL, {}),
            ('FAIL label read for a PASS', _fail(_label()), PASS, {}),
            ('label after the findings', _fail() + '\n' + _label(), FAIL, {}),
            ('author differs', _pass(_label(author='codex')), PASS, {}),
            ('reviewer differs', _pass(_label(reviewer='codex')), PASS, {}),
            ('cross family', _pass(_label('codex', 'codex')), PASS,
             {'key': 'codex-reviewer'}),
            ('families unknown', _pass(_label()), PASS, {'families': None}),
            ('unknown word', _pass(_label()), review_classify.UNKNOWN, {}),
            ('non-str body', None, PASS, {}),
        )
        for name, body, word, options in cases:
            with self.subTest(case=name):
                self.assertIsNone(self.ask(body, word, **options))

    def test_the_label_is_not_read_with_the_mode_off(self):
        reader = Mock(return_value=FOUND)
        with patch.object(review_classify, 'read_same_family_label', reader):
            self.assertIsNone(self.ask(_pass(_label()), PASS, mode=False))
        reader.assert_not_called()


class CallerEntryTests(unittest.TestCase):
    def test_evidence_review_reads_no_task_with_the_mode_off(self):
        load = Mock(return_value={})
        with _mode(False):
            self.assertIsNone(same_family_verdict.evidence_review(
                load, 'claude-reviewer', _pass(_label()), PASS))
        load.assert_not_called()

    def test_task_review_reads_no_family_with_the_mode_off(self):
        with _mode(False), patch.object(
                same_family_verdict.task_completion, '_head_writer_families') as families:
            self.assertIsNone(same_family_verdict.task_review(_pass(_label()), {}))
        families.assert_not_called()

    def test_completion_family_answers(self):
        tc = same_family_verdict.task_completion
        cases = (
            ('cross family', True, True, True, _pass(_label()), (True, None)),
            ('same family, mode off', False, False, True, _pass(_label()), (False, None)),
            ('same family, no label', False, True, True, _pass(), (False, None)),
            ('same family, labelled', False, True, True, _pass(_label()), (True, FOUND)),
            ('not a verdict comment', False, True, False, _pass(_label()), (False, None)),
        )
        for name, compatible, mode, comment, body, expected in cases:
            load = Mock(return_value={})
            with self.subTest(case=name), _mode(mode), patch.object(
                    tc, '_review_task_family_compatible', return_value=compatible), \
                    patch.object(tc, '_head_writer_families', return_value=CLAUDE):
                self.assertEqual(same_family_verdict.completion_family(
                    load, 'claude-reviewer', body, PASS, comment), expected)
                load.assert_called()

    def test_the_field_is_added_only_when_it_applies(self):
        self.assertEqual(same_family_verdict.add_field({'a': 1}, None), {'a': 1})
        self.assertEqual(same_family_verdict.add_field({'a': 1}, FOUND),
                         {'a': 1, 'same_family_review': FOUND})


def _names(path):
    """Imported module names, attribute names and str constants of a module."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.ImportFrom):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.Constant) and type(node.value) is str:
            found.add(node.value)
    return found


class OnePlaceTests(unittest.TestCase):
    SHARED = {'single_ai_mode', 'same_family_allowed', 'read_same_family_label',
              'same_family_review'}

    def test_the_two_deciders_reach_the_reading_only_through_the_new_module(self):
        for name in ('review_result.py', 'task_completion.py'):
            with self.subTest(module=name):
                names = _names(_PACKAGE / name)
                self.assertIn('same_family_verdict', names)
                self.assertEqual(names & self.SHARED, set())
        self.assertTrue(self.SHARED - {'single_ai_mode'} <=
                        _names(_PACKAGE / 'same_family_verdict.py'))

    def test_the_callers_load_the_new_module_where_it_is_used(self):
        for name in ('review_result.py', 'task_completion.py'):
            tree = ast.parse((_PACKAGE / name).read_text(encoding='utf-8'))
            top = [node for node in tree.body
                   if isinstance(node, (ast.Import, ast.ImportFrom)) and
                   any(alias.name == 'same_family_verdict' for alias in node.names)]
            with self.subTest(module=name):
                self.assertEqual(top, [])


if __name__ == '__main__':
    unittest.main()
