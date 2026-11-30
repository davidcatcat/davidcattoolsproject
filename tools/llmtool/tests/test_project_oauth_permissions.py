import inspect
import unittest
from pathlib import Path
from unittest import mock

from llmtool.github_oauth_scopes import (
    denied_scopes as reused_denied_scopes,
    parse_oauth_scopes as reused_parse_oauth_scopes,
)
from llmtool.project_github_permissions import (
    AI_PERMISSION_EXCESSIVE as AI_PERMISSION_EXCESSIVE_CONST,
    AI_ROLE as AI_ROLE_CONST,
    GITHUB_PERMISSIONS_UNVERIFIABLE as GITHUB_PERMISSIONS_UNVERIFIABLE_CONST,
    OWNER_ROLE as OWNER_ROLE_CONST,
    PASS as PASS_CONST,
)
from llmtool.project_oauth_permissions import (
    OWNER_PERMISSION_EXCESSIVE,
    classify_oauth_scopes,
)

# Fixed result vocabulary: a refusal must be one of these codes and
# nothing else, so it can never carry the offending value.
_FIXED_RESULTS = (
    "pass",
    "AI_PERMISSION_EXCESSIVE",
    "OWNER_PERMISSION_EXCESSIVE",
    "GITHUB_PERMISSIONS_UNVERIFIABLE",
)


class ClassifyOAuthScopesResultTests(unittest.TestCase):
    def test_reused_constants_match_the_source_modules(self):
        self.assertEqual("pass", PASS_CONST)
        self.assertEqual(AI_ROLE_CONST, "ai")
        self.assertEqual(OWNER_ROLE_CONST, "owner")
        self.assertEqual(
            AI_PERMISSION_EXCESSIVE_CONST, "AI_PERMISSION_EXCESSIVE",
        )
        self.assertEqual(
            GITHUB_PERMISSIONS_UNVERIFIABLE_CONST,
            "GITHUB_PERMISSIONS_UNVERIFIABLE",
        )
        self.assertEqual(OWNER_PERMISSION_EXCESSIVE, "OWNER_PERMISSION_EXCESSIVE")

    def test_every_result_is_one_of_the_fixed_codes(self):
        """A refusal is a fixed code and never shows the offending value."""
        for raw_value in (
            "repo",
            "repo, user:email",
            "",
            None,
            "repo, bad scope",
        ):
            for role in (AI_ROLE_CONST, OWNER_ROLE_CONST, "admin"):
                with self.subTest(raw_value=raw_value, role=role):
                    result = classify_oauth_scopes(
                        raw_value, role, ["user:email"],
                    )
                    self.assertIn(result, _FIXED_RESULTS)
                    self.assertNotIn("user:email", result)

    def test_rejection_never_carries_the_offending_values(self):
        # The only way a result mentions a scope would be if the scope
        # name leaked into it; no code may ever do that.
        result = classify_oauth_scopes(
            "repo, user:email", AI_ROLE_CONST, ["user:email"],
        )
        self.assertEqual(result, "AI_PERMISSION_EXCESSIVE")
        self.assertNotIn("user:email", result)
        self.assertNotIn("repo", result)

    def test_signature_takes_three_arguments_and_no_deny_list_default(self):
        # The module defines no deny list: all three arguments are
        # required and none has a default.
        signature = inspect.signature(classify_oauth_scopes)
        parameters = list(signature.parameters.values())
        self.assertEqual(
            [name for name in signature.parameters],
            ["raw_scopes", "role", "deny_list"],
        )
        for parameter in parameters:
            with self.subTest(parameter=parameter.name):
                self.assertIs(parameter.default, inspect.Parameter.empty)


class ClassifyOAuthScopesPassTests(unittest.TestCase):
    def test_ai_role_passes_when_no_scope_is_denied(self):
        result = classify_oauth_scopes(
            "repo, workflow", AI_ROLE_CONST, ["gist", "admin:org"],
        )
        self.assertEqual(result, "pass")

    def test_owner_role_passes_when_no_scope_is_denied(self):
        result = classify_oauth_scopes(
            "repo, workflow", OWNER_ROLE_CONST, ["gist", "admin:org"],
        )
        self.assertEqual(result, "pass")

    def test_empty_header_means_no_scopes_and_passes(self):
        self.assertEqual(
            classify_oauth_scopes("", AI_ROLE_CONST, ["repo"]), "pass",
        )
        self.assertEqual(
            classify_oauth_scopes("", OWNER_ROLE_CONST, ["repo"]), "pass",
        )

    def test_empty_deny_list_passes(self):
        self.assertEqual(
            classify_oauth_scopes("repo", AI_ROLE_CONST, []), "pass",
        )
        self.assertEqual(
            classify_oauth_scopes("repo", OWNER_ROLE_CONST, []), "pass",
        )

    def test_deny_list_names_not_held_do_not_refuse(self):
        self.assertEqual(
            classify_oauth_scopes("repo", AI_ROLE_CONST, ["gist"]), "pass",
        )
        self.assertEqual(
            classify_oauth_scopes("workflow", OWNER_ROLE_CONST, ["repo"]),
            "pass",
        )


class ClassifyOAuthScopesExcessiveTests(unittest.TestCase):
    def test_ai_role_refuses_excessive_when_a_scope_is_denied(self):
        result = classify_oauth_scopes(
            "repo, user:email, workflow",
            AI_ROLE_CONST,
            ["user:email", "gist"],
        )
        self.assertEqual(result, "AI_PERMISSION_EXCESSIVE")

    def test_owner_role_refuses_excessive_when_a_scope_is_denied(self):
        result = classify_oauth_scopes(
            "repo, user:email, workflow",
            OWNER_ROLE_CONST,
            ["user:email", "gist"],
        )
        self.assertEqual(result, "OWNER_PERMISSION_EXCESSIVE")

    def test_role_specific_codes_are_distinct(self):
        ai_result = classify_oauth_scopes(
            "repo", AI_ROLE_CONST, ["repo"],
        )
        owner_result = classify_oauth_scopes(
            "repo", OWNER_ROLE_CONST, ["repo"],
        )
        self.assertEqual(ai_result, "AI_PERMISSION_EXCESSIVE")
        self.assertEqual(owner_result, "OWNER_PERMISSION_EXCESSIVE")
        self.assertNotEqual(ai_result, owner_result)

    def test_one_shot_generator_deny_list_is_consumed_exactly_once(self):
        deny_list = (name for name in ("user:email", "gist"))
        result = classify_oauth_scopes(
            "repo, user:email", AI_ROLE_CONST, deny_list,
        )
        self.assertEqual(result, "AI_PERMISSION_EXCESSIVE")


class ClassifyOAuthScopesUnverifiableTests(unittest.TestCase):
    def test_header_that_cannot_be_parsed_refuses_unverifiable(self):
        for raw_value in (
            None,
            3,
            b"repo",
            ["repo"],
            ("repo",),
            "repo, , user",
            ",repo",
            "repo,",
            ",",
            "   ",
            "repo, bad scope",
            "repo, bad\tscope",
            "repo, bad\x00scope",
        ):
            with self.subTest(raw_value=raw_value):
                for role in (AI_ROLE_CONST, OWNER_ROLE_CONST):
                    self.assertEqual(
                        classify_oauth_scopes(
                            raw_value, role, ["repo"],
                        ),
                        "GITHUB_PERMISSIONS_UNVERIFIABLE",
                    )

    def test_unknown_role_refuses_unverifiable(self):
        for role in ("user", "admin", None, 3, [], ("ai",)):
            with self.subTest(role=role):
                self.assertEqual(
                    classify_oauth_scopes(
                        "repo", role, ["repo"],
                    ),
                    "GITHUB_PERMISSIONS_UNVERIFIABLE",
                )

    def test_unknown_role_refuses_even_for_an_unparseable_header(self):
        self.assertEqual(
            classify_oauth_scopes(None, "user", ["repo"]),
            "GITHUB_PERMISSIONS_UNVERIFIABLE",
        )

    def test_deny_list_that_is_not_an_iterable_of_strings_refuses(self):
        for deny_list in (
            42,
            None,
            "repo",          # a raw string is a programming error
            b"repo",         # so are raw bytes
            ["repo", 7],     # a non-string entry
            [42],
            [None],
        ):
            with self.subTest(deny_list=deny_list):
                for role in (AI_ROLE_CONST, OWNER_ROLE_CONST):
                    self.assertEqual(
                        classify_oauth_scopes("repo", role, deny_list),
                        "GITHUB_PERMISSIONS_UNVERIFIABLE",
                    )

    def test_unhashable_string_entry_refuses_unverifiable(self):
        class UnhashableScope(str):
            __hash__ = None

        # A str subclass is still a string, but the reused
        # denied_scopes builds a set from the entries and would raise
        # TypeError on it; the check must refuse instead of raising.
        unhashable = UnhashableScope("repo")
        # Pin the precondition: the entry is genuinely unhashable in
        # this interpreter, so the expected refusal must come from the
        # module's hashability gate rather than from an environment
        # quirk; if this ever failed, the anomaly is in the runtime,
        # not in classify_oauth_scopes.
        with self.assertRaises(TypeError):
            hash(unhashable)
        for deny_list in (
            [unhashable],
            ["gist", unhashable],
            (name for name in (unhashable,)),
        ):
            with self.subTest(deny_list=deny_list):
                for raw_value in ("repo", "repo, user:email"):
                    for role in (AI_ROLE_CONST, OWNER_ROLE_CONST):
                        self.assertEqual(
                            classify_oauth_scopes(
                                raw_value, role, deny_list,
                            ),
                            "GITHUB_PERMISSIONS_UNVERIFIABLE",
                        )

    def test_hashable_string_subclass_entry_is_still_a_valid_deny_list(self):
        class ScopedName(str):
            pass

        self.assertEqual(
            classify_oauth_scopes(
                "repo", AI_ROLE_CONST, [ScopedName("repo")],
            ),
            "AI_PERMISSION_EXCESSIVE",
        )
        self.assertEqual(
            classify_oauth_scopes(
                "repo", OWNER_ROLE_CONST, [ScopedName("gist")],
            ),
            "pass",
        )

    def test_materialize_deny_list_rejects_unhashable_entry(self):
        # Pin the first line of defense: an unhashable str-subclass
        # entry must make the materialization gate return None, so
        # classify_oauth_scopes refuses GITHUB_PERMISSIONS_UNVERIFIABLE
        # before the reused denied_scopes is ever called.
        import llmtool.project_oauth_permissions as module

        class UnhashableScope(str):
            __hash__ = None

        self.assertIsNone(
            module._materialize_deny_list([UnhashableScope("repo")]),
        )
        # A plain hashable string list still materializes as a list.
        self.assertEqual(
            module._materialize_deny_list(["gist", "repo"]),
            ["gist", "repo"],
        )

    def test_deny_list_is_validated_even_when_nothing_is_denied(self):
        self.assertEqual(
            classify_oauth_scopes("repo", AI_ROLE_CONST, 42),
            "GITHUB_PERMISSIONS_UNVERIFIABLE",
        )

    def test_unverifiable_is_not_a_pass(self):
        class UnhashableScope(str):
            __hash__ = None

        for arguments in (
            (None, AI_ROLE_CONST, ["repo"]),
            ("repo", "user", ["repo"]),
            ("repo", AI_ROLE_CONST, "repo"),
            ("repo", AI_ROLE_CONST, [UnhashableScope("repo")]),
        ):
            with self.subTest(arguments=arguments):
                self.assertNotEqual(
                    classify_oauth_scopes(*arguments), "pass",
                )

    def test_intersection_type_error_refuses_unverifiable(self):
        # Regression guard: if the reused denied_scopes raises
        # TypeError while building its set from the materialized deny
        # list (an entry the up-front hashability check could not
        # foresee), classify_oauth_scopes must refuse with the fixed
        # code instead of propagating the error or slipping through as
        # PASS. The screen is patched for this test only; the real
        # behaviour being checked is the guard in
        # classify_oauth_scopes.
        import llmtool.project_oauth_permissions as module

        for role in (AI_ROLE_CONST, OWNER_ROLE_CONST):
            with mock.patch.object(
                module,
                "denied_scopes",
                side_effect=TypeError,
            ):
                self.assertEqual(
                    classify_oauth_scopes("repo", role, ["repo"]),
                    "GITHUB_PERMISSIONS_UNVERIFIABLE",
                )


class ReuseAndPurityTests(unittest.TestCase):
    def _module_source(self):
        source_path = (
            Path(__file__).parents[1] / "llmtool" /
            "project_oauth_permissions.py"
        )
        return source_path.read_text(encoding="utf-8")

    def test_reuses_the_github_oauth_scopes_parser_and_intersection(self):
        from llmtool import github_oauth_scopes, project_oauth_permissions

        self.assertIs(
            project_oauth_permissions.parse_oauth_scopes,
            reused_parse_oauth_scopes,
        )
        self.assertIs(
            project_oauth_permissions.denied_scopes,
            reused_denied_scopes,
        )
        self.assertIs(
            project_oauth_permissions.GitHubOAuthScopesError,
            github_oauth_scopes.GitHubOAuthScopesError,
        )

    def test_reuses_the_project_github_permissions_constants(self):
        from llmtool import project_github_permissions, project_oauth_permissions

        for name in (
            "AI_ROLE",
            "OWNER_ROLE",
            "PASS",
            "AI_PERMISSION_EXCESSIVE",
            "GITHUB_PERMISSIONS_UNVERIFIABLE",
        ):
            with self.subTest(name=name):
                self.assertIs(
                    getattr(project_oauth_permissions, name),
                    getattr(project_github_permissions, name),
                )

    def test_no_reused_name_is_redefined_in_this_module(self):
        source = self._module_source()
        # Reuse only: nothing from the two source modules is re-copied
        # into this module.
        for line in source.splitlines():
            with self.subTest(line=line):
                self.assertNotRegex(line, r"^PASS\s*=")
                self.assertNotRegex(line, r"^AI_ROLE\s*=")
                self.assertNotRegex(line, r"^OWNER_ROLE\s*=")
                self.assertNotRegex(line, r"^AI_PERMISSION_EXCESSIVE\s*=")
                self.assertNotRegex(line, r"^GITHUB_PERMISSIONS_UNVERIFIABLE\s*=")
                self.assertNotRegex(line, r"^def parse_oauth_scopes")
                self.assertNotRegex(line, r"^def denied_scopes")
                self.assertNotRegex(line, r"^class GitHubOAuthScopesError")

    def test_module_source_makes_no_network_or_file_calls(self):
        source = self._module_source()
        for forbidden in (
            "subprocess", "urllib", "socket", "requests",
            "http.client", "open(",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_module_source_keeps_the_fail_closed_gates(self):
        # The unhashable-entry refusal is the core of the fail-closed
        # contract. Pin the two gates directly in the module source so
        # that a workdir whose project_oauth_permissions.py is out of
        # sync with this test module fails loudly here, with explicit
        # evidence, instead of surfacing as an unexplained 'pass' in
        # the refusal tests.
        source = self._module_source()
        self.assertIn("_materialize_deny_list", source)
        # Gate 1: the explicit per-entry hashability check.
        self.assertIn("hash(", source)
        # Gate 2: the refusal when the reused intersection cannot
        # build its set.
        self.assertIn("except TypeError", source)
        # Fail-open is a defect: no TypeError handler may yield PASS.
        self.assertNotRegex(
            source,
            r"except\s+TypeError[^:]*:\s*\n\s*return\s+PASS",
        )


if __name__ == "__main__":
    unittest.main()
