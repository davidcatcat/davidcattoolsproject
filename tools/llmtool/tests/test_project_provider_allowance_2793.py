"""Project provider decisions for Developer, Reviewer and home LLM routes."""

import unittest

from llmtool.project_provider_allowance import ProviderDecision, project_provider_allowance


class ProjectProviderAllowanceTest(unittest.TestCase):
    def test_route_decisions(self):
        for route, family, other in (
            ("codex", "codex", "agy"),
            ("codex-developer", "codex", "claude"),
            ("claude-developer", "claude", "codex"),
            ("opencode-developer", "opencode", "codex"),
            ("agy", "agy", "claude"),
            ("claude-reviewer", "claude", "codex"),
            ("codex-reviewer", "codex", "claude"),
            ("agy-reviewer", "claude", "agy"),
            ("gw-agent", "gw-agent", "opencode"),
        ):
            with self.subTest(route=route):
                declared = {"data_class": "INTERNAL", "allowed_providers": [family]}
                excluded = {"data_class": "INTERNAL", "allowed_providers": [other]}
                self.assertEqual(project_provider_allowance(declared, route),
                                 ProviderDecision(True, None))
                self.assertEqual(project_provider_allowance(excluded, route),
                                 ProviderDecision(False, "PROJECT_PROVIDER_NOT_ALLOWED"))
                self.assertEqual(project_provider_allowance({}, route),
                                 ProviderDecision(False, "PROJECT_PROVIDER_UNDECLARED"))
