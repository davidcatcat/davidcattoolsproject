"""Tests for device and inode identity of a project root and its .git directory."""

import os
import tempfile
import unittest

from llmtool.project_root_stat import (
    PROJECT_IDENTITY_UNVERIFIED,
    PROJECT_ROOT_STALE,
    ProjectRootStatError,
    compare_root_identity,
    observe_root_identity,
)


class ProjectRootStatTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.base = self._temporary.name
        self.root = os.path.join(self.base, "project")
        os.mkdir(self.root)

    def sibling(self, name):
        return os.path.join(self.base, name)

    def make_git_dir(self):
        git_dir = os.path.join(self.root, ".git")
        os.mkdir(git_dir)
        return git_dir

    def symlink(self, target, link):
        try:
            os.symlink(target, link)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"symbolic links unavailable: {error}")

    def assertRefusal(self, code, call):
        with self.assertRaises(ProjectRootStatError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_codes_are_fixed_upper_case_and_distinct(self):
        self.assertEqual(PROJECT_ROOT_STALE, "PROJECT_ROOT_STALE")
        self.assertEqual(PROJECT_IDENTITY_UNVERIFIED, "PROJECT_IDENTITY_UNVERIFIED")
        self.assertNotEqual(PROJECT_ROOT_STALE, PROJECT_IDENTITY_UNVERIFIED)

    def test_observe_returns_lstat_device_and_inode_for_both_paths(self):
        git_dir = self.make_git_dir()
        root_stat = os.lstat(self.root)
        git_stat = os.lstat(git_dir)
        self.assertEqual(
            observe_root_identity(self.root),
            {
                "canonical_root": {
                    "device": root_stat.st_dev,
                    "inode": root_stat.st_ino,
                },
                "git_dir": {
                    "device": git_stat.st_dev,
                    "inode": git_stat.st_ino,
                },
            },
        )

    def test_observe_refuses_missing_root(self):
        self.assertRefusal(
            PROJECT_IDENTITY_UNVERIFIED,
            lambda: observe_root_identity(self.sibling("missing-root")),
        )

    def test_observe_refuses_missing_git_without_partial_result(self):
        # The root is measurable, but the missing .git must still refuse.
        self.assertRefusal(
            PROJECT_IDENTITY_UNVERIFIED,
            lambda: observe_root_identity(self.root),
        )

    def test_observe_refuses_root_that_is_not_a_directory(self):
        path = self.sibling("root-file")
        with open(path, "w", encoding="utf-8"):
            pass
        self.assertRefusal(PROJECT_IDENTITY_UNVERIFIED,
                           lambda: observe_root_identity(path))

    def test_observe_refuses_git_that_is_not_a_directory(self):
        with open(os.path.join(self.root, ".git"), "w", encoding="utf-8"):
            pass
        self.assertRefusal(PROJECT_IDENTITY_UNVERIFIED,
                           lambda: observe_root_identity(self.root))

    def test_observe_refuses_symbolic_link_root_without_following(self):
        self.make_git_dir()
        link = self.sibling("project-link")
        self.symlink(self.root, link)
        self.assertTrue(os.path.isdir(link))
        self.assertRefusal(PROJECT_IDENTITY_UNVERIFIED,
                           lambda: observe_root_identity(link))

    def test_observe_refuses_symbolic_link_git_without_following(self):
        real_git = self.sibling("real-git")
        os.mkdir(real_git)
        link = os.path.join(self.root, ".git")
        self.symlink(real_git, link)
        self.assertTrue(os.path.isdir(link))
        self.assertRefusal(PROJECT_IDENTITY_UNVERIFIED,
                           lambda: observe_root_identity(self.root))

    def test_observe_refuses_non_text_root(self):
        for value in (None, 7, b"/tmp/project", ""):
            with self.subTest(value=repr(value)):
                self.assertRefusal(
                    PROJECT_IDENTITY_UNVERIFIED,
                    lambda value=value: observe_root_identity(value),
                )

    def test_compare_accepts_matching_recorded_identity(self):
        self.make_git_dir()
        recorded = observe_root_identity(self.root)
        self.assertEqual(compare_root_identity(self.root, recorded), recorded)

    def test_compare_refuses_changed_device(self):
        self.make_git_dir()
        recorded = observe_root_identity(self.root)
        recorded["canonical_root"]["device"] += 1
        self.assertRefusal(PROJECT_ROOT_STALE,
                           lambda: compare_root_identity(self.root, recorded))

    def test_compare_refuses_changed_inode(self):
        self.make_git_dir()
        recorded = observe_root_identity(self.root)
        recorded["git_dir"]["inode"] += 1
        self.assertRefusal(PROJECT_ROOT_STALE,
                           lambda: compare_root_identity(self.root, recorded))

    def test_compare_refuses_when_git_is_removed_after_recording(self):
        git_dir = self.make_git_dir()
        recorded = observe_root_identity(self.root)
        os.rmdir(git_dir)
        self.assertRefusal(PROJECT_ROOT_STALE,
                           lambda: compare_root_identity(self.root, recorded))

    def test_compare_refuses_missing_root(self):
        recorded = {
            "canonical_root": {"device": 1, "inode": 1},
            "git_dir": {"device": 1, "inode": 2},
        }
        self.assertRefusal(
            PROJECT_ROOT_STALE,
            lambda: compare_root_identity(self.sibling("missing-root"), recorded),
        )

    def test_compare_refuses_symbolic_link_paths(self):
        self.make_git_dir()
        recorded = observe_root_identity(self.root)
        root_link = self.sibling("project-link")
        self.symlink(self.root, root_link)
        self.assertRefusal(PROJECT_ROOT_STALE,
                           lambda: compare_root_identity(root_link, recorded))

        real_git = self.sibling("real-git")
        os.mkdir(real_git)
        git_link = os.path.join(self.root, ".git")
        os.rmdir(git_link)
        self.symlink(real_git, git_link)
        self.assertRefusal(PROJECT_ROOT_STALE,
                           lambda: compare_root_identity(self.root, recorded))

    def test_compare_refuses_non_directory_paths(self):
        self.make_git_dir()
        recorded = observe_root_identity(self.root)
        root_file = self.sibling("root-file")
        with open(root_file, "w", encoding="utf-8"):
            pass
        self.assertRefusal(PROJECT_ROOT_STALE,
                           lambda: compare_root_identity(root_file, recorded))

        git_file = self.sibling("git-file")
        with open(git_file, "w", encoding="utf-8"):
            pass
        os.rmdir(os.path.join(self.root, ".git"))
        os.rename(git_file, os.path.join(self.root, ".git"))
        self.assertRefusal(PROJECT_ROOT_STALE,
                           lambda: compare_root_identity(self.root, recorded))

    def test_compare_refuses_malformed_recorded_identity(self):
        self.make_git_dir()
        good = observe_root_identity(self.root)
        cases = (
            ("not a mapping", None),
            ("list", []),
            ("missing part", {"canonical_root": good["canonical_root"]}),
            ("extra part", dict(good, extra=good["git_dir"])),
            ("part not mapping", dict(good, git_dir=[])),
            ("missing number",
             {"canonical_root": {"device": good["canonical_root"]["device"]},
              "git_dir": good["git_dir"]}),
            ("extra number",
             {"canonical_root": dict(good["canonical_root"], extra=1),
              "git_dir": good["git_dir"]}),
            ("boolean",
             {"canonical_root": dict(good["canonical_root"], device=True),
              "git_dir": good["git_dir"]}),
            ("float",
             {"canonical_root": dict(good["canonical_root"], inode=1.0),
              "git_dir": good["git_dir"]}),
            ("text",
             {"canonical_root": dict(good["canonical_root"], inode="1"),
              "git_dir": good["git_dir"]}),
            ("negative",
             {"canonical_root": dict(good["canonical_root"], device=-1),
              "git_dir": good["git_dir"]}),
        )
        for label, recorded in cases:
            with self.subTest(label=label):
                self.assertRefusal(
                    PROJECT_ROOT_STALE,
                    lambda recorded=recorded: compare_root_identity(
                        self.root, recorded),
                )


if __name__ == "__main__":
    unittest.main()
