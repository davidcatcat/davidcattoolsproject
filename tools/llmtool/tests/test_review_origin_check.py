"""Tests for the pure review origin checks.

All values are synthetic. The checks reuse ``origin_url_check`` and only
translate its refusal code; they perform no file, Git, gh or network access.
"""

import unittest
from unittest import mock

from llmtool import review_origin_check
from llmtool.errors import LLMToolError
from llmtool.review_origin_check import (
    verify_registered_agent_origin,
    verify_review_repository_origin,
)

HTTPS = "https://github.com/example/project.git"
SSH = "git@github.com:example/project.git"
OTHER = "https://github.com/example/other.git"


class ReviewRepositoryOriginTest(unittest.TestCase):
    def _refused(self, fetch_urls, push_urls, allowed_origins, offending):
        # reject() deliberately redacts the error text, so observe the refusal
        # code passed to it while still running the real rejection path.
        with mock.patch.object(
            review_origin_check, "reject", wraps=review_origin_check.reject
        ) as reject:
            with self.assertRaises(LLMToolError) as caught:
                verify_review_repository_origin(fetch_urls, push_urls, allowed_origins)
        reject.assert_called_once_with("REVIEW_REPOSITORY_INVALID")
        self.assertNotIn(str(offending), str(caught.exception))

    def test_allowed_fetch_and_push_urls_pass(self):
        self.assertTrue(
            verify_review_repository_origin([HTTPS], [SSH], [HTTPS, SSH])
        )
        self.assertTrue(
            verify_review_repository_origin(
                [HTTPS, SSH], [SSH, HTTPS], (HTTPS, SSH)
            )
        )

    def test_disallowed_fetch_or_push_url_is_refused(self):
        self._refused([OTHER], [HTTPS], [HTTPS], OTHER)
        self._refused([HTTPS], [OTHER], [HTTPS], OTHER)

    def test_empty_and_malformed_inputs_are_refused(self):
        self._refused([], [HTTPS], [HTTPS], HTTPS)
        self._refused([HTTPS], [], [HTTPS], HTTPS)
        self._refused([HTTPS, None], [HTTPS], [HTTPS], None)
        self._refused(HTTPS, [HTTPS], [HTTPS], HTTPS)
        self._refused([HTTPS], HTTPS, [HTTPS], HTTPS)
        self._refused([HTTPS], [HTTPS], [], HTTPS)
        self._refused([HTTPS], [HTTPS], HTTPS, HTTPS)

    def test_comparison_is_exact_without_normalisation_or_case_folding(self):
        variations = (
            HTTPS.replace("github.com", "GitHub.com"),
            HTTPS + "/",
            " " + HTTPS,
            HTTPS[:-4],
        )
        for variation in variations:
            with self.subTest(variation=variation):
                self._refused([variation], [HTTPS], [HTTPS], variation)
                self._refused([HTTPS], [variation], [HTTPS], variation)


class ReviewRegistrationOriginTest(unittest.TestCase):
    def _refused(self, origin, allowed_origins, offending):
        # reject() deliberately redacts the error text, so observe the refusal
        # code passed to it while still running the real rejection path.
        with mock.patch.object(
            review_origin_check, "reject", wraps=review_origin_check.reject
        ) as reject:
            with self.assertRaises(LLMToolError) as caught:
                verify_registered_agent_origin(origin, allowed_origins)
        reject.assert_called_once_with("REVIEW_REGISTRATION_INVALID")
        self.assertNotIn(str(offending), str(caught.exception))

    def test_allowed_origin_passes(self):
        self.assertTrue(verify_registered_agent_origin(HTTPS, [HTTPS, SSH]))
        self.assertTrue(verify_registered_agent_origin(SSH, (HTTPS, SSH)))

    def test_disallowed_origin_is_refused(self):
        self._refused(OTHER, [HTTPS], OTHER)
        self._refused(HTTPS, [SSH], HTTPS)
        self._refused(HTTPS, [], HTTPS)

    def test_malformed_origin_or_allowed_list_is_refused(self):
        self._refused(None, [HTTPS], None)
        self._refused(1, [HTTPS], 1)
        self._refused(HTTPS, HTTPS, HTTPS)
        self._refused(HTTPS, [HTTPS, None], HTTPS)


if __name__ == "__main__":
    unittest.main()
