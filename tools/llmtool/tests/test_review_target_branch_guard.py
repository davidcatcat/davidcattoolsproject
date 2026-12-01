"""Synthetic unit tests for pure review target-branch guard helpers."""
import unittest

from llmtool.errors import LLMToolError
from llmtool.project_github_identity import _valid_target_branch
from llmtool.review_target_branch_guard import (
    check_host_authorship_branch,
    check_registered_agent_branch_prefix,
    check_review_observation_branch,
    validate_target_branch,
)


class ReviewTargetBranchGuardTests(unittest.TestCase):
    def _assert_refused(self, fn, *args, expected_code, hidden_value=None):
        with self.assertRaises(LLMToolError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.review_code, expected_code)
        if hidden_value is not None:
            self.assertNotIn(hidden_value, str(caught.exception))

    def test_validate_target_branch_accepts_valid_synthetic_names(self):
        for name in ('main', 'develop', 'release/v1.0', 'trunk_2', 'refs/release'):
            with self.subTest(name=name):
                self.assertEqual(validate_target_branch(name), name)

    def test_validate_target_branch_rejects_missing_or_malformed_names(self):
        bad_names = (
            '',
            None,
            123,
            'refs/heads/main',
            'refs/heads/develop',
            ' develop',
            'develop ',
            'bad branch',
            'bad..branch',
            'a//b',
            'a@{b}',
            'a\\b',
            'a~1',
            'a^2',
            'a:b',
            'a?b',
            'a*b',
            'a[0]',
            '-leading-dash',
            '/leading-slash',
            '.leading-dot',
            'trailing-slash/',
            'trailing-dot.',
            'branch.lock',
            'dir/.hidden',
            'dir/sub.lock',
            '@',
            'bad\nbranch',
        )
        for bad in bad_names:
            with self.subTest(bad=bad):
                hidden = bad if isinstance(bad, str) and bad else None
                self._assert_refused(
                    validate_target_branch,
                    bad,
                    expected_code='PROJECT_TARGET_BRANCH_INVALID',
                    hidden_value=hidden,
                )

    def test_main_target_branch_matches_fixed_main_checks(self):
        self._assert_refused(
            check_review_observation_branch,
            'main',
            'main',
            expected_code='REVIEW_BRANCH_INVALID',
            hidden_value='main',
        )
        self.assertEqual(check_review_observation_branch('feat/synth-1', 'main'), 'feat/synth-1')

        self._assert_refused(
            check_registered_agent_branch_prefix,
            'main',
            'main',
            expected_code='REVIEW_REGISTRATION_INVALID',
            hidden_value='main',
        )
        self.assertEqual(
            check_registered_agent_branch_prefix('feat/writer-', 'main'),
            'feat/writer-',
        )

        self._assert_refused(
            check_host_authorship_branch,
            'main',
            'main',
            expected_code='REVIEW_IDENTITY_NOT_ATTESTED',
            hidden_value='main',
        )
        self.assertEqual(
            check_host_authorship_branch('feat/writer-a', 'main'),
            'feat/writer-a',
        )

    def test_custom_target_branch_rejects_target_and_allows_main_or_feature(self):
        for target in ('release/synth-target', 'refs/release'):
            cases = (
                (check_review_observation_branch, 'REVIEW_BRANCH_INVALID'),
                (check_registered_agent_branch_prefix, 'REVIEW_REGISTRATION_INVALID'),
                (check_host_authorship_branch, 'REVIEW_IDENTITY_NOT_ATTESTED'),
            )
            for fn, code in cases:
                with self.subTest(target=target, fn=fn.__name__):
                    self._assert_refused(fn, target, target, expected_code=code, hidden_value=target)
                    self.assertEqual(fn('main', target), 'main')
                    self.assertEqual(fn('feat/synth-work', target), 'feat/synth-work')

    def test_empty_or_non_string_candidate_branches_fail_closed(self):
        cases = (
            (check_review_observation_branch, 'REVIEW_BRANCH_INVALID'),
            (check_registered_agent_branch_prefix, 'REVIEW_REGISTRATION_INVALID'),
            (check_host_authorship_branch, 'REVIEW_IDENTITY_NOT_ATTESTED'),
        )
        for fn, code in cases:
            for bad in ('', None, 42):
                with self.subTest(fn=fn.__name__, bad=bad):
                    self._assert_refused(fn, bad, 'develop', expected_code=code)

    def test_invalid_target_branch_fails_closed_even_for_feature_branch(self):
        for fn in (
            check_review_observation_branch,
            check_registered_agent_branch_prefix,
            check_host_authorship_branch,
        ):
            for bad_target in ('', None, 'refs/heads/develop'):
                with self.subTest(fn=fn.__name__, bad_target=bad_target):
                    hidden = bad_target if isinstance(bad_target, str) and bad_target else None
                    self._assert_refused(
                        fn,
                        'feat/synth-work',
                        bad_target,
                        expected_code='PROJECT_TARGET_BRANCH_INVALID',
                        hidden_value=hidden,
                    )

    def test_validate_target_branch_matches_project_validator_decisions(self):
        class SyntheticBranchStr(str):
            pass

        accepted_by_project_validator = (
            'release/\xa0v1',
            'feat/synth\u2003work',
            SyntheticBranchStr('release/synth-sub'),
        )
        for name in accepted_by_project_validator:
            with self.subTest(accepted=name):
                self.assertTrue(_valid_target_branch(name))
                self.assertEqual(validate_target_branch(name), name)
                self._assert_refused(
                    check_review_observation_branch,
                    name,
                    name,
                    expected_code='REVIEW_BRANCH_INVALID',
                    hidden_value=str(name),
                )
                self._assert_refused(
                    check_registered_agent_branch_prefix,
                    name,
                    name,
                    expected_code='REVIEW_REGISTRATION_INVALID',
                    hidden_value=str(name),
                )
                self._assert_refused(
                    check_host_authorship_branch,
                    name,
                    name,
                    expected_code='REVIEW_IDENTITY_NOT_ATTESTED',
                    hidden_value=str(name),
                )

        refused_by_project_validator = (
            'refs/heads/main',
            'a//b',
            'dir/.hidden',
            'dir/sub.lock',
            '-leading',
            '@',
            'bad branch',
        )
        for name in refused_by_project_validator:
            with self.subTest(refused=name):
                self.assertFalse(_valid_target_branch(name))
                self._assert_refused(
                    validate_target_branch,
                    name,
                    expected_code='PROJECT_TARGET_BRANCH_INVALID',
                    hidden_value=name,
                )
