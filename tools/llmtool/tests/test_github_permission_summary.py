"""Tests for the A13.1 GitHub permission probe summary.

Tracking #2793.  The summary receives probe results as a mapping, so no
network, git, gh or filesystem access is performed or needed.
"""

from collections.abc import Mapping
from pathlib import Path
import unittest

from llmtool.github_permission_summary import (
    PERMISSION_REFUSAL_CODES,
    PROBE_ACTIONS,
    PROBE_BYPASS_AUTHORITY,
    PROBE_CHECKS,
    PROBE_CROSS_REPO_WRITE_ABSENCE,
    PROBE_ISSUES,
    PROBE_OWNER_MERGE,
    PROBE_PULL_REQUESTS,
    REQUIRED_PROBES,
    summarize_github_permissions,
)
from llmtool.project_github_permissions import (
    AI_PERMISSION_EXCESSIVE,
    AI_PERMISSION_MISSING,
    GITHUB_PERMISSIONS_UNVERIFIABLE,
    OWNER_PERMISSION_MISSING,
    PASS,
)


def _all_pass():
    return {probe: PASS for probe in REQUIRED_PROBES}


class SummarizeGithubPermissionsTests(unittest.TestCase):
    def test_all_probes_pass(self):
        self.assertEqual(summarize_github_permissions(_all_pass()), PASS)

    def test_required_probes_match_the_design_bullet(self):
        self.assertEqual(
            REQUIRED_PROBES,
            (
                PROBE_PULL_REQUESTS,
                PROBE_ISSUES,
                PROBE_CHECKS,
                PROBE_ACTIONS,
                PROBE_OWNER_MERGE,
                PROBE_BYPASS_AUTHORITY,
                PROBE_CROSS_REPO_WRITE_ABSENCE,
            ),
        )

    def test_each_refusal_code_is_returned_for_a_single_failure(self):
        for code in sorted(PERMISSION_REFUSAL_CODES):
            for probe in REQUIRED_PROBES:
                with self.subTest(probe=probe, code=code):
                    results = _all_pass()
                    results[probe] = code
                    self.assertEqual(summarize_github_permissions(results), code)

    def test_first_failure_follows_the_fixed_order(self):
        results = _all_pass()
        results[PROBE_PULL_REQUESTS] = AI_PERMISSION_MISSING
        results[PROBE_OWNER_MERGE] = OWNER_PERMISSION_MISSING
        results[PROBE_BYPASS_AUTHORITY] = GITHUB_PERMISSIONS_UNVERIFIABLE
        self.assertEqual(
            summarize_github_permissions(results), AI_PERMISSION_MISSING
        )

        results = _all_pass()
        results[PROBE_ISSUES] = GITHUB_PERMISSIONS_UNVERIFIABLE
        results[PROBE_BYPASS_AUTHORITY] = AI_PERMISSION_EXCESSIVE
        self.assertEqual(
            summarize_github_permissions(results),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_missing_probe_is_unverifiable(self):
        for probe in REQUIRED_PROBES:
            with self.subTest(probe=probe):
                results = _all_pass()
                del results[probe]
                self.assertEqual(
                    summarize_github_permissions(results),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_none_or_unknown_result_is_unverifiable(self):
        for value in (None, "", "unknown", 0, True, ["pass"]):
            for probe in REQUIRED_PROBES:
                with self.subTest(probe=probe, value=value):
                    results = _all_pass()
                    results[probe] = value
                    self.assertEqual(
                        summarize_github_permissions(results),
                        GITHUB_PERMISSIONS_UNVERIFIABLE,
                    )

    def test_equality_spoofing_result_is_unverifiable(self):
        class _SpoofedPass:
            def __eq__(self, other):
                return True

            def __hash__(self):
                return hash(PASS)

        for probe in REQUIRED_PROBES:
            with self.subTest(probe=probe):
                results = _all_pass()
                results[probe] = _SpoofedPass()
                self.assertEqual(
                    summarize_github_permissions(results),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_str_subclass_spoofing_result_is_unverifiable(self):
        class _SpoofedStr(str):
            def __eq__(self, other):
                return True

            def __hash__(self):
                return hash(PASS)

        for probe in REQUIRED_PROBES:
            with self.subTest(probe=probe):
                results = _all_pass()
                results[probe] = _SpoofedStr("not-a-code")
                self.assertEqual(
                    summarize_github_permissions(results),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_extra_probe_is_unverifiable(self):
        results = _all_pass()
        results["extra_probe"] = PASS
        self.assertEqual(
            summarize_github_permissions(results),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_non_string_probe_name_spoofing_a_required_name_is_refused(self):
        class _SpoofedName:
            def __init__(self, name):
                self._name = name

            def __hash__(self):
                return hash(self._name)

            def __eq__(self, other):
                return other == self._name

        for probe in REQUIRED_PROBES:
            with self.subTest(probe=probe):
                results = _all_pass()
                del results[probe]
                results[_SpoofedName(probe)] = PASS
                self.assertEqual(
                    summarize_github_permissions(results),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_mapping_read_failure_is_unverifiable(self):
        class _RaisingMapping(Mapping):
            def __init__(self, probe):
                self._probe = probe
                self._values = _all_pass()

            def __getitem__(self, key):
                if key == self._probe:
                    raise RuntimeError("probe result unavailable")
                return self._values[key]

            def __iter__(self):
                return iter(self._values)

            def __len__(self):
                return len(self._values)

        for probe in REQUIRED_PROBES:
            with self.subTest(probe=probe):
                self.assertEqual(
                    summarize_github_permissions(_RaisingMapping(probe)),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_non_mapping_input_is_unverifiable(self):
        for results in (None, [], (), "", 42, True):
            with self.subTest(results=results):
                self.assertEqual(
                    summarize_github_permissions(results),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_non_dict_mapping_is_accepted(self):
        from types import MappingProxyType

        self.assertEqual(
            summarize_github_permissions(MappingProxyType(_all_pass())), PASS
        )

    def test_changing_mapping_is_read_once_and_never_passes_a_refusal(self):
        class _ChangingMapping(Mapping):
            def __init__(self, probe, values):
                self._probe = probe
                self._values = values
                self._base = _all_pass()
                self.reads = 0

            def __getitem__(self, key):
                if key == self._probe:
                    index = min(self.reads, len(self._values) - 1)
                    self.reads += 1
                    return self._values[index]
                return self._base[key]

            def __iter__(self):
                return iter(self._base)

            def __len__(self):
                return len(self._base)

        refusal_then_pass = _ChangingMapping(
            PROBE_CHECKS, (GITHUB_PERMISSIONS_UNVERIFIABLE, PASS)
        )
        self.assertEqual(
            summarize_github_permissions(refusal_then_pass),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )
        self.assertEqual(refusal_then_pass.reads, 1)

        pass_then_unknown = _ChangingMapping(
            PROBE_CHECKS, (PASS, "unexpected-result")
        )
        verdict = summarize_github_permissions(pass_then_unknown)
        self.assertEqual(verdict, PASS)
        self.assertEqual(pass_then_unknown.reads, 1)
        self.assertNotIn("unexpected-result", verdict)

    def test_refusal_is_a_code_not_the_offending_value(self):
        results = _all_pass()
        results[PROBE_CHECKS] = "unexpected-result"
        verdict = summarize_github_permissions(results)
        self.assertEqual(verdict, GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertNotIn("unexpected-result", verdict)

    def test_module_source_has_no_process_file_or_network_access(self):
        source_path = (
            Path(__file__).parents[1]
            / "llmtool"
            / "github_permission_summary.py"
        )
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "os.environ", "open(", "urllib",
                          "socket", "pathlib"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
