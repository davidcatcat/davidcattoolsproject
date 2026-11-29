from pathlib import Path
import unittest

from llmtool.github_oauth_scopes import (
    GitHubOAuthScopesError,
    denied_scopes,
    parse_oauth_scopes,
)


class GitHubOAuthScopesTests(unittest.TestCase):
    def test_empty_value_means_no_scopes(self):
        self.assertEqual(parse_oauth_scopes(""), set())

    def test_single_scope_parses(self):
        self.assertEqual(parse_oauth_scopes("repo"), {"repo"})

    def test_spacing_variants_parse_to_the_same_scopes(self):
        expected = {"repo", "user:email", "workflow"}
        for value in (
            "repo,user:email,workflow",
            "repo, user:email, workflow",
            " repo ,user:email , workflow ",
            "  repo  ,  user:email  ,  workflow  ",
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_oauth_scopes(value), expected)

    def test_duplicates_collapse_into_one(self):
        self.assertEqual(parse_oauth_scopes("repo, repo,  repo "), {"repo"})

    def test_non_string_value_refuses(self):
        for value in (None, 3, b"repo", ["repo"], ("repo",)):
            with self.subTest(value=value):
                with self.assertRaises(GitHubOAuthScopesError) as caught:
                    parse_oauth_scopes(value)
                self.assertEqual(
                    caught.exception.code, "GITHUB_PERMISSIONS_UNVERIFIABLE",
                )

    def test_name_empty_after_trimming_refuses(self):
        for value in ("repo, , user", ",repo", "repo,", ",", "   "):
            with self.subTest(value=value):
                with self.assertRaises(GitHubOAuthScopesError) as caught:
                    parse_oauth_scopes(value)
                self.assertEqual(
                    caught.exception.code, "GITHUB_PERMISSIONS_UNVERIFIABLE",
                )

    def test_name_containing_whitespace_refuses(self):
        for value in (
            "repo, bad scope",
            "repo, bad\tscope",
            "repo, bad\nscope",
            "repo, bad\rscore",
            "repo, bad\xa0scope",
            "repo, bad\u2007scope",
            # Only spaces (U+0020) around the commas are trimmed; a tab,
            # CR, LF, FF or the file separators U+001C to U+001F at the
            # edge of a name is not a space and must refuse.
            "repo\t",
            "repo\n",
            "repo\r",
            "repo\x0b",
            "repo\x0c",
            "\x1crepo",
            "repo\x1f",
            "repo\x85,user",
        ):
            with self.subTest(value=value):
                with self.assertRaises(GitHubOAuthScopesError) as caught:
                    parse_oauth_scopes(value)
                self.assertEqual(
                    caught.exception.code, "GITHUB_PERMISSIONS_UNVERIFIABLE",
                )

    def test_name_containing_control_character_refuses(self):
        for value in (
            "repo, bad\x00scope",
            "repo, bad\x1bscope",
            "repo, bad\x7fscore",
            "repo, bad\x85scope",
            "\x00repo",
        ):
            with self.subTest(value=value):
                with self.assertRaises(GitHubOAuthScopesError) as caught:
                    parse_oauth_scopes(value)
                self.assertEqual(
                    caught.exception.code, "GITHUB_PERMISSIONS_UNVERIFIABLE",
                )

    def test_denied_scopes_returns_matching_names(self):
        scopes = parse_oauth_scopes("repo, user:email, workflow")
        self.assertEqual(
            denied_scopes(scopes, ["user:email", "gist"]),
            {"user:email"},
        )

    def test_denied_scopes_with_no_match_is_empty(self):
        scopes = parse_oauth_scopes("repo, workflow")
        self.assertEqual(denied_scopes(scopes, ["gist", "admin:org"]), set())

    def test_denied_scopes_with_empty_list_is_empty(self):
        scopes = parse_oauth_scopes("repo")
        self.assertEqual(denied_scopes(scopes, []), set())

    def test_denied_scopes_accepts_a_one_shot_iterable(self):
        scopes = parse_oauth_scopes("repo, user:email")
        deny_list = (name for name in ("user:email", "gist"))
        self.assertEqual(denied_scopes(scopes, deny_list), {"user:email"})

    def test_denied_scopes_on_empty_scopes_is_empty(self):
        self.assertEqual(denied_scopes(parse_oauth_scopes(""), ["gist"]), set())

    def test_denied_scopes_requires_a_caller_deny_list(self):
        with self.assertRaises(TypeError):
            denied_scopes(parse_oauth_scopes("repo"))

    def test_module_source_makes_no_network_or_file_calls(self):
        source_path = (
            Path(__file__).parents[1] / "llmtool" / "github_oauth_scopes.py"
        )
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "urllib", "socket", "requests",
                          "http.client", "open("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
