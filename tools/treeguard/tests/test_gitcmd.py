"""Tests for the TreeGuard Git runner decision layer (issue #2787, G1).

Standard library only: unittest discovery finds this file in this directory
with no package marker file; no process is started, no Git executable,
network or file access is used, and the tests import the module under test
itself.  Per the owner test-data rule (#763 A), no credential-shaped string
appears anywhere in this module; no production check is disabled, bypassed
or weakened here.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from treeguard.gitcmd import (
    ALLOWED_GIT_SUBCOMMANDS,
    GIT_SUBCOMMAND_ALLOW_LIST,
    GitCommandDecision,
    REASON_ARGUMENT_NOT_A_STRING,
    REASON_SUBCOMMAND_EMPTY,
    REASON_SUBCOMMAND_NOT_A_STRING,
    REASON_SUBCOMMAND_NOT_ALLOWED,
    decide_git_command,
)


class TestAllowList(unittest.TestCase):
    """The allow-list holds exactly the subcommands R1-R9, B1 and P1 need."""

    def test_allow_list_matches_documented_requirements(self):
        # Every requirement R1-R9, B1 and P1 is covered by at least one
        # entry, and every entry carries the requirement it serves.
        expected = {
            'status': 'R4, R5, R8, R9',
            'rev-parse': 'R1, R2',
            'diff': 'R6',
            'log': 'R7',
            'cat-file': 'R3, B1, P1',
        }
        self.assertEqual(set(ALLOWED_GIT_SUBCOMMANDS), set(expected))
        self.assertEqual(set(GIT_SUBCOMMAND_ALLOW_LIST), set(expected))
        for subcommand, requirement in expected.items():
            with self.subTest(subcommand=subcommand):
                self.assertIn(subcommand, GIT_SUBCOMMAND_ALLOW_LIST)
                self.assertIsInstance(ALLOWED_GIT_SUBCOMMANDS[subcommand], str)
                self.assertTrue(ALLOWED_GIT_SUBCOMMANDS[subcommand].strip())
                for token in requirement.split(', '):
                    self.assertIn(token, ALLOWED_GIT_SUBCOMMANDS[subcommand])
        # No superfluous entry: everything allowed is documented.
        self.assertEqual(set(GIT_SUBCOMMAND_ALLOW_LIST),
                         set(ALLOWED_GIT_SUBCOMMANDS))

    def test_no_requirement_left_uncovered(self):
        # The full set of requirements the runner must serve; every one must
        # be named by an allow-list entry, and no entry may serve anything
        # else (tokens are the bare R/P/B codes, so prose words never match).
        import re
        required = set('R1 R2 R3 R4 R5 R6 R7 R8 R9 B1 P1'.split())
        pattern = re.compile(r'\b(R[1-9]|B[1-9]|P[1-9])\b')
        served = set()
        for purpose in ALLOWED_GIT_SUBCOMMANDS.values():
            served.update(pattern.findall(purpose))
        self.assertEqual(required, served)

    def test_common_subcommands_are_not_implicit(self):
        # Subcommands the requirements do not need are refused, not
        # implicitly allowed.
        for subcommand in ('add', 'commit', 'push', 'pull', 'fetch',
                           'init', 'clone', 'checkout', 'reset',
                           'rev-list', 'branch', 'remote'):
            with self.subTest(subcommand=subcommand):
                self.assertNotIn(subcommand, GIT_SUBCOMMAND_ALLOW_LIST)


class TestAllowedDecisions(unittest.TestCase):
    def test_allowed_subcommand_echoes_subcommand_and_args(self):
        for subcommand in sorted(ALLOWED_GIT_SUBCOMMANDS):
            with self.subTest(subcommand=subcommand):
                args = ['--format=%H', '--', 'HEAD']
                decision = decide_git_command(subcommand, args)
                self.assertIsInstance(decision, GitCommandDecision)
                self.assertTrue(decision.allowed)
                self.assertEqual(decision.reason, '')
                self.assertEqual(decision.subcommand, subcommand)
                self.assertEqual(decision.args, args)
                self.assertIsInstance(decision.args, list)

    def test_args_passed_unchanged(self):
        args = ['-b', 'origin/main', '--', '--']
        self.assertEqual(decide_git_command('rev-parse', args).args, args)

    def test_default_args_is_empty_list(self):
        decision = decide_git_command('status')
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.args, [])
        self.assertIsInstance(decision.args, list)

    def test_allowed_result_does_not_mutate_or_alias_input(self):
        args = ['-b', 'origin/main']
        decision = decide_git_command('rev-parse', tuple(args))
        self.assertEqual(decision.args, args)
        self.assertIsNot(decision.args, args)
        decision.args.append('--mutated')
        self.assertEqual(args, ['-b', 'origin/main'])

    def test_allowed_decision_carries_no_refusal_reason(self):
        decision = decide_git_command('log', ['--oneline'])
        self.assertTrue(decision.allowed)
        self.assertNotIn(decision.reason,
                         (REASON_SUBCOMMAND_NOT_A_STRING,
                          REASON_SUBCOMMAND_EMPTY,
                          REASON_SUBCOMMAND_NOT_ALLOWED,
                          REASON_ARGUMENT_NOT_A_STRING))


class TestRefusedDecisions(unittest.TestCase):
    def test_empty_subcommand_is_refused(self):
        decision = decide_git_command('')
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, REASON_SUBCOMMAND_EMPTY)

    def test_subcommand_not_on_allow_list_is_refused(self):
        decision = decide_git_command('push', ['origin', 'main'])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, REASON_SUBCOMMAND_NOT_ALLOWED)

    def test_non_string_subcommand_is_refused(self):
        for bad in (None, 7, 0, b'status', ['status'], ('status',),
                    type('NoStr', (), {})()):
            with self.subTest(value=bad):
                decision = decide_git_command(bad)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason, REASON_SUBCOMMAND_NOT_A_STRING)

    def test_uppercase_allowed_name_is_not_allowed(self):
        # Matching is exact: the same subcommand in the wrong case is a
        # subcommand the requirements do not ask for.
        decision = decide_git_command('STATUS')
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, REASON_SUBCOMMAND_NOT_ALLOWED)

    def test_non_string_argument_is_refused(self):
        for bad in (None, 1, True, b'-b', [7], 0.5, ('status',)):
            with self.subTest(value=bad):
                decision = decide_git_command('status', ['--porcelain', bad])
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason, REASON_ARGUMENT_NOT_A_STRING)

    def test_bool_is_not_a_string(self):
        # bool is an int subclass, not a str: both positions must refuse it.
        self.assertEqual(decide_git_command(True).reason,
                         REASON_SUBCOMMAND_NOT_A_STRING)
        self.assertEqual(decide_git_command('status', [True]).reason,
                         REASON_ARGUMENT_NOT_A_STRING)

    def test_non_iterable_args_is_refused_with_argument_reason(self):
        # An argument list that is not iterable cannot be all strings.
        self.assertEqual(decide_git_command('status', None).reason,
                         REASON_ARGUMENT_NOT_A_STRING)

    def test_check_order_is_stable(self):
        # Subcommand checks precede argument checks.
        self.assertEqual(decide_git_command(None, ['x']).reason,
                         REASON_SUBCOMMAND_NOT_A_STRING)
        self.assertEqual(decide_git_command('', [None]).reason,
                         REASON_SUBCOMMAND_EMPTY)
        self.assertEqual(decide_git_command('push', [None]).reason,
                         REASON_SUBCOMMAND_NOT_ALLOWED)

    def test_refusal_never_answers_allowed(self):
        # The refusal set never answers an allowed request, in either order.
        refused = (REASON_SUBCOMMAND_NOT_A_STRING,
                   REASON_SUBCOMMAND_EMPTY,
                   REASON_SUBCOMMAND_NOT_ALLOWED,
                   REASON_ARGUMENT_NOT_A_STRING)
        for subcommand, args in (('push', ['origin']),
                                 ('', []),
                                 (None, []),
                                 (7, []),
                                 ('status', [7]),
                                 ('status', [b'-b']),
                                 ('status', None)):
            decision = decide_git_command(subcommand, args)
            with self.subTest(subcommand=subcommand, args=args):
                self.assertFalse(decision.allowed)
                self.assertIn(decision.reason, refused)
                self.assertNotIn(decision.reason, ('', None))
        for subcommand in sorted(ALLOWED_GIT_SUBCOMMANDS):
            decision = decide_git_command(subcommand, [])
            with self.subTest(subcommand=subcommand):
                self.assertTrue(decision.allowed)
                self.assertNotIn(decision.reason, refused)


class TestReasonStrings(unittest.TestCase):
    """The refusal reasons are plain, stable upper-case strings here."""

    REASONS = (REASON_SUBCOMMAND_NOT_A_STRING, REASON_SUBCOMMAND_EMPTY,
               REASON_SUBCOMMAND_NOT_ALLOWED, REASON_ARGUMENT_NOT_A_STRING)

    def test_reasons_are_plain_stable_uppercase_strings(self):
        for reason in self.REASONS:
            self.assertIsInstance(reason, str)
            self.assertTrue(reason.isupper())
            self.assertNotIn(' ', reason)

    def test_reasons_are_stable_across_calls(self):
        self.assertEqual(decide_git_command(None).reason,
                         REASON_SUBCOMMAND_NOT_A_STRING)
        self.assertEqual(decide_git_command('').reason, REASON_SUBCOMMAND_EMPTY)
        self.assertEqual(decide_git_command('push').reason,
                         REASON_SUBCOMMAND_NOT_ALLOWED)
        self.assertEqual(decide_git_command('status', [None]).reason,
                         REASON_ARGUMENT_NOT_A_STRING)

    def test_reasons_are_defined_in_this_module(self):
        # Plain string literals, not re-exports from the outcome-code module
        # of the open slice (PR #3550): the module's only import is
        # dataclasses from the standard library.
        import ast
        import inspect
        import treeguard.gitcmd as mod
        source = inspect.getsource(mod)
        for reason in self.REASONS:
            self.assertIn("= '%s'" % reason, source)
        tree = ast.parse(source)
        import_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                import_names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                import_names.add(node.module or '')
        self.assertEqual(import_names, {'dataclasses'})


class TestModuleIsPure(unittest.TestCase):
    """The module runs no process, reads no file, builds no environment."""

    def test_module_imports_standard_library_only_and_stays_pure(self):
        import inspect
        import treeguard.gitcmd as mod
        source = inspect.getsource(mod)
        banned = ('subprocess', 'os.system', 'popen', 'open(', 'socket',
                  'http', 'urllib', 'requests', 'tempfile')
        for token in banned:
            self.assertNotIn(token, source.lower(),
                             'gitcmd.py must not use %r' % token)
        self.assertEqual(set(mod.__all__),
                         {'ALLOWED_GIT_SUBCOMMANDS',
                          'GIT_SUBCOMMAND_ALLOW_LIST',
                          'GitCommandDecision',
                          'REASON_ARGUMENT_NOT_A_STRING',
                          'REASON_SUBCOMMAND_EMPTY',
                          'REASON_SUBCOMMAND_NOT_A_STRING',
                          'REASON_SUBCOMMAND_NOT_ALLOWED',
                          'decide_git_command'})


if __name__ == '__main__':
    unittest.main()
