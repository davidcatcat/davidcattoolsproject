import collections
from pathlib import Path
import unittest

from llmtool.github_oauth_scopes import GitHubOAuthScopesError
from llmtool.github_scopes_header import extract_oauth_scopes_header


class _TwoStringPairSequence:
    """A minimal user-defined two-string sequence (no Sequence base)."""

    def __init__(self, items):
        self._items = tuple(items)

    def __len__(self):
        return len(self._items)

    def __getitem__(self, index):
        if isinstance(index, int) and -len(self._items) <= index < len(
            self._items,
        ):
            return self._items[index]
        raise IndexError(index)


class GitHubScopesHeaderTests(unittest.TestCase):
    def _assert_refuses(self, headers):
        with self.assertRaises(GitHubOAuthScopesError) as caught:
            extract_oauth_scopes_header(headers)
        self.assertEqual(
            caught.exception.code, "GITHUB_PERMISSIONS_UNVERIFIABLE",
        )

    def test_single_header_returns_the_raw_value_unchanged(self):
        raw = " repo , user:email  ,workflow"
        self.assertEqual(
            extract_oauth_scopes_header([("X-OAuth-Scopes", raw)]), raw,
        )

    def test_single_header_on_a_tuple_container_of_mixed_pairs(self):
        headers = (("X-OAuth-Scopes", "repo"), ["Content-Type", "plain"])
        self.assertEqual(extract_oauth_scopes_header(headers), "repo")

    def test_sequence_containers_other_than_list_and_tuple(self):
        for headers in (
            collections.UserList([("X-OAuth-Scopes", "repo")]),
            collections.deque([("X-OAuth-Scopes", "repo")]),
        ):
            with self.subTest(container=type(headers).__name__):
                self.assertEqual(
                    extract_oauth_scopes_header(headers), "repo",
                )

    def test_non_list_sequence_containers_still_refuse(self):
        for headers in (
            collections.UserList([]),
            collections.UserList([("X-OAuth-Scopes", "repo"),
                                  ("X-OAuth-Scopes", "gist")]),
            collections.deque([("X-Auth-Scopes", "repo")]),
        ):
            with self.subTest(container=type(headers).__name__):
                self._assert_refuses(headers)

    def test_sequence_pairs_other_than_list_and_tuple(self):
        for pair in (
            collections.UserList(["X-OAuth-Scopes", "repo"]),
            collections.deque(["X-OAuth-Scopes", "repo"]),
            _TwoStringPairSequence(("X-OAuth-Scopes", "repo")),
        ):
            with self.subTest(pair=type(pair).__name__):
                self.assertEqual(
                    extract_oauth_scopes_header([pair]), "repo",
                )

    def test_sequence_pair_that_is_not_two_strings_refuses(self):
        for pair in (
            collections.UserList(["X-OAuth-Scopes"]),
            collections.UserList(["X-OAuth-Scopes", "repo", "gist"]),
            collections.deque([b"X-OAuth-Scopes", "repo"]),
            _TwoStringPairSequence(("X-OAuth-Scopes",)),
        ):
            with self.subTest(pair=type(pair).__name__):
                self._assert_refuses([pair])

    def test_header_name_matches_case_insensitively(self):
        for name in ("X-OAuth-Scopes", "x-oauth-scopes",
                     "X-OAUTH-SCOPES", "x-OAuth-sCopes"):
            with self.subTest(name=name):
                self.assertEqual(
                    extract_oauth_scopes_header([(name, "repo")]), "repo",
                )

    def test_non_ascii_case_variants_do_not_match(self):
        for name in ("x\u2010oauth-scopes", "x-oauth\u2011scopes",
                     "X\u00A0OAuth-Scopes"):
            with self.subTest(name=name):
                self._assert_refuses([(name, "repo")])

    def test_missing_header_refuses(self):
        for headers in (
            [],
            [("Content-Type", "application/json")],
            [("X-Auth-Scopes", "repo")],
            [("X-OAuth-Scope", "repo")],
        ):
            with self.subTest(headers=headers):
                self._assert_refuses(headers)

    def test_two_or_more_headers_refuse(self):
        for headers in (
            [("X-OAuth-Scopes", "repo"), ("X-OAuth-Scopes", "gist")],
            [("X-OAuth-Scopes", "repo"), ("x-oauth-scopes", "gist")],
            [("X-OAuth-Scopes", "repo"),
             ("Content-Length", "4"),
             ("X-OAUTH-SCOPES", "gist")],
        ):
            with self.subTest(headers=headers):
                self._assert_refuses(headers)

    def test_pair_that_is_not_two_strings_refuses(self):
        for headers in (
            [("X-OAuth-Scopes", b"repo")],
            [(b"X-OAuth-Scopes", "repo")],
            [(3, "repo")],
            [("X-OAuth-Scopes", None)],
            [("X-OAuth-Scopes",)],
            [("X-OAuth-Scopes", "repo", 3)],
            ["X-OAuth-Scopes"],
            [None],
            [("X-OAuth-Scopes", "repo"), ("Content-Type", 3)],
        ):
            with self.subTest(headers=headers):
                self._assert_refuses(headers)

    def test_headers_that_are_not_a_sequence_refuse(self):
        for headers in (
            None,
            42,
            True,
            "X-OAuth-Scopes",
            {"X-OAuth-Scopes": "repo"},
            b"X-OAuth-Scopes",
            collections.UserDict({"X-OAuth-Scopes": "repo"}),
            collections.defaultdict(str, {"X-OAuth-Scopes": "repo"}),
        ):
            with self.subTest(headers=type(headers).__name__):
                self._assert_refuses(headers)

    def test_present_empty_value_is_returned_not_substituted(self):
        self.assertEqual(
            extract_oauth_scopes_header([("X-OAuth-Scopes", "")]), "",
        )

    def test_refusal_never_shows_the_offending_value(self):
        marker = "synthetic-scope-marker-01"
        for headers in (
            [("X-OAuth-Scopes", marker), ("X-OAuth-Scopes", marker)],
            [(marker,)],
            {"X-OAuth-Scopes": marker},
            collections.UserDict({"X-OAuth-Scopes": marker}),
        ):
            with self.subTest(headers=type(headers).__name__):
                with self.assertRaises(GitHubOAuthScopesError) as caught:
                    extract_oauth_scopes_header(headers)
                self.assertEqual(
                    caught.exception.code, "GITHUB_PERMISSIONS_UNVERIFIABLE",
                )
                self.assertNotIn(marker, str(caught.exception))

    def test_call_does_not_mutate_the_headers(self):
        headers = [["X-OAuth-Scopes", "repo"], ["Content-Type", "plain"]]
        snapshot = [list(pair) for pair in headers]
        self.assertEqual(extract_oauth_scopes_header(headers), "repo")
        self.assertEqual([list(pair) for pair in headers], snapshot)

    def test_module_source_makes_no_network_or_file_calls(self):
        source_path = (
            Path(__file__).parents[1] / "llmtool" / "github_scopes_header.py"
        )
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "urllib", "socket", "requests",
                          "http.client", "open("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
