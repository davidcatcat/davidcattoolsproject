"""Tests for ``llmtool.target_branch_suggest.suggest_target_branch``.

Two test classes. Made-up branch names only. The function is pure
(no I/O), so the tests call it directly and check that every refusal
returns the fixed code, which never shows the refused value. Both
classes exercise the same registration design rule:
``suggest_target_branch`` applies the length and charset half itself
and the ``git check-ref-format`` half via the existing target-branch
validator ``project_github_identity._valid_target_branch``.

Every test runs with its own temporary home directory: ``setUp`` creates a
temp directory, starts a patched ``os.environ`` with ``HOME`` set to it
and ``XDG_STATE_HOME`` and ``XDG_CONFIG_HOME`` set to directories
inside it, and the cleanup registered in ``setUp`` stops the patch and
removes the temp directory, so no test in this file creates or reads
anything in the real home.
"""

import os
import tempfile
import unittest
from types import MappingProxyType
from unittest import mock

from llmtool.project_github_identity import _valid_target_branch
from llmtool.target_branch_suggest import (INVALID_BRANCH,
                                           suggest_target_branch)


class _TempHomeCase(unittest.TestCase):
    def setUp(self):
        # Temp home first (before the env patch): with the temp
        # directory still on the real filesystem, the created
        # directory can never end up inside the patched HOME.
        self._tmp_home = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_home.cleanup)
        home = self._tmp_home.name
        # patch.dict restores the whole environment on stop.
        environ = mock.patch.dict(os.environ, {
            'HOME': home,
            'XDG_STATE_HOME': os.path.join(home, 'state'),
            'XDG_CONFIG_HOME': os.path.join(home, 'config'),
        })
        environ.start()
        self.addCleanup(environ.stop)


_OTHER = {'default_branch': 'other'}

# Every branch value the suggest tests accept. They must also be
# accepted by the project_github_identity.py target-branch validator
# (the check-ref-format half of the design rule).
VALID_BRANCHES = (
    'main',
    'release/2.0',
    'feature/x_y-z.1',
    '1',
    'a' * 200,
)


class TargetBranchSuggestTest(_TempHomeCase):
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
            'a//b',             # consecutive slashes (check-ref-format)
            'a/.b',             # path component starts with a dot
            'a/b.lock/c',       # .lock component that is not the last
        )
        for value in invalid_forms:
            with self.subTest(value=value):
                self.assertRefuses({'default_branch': value}, {})

    def test_refusal_code_never_shows_the_value(self):
        value = 'a' * 201
        code = suggest_target_branch({'default_branch': value}, {})
        self.assertEqual(code, INVALID_BRANCH)
        self.assertNotIn(value, code)


class TargetBranchSuggestAgreementTest(_TempHomeCase):
    def test_accepted_values_also_pass_the_validator(self):
        # Every value the suggest tests accept must also be accepted
        # by the project_github_identity.py target-branch validator,
        # which owns the check-ref-format half of the design rule.
        for branch in VALID_BRANCHES:
            with self.subTest(branch=branch):
                self.assertEqual(suggest_target_branch(
                    {'default_branch': branch}, {}),
                    branch)
                self.assertTrue(_valid_target_branch(branch), branch)
