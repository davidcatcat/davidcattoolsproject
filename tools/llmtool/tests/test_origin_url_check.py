"""Tests for the origin fetch and push URL check.

All values are synthetic. The check performs the same exact membership
test as ``verify_repository`` in ``trust.py``: no normalisation and no
case folding.

Empty push list: git-remote(1) documents ``get-url --push`` as querying
push URLs, and documents no case where an empty push result means the
fetch URLs. ``verify_origin_urls`` therefore refuses an empty push list
instead of inferring fetch equality.
"""

import unittest

from llmtool.origin_url_check import verify_origin_urls
from llmtool.trust import TrustError

HTTPS = "https://github.com/example/project.git"
SSH = "git@github.com:example/project.git"
OTHER = "https://github.com/example/other.git"


class OriginUrlCheckTest(unittest.TestCase):
    def _refused(self, fetch_urls, push_urls, allowed_origins):
        with self.assertRaises(TrustError) as caught:
            verify_origin_urls(fetch_urls, push_urls, allowed_origins)
        self.assertEqual(caught.exception.code, "TRUST_REPOSITORY_INVALID")
        self.assertEqual(str(caught.exception), "TRUST_REPOSITORY_INVALID")

    def test_every_fetch_and_push_url_allowed_passes(self):
        self.assertTrue(verify_origin_urls([HTTPS], [SSH], [HTTPS, SSH]))
        self.assertTrue(
            verify_origin_urls([HTTPS, SSH], [SSH, HTTPS], (HTTPS, SSH))
        )

    def test_empty_fetch_list_is_refused(self):
        self._refused([], [HTTPS], [HTTPS])
        self._refused([], [], [HTTPS])

    def test_non_string_and_non_list_inputs_are_refused(self):
        self._refused([HTTPS, None], [HTTPS], [HTTPS])
        self._refused([HTTPS], [HTTPS, 1], [HTTPS])
        self._refused([HTTPS], [HTTPS], [HTTPS, None])
        self._refused(HTTPS, [HTTPS], [HTTPS])
        self._refused([HTTPS], HTTPS, [HTTPS])
        self._refused([HTTPS], [HTTPS], HTTPS)

    def test_url_outside_allowed_origins_is_refused(self):
        self._refused([OTHER], [HTTPS], [HTTPS])
        self._refused([HTTPS], [OTHER], [HTTPS])
        self._refused([HTTPS], [HTTPS], [])

    def test_comparison_is_exact_without_normalisation_or_case_folding(self):
        variations = (
            HTTPS.replace("github.com", "GitHub.com"),
            HTTPS + "/",
            " " + HTTPS,
            HTTPS[:-4],
        )
        for variation in variations:
            with self.subTest(variation=variation):
                self._refused([variation], [HTTPS], [HTTPS])
                self._refused([HTTPS], [variation], [HTTPS])

    def test_empty_push_list_is_refused(self):
        # No documented git behaviour equates an empty push list with fetch.
        self._refused([HTTPS], [], [HTTPS])


if __name__ == "__main__":
    unittest.main()
