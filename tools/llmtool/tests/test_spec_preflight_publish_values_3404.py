"""#3404: refuse specs asking the Developer for publish-time guidance hashes.

The detection rule is deterministic text matching on the spec's goal and
acceptance fields only. Limits text, write paths, and unrelated digests are
not refused, and the check never reads repository code.
"""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "spec_preflight.py"

SPEC = importlib.util.spec_from_file_location("spec_preflight_publish_values_3404", SCRIPT)
spec_preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(spec_preflight)

LABEL = "publish_time_value_requested"
FAIL = f"SPEC_PREFLIGHT_FAIL:{LABEL}\n"
OK = "SPEC_PREFLIGHT_OK\n"

BASE_SPEC = {
    "request": "Add a bounded helper.",
    "summary": "Screen a dispatch spec locally.",
    "goal": "Print field names only.",
    "acceptance": ["Return a clean result."],
    "write": ["tools/llmtool/scripts/spec_preflight.py"],
}


class PublishTimeValueRequestedTests(unittest.TestCase):
    def run_main(self, spec):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec.json"
            path.write_text(json.dumps(spec), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = spec_preflight.main([str(path)])
            return status, output.getvalue()

    def assert_refused(self, spec):
        self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [LABEL])
        self.assertEqual(spec_preflight.check(spec), [LABEL])
        self.assertEqual(self.run_main(spec), (1, FAIL))

    def assert_allowed(self, spec):
        self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
        self.assertEqual(spec_preflight.check(spec), [])
        self.assertEqual(self.run_main(spec), (0, OK))

    def test_phrasing_1_update_guidance_drift_with_agents_hash(self):
        phrase = "Update guidance-drift.json with the AGENTS.md hash."
        self.assert_refused(dict(BASE_SPEC, goal=phrase))
        self.assert_refused(dict(BASE_SPEC, acceptance=[phrase]))

    def test_phrasing_2_compute_the_newline_agents_hash(self):
        phrase = "Compute the\nAGENTS.md hash"
        self.assert_refused(dict(BASE_SPEC, goal=phrase))
        self.assert_refused(dict(BASE_SPEC, acceptance=[phrase]))

    def test_phrasing_3_compute_and_verify_the_agents_hash(self):
        phrase = "Compute and verify the AGENTS.md hash"
        self.assert_refused(dict(BASE_SPEC, goal=phrase))
        self.assert_refused(dict(BASE_SPEC, acceptance=[phrase]))

    def test_phrasing_4_compute_the_hash_value_of_agents(self):
        phrase = "Compute the hash value of AGENTS.md"
        self.assert_refused(dict(BASE_SPEC, goal=phrase))
        self.assert_refused(dict(BASE_SPEC, acceptance=[phrase]))

    def test_hash_digest_and_sha256_for_both_guidance_files(self):
        phrases = (
            "Compute the AGENTS.md hash.",
            "Refresh the CLAUDE.md digest.",
            "Update the sha256 of AGENTS.md.",
            "Write the CLAUDE.md sha256 to guidance-drift.json.",
            "Update the hash in guidance-drift.json.",
        )
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assert_refused(dict(BASE_SPEC, goal=phrase))
                self.assert_refused(dict(BASE_SPEC, acceptance=[phrase]))

    def test_guidance_drift_in_write_only_is_allowed(self):
        for key in ("write", "write_paths"):
            with self.subTest(key=key):
                spec = dict(BASE_SPEC)
                spec.pop("write", None)
                spec[key] = ["tools/llmtool/guidance-drift.json"]
                self.assert_allowed(spec)

    def test_hash_named_only_in_limits_is_allowed(self):
        spec = dict(
            BASE_SPEC,
            limits=["Update guidance-drift.json with the AGENTS.md hash."],
        )
        self.assert_allowed(spec)

    def test_unrelated_sha256_such_as_fixture_digest_is_allowed(self):
        specs = (
            dict(BASE_SPEC, goal="Compute the sha256 digest of the test fixture."),
            dict(BASE_SPEC, acceptance=["Verify the test fixture sha256 hash matches."]),
        )
        for spec in specs:
            with self.subTest(spec=spec):
                self.assert_allowed(spec)

    def test_corrected_3bb19c08_limit_wording_is_allowed(self):
        spec = dict(
            BASE_SPEC,
            limits=["Do not edit the drift file and do not compute any hash."],
        )
        self.assert_allowed(spec)

    def test_module_docstring_states_the_detection_rule(self):
        docstring = spec_preflight.__doc__ or ""
        self.assertIn("#3404", docstring)
        self.assertIn("publish_time_value_requested", docstring)
        self.assertIn("goal and acceptance", docstring)
        self.assertIn("never reads repository code", docstring)


if __name__ == "__main__":
    unittest.main()
