"""Tests for ``llmtool.target_branch_suggest.suggest_target_branch``.

One test class. Made-up branch names only. The function is pure (no I/O),
so the tests call it directly and check that every refusal returns the
fixed code, which never shows the refused value.
"""

import unittest
from types import MappingProxyType

from llmtool.target_branch_suggest import (INVALID_BRANCH,
                                           suggest_target_branch)

_OTHER = {'default_branch': 'other'}


class TargetBranchSuggestTest(unittest.TestCase):
    def assertRefuses(self, repository, mapping):
        code = suggest_target_branch(repository, mapping)
        self.assertEqual(code, INVALID_BRANCH)

    def test_valid_default_branch_is_suggested(self):
        for branch in ('main', 'release/2.0', 'feature/x_y-z.1', '1'):
            with self.subTest(branch=branch):
                repository = {'full_name': 'example/example',
                              'id': 1,
                              'default_branch': branch}
                for mapping in ({}, _OTHER, MappingProxyType({})):
                    self.assertEqual(
                        suggest_target_branch(repository, mapping), branch)

    def test_boundary_length_200_is_suggested(self):
        branch = 'a' * 200
        self.assertEqual(suggest_target_branch({'default_branch': branch},
                                               {}),
                         branch)

    def test_mapping_inputs_are_accepted(self):
        self.assertEqual(suggest_target_branch(
            {'default_branch': 'main'}, MappingProxyType({})),
            'main')
        self.assertEqual(suggest_target_branch(
            {'default_branch': 'main'},
            MappingProxyType({'default_branch': 'other'})),
            'main')
        self.assertEqual(suggest_target_branch(
            MappingProxyType({'default_branch': 'release/2.0'}), {}),
            'release/2.0')

    def test_differing_repository_inputs_give_their_own_branch(self):
        self.assertEqual(
            suggest_target_branch({'default_branch': 'main'}, _OTHER),
            'main')
        self.assertEqual(
            suggest_target_branch({'default_branch': 'release/2.0'}, {}),
            'release/2.0')
        self.assertEqual(
            suggest_target_branch(
                {'full_name': 'example/example', 'id': 1,
                 'default_branch': 'feature/x_y-z.1'},
                {'default_branch': 'other', 'target': 'main'}),
            'feature/x_y-z.1')

    def test_missing_key_refuses_with_fixed_code(self):
        self.assertRefuses({}, {})
        self.assertRefuses({'other_key': 'main'}, _OTHER)

    def test_wrong_value_types_refuse_with_fixed_code(self):
        for value in (3, 3.0, None, True, ['main'], b'main',
                      {'default_branch': 'main'}):
            with self.subTest(value=value):
                self.assertRefuses({'default_branch': value}, {})

    def test_wrong_repository_or_mapping_type_refuses(self):
        self.assertRefuses(None, {})
        self.assertRefuses(['default_branch'], {})
        self.assertRefuses({'default_branch': 'main'}, None)
        self.assertRefuses({'default_branch': 'main'}, 'main')

    def test_each_invalid_form_refuses_with_fixed_code(self):
        invalid_forms = (
            '',                 # shorter than 1 character
            'a' * 201,          # longer than 200 characters
            '.hidden',          # starts with a dot
            'main.',            # ends with a dot
            '-main',            # starts with a hyphen
            'main branch',      # space is not allowed
            'ma\xcaf',          # non-ASCII letter is not allowed
            'main\n',           # trailing newline (regression for $ anchor)
            'a..b',             # two consecutive dots
            'a/..b',            # two consecutive dots after a slash
            'main/',            # ends with a slash
            'package.lock',     # ends with .lock
            'a/b.lock',         # ends with .lock after a slash
        )
        for value in invalid_forms:
            with self.subTest(value=value):
                self.assertRefuses({'default_branch': value}, {})

    def test_refusal_code_never_shows_the_value(self):
        value = 'a' * 201
        code = suggest_target_branch({'default_branch': value}, {})
        self.assertEqual(code, INVALID_BRANCH)
        self.assertNotIn(value, code)
