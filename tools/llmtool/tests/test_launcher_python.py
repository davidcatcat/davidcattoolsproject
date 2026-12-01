"""Setup wizard v1 interpreter selection.

The chooser is pure: every case injects synthetic candidate paths and version
observations, so these tests start no process and perform no I/O.
"""

import unittest

from llmtool import launcher_python as lp


REMEDIATION = "Install Python 3.9 or later."


def candidate(path, version):
    return lp.Candidate(path, version)


class SelectInterpreterTests(unittest.TestCase):
    def assertRefusal(self, candidates, code):
        with self.assertRaises(lp.PythonSelectionError) as caught:
            lp.select_interpreter(candidates)
        failure = caught.exception
        self.assertEqual(failure.code, code)
        self.assertEqual(failure.remediation, REMEDIATION)
        self.assertIn(REMEDIATION, str(failure))
        for item in candidates:
            self.assertNotIn(item.path, str(failure))
        return failure

    def test_returns_the_first_supported_candidate_and_skips_older(self):
        older = candidate("/synthetic/python3.8", "3.8.18")
        chosen = candidate("/synthetic/python3.9", "3.9.18")
        newer = candidate("/synthetic/python3.12", "3.12.3")
        self.assertIs(lp.select_interpreter([older, chosen, newer]), chosen)

    def test_accepts_the_minimum_version(self):
        minimum = candidate("/synthetic/python3.9", "3.9")
        self.assertIs(lp.select_interpreter([minimum]), minimum)

    def test_accepts_a_version_with_a_python_prefix(self):
        chosen = candidate("/synthetic/python3.10", "Python 3.10.13")
        self.assertIs(lp.select_interpreter([chosen]), chosen)

    def test_no_candidate_refuses_with_its_own_code(self):
        self.assertRefusal([], lp.NO_CANDIDATE)

    def test_unreadable_observation_refuses_with_its_own_code(self):
        for version in (
            None,
            "",
            "python",
            "3",
            "not-a-version",
            "3.9.invalid",
            "3.9.18rc1",
        ):
            with self.subTest(version=version):
                self.assertRefusal(
                    [candidate("/synthetic/python-unreadable", version)],
                    lp.VERSION_UNREADABLE,
                )

    def test_only_older_candidates_refuse_with_their_own_code(self):
        self.assertRefusal(
            [
                candidate("/synthetic/python3.8", "3.8.19"),
                candidate("/synthetic/python3.7", "3.7.17"),
            ],
            lp.TOO_OLD,
        )

    def test_refusal_codes_are_distinct(self):
        self.assertEqual(
            len({lp.NO_CANDIDATE, lp.VERSION_UNREADABLE, lp.TOO_OLD}),
            3,
        )


if __name__ == "__main__":
    unittest.main()
