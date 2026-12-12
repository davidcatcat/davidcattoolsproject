"""#3830 T1: the single-AI mode value, its reader, the same-family question
and the same-family label reader (docs/design/single-ai-mode-3830.md sections
2, 3.1 and 4.1 to 4.3).

Tests set the mode by replacing the policy source (``repair_policy.policy_path``
or ``repair_policy.load_policy``), never by editing the repository policy.json.
No credential-shaped string is used. No subprocess, no network.
"""

import ast
import importlib
import itertools
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import repair_policy, review_classify, single_ai_mode
from llmtool.errors import LLMToolError


_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
_PACKAGE = _LLMTOOL_ROOT / 'llmtool'
_REPO_POLICY = _LLMTOOL_ROOT / 'policy.json'
_KEY = 'single_ai_mode'

BASE = {
    'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 3,
    'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
    'test_fail_max': 5, 'review_fail_max': 6,
    'waiting_notify_after_hours': 24,
}


class _PolicyFiles(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'policy.json'

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding='utf-8')
        return self.path


class PolicyValueTests(_PolicyFiles):
    def test_exact_true_and_false_load(self):
        for value in (True, False):
            with self.subTest(value=value):
                policy = repair_policy.load_policy(self.write(dict(BASE, **{_KEY: value})))
                self.assertIs(policy[_KEY], value)

    def test_any_other_value_refuses_policy_invalid(self):
        for value in (1, 0, 'true', None, [True], {'on': True}, 1.0):
            with self.subTest(value=value):
                path = self.write(dict(BASE, **{_KEY: value}))
                with self.assertRaises(LLMToolError) as raised:
                    repair_policy.load_policy(path)
                self.assertEqual(str(raised.exception), 'POLICY_INVALID')

    def test_misspelt_key_refuses_policy_invalid(self):
        for key in ('single_ai_mod', 'Single_AI_Mode', 'single-ai-mode'):
            with self.subTest(key=key):
                path = self.write(dict(BASE, **{key: True}))
                with self.assertRaises(LLMToolError) as raised:
                    repair_policy.load_policy(path)
                self.assertEqual(str(raised.exception), 'POLICY_INVALID')

    def test_absent_value_loads_and_the_mode_is_off(self):
        path = self.write(BASE)
        self.assertNotIn(_KEY, repair_policy.load_policy(path))
        with patch.object(repair_policy, 'policy_path', return_value=path):
            self.assertIs(single_ai_mode.enabled(), False)


class ModeReaderTests(_PolicyFiles):
    def test_a_changed_policy_source_changes_the_answer_without_restart(self):
        with patch.object(repair_policy, 'policy_path', return_value=self.path):
            self.write(dict(BASE, **{_KEY: True}))
            self.assertIs(single_ai_mode.enabled(), True)
            self.write(dict(BASE, **{_KEY: False}))
            self.assertIs(single_ai_mode.enabled(), False)
            self.write(dict(BASE, **{_KEY: True}))
            self.assertIs(single_ai_mode.enabled(), True)
            self.write(BASE)
            self.assertIs(single_ai_mode.enabled(), False)

    def test_a_malformed_value_is_never_on(self):
        with patch.object(repair_policy, 'policy_path', return_value=self.path):
            self.write(dict(BASE, **{_KEY: 'true'}))
            self.assertIs(single_ai_mode.enabled(), False)

    def test_the_reader_loads_the_policy_at_each_call(self):
        with patch.object(repair_policy, 'load_policy',
                          return_value=dict(BASE, **{_KEY: True})) as loaded:
            single_ai_mode.enabled()
            single_ai_mode.enabled()
        self.assertEqual(loaded.call_count, 2)


class SameFamilyQuestionTests(unittest.TestCase):
    def ask(self, mode, families, key):
        policy = dict(BASE) if mode is None else dict(BASE, **{_KEY: mode})
        with patch.object(repair_policy, 'load_policy', return_value=policy):
            return single_ai_mode.same_family_allowed(families, key)

    def test_yes_only_with_the_mode_on_and_a_known_same_family_reviewer(self):
        self.assertIs(self.ask(True, frozenset({'claude'}), 'claude-reviewer'), True)
        self.assertIs(self.ask(True, frozenset({'claude'}), 'agy-reviewer'), True)
        self.assertIs(self.ask(True, {'codex', 'claude'}, 'codex-reviewer'), True)

    def test_every_other_case_is_no(self):
        cases = (
            ('mode off', False, frozenset({'claude'}), 'claude-reviewer'),
            ('mode absent', None, frozenset({'claude'}), 'claude-reviewer'),
            ('families unknown', True, None, 'claude-reviewer'),
            ('families empty', True, frozenset(), 'claude-reviewer'),
            ('families not a set', True, ['claude'], 'claude-reviewer'),
            ('empty family', True, frozenset({'claude', ''}), 'claude-reviewer'),
            ('non-str family', True, frozenset({'claude', 1}), 'claude-reviewer'),
            ('cross family', True, frozenset({'claude'}), 'codex-reviewer'),
            ('unknown key', True, frozenset({'claude'}), 'other-reviewer'),
            ('non-str key', True, frozenset({'claude'}), None),
        )
        for name, mode, families, key in cases:
            with self.subTest(case=name):
                self.assertIs(self.ask(mode, families, key), False)

    def test_a_policy_that_refuses_is_no(self):
        with patch.object(repair_policy, 'load_policy',
                          side_effect=LLMToolError('POLICY_INVALID')):
            self.assertIs(single_ai_mode.same_family_allowed(
                frozenset({'claude'}), 'claude-reviewer'), False)


LABEL = 'LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude'
MARKER = '<!-- review marker placeholder -->'
VERDICT_PASS = 'Verdict: PASS placeholder'
VERDICT_FAIL = 'Verdict: FAIL placeholder'
ACCEPT = 'ACCEPT placeholder'
BINDING = 'LLMTOOL-REVIEW-BINDING placeholder'
RULING_MARKER = '<!-- ruling marker placeholder -->'
RULING_HEADER = 'Ruling: F1 UPHELD placeholder'
RULING_BINDING = 'LLMTOOL-REVIEW-BINDING ruling placeholder'
FOUND = {'author': 'claude', 'reviewer': 'claude'}


def _pass(label=LABEL):
    return '\n'.join((MARKER, VERDICT_PASS, ACCEPT, BINDING, label, 'Evidence: e'))


def _fail(label=LABEL):
    return '\n'.join((MARKER, VERDICT_FAIL, BINDING, label, 'Finding F1: f'))


def _ruling(label=LABEL):
    return '\n'.join((RULING_MARKER, '', RULING_HEADER, RULING_BINDING, '', label,
                      'Reason: r'))


class LabelReaderTests(unittest.TestCase):
    read = staticmethod(review_classify.read_same_family_label)

    def test_label_is_read_at_each_fixed_place(self):
        self.assertEqual(self.read(_pass(), review_classify.LABEL_PLACE_PASS), FOUND)
        self.assertEqual(self.read(_fail(), review_classify.LABEL_PLACE_OTHER_VERDICT),
                         FOUND)
        self.assertEqual(self.read(_ruling(), review_classify.LABEL_PLACE_RULING), FOUND)
        self.assertEqual(
            self.read(_fail().replace('\n', '\r\n'),
                      review_classify.LABEL_PLACE_OTHER_VERDICT), FOUND)

    def test_author_and_reviewer_family_are_given(self):
        text = _fail('LLMTOOL-SAME-FAMILY-REVIEW v1 author=codex reviewer=claude')
        self.assertEqual(self.read(text, review_classify.LABEL_PLACE_OTHER_VERDICT),
                         {'author': 'codex', 'reviewer': 'claude'})

    def test_missing_label_is_no_label(self):
        self.assertIsNone(self.read(
            '\n'.join((MARKER, VERDICT_PASS, ACCEPT, BINDING, 'Evidence: e')),
            review_classify.LABEL_PLACE_PASS))
        self.assertIsNone(self.read(
            '\n'.join((MARKER, VERDICT_FAIL, BINDING)),
            review_classify.LABEL_PLACE_OTHER_VERDICT))
        self.assertIsNone(self.read(
            '\n'.join((RULING_MARKER, RULING_HEADER, RULING_BINDING)),
            review_classify.LABEL_PLACE_RULING))

    def test_malformed_label_is_no_label(self):
        for label in (
                'LLMTOOL-SAME-FAMILY-REVIEW v2 author=claude reviewer=claude',
                'LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude',
                'LLMTOOL-SAME-FAMILY-REVIEW v1 reviewer=claude author=claude',
                'LLMTOOL-SAME-FAMILY-REVIEW v1 author=Claude reviewer=claude',
                'LLMTOOL-SAME-FAMILY-REVIEW v1 author= reviewer=claude',
                'LLMTOOL-SAME-FAMILY-REVIEW  v1 author=claude reviewer=claude',
                'LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude extra',
                ' LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude',
                LABEL + ' '):
            with self.subTest(label=label):
                self.assertIsNone(self.read(_fail(label),
                                            review_classify.LABEL_PLACE_OTHER_VERDICT))

    def test_misplaced_or_repeated_label_is_no_label(self):
        cases = (
            # A PASS-place label read at the other-verdict place, and back.
            (_pass(), review_classify.LABEL_PLACE_OTHER_VERDICT),
            (_fail(), review_classify.LABEL_PLACE_PASS),
            # Inside the header, between the ACCEPT and binding lines.
            ('\n'.join((MARKER, VERDICT_PASS, ACCEPT, LABEL, BINDING, 'Evidence: e')),
             review_classify.LABEL_PLACE_PASS),
            # After the evidence instead of straight after the header.
            ('\n'.join((MARKER, VERDICT_FAIL, BINDING, 'Finding F1: f', LABEL)),
             review_classify.LABEL_PLACE_OTHER_VERDICT),
            # In a ruling, as the fifth non-empty line.
            ('\n'.join((RULING_MARKER, RULING_HEADER, RULING_BINDING, 'Reason: r', LABEL)),
             review_classify.LABEL_PLACE_RULING),
            # At its place but repeated later.
            (_fail() + '\n' + LABEL, review_classify.LABEL_PLACE_OTHER_VERDICT),
        )
        for text, place in cases:
            with self.subTest(text=text, place=place):
                self.assertIsNone(self.read(text, place))

    def test_bad_input_is_no_label_and_never_raises(self):
        for text, place in ((None, review_classify.LABEL_PLACE_PASS),
                            (b'bytes', review_classify.LABEL_PLACE_PASS),
                            ('', review_classify.LABEL_PLACE_RULING),
                            (_pass(), 'unknown_place'),
                            (_pass(), None),
                            (_pass(), ['pass_verdict'])):
            with self.subTest(text=text, place=place):
                self.assertIsNone(self.read(text, place))


def _uses(tree):
    """True when a module imports single_ai_mode or names the label reader."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name.split('.')[-1] == 'single_ai_mode' for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or '').split('.')[-1] == 'single_ai_mode':
                return True
            if any(alias.name in ('single_ai_mode', 'read_same_family_label')
                   for alias in node.names):
                return True
        elif isinstance(node, ast.Attribute) and node.attr in (
                'single_ai_mode', 'read_same_family_label'):
            return True
        elif isinstance(node, ast.Name) and node.id == 'read_same_family_label':
            return True
    return False


class BoundaryTests(unittest.TestCase):
    # T1's own modules, then exactly the modules the design note (section 8)
    # assigns to T2 through T6, plus T2's one new module holding the shared
    # same-family reading. No other module may use the mode or the label.
    WRITTEN = frozenset((
        'repair_policy_limits.py', 'review_classify.py', 'single_ai_mode.py',
        'review_result.py', 'task_completion.py',                       # T2
        'same_family_verdict.py',                                       # T2 (new)
        'task_advance.py',                                              # T3
        'review_repair.py', 'dispute_arbiter.py',                       # T4
        'task_submission_cli.py', 'direct_reassignment.py', 'task_store.py',  # T5
        'review_dispatch.py',                                           # T6
    ))
    # The mode module, the family module it builds on, T2's shared module and
    # its two users.
    FAMILY_MODULES = ('single_ai_mode', 'reviewer_families', 'same_family_verdict',
                      'task_completion', 'review_result')

    def test_the_allowed_set_is_exactly_the_design_note_modules(self):
        self.assertEqual(len(self.WRITTEN), 13)
        self.assertNotIn('review_transcript.py', self.WRITTEN)
        self.assertNotIn('reviewer_families.py', self.WRITTEN)

    def test_family_modules_load_in_any_order(self):
        package = sys.modules['llmtool']
        saved_modules = {name: module for name, module in sys.modules.items()
                         if name.startswith('llmtool.')}
        saved_attrs = dict(vars(package))

        def drop():
            for name in [name for name in sys.modules if name.startswith('llmtool.')]:
                del sys.modules[name]
            # A submodule left as a package attribute would satisfy
            # ``from . import name`` without loading it, so the next order
            # would not start from a clean package.
            for name in [name for name, value in vars(package).items()
                         if isinstance(value, types.ModuleType) and
                         getattr(value, '__name__', '').startswith('llmtool.')]:
                delattr(package, name)

        try:
            for order in itertools.permutations(self.FAMILY_MODULES):
                with self.subTest(order=order):
                    drop()
                    for name in order:
                        importlib.import_module('llmtool.' + name)
        finally:
            drop()
            sys.modules.update(saved_modules)
            for name in [name for name in vars(package) if name not in saved_attrs]:
                delattr(package, name)
            for name, value in saved_attrs.items():
                setattr(package, name, value)

    def test_no_other_module_uses_the_new_module_or_the_label_reader(self):
        users = []
        for path in sorted(_PACKAGE.rglob('*.py')):
            if '__pycache__' in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            if _uses(tree):
                users.append(path.relative_to(_PACKAGE).as_posix())
        self.assertTrue(set(users) <= self.WRITTEN, users)

    def test_the_detector_sees_an_importer(self):
        for source in ('from . import single_ai_mode\n',
                       'from .single_ai_mode import enabled\n',
                       'import llmtool.single_ai_mode\n',
                       'x = review_classify.read_same_family_label(t, p)\n'):
            with self.subTest(source=source):
                self.assertTrue(_uses(ast.parse(source)))
        self.assertFalse(_uses(ast.parse('from . import review_classify\n')))

    def test_the_repository_policy_does_not_carry_the_value(self):
        data = json.loads(_REPO_POLICY.read_text(encoding='utf-8'))
        self.assertNotIn(_KEY, data)


if __name__ == '__main__':
    unittest.main()
