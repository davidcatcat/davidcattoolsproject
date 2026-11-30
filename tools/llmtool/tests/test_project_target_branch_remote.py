from pathlib import Path
import unittest

from llmtool.project_target_branch_remote import (
    ProjectTargetBranchRemoteError,
    resolve_target_branch_sha,
)


TARGET_SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "89abcdef0123456789abcdef0123456789abcdef"
MAIN_SHA = "f" * 40
OPERATIONS = {
    "publish": "PUBLISH_TARGET_BRANCH_UNAVAILABLE",
    "train": "TRAIN_TARGET_BRANCH_UNAVAILABLE",
}


def _line(sha, ref):
    return sha + "\t" + ref


def _listing(*entries):
    return "\n".join(entries) + "\n"


def _assert_code(testcase, code, func, *args):
    with testcase.assertRaises(ProjectTargetBranchRemoteError) as caught:
        func(*args)
    testcase.assertEqual(caught.exception.code, code)
    testcase.assertEqual(str(caught.exception), code)
    return caught.exception


class ResolveTargetBranchShaTests(unittest.TestCase):
    def test_publish_returns_exact_target_sha(self):
        listing = _listing(
            _line(MAIN_SHA, "refs/heads/main"),
            _line(TARGET_SHA, "refs/heads/trunk"),
        )
        self.assertEqual(
            resolve_target_branch_sha("trunk", listing, "publish"),
            TARGET_SHA,
        )

    def test_train_returns_exact_target_sha(self):
        listing = _listing(_line(TARGET_SHA, "refs/heads/release/2026.11"))
        self.assertEqual(
            resolve_target_branch_sha("release/2026.11", listing, "train"),
            TARGET_SHA,
        )

    def test_unicode_space_branch_returns_exact_target_sha(self):
        target_branch = "release\u00a0candidate"
        listing = _listing(
            _line(TARGET_SHA, "refs/heads/" + target_branch)
        )
        for operation in OPERATIONS:
            with self.subTest(operation=operation):
                self.assertEqual(
                    resolve_target_branch_sha(
                        target_branch, listing, operation
                    ),
                    TARGET_SHA,
                )

    def test_other_unicode_space_branch_names_resolve(self):
        for target_branch in ("topic\u2003name", "release\u2028candidate"):
            listing = _listing(
                _line(TARGET_SHA, "refs/heads/" + target_branch)
            )
            for operation in OPERATIONS:
                with self.subTest(
                    target_branch=target_branch, operation=operation
                ):
                    self.assertEqual(
                        resolve_target_branch_sha(
                            target_branch, listing, operation
                        ),
                        TARGET_SHA,
                    )

    def test_ascii_space_does_not_substitute_for_unicode_space_target(self):
        target_branch = "release\u00a0candidate"
        listing = _listing(
            _line(TARGET_SHA, "refs/heads/release candidate")
        )
        for operation, code in OPERATIONS.items():
            with self.subTest(operation=operation):
                _assert_code(
                    self,
                    code,
                    resolve_target_branch_sha,
                    target_branch,
                    listing,
                    operation,
                )

    def test_returns_a_forty_hex_string(self):
        listing = _listing(_line(TARGET_SHA, "refs/heads/trunk"))
        result = resolve_target_branch_sha("trunk", listing, "publish")
        self.assertEqual(len(result), 40)
        self.assertEqual(result, result.lower())

    def test_absent_target_ref_refuses_with_operation_code(self):
        listing = _listing(
            _line(MAIN_SHA, "refs/heads/main"),
            _line(OTHER_SHA, "refs/heads/other"),
        )
        for operation, code in OPERATIONS.items():
            with self.subTest(operation=operation):
                _assert_code(
                    self,
                    code,
                    resolve_target_branch_sha,
                    "trunk",
                    listing,
                    operation,
                )

    def test_empty_listing_refuses(self):
        for operation, code in OPERATIONS.items():
            with self.subTest(operation=operation):
                _assert_code(
                    self,
                    code,
                    resolve_target_branch_sha,
                    "trunk",
                    "",
                    operation,
                )

    def test_duplicate_target_ref_refuses(self):
        for second_sha in (TARGET_SHA, OTHER_SHA):
            with self.subTest(second_sha=second_sha):
                listing = _listing(
                    _line(TARGET_SHA, "refs/heads/trunk"),
                    _line(second_sha, "refs/heads/trunk"),
                )
                for operation, code in OPERATIONS.items():
                    with self.subTest(operation=operation):
                        _assert_code(
                            self,
                            code,
                            resolve_target_branch_sha,
                            "trunk",
                            listing,
                            operation,
                        )

    def test_duplicate_other_ref_refuses(self):
        listing = _listing(
            _line(TARGET_SHA, "refs/heads/trunk"),
            _line(OTHER_SHA, "refs/heads/other"),
            _line(OTHER_SHA, "refs/heads/other"),
        )
        _assert_code(
            self,
            "PUBLISH_TARGET_BRANCH_UNAVAILABLE",
            resolve_target_branch_sha,
            "trunk",
            listing,
            "publish",
        )

    def test_malformed_lines_refuse(self):
        malformed = (
            "only-one-field",
            TARGET_SHA + "\trefs/heads/trunk\textra-field",
            TARGET_SHA + "\trefs/tags/v1",
        )
        for line in malformed:
            listing = line + "\n" + _line(OTHER_SHA, "refs/heads/main")
            for operation, code in OPERATIONS.items():
                with self.subTest(line=line, operation=operation):
                    _assert_code(
                        self,
                        code,
                        resolve_target_branch_sha,
                        "trunk",
                        listing,
                        operation,
                    )

    def test_malformed_other_head_ref_refuses_even_with_valid_target(self):
        malformed_refs = (
            "refs/heads/bad..name",
            "refs/heads/bad name",
            "refs/heads/.hidden",
            "refs/heads/foo.lock",
            "refs/heads/trailing/",
            "refs/heads//double",
        )
        for bad_ref in malformed_refs:
            listing = _listing(
                _line(TARGET_SHA, "refs/heads/trunk"),
                _line(OTHER_SHA, bad_ref),
            )
            for operation, code in OPERATIONS.items():
                with self.subTest(bad_ref=bad_ref, operation=operation):
                    _assert_code(
                        self,
                        code,
                        resolve_target_branch_sha,
                        "trunk",
                        listing,
                        operation,
                    )

    def test_valid_unrelated_head_refs_do_not_block_target(self):
        unrelated_refs = (
            "refs/heads/-leading",
            "refs/heads/@",
            "refs/heads/refs/heads/topic",
            "refs/heads/release\u00a0candidate",
            "refs/heads/topic\u2003name",
            "refs/heads/release\u2028candidate",
        )
        target_line = _line(TARGET_SHA, "refs/heads/trunk")
        for unrelated_ref in unrelated_refs:
            unrelated_line = _line(OTHER_SHA, unrelated_ref)
            listings = (
                _listing(target_line, unrelated_line),
                _listing(unrelated_line, target_line),
            )
            for listing in listings:
                for operation in OPERATIONS:
                    with self.subTest(
                        unrelated_ref=unrelated_ref,
                        listing=listing,
                        operation=operation,
                    ):
                        self.assertEqual(
                            resolve_target_branch_sha(
                                "trunk", listing, operation
                            ),
                            TARGET_SHA,
                        )

    def test_blank_line_is_malformed(self):
        listing = _line(TARGET_SHA, "refs/heads/trunk") + "\n\n"
        _assert_code(
            self,
            "PUBLISH_TARGET_BRANCH_UNAVAILABLE",
            resolve_target_branch_sha,
            "trunk",
            listing,
            "publish",
        )

    def test_malformed_whitespace_and_separators_refuse(self):
        target_line = _line(TARGET_SHA, "refs/heads/trunk")
        other_line = _line(OTHER_SHA, "refs/heads/main")
        listings = (
            " " + target_line + "\n",
            "\t" + target_line + "\n",
            target_line + " \n",
            target_line.replace("\t", " ") + "\n",
            target_line + "\r\n",
            target_line + "\v" + other_line + "\n",
            target_line + "\f" + other_line + "\n",
            target_line + "\u2028" + other_line + "\n",
            target_line + "\n\v" + other_line + "\n",
            _line(TARGET_SHA, "refs/heads/trunk\v") + "\n",
        )
        for listing in listings:
            for operation, code in OPERATIONS.items():
                with self.subTest(listing=repr(listing), operation=operation):
                    _assert_code(
                        self,
                        code,
                        resolve_target_branch_sha,
                        "trunk",
                        listing,
                        operation,
                    )

    def test_sha_not_forty_lowercase_hex_refuses(self):
        bad_shas = (
            TARGET_SHA.upper(),
            TARGET_SHA[:-1],
            TARGET_SHA + "0",
            "g" + TARGET_SHA[1:],
            "",
        )
        for sha in bad_shas:
            listing = _listing(_line(sha, "refs/heads/trunk"))
            for operation, code in OPERATIONS.items():
                with self.subTest(sha=sha, operation=operation):
                    _assert_code(
                        self,
                        code,
                        resolve_target_branch_sha,
                        "trunk",
                        listing,
                        operation,
                    )

    def test_non_string_listing_refuses(self):
        for value in (None, 17, ["not", "listing"]):
            with self.subTest(value=value):
                _assert_code(
                    self,
                    "PUBLISH_TARGET_BRANCH_UNAVAILABLE",
                    resolve_target_branch_sha,
                    "trunk",
                    value,
                    "publish",
                )

    def test_unknown_operation_refuses_invalid(self):
        listing = _listing(_line(TARGET_SHA, "refs/heads/trunk"))
        for operation in ("", "merge", "PUBLISH", None, [], {}, ["publish"],
                          ("train",)):
            with self.subTest(operation=operation):
                _assert_code(
                    self,
                    "PROJECT_TARGET_BRANCH_INVALID",
                    resolve_target_branch_sha,
                    "trunk",
                    listing,
                    operation,
                )

    def test_invalid_target_branch_refuses_invalid(self):
        listing = _listing(_line(TARGET_SHA, "refs/heads/trunk"))
        for branch in ("", "refs/heads/main", "-leading", "has space",
                       "two..dots", "trailing/"):
            with self.subTest(branch=branch):
                _assert_code(
                    self,
                    "PROJECT_TARGET_BRANCH_INVALID",
                    resolve_target_branch_sha,
                    branch,
                    listing,
                    "publish",
                )

    def test_prefix_and_suffix_branches_never_match(self):
        listing = _listing(
            _line(OTHER_SHA, "refs/heads/trunk/child"),
            _line(OTHER_SHA, "refs/heads/trunk-extra"),
            _line(OTHER_SHA, "refs/heads/my-trunk"),
            _line(OTHER_SHA, "refs/heads/xtrunk"),
        )
        for operation, code in OPERATIONS.items():
            with self.subTest(operation=operation):
                _assert_code(
                    self,
                    code,
                    resolve_target_branch_sha,
                    "trunk",
                    listing,
                    operation,
                )

    def test_main_is_never_assumed_or_returned(self):
        listing = _listing(_line(MAIN_SHA, "refs/heads/main"))
        for operation, code in OPERATIONS.items():
            with self.subTest(operation=operation):
                _assert_code(
                    self,
                    code,
                    resolve_target_branch_sha,
                    "trunk",
                    listing,
                    operation,
                )

    def test_refusal_does_not_show_the_offending_value(self):
        offending = _line("notahash", "refs/heads/trunk")
        listing = offending + "\n" + _line(OTHER_SHA, "refs/heads/main")
        caught = _assert_code(
            self,
            "PUBLISH_TARGET_BRANCH_UNAVAILABLE",
            resolve_target_branch_sha,
            "trunk",
            listing,
            "publish",
        )
        self.assertNotIn("notahash", str(caught))
        self.assertNotIn("notahash", repr(caught))

    def test_module_source_has_no_file_git_gh_or_network_access(self):
        source = self._source()
        for forbidden in (
            "subprocess",
            "os.environ",
            "os.system",
            "os.popen",
            "open(",
            "read_text",
            ".exists(",
            ".is_dir(",
            "socket",
            "urllib",
            "requests",
            "github_get",
            "import git",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_module_reuses_target_branch_validation(self):
        source = self._source()
        self.assertIn(
            "from .project_github_identity import _valid_target_branch",
            source,
        )

    @staticmethod
    def _source():
        source_path = (
            Path(__file__).parents[1]
            / "llmtool"
            / "project_target_branch_remote.py"
        )
        return source_path.read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
