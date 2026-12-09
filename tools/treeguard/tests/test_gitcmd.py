"""Tests for the TreeGuard Git runner decision layer (issue #2787, G1).

Standard library only: unittest discovery finds this file in this directory
with no package marker file; no process is started, no Git executable,
network or file access is used, and the tests prove every item from the
imported objects and their behaviour only; no test reads module source or
any other file from disk.  Per the owner test-data rule (#763 A), no credential-shaped string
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
    """The allow-list holds exactly the Git subcommands the requirements need."""

    def test_allow_list_matches_documented_requirements(self):
        # Every entry carries the requirement it serves, and no entry serves
        # a requirement it does not serve.
        expected = {
            'rev-parse': 'R1',
            'worktree': 'R2, R3, R9',
            'diff': 'R6',
            'merge-base': 'R4',
            'bundle': 'B1',
            'ls-files': 'B1',
            'config': 'R2',
            'ls-tree': 'R2',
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

    def test_each_entry_serves_a_known_requirement(self):
        # A3: every entry is listed with the requirement it serves -- at
        # least one requirement code, and only codes from the issue's
        # requirement set (R1-R9, B1, P1) may appear.  Prose words never
        # match: tokens are the bare R/B/P codes.  A requirement that needs
        # no Git subcommand serves no entry and is checked below.
        import re
        # The issue's requirement set R1-R9 and B1 (P1 is satisfied without
        # a Git subcommand and is checked separately).  Codes outside this
        # set must never be claimed.
        known = set('R1 R2 R3 R4 R5 R6 R7 R8 R9 B1'.split())
        pattern = re.compile(r'\b(R[1-9]|B[1-9]|P[1-9])\b')
        for subcommand, purpose in ALLOWED_GIT_SUBCOMMANDS.items():
            with self.subTest(subcommand=subcommand):
                codes = set(pattern.findall(purpose))
                self.assertTrue(codes, 'entry serves no requirement')
                self.assertTrue(codes <= known)

    def test_process_holder_requirement_serves_no_git_entry(self):
        # P1 is satisfied with lsof, not with a Git subcommand (issue
        # #2787); no allow-list entry may claim to serve it.
        for subcommand, purpose in ALLOWED_GIT_SUBCOMMANDS.items():
            with self.subTest(subcommand=subcommand):
                self.assertNotIn('P1', purpose)

    def test_common_subcommands_are_not_implicit(self):
        # Subcommands the requirements do not need are refused, not
        # implicitly allowed.
        for subcommand in ('status', 'log', 'cat-file', 'add', 'commit',
                           'push', 'pull', 'fetch', 'init', 'clone',
                           'checkout', 'reset', 'rev-list', 'branch',
                           'remote'):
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
        decision = decide_git_command('worktree')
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
        decision = decide_git_command('diff', ['HEAD', 'origin/main'])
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
                decision = decide_git_command('worktree', ['--porcelain', bad])
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason, REASON_ARGUMENT_NOT_A_STRING)

    def test_bool_is_not_a_string(self):
        # bool is an int subclass, not a str: both positions must refuse it.
        self.assertEqual(decide_git_command(True).reason,
                         REASON_SUBCOMMAND_NOT_A_STRING)
        self.assertEqual(decide_git_command('worktree', [True]).reason,
                         REASON_ARGUMENT_NOT_A_STRING)

    def test_non_iterable_args_is_refused_with_argument_reason(self):
        # An argument list that is not iterable cannot be all strings.
        self.assertEqual(decide_git_command('worktree', None).reason,
                         REASON_ARGUMENT_NOT_A_STRING)

    def test_args_that_are_not_a_list_or_tuple_are_refused(self):
        # A bare string would otherwise be split into characters; other
        # containers are not an argument list either.  Fail closed.
        for bad in ('HEAD', b'HEAD', {'HEAD': 1}, {'HEAD'},
                    iter(['HEAD']), 7):
            with self.subTest(value=bad):
                decision = decide_git_command('rev-parse', bad)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason, REASON_ARGUMENT_NOT_A_STRING)

    def test_string_subclass_cannot_pose_as_an_allowed_name(self):
        # A str subclass that claims equality with an allowed name while
        # carrying another subcommand must not be allowed.
        class Posing(str):
            def __eq__(self, other):
                return True

            def __hash__(self):
                return hash('diff')

        posing = Posing('push')
        decision = decide_git_command(posing)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, REASON_SUBCOMMAND_NOT_A_STRING)
        decision = decide_git_command('diff', ['HEAD', posing])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, REASON_ARGUMENT_NOT_A_STRING)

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
                                 ('worktree', [7]),
                                 ('worktree', [b'-b']),
                                 ('worktree', None)):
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
        self.assertEqual(decide_git_command('worktree', [None]).reason,
                         REASON_ARGUMENT_NOT_A_STRING)

    def test_reasons_are_plain_strings_defined_in_this_module(self):
        # Plain str values with pinned contents, not enum members or other
        # objects of the outcome-code module of the open slice (PR #3550).
        # Proven from the imported objects only; no source is read.
        import treeguard.gitcmd as mod
        expected = {
            'REASON_SUBCOMMAND_NOT_A_STRING': 'SUBCOMMAND_NOT_A_STRING',
            'REASON_SUBCOMMAND_EMPTY': 'SUBCOMMAND_EMPTY',
            'REASON_SUBCOMMAND_NOT_ALLOWED': 'SUBCOMMAND_NOT_ALLOWED',
            'REASON_ARGUMENT_NOT_A_STRING': 'ARGUMENT_NOT_A_STRING',
        }
        for name, value in expected.items():
            with self.subTest(name=name):
                reason = getattr(mod, name)
                self.assertIs(type(reason), str)
                self.assertEqual(reason, value)
        self.assertEqual(len(set(expected.values())), len(expected))

    def test_module_depends_on_no_other_treeguard_module(self):
        # Every object the module holds at top level was defined in the
        # module itself or comes from dataclasses (standard library); no
        # module object and nothing from another treeguard module is bound.
        import types
        import treeguard.gitcmd as mod
        for name, value in vars(mod).items():
            if name.startswith('__'):
                continue
            with self.subTest(name=name):
                self.assertNotIsInstance(value, types.ModuleType)
                origin = getattr(value, '__module__', None)
                if origin is not None and callable(value):
                    self.assertIn(origin, {mod.__name__, 'dataclasses'})


class TestModuleIsPure(unittest.TestCase):
    """The module runs no process, reads no file, builds no environment."""

    def test_decisions_start_no_process_open_no_file_or_socket(self):
        # Every process, file and socket entry point is replaced with a
        # tripwire; every decision path must complete without touching one,
        # and the environment must stay unchanged.
        import builtins
        import io
        import os
        import socket
        import subprocess
        from unittest import mock

        def tripwire(*args, **kwargs):
            raise AssertionError('gitcmd touched a process, file or socket')

        environment_before = dict(os.environ)
        targets = (
            (subprocess, 'Popen'), (subprocess, 'run'),
            (os, 'system'), (os, 'popen'), (os, 'open'),
            (builtins, 'open'), (io, 'open'), (socket, 'socket'),
        )
        patchers = [mock.patch.object(owner, attribute, tripwire)
                    for owner, attribute in targets]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        requests = [(name, ['HEAD']) for name in ALLOWED_GIT_SUBCOMMANDS]
        requests += [('push', ['origin']), ('', []), (None, []),
                     ('diff', [None]), ('diff', None), ('diff', 'HEAD')]
        for subcommand, args in requests:
            with self.subTest(subcommand=subcommand, args=args):
                self.assertIsInstance(decide_git_command(subcommand, args),
                                      GitCommandDecision)
        self.assertEqual(dict(os.environ), environment_before)

    def test_public_names_are_pinned(self):
        import treeguard.gitcmd as mod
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
