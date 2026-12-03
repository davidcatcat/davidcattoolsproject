"""#3309: pin the observable behaviour of ``llmtool.review_origins``.

The review modules that read repository identity through
``review_origins`` (``review_trust``, ``trusted_repository``,
``trusted_slug``, ``origin_allowed``,
``host_policy_reference_pattern`` and ``actions_run_pattern``) are covered
here. ``review_trust_fixture.use_trust`` patches ``trust.load_trust`` for
every call, so no real ``trust.json`` is ever read.
"""

import re
import unittest
from unittest.mock import patch

from llmtool import review_origins, trust
import review_trust_fixture

_ACTIONS_HOST = 'https://github.com/'
_COMMENT_SUFFIX = '#issuecomment-'
_RUNS_PATH = '/actions/runs/'


def _comment_url(slug, issue, comment_id=None):
    url = 'https://github.com/' + slug + '/issues/' + str(issue)
    if comment_id is not None:
        url += _COMMENT_SUFFIX + str(comment_id)
    return url


class TrustPassThroughTest(unittest.TestCase):
    def setUp(self):
        self._patcher = review_trust_fixture.use_trust()
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()

    def test_review_trust_returns_the_loaded_config(self):
        self.assertIs(review_origins.review_trust(), trust.load_trust())

    def test_trusted_repository_returns_the_repository_mapping(self):
        config = review_trust_fixture.make_trust()
        with review_trust_fixture.use_trust(config):
            self.assertIs(review_origins.trusted_repository(),
                          config.repository)

    def test_trusted_slug_reads_the_slug_key(self):
        self.assertEqual(review_origins.trusted_slug(),
                         review_trust_fixture.OWNER_SLUG)


class TrustRefusalTest(unittest.TestCase):
    def test_refusal_carries_the_trust_code(self):
        exc = object.__new__(trust.TrustError)
        exc.code = 'TRUST_BAD_MODE'
        with patch.object(trust, 'load_trust', side_effect=exc):
            with self.assertRaises(trust.TrustError) as raised:
                review_origins.review_trust()
        self.assertEqual(raised.exception.review_code, 'TRUST_BAD_MODE')


class OriginAllowedTest(unittest.TestCase):
    def setUp(self):
        self._patcher = review_trust_fixture.use_trust()
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()

    def _config(self):
        return review_trust_fixture.make_trust(
            slug='acme/odd.repo+name',
            origins=('git@github.com:acme/odd.repo+name.git',))

    def test_exact_membership_is_true(self):
        config = self._config()
        self.assertTrue(review_origins.origin_allowed(
            config.repository['allowed_origins'][0]))
        self.assertTrue(review_origins.origin_allowed(
            'https://github.com/' + review_trust_fixture.OWNER_SLUG + '.git'))

    def test_near_misses_are_false_without_normalisation(self):
        with review_trust_fixture.use_trust():
            slug = review_trust_fixture.OWNER_SLUG
            self.assertFalse(review_origins.origin_allowed(
                'https://github.com/' + slug + '.git/'))
            self.assertFalse(review_origins.origin_allowed(
                'https://github.com/' + slug + '.git#fragment'))
            self.assertFalse(review_origins.origin_allowed(
                'HTTPS://github.com/' + slug + '.git'))
            self.assertFalse(review_origins.origin_allowed(
                'https://github.com/' + slug + '.git '))

    def test_non_string_values_are_false(self):
        with review_trust_fixture.use_trust():
            for value in (None, 7, b'git@github.com:acme/x.git',
                          ('git@github.com:acme/x.git',)):
                self.assertFalse(review_origins.origin_allowed(value),
                                 repr(value))


class HostPolicyReferencePatternTest(unittest.TestCase):
    def test_matches_a_comment_url_for_the_fixture_slug_and_issue(self):
        config = review_trust_fixture.make_trust()
        with review_trust_fixture.use_trust(config):
            pattern = review_origins.host_policy_reference_pattern()
        slug = config.repository['slug']
        issue = config.repository['approval_refs'][
            'reviewer_host_policy_issue']
        self.assertTrue(re.fullmatch(pattern,
                                     _comment_url(slug, issue, 42)).group(0))
        self.assertTrue(re.fullmatch(pattern,
                                     _comment_url(slug, issue,
                                                  9007199254740993)).group(0))

    def test_rejects_another_slug_issue_or_missing_comment_id(self):
        config = review_trust_fixture.make_trust()
        with review_trust_fixture.use_trust(config):
            pattern = review_origins.host_policy_reference_pattern()
        slug = config.repository['slug']
        issue = config.repository['approval_refs'][
            'reviewer_host_policy_issue']
        self.assertIsNone(re.fullmatch(pattern, _comment_url('acme/other',
                                                             issue, 42)))
        self.assertIsNone(re.fullmatch(pattern,
                                       _comment_url(slug, issue + 1, 42)))
        self.assertIsNone(re.fullmatch(pattern, _comment_url(slug, issue)))
        self.assertIsNone(re.fullmatch(pattern, _comment_url(slug, issue + 1)))
        self.assertIsNone(re.fullmatch(pattern, 'https://github.com/'
                                               + slug + '/issues/'
                                               + str(issue)))


class SlugEscapingTest(unittest.TestCase):
    SLUG = 'acme/odd.repo+name'

    def test_metacharacters_are_escaped_in_both_patterns(self):
        config = review_trust_fixture.make_trust(slug=self.SLUG)
        with review_trust_fixture.use_trust(config):
            host_pattern = review_origins.host_policy_reference_pattern()
            run_pattern = review_origins.actions_run_pattern()
        slug = config.repository['slug']
        self.assertEqual(re.fullmatch(host_pattern,
                                      _comment_url(slug, 120, 7)).group(0),
                         _comment_url(slug, 120, 7))
        self.assertIsNone(re.fullmatch(host_pattern,
                                       _comment_url('acme/odd.xrepo+name',
                                                    120, 7)))
        self.assertIsNone(re.fullmatch(host_pattern,
                                       _comment_url('acme/odd.repo+namex',
                                                    120, 7)))
        base = _ACTIONS_HOST + slug + _RUNS_PATH
        self.assertTrue(re.fullmatch(run_pattern, base + '31').group(0))
        self.assertIsNone(re.fullmatch(run_pattern, base + '31/extra'))


class ActionsRunPatternTest(unittest.TestCase):
    def setUp(self):
        self._patcher = review_trust_fixture.use_trust()
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()

    def _url(self, run_id):
        return (_ACTIONS_HOST + review_trust_fixture.OWNER_SLUG + _RUNS_PATH
                + run_id)

    def test_run_ids_of_one_to_twenty_digits_are_accepted(self):
        pattern = review_origins.actions_run_pattern()
        for run_id in ['1'] + [str(10 ** digits - 1)
                               for digits in range(2, 21)]:
            self.assertTrue(re.fullmatch(pattern, self._url(run_id)).group(0),
                            run_id)

    def test_other_run_ids_are_rejected(self):
        pattern = review_origins.actions_run_pattern()
        for run_id in ('0', '01', '0' + '7' * 19, '1' * 21, '31/extra',
                       '', '-3', '3a'):
            self.assertIsNone(re.fullmatch(pattern, self._url(run_id)),
                              run_id)


if __name__ == '__main__':
    unittest.main()
