"""#3404: refuse specs asking the Developer to compute publish-time guidance hashes.

The detection rule is deterministic text matching on the spec's goal and
acceptance fields only. Listing guidance-drift.json in write, naming the hash
only in limits, unrelated sha256 digests, and negated limits are not refused,
and the check never reads repository code.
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

FAIL = "SPEC_PREFLIGHT_FAIL:publish_time_value_requested\n"
OK = "SPEC_PREFLIGHT_OK\n"

BASE_SPEC = {
    "request": "Update guidance rules.",
    "summary": "Document a policy update.",
    "goal": "Update AGENTS.md with the agreed wording.",
    "acceptance": ["The updated wording is present in AGENTS.md."],
    "write": ["AGENTS.md"],
}


class PublishTimeValueTests(unittest.TestCase):
    def run_main(self, spec):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec.json"
            path.write_text(json.dumps(spec), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = spec_preflight.main([str(path)])
            return status, output.getvalue()

    def test_positive_cases_fail_with_fixed_label(self):
        cases = (
            dict(
                BASE_SPEC,
                goal="Compute the guidance-drift.json hash after editing AGENTS.md.",
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update tools/llmtool/guidance-drift.json with the new sha256."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Refresh the digest of AGENTS.md."],
            ),
            dict(
                BASE_SPEC,
                goal="Write the CLAUDE.md sha256 hash.",
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Recompute the SHA-256 digest for CLAUDE.md."],
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["The AGENTS.md hash in guidance-drift.json is updated."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["AGENTS.md hash updated in guidance-drift.json"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["AGENTS.md hash in guidance-drift.json updated."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["CLAUDE.md digest refreshed."],
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["guidance-drift.json sha256 recomputed."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["The digest of AGENTS.md written to guidance-drift.json."],
            ),
        )
        for spec in cases:
            with self.subTest(goal=spec["goal"], acceptance=spec["acceptance"]):
                self.assertEqual(
                    spec_preflight.check_publish_time_value_requested(spec),
                    ["publish_time_value_requested"],
                )
                self.assertEqual(spec_preflight.check(spec), ["publish_time_value_requested"])
                self.assertEqual(self.run_main(spec), (1, FAIL))

    def test_guidance_drift_in_write_only_passes(self):
        for key in ("write", "write_paths"):
            with self.subTest(key=key):
                spec = dict(
                    BASE_SPEC,
                    goal="Add a codex_only exception to guidance-drift.json.",
                    acceptance=["tools/llmtool/guidance-drift.json contains the new exception."],
                )
                spec.pop("write", None)
                spec[key] = ["tools/llmtool/guidance-drift.json"]
                self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_hash_named_only_in_limits_passes(self):
        specs = (
            dict(
                BASE_SPEC,
                limits=["Compute or refresh the guidance-drift.json hash for AGENTS.md."],
            ),
            dict(
                BASE_SPEC,
                limits="Do not update the CLAUDE.md sha256 digest.",
            ),
            dict(
                BASE_SPEC,
                request="Compute the AGENTS.md hash.",
                summary="Refresh the CLAUDE.md digest.",
            ),
        )
        for spec in specs:
            with self.subTest(spec=spec):
                self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_unrelated_sha256_passes(self):
        spec = dict(
            BASE_SPEC,
            goal="Compute and verify the sha256 digest of the test fixture.",
            acceptance=["The test fixture sha256 digest matches the expected value."],
        )
        self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
        self.assertEqual(self.run_main(spec), (0, OK))

    def test_mixed_action_unrelated_sha256_with_guidance_target_passes(self):
        specs = (
            dict(
                BASE_SPEC,
                goal="Update AGENTS.md wording and compute the sha256 digest of the test fixture.",
                acceptance=["AGENTS.md wording and the test fixture sha256 digest are updated."],
            ),
            dict(
                BASE_SPEC,
                goal="Update CLAUDE.md with a note about the sha256 digest of the test fixture.",
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                goal="Update AGENTS.md wording, and do not compute the AGENTS.md sha256 digest.",
            ),
            dict(
                BASE_SPEC,
                acceptance=["Verify the AGENTS.md hash and update the test fixture."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["The AGENTS.md hash in guidance-drift.json is not updated."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["AGENTS.md hash in guidance-drift.json not updated."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Verify the AGENTS.md hash update."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Check that the AGENTS.md hash refresh is skipped."],
            ),
        )
        for spec in specs:
            with self.subTest(goal=spec["goal"], acceptance=spec["acceptance"]):
                self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_corrected_task_3bb19c08_wording_passes(self):
        specs = (
            dict(
                BASE_SPEC,
                goal="Update AGENTS.md with the #3404 rule.",
                acceptance=["AGENTS.md documents the rule."],
                limits=[
                    "Do not edit tools/llmtool/guidance-drift.json and do not compute any hash."
                ],
            ),
            dict(
                BASE_SPEC,
                goal="Update AGENTS.md with the #3404 rule.",
                acceptance=[
                    "AGENTS.md documents the rule.",
                    "Do not edit tools/llmtool/guidance-drift.json and do not compute any hash.",
                ],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Do not compute or update the guidance-drift.json hash."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Do not compute the AGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Do not manually compute the AGENTS.md hash."],
            ),
        )
        for spec in specs:
            with self.subTest(acceptance=spec["acceptance"], limits=spec.get("limits")):
                self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_drift_destination_with_guidance_hash_cases(self):
        positives = (
            dict(
                BASE_SPEC,
                goal="Update guidance-drift.json with the AGENTS.md hash.",
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update guidance-drift.json with the AGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update tools/llmtool/guidance-drift.json with the CLAUDE.md digest."],
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update guidance-drift.json with the hash of AGENTS.md."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["guidance-drift.json with the AGENTS.md hash updated."],
            ),
        )
        for spec in positives:
            with self.subTest(kind="positive", goal=spec["goal"], acceptance=spec["acceptance"]):
                self.assertEqual(
                    spec_preflight.check_publish_time_value_requested(spec),
                    ["publish_time_value_requested"],
                )
                self.assertEqual(spec_preflight.check(spec), ["publish_time_value_requested"])
                self.assertEqual(self.run_main(spec), (1, FAIL))

        negatives = (
            dict(
                BASE_SPEC,
                goal="Do not update guidance-drift.json with the AGENTS.md hash.",
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update guidance-drift.json with a note about the AGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["guidance-drift.json with the AGENTS.md hash is not updated."],
            ),
        )
        for spec in negatives:
            with self.subTest(kind="negative", goal=spec["goal"], acceptance=spec["acceptance"]):
                self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
                self.assertEqual(spec_preflight.check(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_line_wrapped_and_coordinated_requests_fail(self):
        cases = (
            dict(
                BASE_SPEC,
                goal="Compute the\nAGENTS.md hash",
            ),
            dict(
                BASE_SPEC,
                goal="Compute the\r\nCLAUDE.md digest",
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update the\nguidance-drift.json sha256."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Refresh the\r\nAGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                goal="Compute and verify the AGENTS.md hash",
            ),
            dict(
                BASE_SPEC,
                acceptance=["Compute and verify the AGENTS.md hash"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Compute, verify, and record the CLAUDE.md digest."],
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update and check the guidance-drift.json sha256."],
            ),
            dict(
                BASE_SPEC,
                goal="Compute and then verify\nthe AGENTS.md hash.",
            ),
        )
        for spec in cases:
            with self.subTest(goal=spec["goal"], acceptance=spec["acceptance"]):
                self.assertEqual(
                    spec_preflight.check_publish_time_value_requested(spec),
                    ["publish_time_value_requested"],
                )
                self.assertEqual(spec_preflight.check(spec), ["publish_time_value_requested"])
                self.assertEqual(self.run_main(spec), (1, FAIL))

    def test_line_wrapped_coordinated_and_boundary_negatives_pass(self):
        cases = (
            dict(
                BASE_SPEC,
                goal="Do not compute\nthe AGENTS.md hash.",
            ),
            dict(
                BASE_SPEC,
                acceptance=["Do not compute\r\nthe CLAUDE.md digest."],
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                goal="Do not compute and verify the AGENTS.md hash.",
            ),
            dict(
                BASE_SPEC,
                acceptance=["Do not verify and compute the AGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Never check, verify, or update the CLAUDE.md digest."],
                write=["CLAUDE.md"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Verify and check the AGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update the test fixture and verify the AGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Update AGENTS.md wording and verify the AGENTS.md hash."],
            ),
            dict(
                BASE_SPEC,
                goal="Compute the",
                acceptance=["AGENTS.md hash"],
            ),
            dict(
                BASE_SPEC,
                acceptance=["Compute the", "AGENTS.md hash"],
            ),
            dict(
                BASE_SPEC,
                goal="Compute the. AGENTS.md hash",
            ),
            dict(
                BASE_SPEC,
                goal="Compute the; AGENTS.md hash",
            ),
        )
        for spec in cases:
            with self.subTest(goal=spec["goal"], acceptance=spec["acceptance"]):
                self.assertEqual(spec_preflight.check_publish_time_value_requested(spec), [])
                self.assertEqual(spec_preflight.check(spec), [])
                self.assertEqual(self.run_main(spec), (0, OK))

    def test_module_docstring_states_the_detection_rule(self):
        docstring = spec_preflight.__doc__ or ""
        self.assertIn("publish_time_value_requested", docstring)
        self.assertIn("guidance-drift.json", docstring)
        self.assertIn("goal and acceptance", docstring)
        self.assertIn("never reads repository code", docstring)


if __name__ == "__main__":
    unittest.main()
