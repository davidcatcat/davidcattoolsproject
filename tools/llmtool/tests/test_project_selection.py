"""Tests for the project selection binding check (A13.1 section 2.5).

All values are synthetic.
"""

import hashlib
import unittest

from llmtool.project_selection import check_project_selection
from llmtool.trust import TrustError

_KEY = "example-project"
_OTHER_KEY = "other-project"
_TRUST_BYTES = b"synthetic trust file content"
_OTHER_TRUST_BYTES = b"other synthetic trust file content"
_DIGEST = hashlib.sha256(_TRUST_BYTES).hexdigest()
_OTHER_DIGEST = hashlib.sha256(_OTHER_TRUST_BYTES).hexdigest()


class ProjectSelectionBindingTest(unittest.TestCase):
    def _check(self, selected_key, registry, trust_bytes, project_id):
        return check_project_selection(
            selected_key,
            registry,
            trust_bytes,
            project_id,
        )

    def _assert_refuses(
        self, selected_key, registry, trust_bytes, project_id, code
    ):
        with self.assertRaises(TrustError) as caught:
            self._check(selected_key, registry, trust_bytes, project_id)
        self.assertEqual(caught.exception.code, code)

    def test_no_selected_key_refuses(self):
        self._assert_refuses(
            None,
            {_KEY: _DIGEST},
            _TRUST_BYTES,
            _KEY,
            "PROJECT_SELECTION_REQUIRED",
        )

    def test_key_not_registered_refuses(self):
        self._assert_refuses(
            _OTHER_KEY,
            {_KEY: _DIGEST},
            _TRUST_BYTES,
            _KEY,
            "PROJECT_NOT_REGISTERED",
        )

    def test_trust_digest_mismatch_refuses(self):
        self._assert_refuses(
            _KEY,
            {_KEY: _DIGEST},
            b"different synthetic trust content",
            _KEY,
            "PROJECT_TRUST_DIGEST_MISMATCH",
        )

    def test_project_context_mismatch_refuses(self):
        self._assert_refuses(
            _KEY,
            {_KEY: _DIGEST},
            _TRUST_BYTES,
            _OTHER_KEY,
            "PROJECT_CONTEXT_MISMATCH",
        )

    def test_matching_selection_passes(self):
        registry = {_KEY: _DIGEST, _OTHER_KEY: _OTHER_DIGEST}
        self.assertIsNone(self._check(_KEY, registry, _TRUST_BYTES, _KEY))


if __name__ == "__main__":
    unittest.main()
