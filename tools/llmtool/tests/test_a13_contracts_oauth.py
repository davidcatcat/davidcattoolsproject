"""Cumulative integration tests for the A13.1 classic OAuth scope chain.

Verifies that :mod:`llmtool.github_scopes_header`,
:mod:`llmtool.github_oauth_scopes`, and :mod:`llmtool.project_oauth_permissions`
work together end to end:

1. ``extract_oauth_scopes_header`` extracts a single ``X-OAuth-Scopes`` value.
2. ``parse_oauth_scopes`` parses that extracted value into a scope set.
3. ``validate_caller_deny_list`` validates the caller-supplied deny list.
4. ``denied_scopes`` identifies the exact denied scopes from the parsed set.
"""

from collections import UserList
import unittest

from llmtool.github_oauth_scopes import (
    GitHubOAuthScopesError,
    denied_scopes,
    parse_oauth_scopes,
)
from llmtool.github_scopes_header import extract_oauth_scopes_header
from llmtool.project_oauth_permissions import (
    ProjectOAuthPermissionsError,
    validate_caller_deny_list,
)


def _run_oauth_scope_chain(headers, deny_list):
    """Run all three A13.1 classic OAuth scope modules in sequence."""
    raw_value = extract_oauth_scopes_header(headers)
    parsed_scopes = parse_oauth_scopes(raw_value)
    validated_deny_list = validate_caller_deny_list(deny_list)
    return parsed_scopes, denied_scopes(parsed_scopes, validated_deny_list)


class TestA13OAuthScopeChain(unittest.TestCase):
    """Cumulative contract tests for the classic OAuth scope guard chain."""

    def test_chain_accepts_extracted_header_and_identifies_denied_scopes(self):
        headers = [
            ("Content-Type", "application/json"),
            ("x-OAuth-sCoPeS", "repo, read:org , gist, repo"),
            ("X-RateLimit-Remaining", "42"),
        ]
        deny_list = ["delete_repo", "repo", "admin:org"]

        raw_value = extract_oauth_scopes_header(headers)
        self.assertEqual(raw_value, "repo, read:org , gist, repo")

        parsed_scopes = parse_oauth_scopes(raw_value)
        self.assertEqual(parsed_scopes, {"repo", "read:org", "gist"})

        validated_deny_list = validate_caller_deny_list(deny_list)
        self.assertEqual(validated_deny_list, ["delete_repo", "repo", "admin:org"])

        denied = denied_scopes(parsed_scopes, validated_deny_list)
        self.assertEqual(denied, {"repo"})

    def test_chain_supports_one_shot_generator_deny_list_and_user_list_headers(self):
        headers = UserList([
            UserList(["X-OAuth-Scopes", "user:email, write:repo_hook, read:user"]),
        ])
        deny_items = ("write:repo_hook", "user:email", "workflow")
        deny_generator = (item for item in deny_items)

        parsed_scopes, denied = _run_oauth_scope_chain(headers, deny_generator)

        self.assertEqual(
            parsed_scopes,
            {"user:email", "write:repo_hook", "read:user"},
        )
        self.assertEqual(denied, {"user:email", "write:repo_hook"})

    def test_chain_accepts_present_empty_header_as_empty_scope_set(self):
        headers = [("X-OAuth-Scopes", "")]
        deny_list = ["repo", "delete_repo"]

        parsed_scopes, denied = _run_oauth_scope_chain(headers, deny_list)

        self.assertEqual(parsed_scopes, set())
        self.assertEqual(denied, set())

    def test_chain_returns_empty_denied_set_when_deny_list_is_disjoint_or_empty(self):
        headers = [("X-OAuth-Scopes", "read:org, gist")]

        parsed_scopes, denied_empty = _run_oauth_scope_chain(headers, [])
        self.assertEqual(parsed_scopes, {"read:org", "gist"})
        self.assertEqual(denied_empty, set())

        parsed_scopes, denied_disjoint = _run_oauth_scope_chain(
            headers,
            ("delete_repo", "admin:org"),
        )
        self.assertEqual(parsed_scopes, {"read:org", "gist"})
        self.assertEqual(denied_disjoint, set())

    def test_missing_scopes_header_refuses_before_parsing(self):
        cases = [
            [],
            [("Content-Type", "application/json"), ("X-Other-Header", "repo")],
        ]
        for headers in cases:
            with self.subTest(headers=headers):
                with self.assertRaises(GitHubOAuthScopesError) as ctx:
                    _run_oauth_scope_chain(headers, ["repo"])
                self.assertEqual(str(ctx.exception), GitHubOAuthScopesError.code)

    def test_multiple_scopes_headers_refuse_before_parsing(self):
        cases = [
            [
                ("X-OAuth-Scopes", "repo"),
                ("x-oauth-scopes", "gist"),
            ],
            [
                ("X-OAuth-Scopes", ""),
                ("X-OAuth-Scopes", "read:org"),
            ],
        ]
        for headers in cases:
            with self.subTest(headers=headers):
                with self.assertRaises(GitHubOAuthScopesError) as ctx:
                    _run_oauth_scope_chain(headers, ["repo"])
                self.assertEqual(str(ctx.exception), GitHubOAuthScopesError.code)
                for _, header_value in headers:
                    if header_value:
                        self.assertNotIn(header_value, str(ctx.exception))

    def test_non_sequence_headers_refuse_with_presence_error_without_leaking_value(self):
        offending_scope = "offending_scope_alpha"
        bad_headers = {"X-OAuth-Scopes": offending_scope}

        with self.assertRaises(GitHubOAuthScopesError) as ctx:
            _run_oauth_scope_chain(bad_headers, ["repo"])

        self.assertEqual(str(ctx.exception), GitHubOAuthScopesError.code)
        self.assertNotIn(offending_scope, str(ctx.exception))
        self.assertNotIn(offending_scope, repr(ctx.exception.args))

    def test_invalid_header_value_refuses_in_parser_without_leaking_value(self):
        invalid_values = [
            "offending_scope_trailing, ",
            "offending_scope_empty,,gist",
            "offending scope space",
            "offending_scope_tab\t",
            "offending_scope_ctrl\x00",
        ]
        for bad_value in invalid_values:
            with self.subTest(bad_value=bad_value):
                headers = [("X-OAuth-Scopes", bad_value)]
                extracted = extract_oauth_scopes_header(headers)
                self.assertEqual(extracted, bad_value)

                with self.assertRaises(GitHubOAuthScopesError) as ctx:
                    _run_oauth_scope_chain(headers, ["repo"])

                self.assertEqual(str(ctx.exception), GitHubOAuthScopesError.code)
                self.assertNotIn(bad_value, str(ctx.exception))
                self.assertNotIn(bad_value, repr(ctx.exception.args))

    def test_invalid_deny_list_refuses_with_validator_error_without_leaking_value(self):
        headers = [("X-OAuth-Scopes", "repo, read:org")]

        class _ExplodingIterable:
            def __iter__(self):
                yield "repo"
                raise RuntimeError("offending_scope_iter_boom")

        class _UnhashableStr(str):
            def __hash__(self):
                raise TypeError("offending_scope_hash_boom")

        bad_deny_lists = [
            ("offending_scope_string", "offending_scope_string"),
            (12345, "12345"),
            (["repo", 999], "999"),
            (_ExplodingIterable(), "offending_scope_iter_boom"),
            ([_UnhashableStr("offending_scope_unhashable")], "offending_scope_unhashable"),
        ]
        for bad_deny_list, leaked_marker in bad_deny_lists:
            with self.subTest(leaked_marker=leaked_marker):
                with self.assertRaises(ProjectOAuthPermissionsError) as ctx:
                    _run_oauth_scope_chain(headers, bad_deny_list)

                self.assertNotIsInstance(ctx.exception, GitHubOAuthScopesError)
                self.assertEqual(
                    str(ctx.exception),
                    ProjectOAuthPermissionsError.code,
                )
                self.assertNotIn(leaked_marker, str(ctx.exception))
                self.assertNotIn(leaked_marker, repr(ctx.exception.args))


if __name__ == "__main__":
    unittest.main()
